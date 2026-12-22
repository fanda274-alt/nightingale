mod backgrounds;
mod logging;
mod microphones;

use std::{
    collections::HashMap,
    path::Path,
    sync::{Arc, Mutex},
};

use app_api::{CommandRuntime, CommandState};
use app_core::{AppConfig, SongsStore, WindowState, position_on_screen};
use backgrounds::import_custom_background;
use base64::{engine::general_purpose::STANDARD as B64, Engine as _};
use microphones::{
    list_microphones, set_mic_monitoring, set_monitor_gain, start_mic_capture, stop_mic_capture,
};
use serde_json::Value;
use server::{AppState as RemoteAppState, EventBus};
use tauri::{
    AppHandle, Emitter, Manager, PhysicalPosition, PhysicalSize, RunEvent, WebviewWindow,
    WebviewWindowBuilder, WindowEvent,
};

#[derive(Clone)]
struct DesktopRuntime {
    app: AppHandle,
    events: Arc<EventBus>,
}

/// Owns the LAN listener and the token phones present.
struct RemoteServer {
    commands: CommandState,
    events: Arc<EventBus>,
    control: Mutex<app_core::RemoteControl>,
    listener: Mutex<Option<tauri::async_runtime::JoinHandle<()>>>,
    /// Set when the listener could not bind, so the UI reports an unavailable
    /// link instead of showing a QR code no phone can open.
    failure: Mutex<Option<String>>,
}

impl RemoteServer {
    fn new(commands: CommandState, events: Arc<EventBus>) -> Self {
        Self {
            commands,
            events,
            control: Mutex::new(app_core::RemoteControl::load()),
            listener: Mutex::new(None),
            failure: Mutex::new(None),
        }
    }

    fn info(&self) -> app_core::RemoteInfo {
        if self
            .failure
            .lock()
            .map(|failure| failure.is_some())
            .unwrap_or(false)
        {
            return app_core::RemoteInfo {
                url: None,
                qr_svg: None,
            };
        }

        let control = self
            .control
            .lock()
            .unwrap_or_else(|error| error.into_inner());
        control.info()
    }

    async fn start(&self) -> Result<(), String> {
        if self
            .listener
            .lock()
            .unwrap_or_else(|error| error.into_inner())
            .is_some()
        {
            return Ok(());
        }

        let address = std::net::SocketAddr::from(([0, 0, 0, 0], app_core::REMOTE_PORT));
        let listener = match tokio::net::TcpListener::bind(address).await {
            Ok(listener) => listener,
            Err(error) => {
                let message = format!("cannot listen on port {}: {error}", app_core::REMOTE_PORT);
                *self
                    .failure
                    .lock()
                    .unwrap_or_else(|poisoned| poisoned.into_inner()) = Some(message.clone());
                return Err(message);
            }
        };

        let control = self
            .control
            .lock()
            .unwrap_or_else(|error| error.into_inner())
            .clone();
        let state = RemoteAppState::new(
            self.commands.clone(),
            self.events.clone(),
            control,
            server::RemoteAddress::new(address, None),
            false,
            false,
        );

        tracing::info!(%address, "remote control listening");
        let handle = tauri::async_runtime::spawn(serve_remote(listener, state));
        *self
            .listener
            .lock()
            .unwrap_or_else(|error| error.into_inner()) = Some(handle);

        Ok(())
    }
}

async fn serve_remote(listener: tokio::net::TcpListener, state: RemoteAppState) {
    if let Err(error) =
        axum::serve(listener, server::remote_router(state).into_make_service()).await
    {
        tracing::error!("remote control server error: {error}");
    }
}

#[derive(Default)]
struct WindowStates(Arc<Mutex<HashMap<String, WindowState>>>);

fn saved_window_state(config: &AppConfig, label: &str) -> WindowState {
    match label {
        "main" => config.desktop_window.clone(),
        "playback" => config.playback_window.clone(),
        _ => WindowState::default(),
    }
}

fn save_window_state(label: &str, state: WindowState) {
    if !matches!(label, "main" | "playback") {
        return;
    }
    // Under the config lock: a load/modify/save here raced the settings page
    // and one of the two saves was lost.
    AppConfig::update(|config| {
        if label == "main" {
            config.desktop_window = state;
        } else {
            config.playback_window = state;
        }
    });
}

/// Keeps the size the window has on its own. A minimized or fullscreen window
/// reports one it must not come back with, so what was known before stays.
fn track_window_size(window: &WebviewWindow, state: &mut WindowState) {
    if window.is_minimized().unwrap_or(false) || window_immersive(window.clone()).unwrap_or(false) {
        return;
    }
    state.maximized = window.is_maximized().unwrap_or(false);
    if !state.maximized {
        if let Ok(size) = window.inner_size() {
            state.width = Some(size.width);
            state.height = Some(size.height);
        }
    }
}

fn save_tracked_window(window: &WebviewWindow) {
    let states = window.state::<WindowStates>().inner().0.clone();
    let state = states.lock().ok().and_then(|mut states| {
        let state = states.get_mut(window.label())?;
        track_window_size(window, state);
        Some(state.clone())
    });
    if let Some(state) = state {
        save_window_state(window.label(), state);
    }
}

fn register_window_state(window: &WebviewWindow, state: WindowState) {
    let label = window.label().to_string();
    let states = window.state::<WindowStates>().inner().0.clone();
    if let Ok(mut states) = states.lock() {
        states.insert(label.clone(), state);
    }
    let app = window.app_handle().clone();
    let tracked_window = window.clone();
    window.on_window_event(move |event| match event {
        // Asking the window for its state would slow a drag down on macOS; there
        // the size is only taken when the window closes.
        WindowEvent::Resized(_) if !cfg!(target_os = "macos") => {
            if let Ok(mut states) = states.lock() {
                if let Some(state) = states.get_mut(&label) {
                    track_window_size(&tracked_window, state);
                }
            }
        }
        WindowEvent::CloseRequested { .. } => save_tracked_window(&tracked_window),
        WindowEvent::Destroyed if label == "main" => app.exit(0),
        // Normally the playback window publishes "no song" before it closes;
        // if it went without, the analyzer would stay at idle priority.
        WindowEvent::Destroyed if label == "playback" => {
            app.state::<CommandState>().end_session_playback();
        }
        _ => {}
    });
}

/// Gives a new window its saved size, or its default one, so that all of it is
/// on the screen, and keeps track of it from then on.
fn configure_window_state(window: &WebviewWindow, state: WindowState) {
    if let Err(error) = place_window(window, &state) {
        tracing::warn!("could not place the {} window: {error}", window.label());
    }
    if state.maximized {
        let _ = window.maximize();
    }
    register_window_state(window, state);
}

fn place_window(window: &WebviewWindow, state: &WindowState) -> tauri::Result<()> {
    let (inner, outer) = (window.inner_size()?, window.outer_size()?);
    let frame = (
        outer.width.saturating_sub(inner.width),
        outer.height.saturating_sub(inner.height),
    );
    let monitor = match window.current_monitor()? {
        Some(monitor) => Some(monitor),
        None => window.primary_monitor()?,
    };
    let area = monitor.as_ref().map(|monitor| *monitor.work_area());
    let room = area.map_or((0, 0), |area| {
        (
            area.size.width.saturating_sub(frame.0),
            area.size.height.saturating_sub(frame.1),
        )
    });
    let (width, height) = state.content_size((inner.width, inner.height), room);
    window.set_size(PhysicalSize::new(width, height))?;
    if let Some(area) = area {
        let at = window.outer_position()?;
        let (x, y) = position_on_screen(
            (at.x, at.y),
            (width + frame.0, height + frame.1),
            (area.position.x, area.position.y),
            (area.size.width, area.size.height),
        );
        if (x, y) != (at.x, at.y) {
            window.set_position(PhysicalPosition::new(x, y))?;
        }
    }
    Ok(())
}

fn save_open_window_states(app: &AppHandle) {
    for window in app.webview_windows().values() {
        save_tracked_window(window);
    }
}

impl CommandRuntime for DesktopRuntime {
    fn emit(&self, name: &str, payload: Value) {
        let _ = self.app.emit(name, payload.clone());
        self.events.emit_value(name, payload);
    }

    fn set_monitor_gain(&self, gain: f32) {
        set_monitor_gain(gain);
    }

    fn allow_directory(&self, path: &Path) -> Result<(), String> {
        self.app
            .asset_protocol_scope()
            .allow_directory(path, true)
            .map_err(|error| format!("failed to allow asset protocol for {path:?}: {error}"))
    }
}

#[tauri::command]
async fn dispatch_command(
    state: tauri::State<'_, CommandState>,
    name: String,
    payload: Value,
) -> Result<Value, String> {
    app_api::dispatch(state.inner().clone(), &name, payload)
        .await
        .map_err(|error| error.to_string())
}

#[tauri::command]
fn get_media_endpoint() -> app_core::MediaEndpoint {
    app_core::media_server::endpoint()
}

#[tauri::command]
fn remote_control_info(remote: tauri::State<'_, RemoteServer>) -> app_core::RemoteInfo {
    remote.info()
}

#[tauri::command]
fn frontend_ready(window: tauri::Window) -> Result<(), String> {
    window.show().map_err(|error| error.to_string())
}

/// True for native fullscreen or macOS "simple" fullscreen (`set_simple_fullscreen`), where
/// `isFullscreen()` stays false but the window fills the screen.
#[tauri::command]
fn window_immersive(window: WebviewWindow) -> Result<bool, String> {
    if window.is_fullscreen().map_err(|e| e.to_string())? {
        return Ok(true);
    }
    #[cfg(target_os = "macos")]
    {
        let inner = window.inner_size().map_err(|e| e.to_string())?;
        if let Some(monitor) = window.current_monitor().map_err(|e| e.to_string())? {
            let ms = monitor.size();
            let dw = (inner.width as i32 - ms.width as i32).abs();
            let dh = (inner.height as i32 - ms.height as i32).abs();
            if dw <= 2 && dh <= 2 {
                return Ok(true);
            }
        }
    }
    Ok(false)
}

/// macOS simple fullscreen clears `Miniaturizable`; exit that mode before minimizing.
#[tauri::command]
fn minimize_window(window: WebviewWindow) -> Result<(), String> {
    #[cfg(target_os = "macos")]
    {
        let _ = window.set_simple_fullscreen(false);
    }
    window.minimize().map_err(|e| e.to_string())
}

/// Sizes a window the page opened as it was last time and keeps track of it.
#[tauri::command]
fn restore_window_state(app: AppHandle, label: String) -> Result<(), String> {
    if label != "main" && label != "playback" {
        return Err("unsupported window label".into());
    }
    let window = app
        .get_webview_window(&label)
        .ok_or_else(|| "window not found".to_string())?;
    configure_window_state(&window, saved_window_state(&AppConfig::load(), &label));
    Ok(())
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    // Taken before logging starts, which empties the log the running copy writes.
    let instance = app_core::acquire_instance_lock();
    if matches!(instance, Ok(None)) {
        return;
    }
    logging::init();
    if let Err(error) = &instance {
        tracing::warn!(%error, "could not check for another running copy; starting anyway");
    }

    tauri::Builder::default()
        .plugin(tauri_plugin_dialog::init())
        .plugin(tauri_plugin_opener::init())
        .plugin(tauri_plugin_os::init())
        .plugin(tauri_plugin_process::init())
        .invoke_handler(tauri::generate_handler![
            dispatch_command,
            frontend_ready,
            window_immersive,
            minimize_window,
            restore_window_state,
            import_custom_background,
            get_media_endpoint,
            remote_control_info,
            list_microphones,
            start_mic_capture,
            set_mic_monitoring,
            stop_mic_capture,
        ])
        .setup(|app| {
            let _ = dotenvy::dotenv();
            let events = Arc::new(EventBus::new());
            let commands = CommandState::new(Arc::new(DesktopRuntime {
                app: app.handle().clone(),
                events: events.clone(),
            }));
            app.manage(commands.clone());
            app.manage(RemoteServer::new(commands, events));
            app.manage(WindowStates::default());
            app_core::startup()?;
            app_core::media_server::start()?;
            let media_endpoint = app_core::media_server::endpoint();

            let handle = app.handle().clone();
            tauri::async_runtime::spawn(async move {
                let remote = handle.state::<RemoteServer>();
                if let Err(error) = remote.start().await {
                    tracing::error!(%error, "failed to start remote control");
                }
            });

            let config = AppConfig::load();
            set_monitor_gain(config.mic_monitor_gain());
            app.handle()
                .asset_protocol_scope()
                .allow_directory(config.effective_data_path(), true)
                .map_err(|e| format!("failed to allow asset protocol for data path: {e}"))?;
            app.handle()
                .asset_protocol_scope()
                .allow_directory(app_core::default_nightingale_dir(), true)
                .map_err(|e| format!("failed to allow asset protocol for default path: {e}"))?;
            for root in app_core::cache_roots() {
                app.handle()
                    .asset_protocol_scope()
                    .allow_directory(root, true)
                    .map_err(|e| format!("failed to allow asset protocol for cache path: {e}"))?;
            }
            let json = serde_json::to_string(&config).map_err(|e| e.to_string())?;
            let b64 = B64.encode(json.as_bytes());

            let songs_meta = SongsStore::load_meta();
            let meta_json = serde_json::to_string(&songs_meta).map_err(|e| e.to_string())?;
            let meta_b64 = B64.encode(meta_json.as_bytes());

            let endpoint_json =
                serde_json::to_string(&media_endpoint).map_err(|e| e.to_string())?;
            let endpoint_b64 = B64.encode(endpoint_json.as_bytes());

            // `atob` gives one character per byte, so the JSON's UTF-8 has to
            // be decoded as such: parsed straight from `atob`, Korean profile
            // and microphone names in the saved multiplayer setup came back
            // as mojibake and no longer matched anything.
            let init_script = format!(
                "(() => {{ \
                 const read = (b64) => JSON.parse(new TextDecoder().decode( \
                 Uint8Array.from(atob(b64), (c) => c.charCodeAt(0)))); \
                 window.__NIGHTINGALE_APP_CONFIG__ = read('{b64}'); \
                 window.__NIGHTINGALE_SONGS_META__ = read('{meta_b64}'); \
                 window.__NIGHTINGALE_MEDIA_ENDPOINT__ = read('{endpoint_b64}'); \
                 }})();",
            );

            let window_config = app
                .config()
                .app
                .windows
                .first()
                .ok_or_else(|| "tauri.conf.json must define at least one window".to_string())?;

            let window = WebviewWindowBuilder::from_config(app.handle(), window_config)
                .map_err(|e| e.to_string())?
                .initialization_script(init_script)
                .build()
                .map_err(|e| e.to_string())?;

            configure_window_state(&window, saved_window_state(&config, "main"));

            if config.fullscreen == Some(true) {
                let _ = window.set_simple_fullscreen(true);
            }

            Ok(())
        })
        .build(tauri::generate_context!())
        .expect("error while building tauri application")
        .run(|app, event| match event {
            RunEvent::ExitRequested { .. } => save_open_window_states(app),
            RunEvent::Exit => app_core::shutdown_server(),
            _ => {}
        });
}
