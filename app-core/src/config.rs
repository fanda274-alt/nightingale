use std::collections::{HashMap, HashSet};
use std::io::Write;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Mutex, PoisonError};

use serde::{Deserialize, Deserializer, Serialize};
use ts_rs::TS;

use crate::secret;
use crate::{
    backgrounds::{BackgroundSelection, CustomBackground},
    cache::{CachePaths, config_path},
    library_model::SongSort,
    playback_session::PlaybackPlayer,
};

/// Where the user wants Nightingale to source songs from. Persisted in
/// `config.json` and consumed by both the scanner and the analyzer.
#[derive(Clone, Serialize, Deserialize, TS, PartialEq, Eq)]
#[serde(tag = "kind", rename_all = "snake_case")]
#[ts(export)]
pub enum LibrarySource {
    Folder {
        path: PathBuf,
    },
    Jellyfin {
        base_url: String,
        user_id: String,
        username: String,
        /// Access token returned by `/Users/AuthenticateByName`. At rest in
        /// `config.json` this value is an encrypted envelope; in-memory and
        /// over IPC it's the plaintext token. See `secret.rs` for the on-disk
        /// format + migration semantics.
        access_token: String,
        /// Stable per-install identifier we hand to Jellyfin in the
        /// `X-Emby-Authorization` header. Generated once at connect time.
        device_id: String,
        /// Ids of the Jellyfin libraries (user views) the scan is restricted
        /// to. Empty means "every library" — preserves the pre-selection
        /// behaviour for configs written before this field existed.
        #[serde(default)]
        library_ids: Vec<String>,
    },
    Navidrome {
        base_url: String,
        username: String,
        /// Subsonic user password. Same secret-at-rest envelope as the
        /// Jellyfin `access_token` (encrypted in `config.json`, plaintext
        /// in-memory). Required at request time because the Subsonic auth
        /// token is `MD5(password + salt)` with a fresh salt per call.
        password: String,
    },
    Plex {
        base_url: String,
        server_name: String,
        machine_id: String,
        username: String,
        /// PMS access token obtained through hosted PIN linking or entered in
        /// the advanced manual flow. It is encrypted in `config.json` and is
        /// never placed in provider/media URLs.
        access_token: String,
        /// Stable install identity sent in Plex request headers.
        client_id: String,
        /// One or more explicitly selected Plex music section keys.
        section_ids: Vec<String>,
    },
}

#[derive(Debug, Clone, Serialize, Deserialize, TS, PartialEq, Eq)]
#[ts(export)]
pub struct LibrarySourceEntry {
    pub id: String,
    pub label: String,
    pub source: LibrarySource,
}

impl LibrarySourceEntry {
    pub fn new(source: LibrarySource) -> Self {
        Self {
            id: source.stable_id(),
            label: source.display_label(),
            source,
        }
    }
}

impl std::fmt::Debug for LibrarySource {
    fn fmt(&self, formatter: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            Self::Folder { path } => formatter
                .debug_struct("Folder")
                .field("path", path)
                .finish(),
            Self::Jellyfin {
                base_url,
                user_id,
                username,
                device_id,
                library_ids,
                ..
            } => formatter
                .debug_struct("Jellyfin")
                .field("base_url", base_url)
                .field("user_id", user_id)
                .field("username", username)
                .field("access_token", &"[REDACTED]")
                .field("device_id", device_id)
                .field("library_ids", library_ids)
                .finish(),
            Self::Navidrome {
                base_url, username, ..
            } => formatter
                .debug_struct("Navidrome")
                .field("base_url", base_url)
                .field("username", username)
                .field("password", &"[REDACTED]")
                .finish(),
            Self::Plex {
                base_url,
                server_name,
                machine_id,
                username,
                client_id,
                section_ids,
                ..
            } => formatter
                .debug_struct("Plex")
                .field("base_url", base_url)
                .field("server_name", server_name)
                .field("machine_id", machine_id)
                .field("username", username)
                .field("access_token", &"[REDACTED]")
                .field("client_id", client_id)
                .field("section_ids", section_ids)
                .finish(),
        }
    }
}

impl LibrarySource {
    pub fn kind(&self) -> &'static str {
        match self {
            Self::Folder { .. } => "folder",
            Self::Jellyfin { .. } => "jellyfin",
            Self::Navidrome { .. } => "navidrome",
            Self::Plex { .. } => "plex",
        }
    }

    /// Stable across restarts and config rewrites. A reconnect to the same
    /// server/user/path updates the existing source instead of duplicating it.
    pub fn stable_id(&self) -> String {
        let identity = match self {
            Self::Folder { path } => format!("folder:{}", path.to_string_lossy()),
            Self::Jellyfin {
                base_url, user_id, ..
            } => format!("jellyfin:{base_url}:{user_id}"),
            Self::Navidrome {
                base_url, username, ..
            } => format!("navidrome:{base_url}:{username}"),
            Self::Plex {
                base_url,
                machine_id,
                username,
                ..
            } => format!("plex:{base_url}:{machine_id}:{username}"),
        };
        let digest = blake3::hash(identity.as_bytes()).to_hex()[..12].to_string();
        format!("{}-{digest}", self.kind())
    }

    pub fn display_label(&self) -> String {
        match self {
            Self::Folder { path } => path.to_string_lossy().into_owned(),
            Self::Jellyfin { base_url, .. } => format!("Jellyfin: {base_url}"),
            Self::Navidrome { base_url, .. } => format!("Navidrome: {base_url}"),
            Self::Plex { server_name, .. } => format!("Plex: {server_name}"),
        }
    }

    /// Apply `transform` to every credential field that lives in the
    /// secret-at-rest envelope (Jellyfin's access token, Navidrome's
    /// password). New remote sources that carry secrets must extend this
    /// match.
    fn map_secret(self, transform: impl FnOnce(&str) -> String) -> Self {
        match self {
            Self::Folder { path } => Self::Folder { path },
            Self::Jellyfin {
                base_url,
                user_id,
                username,
                access_token,
                device_id,
                library_ids,
            } => Self::Jellyfin {
                base_url,
                user_id,
                username,
                access_token: transform(&access_token),
                device_id,
                library_ids,
            },
            Self::Navidrome {
                base_url,
                username,
                password,
            } => Self::Navidrome {
                base_url,
                username,
                password: transform(&password),
            },
            Self::Plex {
                base_url,
                server_name,
                machine_id,
                username,
                access_token,
                client_id,
                section_ids,
            } => Self::Plex {
                base_url,
                server_name,
                machine_id,
                username,
                access_token: transform(&access_token),
                client_id,
                section_ids,
            },
        }
    }
}

pub(crate) const ANALYZER_SETUP_REFRESH_VERSION: u32 = 1;

const LIGHT_WHISPER_MODEL: &str = "large-v3-turbo";
const LIGHT_BEAM_SIZE: u32 = 2;
const LIGHT_BATCH_SIZE: u32 = 1;
/// PCs with less installed memory than this that analyse on the CPU get the
/// light analysis settings suggested. 8 GB PCs report about 7.7 GiB.
const LIGHT_SETTINGS_MEMORY_GIB: f64 = 12.0;
/// Demucs: about 1–2 minutes a song on a 4-thread CPU, against roughly 25 for
/// the Roformer ("karaoke") separator.
const FAST_SEPARATOR: &str = "demucs";
/// The Roformer separator, far too slow to be a default without a GPU.
const ROFORMER_SEPARATOR: &str = "karaoke";

/// The analysis settings a fresh install picks on this PC, which "Restore
/// defaults" on the settings page writes too.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, TS)]
#[ts(export)]
pub struct AnalysisDefaults {
    /// No GPU for analysis here: separation and transcription run on the CPU.
    pub cpu_only: bool,
    pub separator: String,
    pub whisper_model: String,
    pub beam_size: u32,
    pub batch_size: u32,
}

impl AnalysisDefaults {
    /// The defaults for a PC with or without a GPU for analysis. Without one
    /// they are [`AppConfig::fill_light_analysis_defaults`], as at startup.
    pub(crate) fn for_machine(has_gpu: bool) -> Self {
        let mut config = AppConfig::default();
        config.fill_fresh_analysis_defaults(has_gpu);
        Self {
            cpu_only: !has_gpu,
            separator: config.separator().to_string(),
            whisper_model: config.whisper_model().to_string(),
            beam_size: config.beam_size(),
            batch_size: config.batch_size(),
        }
    }
}

/// What the notice that suggests lighter analysis settings on a CPU-only PC
/// with little memory is about.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, TS)]
#[ts(export)]
pub struct LightAnalysisSuggestion {
    /// The saved Whisper settings are heavier than the light ones.
    pub heavy_transcription: bool,
    /// The vocal separator is the Roformer model, which takes roughly 20–30
    /// minutes a song on such a PC. Only switched if the user asks.
    pub slow_separator: bool,
}

/// Config keys that setup, the library and the window code own. The settings
/// page never edits them, so a save from the page must not overwrite them with
/// the copy it loaded earlier (e.g. before setup picked the data folder).
const SERVER_OWNED_KEYS: &[&str] = &[
    "data_path",
    "cache_paths",
    "last_folder",
    "library_source",
    "library_sources",
    "custom_backgrounds",
    "language_overrides",
    "analyzer_setup_version",
    "desktop_window",
    "playback_window",
];

#[derive(Debug, Clone, Serialize, Deserialize, TS)]
#[ts(export)]
pub struct AppConfig {
    #[serde(default = "default_data_path_option")]
    pub data_path: Option<PathBuf>,
    #[serde(default)]
    pub cache_paths: Option<CachePaths>,
    /// Deprecated. Kept for one-shot migration into `library_source`; never
    /// written by code that has been through `with_defaults`.
    pub last_folder: Option<PathBuf>,
    #[serde(default)]
    pub library_source: Option<LibrarySource>,
    #[serde(default)]
    pub library_sources: Vec<LibrarySourceEntry>,
    pub last_theme: Option<usize>,
    #[serde(default)]
    pub custom_backgrounds: Vec<CustomBackground>,
    pub last_background: Option<BackgroundSelection>,
    pub guide_volume: Option<f64>,
    pub master_volume: Option<f64>,
    pub fullscreen: Option<bool>,
    #[serde(default)]
    #[ts(skip)]
    pub desktop_window: WindowState,
    #[serde(default)]
    #[ts(skip)]
    pub playback_window: WindowState,
    pub playback_mode: Option<String>,
    pub dark_mode: Option<bool>,
    pub mic_active: Option<bool>,
    /// `serde(alias = "mic_mirroring")` keeps configs written by builds that
    /// called this feature "mic mirroring" loading without a manual migration;
    /// the next `save` rewrites them under the new name.
    #[serde(alias = "mic_mirroring")]
    pub mic_monitoring: Option<bool>,
    #[serde(alias = "mic_mirror_gain")]
    pub mic_monitor_gain: Option<f64>,
    pub mic_latency_compensation_sec: Option<f64>,
    pub combine_multi_channel: Option<bool>,
    pub multiplayer_combine_multi_channel: Option<bool>,
    pub preferred_mic: Option<String>,
    pub multiplayer_players: Option<Vec<PlaybackPlayer>>,
    pub whisper_model: Option<String>,
    pub beam_size: Option<u32>,
    pub batch_size: Option<u32>,
    /// When `true`, songs are analysed with the beam and batch size that suit
    /// this PC's hardware; `beam_size` and `batch_size` keep the user's own
    /// choice for when it is turned off again.
    pub auto_tune: Option<bool>,
    pub last_video_flavor: Option<usize>,
    pub lyrics_vertical_position: Option<String>,
    pub lyrics_horizontal_position: Option<String>,
    pub lyrics_scale: Option<f64>,
    pub pitch_graph_scale: Option<f64>,
    pub lyrics_romanization_mode: Option<String>,
    pub separator: Option<String>,
    pub asr_engine: Option<String>,
    pub align_backend: Option<String>,
    pub vocal_detection_threshold_pct: Option<f64>,
    pub auto_analyze: Option<bool>,
    /// When `true` (the default), analysis looks for the song's TJ노래방
    /// karaoke video and times the lyrics from it.
    pub tj_timing: Option<bool>,
    /// When `true`, the results screen starts the next queued song by itself
    /// after a short countdown.
    pub auto_continue_queue: Option<bool>,
    pub song_list_view: Option<String>,
    /// Detail level the playback HUD settings block was left in:
    /// `collapsed`, `expanded`, or `hidden`.
    pub playback_hud_view: Option<String>,
    #[serde(default, deserialize_with = "deserialize_song_list_sort")]
    pub song_list_sort: Option<Vec<SongSort>>,
    /// Interface language preference (`system` or a BCP 47 tag such as
    /// `zh-cn`). `None` follows the system language.
    pub language: Option<String>,
    pub language_overrides: Option<HashMap<String, String>>,
    #[serde(default)]
    pub analyzer_setup_version: Option<u32>,
    /// `true` once the user answered the notice that suggests lighter analysis
    /// settings for a CPU-only PC with little memory, either way.
    pub light_settings_notice_dismissed: Option<bool>,
    /// Keys this build does not know, kept so a save does not drop what a
    /// newer (or older) build wrote into the same `config.json`.
    #[serde(flatten)]
    #[ts(skip)]
    pub extra: serde_json::Map<String, serde_json::Value>,
}

fn default_data_path_option() -> Option<PathBuf> {
    Some(AppConfig::default_data_path())
}

fn deserialize_song_list_sort<'de, D>(deserializer: D) -> Result<Option<Vec<SongSort>>, D::Error>
where
    D: Deserializer<'de>,
{
    #[derive(Deserialize)]
    #[serde(untagged)]
    enum PersistedSongSort {
        One(SongSort),
        Many(Vec<SongSort>),
    }

    Ok(
        Option::<PersistedSongSort>::deserialize(deserializer)?.map(|sort| match sort {
            PersistedSongSort::One(sort) => vec![sort],
            PersistedSongSort::Many(sorts) => sorts,
        }),
    )
}

impl Default for AppConfig {
    fn default() -> Self {
        Self {
            data_path: default_data_path_option(),
            cache_paths: None,
            last_folder: None,
            library_source: None,
            library_sources: Vec::new(),
            last_theme: None,
            custom_backgrounds: Vec::new(),
            last_background: None,
            guide_volume: None,
            master_volume: None,
            fullscreen: None,
            desktop_window: WindowState::default(),
            playback_window: WindowState::default(),
            playback_mode: None,
            dark_mode: None,
            mic_active: None,
            mic_monitoring: None,
            mic_monitor_gain: None,
            mic_latency_compensation_sec: None,
            combine_multi_channel: None,
            multiplayer_combine_multi_channel: None,
            preferred_mic: None,
            multiplayer_players: None,
            whisper_model: None,
            beam_size: None,
            batch_size: None,
            auto_tune: None,
            last_video_flavor: None,
            lyrics_vertical_position: None,
            lyrics_horizontal_position: None,
            lyrics_scale: None,
            pitch_graph_scale: None,
            lyrics_romanization_mode: None,
            separator: None,
            asr_engine: None,
            align_backend: None,
            vocal_detection_threshold_pct: None,
            auto_analyze: None,
            tj_timing: None,
            auto_continue_queue: None,
            song_list_view: None,
            playback_hud_view: None,
            song_list_sort: None,
            language: None,
            language_overrides: None,
            analyzer_setup_version: None,
            light_settings_notice_dismissed: None,
            extra: serde_json::Map::new(),
        }
    }
}

#[derive(Debug, Clone, Default, Serialize, Deserialize)]
pub struct WindowState {
    pub width: Option<u32>,
    pub height: Option<u32>,
    pub maximized: bool,
}

/// A saved size below this was a minimized window's, not one the user chose.
const SMALLEST_WINDOW: (u32, u32) = (320, 240);

impl WindowState {
    /// The content size to open the window with, in physical pixels: the saved
    /// one if it is usable, else `default`, made to fit into `room`.
    pub fn content_size(&self, default: (u32, u32), room: (u32, u32)) -> (u32, u32) {
        let usable = |size: &(u32, u32)| size.0 >= SMALLEST_WINDOW.0 && size.1 >= SMALLEST_WINDOW.1;
        let size = self
            .width
            .zip(self.height)
            .filter(usable)
            .unwrap_or(default);
        if usable(&room) {
            (size.0.min(room.0), size.1.min(room.1))
        } else {
            size
        }
    }
}

/// Moves a window that sticks out of the screen's work area back into it.
pub fn position_on_screen(
    at: (i32, i32),
    size: (u32, u32),
    area_at: (i32, i32),
    area_size: (u32, u32),
) -> (i32, i32) {
    let inside = |at: i32, size: u32, area_at: i32, area_size: u32| {
        let last = area_at
            .saturating_add_unsigned(area_size)
            .saturating_sub_unsigned(size);
        at.min(last).max(area_at)
    };
    (
        inside(at.0, size.0, area_at.0, area_size.0),
        inside(at.1, size.1, area_at.1, area_size.1),
    )
}

impl AppConfig {
    pub fn default_data_path() -> PathBuf {
        crate::cache::default_nightingale_dir()
    }

    pub fn effective_data_path(&self) -> PathBuf {
        self.data_path
            .clone()
            .unwrap_or_else(Self::default_data_path)
    }

    pub fn analyzer_setup_refresh_needed(&self) -> bool {
        self.analyzer_setup_version.unwrap_or(0) < ANALYZER_SETUP_REFRESH_VERSION
    }

    fn with_defaults(mut self) -> Self {
        // An empty `data_path` (a hand edit) is no folder: the rest of the app
        // (`cache::nightingale_dir`) already falls back to the default for it,
        // but the asset scope and media roots were given "" instead.
        if self
            .data_path
            .as_ref()
            .is_none_or(|path| path.as_os_str().is_empty())
        {
            self.data_path = Some(Self::default_data_path());
        }
        self.normalize_library_sources();
        self
    }

    fn normalize_library_sources(&mut self) {
        if self.library_sources.is_empty() {
            if let Some(source) = self.library_source.take() {
                self.library_sources.push(LibrarySourceEntry::new(source));
            } else if let Some(path) = self.last_folder.take() {
                self.library_sources
                    .push(LibrarySourceEntry::new(LibrarySource::Folder { path }));
            }
        }

        let mut seen = HashSet::new();
        let mut seen_kinds = HashSet::new();
        self.library_sources.retain_mut(|entry| {
            if entry.id.is_empty() {
                entry.id = entry.source.stable_id();
            }
            if entry.label.is_empty() {
                entry.label = entry.source.display_label();
            }
            seen.insert(entry.id.clone()) && seen_kinds.insert(entry.source.kind())
        });

        self.library_source = self
            .library_sources
            .first()
            .map(|entry| entry.source.clone());
    }

    pub fn source_by_id(&self, id: &str) -> Option<&LibrarySourceEntry> {
        self.library_sources.iter().find(|entry| entry.id == id)
    }

    pub fn upsert_source(&mut self, source: LibrarySource) -> LibrarySourceEntry {
        let entry = LibrarySourceEntry::new(source);
        if let Some(existing) = self
            .library_sources
            .iter_mut()
            .find(|existing| existing.source.kind() == entry.source.kind())
        {
            *existing = entry.clone();
        } else {
            self.library_sources.push(entry.clone());
        }
        self.library_source = self
            .library_sources
            .first()
            .map(|entry| entry.source.clone());
        entry
    }

    pub fn remove_source(&mut self, id: &str) -> bool {
        let before = self.library_sources.len();
        self.library_sources.retain(|entry| entry.id != id);
        self.library_source = self
            .library_sources
            .first()
            .map(|entry| entry.source.clone());
        self.library_sources.len() != before
    }

    pub fn replace_sources(&mut self, sources: Vec<LibrarySource>) {
        self.library_sources = sources.into_iter().map(LibrarySourceEntry::new).collect();
        self.library_source = self
            .library_sources
            .first()
            .map(|entry| entry.source.clone());
    }

    /// Pre-Jellyfin builds never wrote `last_folder` — the chosen folder lived
    /// only in `library_meta.folder` inside the DB. Recover it here so users
    /// upgrading with a pre-existing library don't lose their source (and the
    /// Rescan button doesn't get stuck disabled).
    fn migrate_from_library_db(&mut self) -> bool {
        if !self.library_sources.is_empty() {
            return false;
        }

        let Ok((folder, count)) = crate::library_db::read_library_meta() else {
            return false;
        };

        if folder.is_empty() {
            return false;
        }

        let path = PathBuf::from(folder);
        if count == 0 || !path.is_dir() {
            return false;
        }

        self.library_sources
            .push(LibrarySourceEntry::new(LibrarySource::Folder { path }));
        self.normalize_library_sources();

        true
    }

    pub fn load() -> Self {
        Self::load_at(&config_path()).0
    }

    /// Like [`AppConfig::load`], but `None` when `config.json` is there and
    /// could not be read, instead of the defaults.
    pub(crate) fn load_readable() -> Option<Self> {
        let (config, readable) = Self::load_at(&config_path());
        readable.then_some(config)
    }

    /// The config stored at `path`, and whether it may be saved over.
    fn load_at(path: &Path) -> (Self, bool) {
        let text = match read_config_text(path) {
            Ok(text) => text,
            Err(error) => {
                tracing::warn!("config.json could not be read ({error}); not saving over it");
                return (Self::default().with_defaults(), false);
            }
        };
        let loaded = text.and_then(|s| {
            let has_library_source_key = serde_json::from_str::<serde_json::Value>(&s)
                .ok()
                .and_then(|value| {
                    value.as_object().map(|obj| {
                        obj.contains_key("library_source") || obj.contains_key("library_sources")
                    })
                })
                .unwrap_or(false);

            match serde_json::from_str::<Self>(&s) {
                Ok(config) => Some((config, has_library_source_key, false)),
                Err(error) => {
                    keep_unreadable_config(path, &s, &error);
                    salvage_config(&s).map(|config| {
                        let has_key =
                            config.library_source.is_some() || !config.library_sources.is_empty();
                        (config, has_key, true)
                    })
                }
            }
        });

        let (mut config, mut should_save, allow_db_source_migration) = match loaded {
            Some((mut cfg, has_library_source_key, salvaged)) => {
                let had_data_path = cfg.data_path.is_some();
                let had_sources = !cfg.library_sources.is_empty();
                let had_library_source = cfg.library_source.is_some() || had_sources;
                let had_legacy_folder = cfg.last_folder.is_some();
                let had_plaintext_secret = cfg
                    .library_source
                    .as_ref()
                    .is_some_and(has_plaintext_secret)
                    || cfg
                        .library_sources
                        .iter()
                        .any(|entry| has_plaintext_secret(&entry.source));
                let needs_save = salvaged
                    || !had_data_path
                    || (!had_library_source && had_legacy_folder)
                    || (!had_sources && cfg.library_source.is_some())
                    || had_plaintext_secret;
                if let Some(src) = cfg.library_source.take() {
                    cfg.library_source = Some(src.map_secret(secret::decrypt_string));
                }
                for entry in &mut cfg.library_sources {
                    let source = std::mem::replace(
                        &mut entry.source,
                        LibrarySource::Folder {
                            path: PathBuf::new(),
                        },
                    );
                    entry.source = source.map_secret(secret::decrypt_string);
                }
                (cfg.with_defaults(), needs_save, !has_library_source_key)
            }
            None => (Self::default().with_defaults(), true, false),
        };

        if allow_db_source_migration && config.migrate_from_library_db() {
            should_save = true;
        }
        config.normalize_library_sources();

        if should_save {
            // Not `save`: `update` holds the lock while it loads.
            if let Err(error) = config.write_to_disk_at(path) {
                tracing::warn!("failed writing config: {error}");
            }
        }

        (config, true)
    }

    /// Writes the whole config. Use [`AppConfig::update`] to change a few
    /// fields of the stored config instead of saving a copy loaded earlier.
    pub fn save(&self) {
        let _guard = CONFIG_LOCK.lock().unwrap_or_else(PoisonError::into_inner);
        self.write_to_disk();
    }

    /// Re-reads `config.json`, applies `change` and saves the result, all
    /// under [`CONFIG_LOCK`]; returns the saved config and what `change`
    /// returned. Commands used to load, change and save their own copy, so
    /// two at once (a window move saving its size while the settings page
    /// saves, a language override during a library change) lost one change.
    /// A change that could not be saved is only logged.
    pub fn update<R>(change: impl FnOnce(&mut Self) -> R) -> (Self, R) {
        let changed: Result<_, std::convert::Infallible> =
            Self::change_at(&config_path(), |config| Ok(change(config)));
        let (config, result, saved) = match changed {
            Ok(changed) => changed,
            Err(never) => match never {},
        };
        if let Err(error) = saved {
            tracing::warn!("{error}");
        }
        (config, result)
    }

    /// Like [`AppConfig::update`], but nothing is saved when `change` fails,
    /// and a change that could not be saved is an error.
    pub fn try_update<R, E: From<ConfigNotSaved>>(
        change: impl FnOnce(&mut Self) -> Result<R, E>,
    ) -> Result<(Self, R), E> {
        Self::try_update_at(&config_path(), change)
    }

    fn try_update_at<R, E: From<ConfigNotSaved>>(
        path: &Path,
        change: impl FnOnce(&mut Self) -> Result<R, E>,
    ) -> Result<(Self, R), E> {
        let (config, result, saved) = Self::change_at(path, change)?;
        saved?;
        Ok((config, result))
    }

    /// Loads, changes and saves the config at `path` under [`CONFIG_LOCK`];
    /// the last value says whether the changed config was stored.
    fn change_at<R, E>(
        path: &Path,
        change: impl FnOnce(&mut Self) -> Result<R, E>,
    ) -> Result<(Self, R, Result<(), ConfigNotSaved>), E> {
        let ((config, _), result, saved) = locked_update(
            &CONFIG_LOCK,
            || Self::load_at(path),
            |(config, writable): &(Self, bool)| {
                if *writable {
                    config.write_to_disk_at(path).map_err(ConfigNotSaved::Write)
                } else {
                    Err(ConfigNotSaved::Unreadable)
                }
            },
            |(config, _)| change(config),
        )?;
        Ok((config, result, saved))
    }

    fn write_to_disk(&self) {
        if let Err(error) = self.write_to_disk_at(&config_path()) {
            tracing::warn!("failed writing config: {error}");
        }
    }

    fn write_to_disk_at(&self, path: &Path) -> std::io::Result<()> {
        if let Some(parent) = path.parent() {
            let _ = std::fs::create_dir_all(parent);
        }
        let mut for_disk = self.clone();
        for_disk.normalize_library_sources();
        for entry in &mut for_disk.library_sources {
            let source = std::mem::replace(
                &mut entry.source,
                LibrarySource::Folder {
                    path: PathBuf::new(),
                },
            );
            entry.source = source.map_secret(secret::encrypt_string);
            entry.label = entry.source.display_label();
        }
        for_disk.library_source = for_disk
            .library_sources
            .first()
            .map(|entry| entry.source.clone());
        let json = serde_json::to_string_pretty(&for_disk)?;
        write_atomic(path, json.as_bytes())
    }

    /// True while the user has not chosen any of the analysis model settings.
    pub(crate) fn analysis_settings_unset(&self) -> bool {
        self.whisper_model.is_none()
            && self.beam_size.is_none()
            && self.batch_size.is_none()
            && self.auto_tune.is_none()
            && self.separator.is_none()
    }

    /// What a fresh install starts with: beam and batch size picked for this
    /// PC, and the light settings without a GPU for analysis.
    pub(crate) fn fill_fresh_analysis_defaults(&mut self, has_gpu: bool) {
        self.auto_tune = Some(true);
        if !has_gpu {
            self.fill_light_analysis_defaults();
        }
    }

    /// Settings that let a CPU-only PC with 8 GB of memory finish an analysis.
    pub(crate) fn fill_light_analysis_defaults(&mut self) {
        self.apply_light_transcription_settings();
        self.apply_fast_separator();
    }

    /// Switches the vocal separator to Demucs. Never done to a saved choice
    /// unless the user asks for it.
    pub(crate) fn apply_fast_separator(&mut self) {
        self.separator = Some(FAST_SEPARATOR.to_string());
    }

    /// True when the vocal separator is the Roformer model (also when unset).
    pub(crate) fn has_slow_separator(&self) -> bool {
        self.separator() == ROFORMER_SEPARATOR
    }

    /// What the light-settings notice should offer on a PC with `has_gpu`
    /// and `memory_gib` of memory, or `None` when it should not be shown:
    /// after it was answered, with a GPU, with 12 GB or more (or unknown
    /// memory), or when neither the Whisper settings nor the separator are
    /// heavy.
    pub(crate) fn light_analysis_suggestion(
        &self,
        has_gpu: bool,
        memory_gib: Option<f64>,
    ) -> Option<LightAnalysisSuggestion> {
        if self.light_settings_notice_dismissed == Some(true)
            || has_gpu
            || !memory_gib.is_some_and(|gib| gib < LIGHT_SETTINGS_MEMORY_GIB)
        {
            return None;
        }
        let suggestion = LightAnalysisSuggestion {
            heavy_transcription: self.has_heavy_transcription_settings(),
            slow_separator: self.has_slow_separator(),
        };
        (suggestion.heavy_transcription || suggestion.slow_separator).then_some(suggestion)
    }

    /// The Whisper part of [`AppConfig::fill_light_analysis_defaults`]. The
    /// vocal separator is left alone: the user chose it for how the
    /// instrumental sounds, and the analyzer already runs the Roformer model
    /// with less overlap on such PCs and retries a song that ran out of
    /// memory with Demucs.
    pub(crate) fn apply_light_transcription_settings(&mut self) {
        self.whisper_model = Some(LIGHT_WHISPER_MODEL.to_string());
        self.beam_size = Some(LIGHT_BEAM_SIZE);
        self.batch_size = Some(LIGHT_BATCH_SIZE);
    }

    /// True when the saved Whisper settings use more memory than
    /// [`AppConfig::apply_light_transcription_settings`] would, e.g. a config
    /// kept from an install that predates the light defaults.
    pub(crate) fn has_heavy_transcription_settings(&self) -> bool {
        let large_model = self.asr_engine() == "whisper"
            && matches!(
                self.whisper_model(),
                "large-v3" | "large-v2" | "large-v1" | "large"
            );
        let heavy_load = self.auto_tune != Some(true)
            && (self.beam_size() > LIGHT_BEAM_SIZE || self.batch_size() > LIGHT_BATCH_SIZE);
        large_model || heavy_load
    }

    /// Applies the settings page's changes to this (freshly loaded) config.
    ///
    /// Only keys the page may edit are taken: the page's copy can be older
    /// than what setup, the library or the window code saved since, so
    /// `data_path`, `cache_paths`, `analyzer_setup_version`, the library
    /// sources, window sizes and the like always stay as stored. Keys this
    /// build does not know are ignored too.
    pub fn apply_page_changes(
        &mut self,
        changes: serde_json::Map<String, serde_json::Value>,
    ) -> Result<(), serde_json::Error> {
        let known = match serde_json::to_value(Self::default())? {
            serde_json::Value::Object(map) => map,
            _ => serde_json::Map::new(),
        };
        let mut merged = match serde_json::to_value(&*self)? {
            serde_json::Value::Object(map) => map,
            _ => serde_json::Map::new(),
        };
        let mut changed = false;
        for (key, value) in changes {
            if known.contains_key(&key) && !SERVER_OWNED_KEYS.contains(&key.as_str()) {
                merged.insert(key, value);
                changed = true;
            }
        }
        if changed {
            *self = serde_json::from_value(serde_json::Value::Object(merged))?;
        }
        Ok(())
    }

    /// Like [`AppConfig::apply_page_changes`] for a page that sends its whole
    /// copy of the config (builds before `changes` existed).
    pub fn apply_page_copy(&mut self, page: &Self) -> Result<(), serde_json::Error> {
        match serde_json::to_value(page)? {
            serde_json::Value::Object(map) => self.apply_page_changes(map),
            _ => Ok(()),
        }
    }

    pub fn whisper_model(&self) -> &str {
        self.whisper_model.as_deref().unwrap_or("large-v3")
    }

    pub fn beam_size(&self) -> u32 {
        self.beam_size.unwrap_or(8)
    }

    pub fn batch_size(&self) -> u32 {
        self.batch_size.unwrap_or(8)
    }

    /// The beam and batch size songs are analysed with: `tuned`, this PC's
    /// own, when the user left the choice to the app, the saved ones otherwise.
    pub(crate) fn whisper_load(&self, tuned: impl FnOnce() -> (u32, u32)) -> (u32, u32) {
        if self.auto_tune == Some(true) {
            tuned()
        } else {
            (self.beam_size(), self.batch_size())
        }
    }

    pub fn separator(&self) -> &str {
        self.separator.as_deref().unwrap_or("karaoke")
    }

    pub fn asr_engine(&self) -> &str {
        self.asr_engine.as_deref().unwrap_or("whisper")
    }

    pub fn align_backend(&self) -> &str {
        self.align_backend.as_deref().unwrap_or("whisperx")
    }

    pub fn vocal_detection_threshold_pct(&self) -> f64 {
        self.vocal_detection_threshold_pct
            .unwrap_or(0.15)
            .clamp(0.0, 1.0)
    }

    pub fn auto_analyze(&self) -> bool {
        self.auto_analyze.unwrap_or(false)
    }

    pub fn tj_timing(&self) -> bool {
        self.tj_timing.unwrap_or(true)
    }

    pub fn mic_monitor_gain(&self) -> f32 {
        self.mic_monitor_gain
            .map(|v| v as f32)
            .unwrap_or(0.65)
            .clamp(0.0, 2.0)
    }

    pub fn mic_latency_compensation_sec(&self) -> f32 {
        self.mic_latency_compensation_sec
            .map(|v| v as f32)
            .unwrap_or(0.08)
            .clamp(0.0, 0.5)
    }

    pub fn language_override(&self, file_hash: &str) -> Option<&str> {
        self.language_overrides
            .as_ref()
            .and_then(|m| m.get(file_hash))
            .map(|s| s.as_str())
    }

    pub fn set_language_override(&mut self, file_hash: String, lang: String) {
        self.language_overrides
            .get_or_insert_with(HashMap::new)
            .insert(file_hash, lang);
    }
}

/// Detects credentials still sitting on disk in plaintext (older builds or a
/// hand-edited `config.json`). `load` uses this to know whether to re-save
/// after decrypting, so the next write re-wraps the secret in the at-rest
/// envelope. Any new remote source that persists a secret must extend this.
fn has_plaintext_secret(src: &LibrarySource) -> bool {
    let secret = match src {
        LibrarySource::Folder { .. } => return false,
        LibrarySource::Jellyfin { access_token, .. } => access_token,
        LibrarySource::Navidrome { password, .. } => password,
        LibrarySource::Plex { access_token, .. } => access_token,
    };
    !secret.is_empty() && !secret::is_encrypted(secret)
}

/// Serializes read-modify-write of `config.json` (the same fix as
/// `PROFILES_LOCK` for `profiles.json`).
static CONFIG_LOCK: Mutex<()> = Mutex::new(());

/// Why a change to `config.json` was not stored.
#[derive(Debug)]
pub enum ConfigNotSaved {
    /// The file is there but could not be read, so it is not saved over.
    Unreadable,
    Write(std::io::Error),
}

impl std::fmt::Display for ConfigNotSaved {
    fn fmt(&self, formatter: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            Self::Unreadable => formatter.write_str("config.json could not be read"),
            Self::Write(error) => write!(formatter, "config.json could not be saved: {error}"),
        }
    }
}

impl std::error::Error for ConfigNotSaved {}

impl From<ConfigNotSaved> for String {
    fn from(error: ConfigNotSaved) -> Self {
        error.to_string()
    }
}

/// Loads, changes and saves under `lock`, saving only when `change` succeeds.
/// [`AppConfig::load`] starts from defaults and saves them when `config.json`
/// does not parse (say a field whose type another build changed). Keep the
/// old file next to it first, so the settings in it can still be recovered.
fn keep_unreadable_config(path: &Path, contents: &str, error: &serde_json::Error) {
    tracing::warn!("config.json could not be read ({error}); starting from defaults");
    if contents.trim().is_empty() {
        return;
    }
    let backup = path.with_extension("json.unreadable");
    if let Err(error) = write_atomic(&backup, contents.as_bytes()) {
        tracing::warn!("failed keeping the unreadable config: {error}");
    }
}

/// What can be kept of a `config.json` that does not parse as a whole: one
/// value of the wrong type (a setting another build stored differently, a
/// hand edit, a `null` where a list belongs) used to drop every setting,
/// the library folders included, so the user's songs disappeared from the
/// app. Each key is kept when it reads on its own, and each library source
/// when it does; the rest is left to the defaults. `None` when the text is not
/// a JSON object at all (cut short, say). The whole file is kept aside first
/// by [`keep_unreadable_config`].
fn salvage_config(text: &str) -> Option<AppConfig> {
    let serde_json::Value::Object(stored) = serde_json::from_str(text).ok()? else {
        return None;
    };
    let mut kept = serde_json::Map::new();
    for (key, mut value) in stored {
        if key == "library_sources"
            && let serde_json::Value::Array(entries) = &mut value
        {
            entries.retain(|entry| {
                serde_json::from_value::<LibrarySourceEntry>(entry.clone()).is_ok()
            });
        }
        let mut single = serde_json::Map::new();
        single.insert(key.clone(), value);
        if serde_json::from_value::<AppConfig>(serde_json::Value::Object(single.clone())).is_ok() {
            kept.extend(single);
        } else {
            tracing::warn!("config.json: dropped the unreadable value of `{key}`");
        }
    }
    serde_json::from_value(serde_json::Value::Object(kept)).ok()
}

const SETTINGS_READ_ATTEMPTS: u32 = 5;
const SETTINGS_READ_RETRY_DELAY: std::time::Duration = std::time::Duration::from_millis(100);

/// Reads a settings file; `Ok(None)` when there is none. Any other failure is
/// tried again for half a second (a virus scanner or backup tool on Windows
/// can hold the file for a moment) and then returned: a file that is there
/// but could not be read must not be taken for a missing one and saved over.
pub(crate) fn read_settings_file(path: &Path) -> std::io::Result<Option<Vec<u8>>> {
    let mut attempt = 1;
    loop {
        match std::fs::read(path) {
            Ok(bytes) => return Ok(Some(bytes)),
            Err(error) if error.kind() == std::io::ErrorKind::NotFound => return Ok(None),
            Err(error) if attempt >= SETTINGS_READ_ATTEMPTS => return Err(error),
            Err(_) => {
                attempt += 1;
                std::thread::sleep(SETTINGS_READ_RETRY_DELAY);
            }
        }
    }
}

/// Reads `config.json` as text. A file that is not UTF-8 (saved by hand in an
/// editor's local code page, say with a Korean library path) used to read as
/// missing, so defaults were saved over it with no copy kept; keep it aside
/// like any other file that does not parse. The byte-order mark Notepad on
/// Windows 10 1809 puts before UTF-8 is dropped: serde_json refuses it, so a
/// hand-edited config was read as broken and saved over with the defaults.
fn read_config_text(path: &Path) -> std::io::Result<Option<String>> {
    let Some(bytes) = read_settings_file(path)? else {
        return Ok(None);
    };
    Ok(match String::from_utf8(bytes) {
        Ok(text) => Some(match text.strip_prefix('\u{feff}') {
            Some(rest) => rest.to_string(),
            None => text,
        }),
        Err(error) => {
            tracing::warn!("config.json is not UTF-8 ({error}); starting from defaults");
            let backup = path.with_extension("json.unreadable");
            if let Err(error) = write_atomic(&backup, error.as_bytes()) {
                tracing::warn!("failed keeping the unreadable config: {error}");
            }
            None
        }
    })
}

fn locked_update<T, R, S, E>(
    lock: &Mutex<()>,
    load: impl FnOnce() -> T,
    save: impl FnOnce(&T) -> S,
    change: impl FnOnce(&mut T) -> Result<R, E>,
) -> Result<(T, R, S), E> {
    let _guard = lock.lock().unwrap_or_else(PoisonError::into_inner);
    let mut fresh = load();
    let result = change(&mut fresh)?;
    let saved = save(&fresh);
    Ok((fresh, result, saved))
}

/// Replaces `path` with `contents` so that a power cut leaves either the old
/// file or the new one, never a truncated mix: the bytes go to a sibling
/// temporary file, are flushed to disk, and only then renamed over `path`.
/// A plain `fs::write` truncates first, so the car PC losing power mid-save
/// emptied `config.json` / `profiles.json` and the next launch silently fell
/// back to defaults (library folders, settings and every score gone).
pub(crate) fn write_atomic(path: &Path, contents: &[u8]) -> std::io::Result<()> {
    static COUNTER: AtomicU64 = AtomicU64::new(0);
    let mut name = path.file_name().unwrap_or_default().to_os_string();
    name.push(format!(
        ".{}-{}.part",
        std::process::id(),
        COUNTER.fetch_add(1, Ordering::Relaxed)
    ));
    let temporary = path.with_file_name(name);
    let result = (|| {
        let mut file = std::fs::File::create(&temporary)?;
        file.write_all(contents)?;
        file.sync_all()?;
        drop(file);
        // An antivirus scan of the new file, or another program reading
        // `path`, blocks the rename for a moment on Windows; the save was
        // then lost with only a log line.
        crate::vendor::rename_waiting_for_scan(&temporary, path)
    })();
    if result.is_err() {
        let _ = std::fs::remove_file(&temporary);
    }
    result
}

#[cfg(test)]
#[allow(clippy::unwrap_used)]
mod write_atomic_tests {
    use std::sync::Mutex;

    use super::{locked_update, read_config_text, write_atomic};

    #[test]
    fn a_config_that_is_not_utf8_is_kept_aside() {
        let dir = std::env::temp_dir().join(format!("nightingale-cp949-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        let path = dir.join("config.json");
        // "노래" in CP949, as Notepad's ANSI encoding saves it.
        let local = b"{\"last_folder\":\"D:/\xb3\xeb\xb7\xa1\"}".to_vec();
        std::fs::write(&path, &local).unwrap();

        assert_eq!(read_config_text(&path).unwrap(), None);
        assert_eq!(
            std::fs::read(dir.join("config.json.unreadable")).unwrap(),
            local
        );

        std::fs::write(&path, "{\"a\":\"노래\"}").unwrap();
        assert_eq!(
            read_config_text(&path).unwrap().unwrap(),
            "{\"a\":\"노래\"}"
        );
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[cfg(unix)]
    #[test]
    fn a_settings_file_that_cannot_be_read_is_not_taken_for_a_missing_one() {
        let dir = std::env::temp_dir().join(format!("nightingale-settings-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();

        assert!(
            super::read_settings_file(&dir.join("none.json"))
                .unwrap()
                .is_none()
        );
        let looped = dir.join("looped.json");
        std::os::unix::fs::symlink("looped.json", &looped).unwrap();
        assert!(super::read_settings_file(&looped).is_err());
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[cfg(unix)]
    #[test]
    fn a_config_that_cannot_be_read_is_not_saved_over() {
        // A link to itself is there but never reads, as a file a virus
        // scanner holds open does on Windows.
        let dir =
            std::env::temp_dir().join(format!("nightingale-unreadable-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        let path = dir.join("config.json");
        std::os::unix::fs::symlink("config.json", &path).unwrap();

        let changed = super::AppConfig::try_update_at(&path, |config| {
            config.tj_timing = Some(false);
            Ok::<(), String>(())
        });

        assert!(changed.is_err(), "a change that was not stored is an error");
        assert_eq!(
            std::fs::read_link(&path).unwrap(),
            std::path::Path::new("config.json")
        );
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[cfg(unix)]
    #[test]
    fn a_config_change_that_could_not_be_written_is_an_error() {
        // The folder `config.json` goes in is a link to one that is gone:
        // the config reads as missing, and no save can be written there.
        let dir =
            std::env::temp_dir().join(format!("nightingale-unwritable-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        let folder = dir.join("settings");
        std::os::unix::fs::symlink("gone", &folder).unwrap();

        let changed = super::AppConfig::try_update_at(&folder.join("config.json"), |config| {
            config.tj_timing = Some(false);
            Ok::<(), String>(())
        });

        assert!(changed.is_err(), "a change that was not stored is an error");
        assert!(!dir.join("gone").exists());
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn a_config_saved_with_a_byte_order_mark_still_reads() {
        // Notepad on Windows 10 1809 saves UTF-8 with a byte-order mark,
        // which serde_json does not take: the hand-edited config was read as
        // broken and saved over with the defaults (library folders gone).
        let dir = std::env::temp_dir().join(format!("nightingale-bom-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        let path = dir.join("config.json");
        std::fs::write(&path, "\u{feff}{\"last_folder\":\"D:/노래\"}").unwrap();

        let text = read_config_text(&path).unwrap().unwrap();
        let config: super::AppConfig = serde_json::from_str(&text).unwrap();
        assert_eq!(
            config.last_folder,
            Some(std::path::PathBuf::from("D:/노래"))
        );
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn concurrent_updates_are_all_kept() {
        let dir = std::env::temp_dir().join(format!("nightingale-update-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        let path = dir.join("config.json");
        write_atomic(&path, b"[]").unwrap();
        let lock = Mutex::new(());
        let load =
            || -> Vec<String> { serde_json::from_slice(&std::fs::read(&path).unwrap()).unwrap() };
        let save = |names: &Vec<String>| {
            write_atomic(&path, &serde_json::to_vec(names).unwrap()).unwrap();
        };

        std::thread::scope(|scope| {
            for i in 0..8 {
                let (lock, load, save) = (&lock, &load, &save);
                scope.spawn(move || {
                    locked_update(lock, load, save, |names| {
                        // Widen the window a lost update needs.
                        std::thread::sleep(std::time::Duration::from_millis(5));
                        names.push(format!("change{i}"));
                        Ok::<_, ()>(())
                    })
                    .unwrap();
                });
            }
        });

        assert_eq!(load().len(), 8);
        let failed = locked_update(&lock, load, save, |names| {
            names.clear();
            Err::<(), _>("refused")
        });
        assert!(failed.is_err());
        assert_eq!(load().len(), 8, "a failed change is not saved");
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn replaces_the_file_and_leaves_no_temporary_behind() {
        let dir = std::env::temp_dir().join(format!("nightingale-atomic-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        let path = dir.join("config.json");

        write_atomic(&path, b"{\"old\":true}").unwrap();
        write_atomic(&path, b"{\"new\":true}").unwrap();

        assert_eq!(std::fs::read(&path).unwrap(), b"{\"new\":true}");
        let names: Vec<_> = std::fs::read_dir(&dir)
            .unwrap()
            .map(|entry| entry.unwrap().file_name())
            .collect();
        assert_eq!(names, vec![std::ffi::OsString::from("config.json")]);
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn failed_write_keeps_the_old_file() {
        let dir =
            std::env::temp_dir().join(format!("nightingale-atomic-fail-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        // A directory in the way makes the final rename fail.
        let path = dir.join("profiles.json");
        std::fs::create_dir_all(path.join("occupied")).unwrap();

        assert!(write_atomic(&path, b"new").is_err());
        let names: Vec<_> = std::fs::read_dir(&dir)
            .unwrap()
            .map(|entry| entry.unwrap().file_name())
            .collect();
        assert_eq!(names, vec![std::ffi::OsString::from("profiles.json")]);
        let _ = std::fs::remove_dir_all(&dir);
    }
}

#[cfg(test)]
#[allow(clippy::unwrap_used)]
mod page_save_tests {
    use std::path::PathBuf;

    use serde_json::json;

    use super::{
        AnalysisDefaults, AppConfig, LibrarySource, LightAnalysisSuggestion, WindowState,
        position_on_screen, salvage_config,
    };

    fn object(value: serde_json::Value) -> serde_json::Map<String, serde_json::Value> {
        match value {
            serde_json::Value::Object(map) => map,
            _ => panic!("not an object"),
        }
    }

    /// What `config.json` looks like after setup and a few window moves.
    fn stored() -> AppConfig {
        let mut config: AppConfig = serde_json::from_value(json!({
            "data_path": "D:/Nightingale",
            "cache_paths": null,
            "whisper_model": "large-v3-turbo",
            "beam_size": 2,
            "separator": "karaoke",
            "tj_timing": false,
            "analyzer_setup_version": 1,
            "desktop_window": { "width": 1280, "height": 720, "maximized": false },
        }))
        .unwrap();
        config.language_overrides = Some([("abc".to_string(), "ko".to_string())].into());
        config
    }

    #[test]
    fn page_changes_touch_only_the_changed_fields() {
        let mut config = stored();
        config
            .apply_page_changes(object(json!({ "beam_size": 4, "dark_mode": false })))
            .unwrap();

        assert_eq!(config.beam_size, Some(4));
        assert_eq!(config.dark_mode, Some(false));
        assert_eq!(config.whisper_model.as_deref(), Some("large-v3-turbo"));
        assert_eq!(config.separator.as_deref(), Some("karaoke"));
        assert_eq!(config.tj_timing, Some(false));
        assert_eq!(config.analyzer_setup_version, Some(1));
        assert_eq!(config.data_path, Some(PathBuf::from("D:/Nightingale")));
        assert_eq!(config.desktop_window.width, Some(1280));
    }

    #[test]
    fn page_changes_can_clear_a_field() {
        let mut config = stored();
        config.language = Some("ko".to_string());
        config
            .apply_page_changes(object(json!({ "language": null })))
            .unwrap();
        assert_eq!(config.language, None);
    }

    #[test]
    fn stale_page_copy_keeps_server_owned_fields() {
        // The page loaded its copy before setup ran: default data path, no
        // setup version, no window sizes, no language overrides.
        let page = AppConfig {
            data_path: Some(PathBuf::from("C:/stale")),
            beam_size: Some(5),
            ..AppConfig::default()
        };

        let mut config = stored();
        config.apply_page_copy(&page).unwrap();

        assert_eq!(config.data_path, Some(PathBuf::from("D:/Nightingale")));
        assert_eq!(config.analyzer_setup_version, Some(1));
        assert_eq!(config.desktop_window.width, Some(1280));
        assert_eq!(
            config
                .language_overrides
                .as_ref()
                .and_then(|map| map.get("abc")),
            Some(&"ko".to_string())
        );
        assert_eq!(config.beam_size, Some(5));
    }

    #[test]
    fn page_cannot_write_server_owned_or_unknown_keys() {
        let mut config = stored();
        config
            .apply_page_changes(object(json!({
                "data_path": "C:/elsewhere",
                "analyzer_setup_version": null,
                "cache_paths": { "models": "C:/x" },
                "made_up_key": 1,
            })))
            .unwrap();

        assert_eq!(config.data_path, Some(PathBuf::from("D:/Nightingale")));
        assert_eq!(config.analyzer_setup_version, Some(1));
        assert!(config.cache_paths.is_none());
        assert!(!config.extra.contains_key("made_up_key"));
    }

    #[test]
    fn page_change_of_the_wrong_type_is_an_error() {
        let mut config = stored();
        let before = serde_json::to_value(&config).unwrap();
        assert!(
            config
                .apply_page_changes(object(json!({ "beam_size": "lots" })))
                .is_err()
        );
        assert_eq!(serde_json::to_value(&config).unwrap(), before);
    }

    #[test]
    fn old_config_loads_with_defaults_and_keeps_unknown_keys() {
        // A config.json written by an older build: no tj_timing,
        // analyzer_setup_version or light-settings answer; a field this build
        // dropped; the old name of mic monitoring.
        let old = json!({
            "data_path": "C:/Users/me/.nightingale",
            "whisper_model": "large-v3",
            "beam_size": 5,
            "batch_size": 8,
            "separator": "karaoke",
            "mic_mirroring": true,
            "removed_setting": { "kept": [1, 2] },
        });
        let config: AppConfig = serde_json::from_value(old).unwrap();

        assert_eq!(config.tj_timing, None);
        assert!(config.tj_timing());
        assert_eq!(config.analyzer_setup_version, None);
        assert!(config.analyzer_setup_refresh_needed());
        assert_eq!(config.light_settings_notice_dismissed, None);
        assert_eq!(config.mic_monitoring, Some(true));
        assert!(!config.extra.contains_key("mic_mirroring"));
        assert!(config.desktop_window.width.is_none());
        assert!(config.library_sources.is_empty());

        let mut saved = config.clone();
        saved
            .apply_page_changes(object(json!({ "dark_mode": true })))
            .unwrap();
        let written = serde_json::to_value(&saved).unwrap();
        assert_eq!(written["removed_setting"], json!({ "kept": [1, 2] }));
        assert_eq!(written["mic_monitoring"], json!(true));
        assert_eq!(written["dark_mode"], json!(true));
        assert_eq!(written["separator"], json!("karaoke"));
    }

    #[test]
    fn a_wrong_typed_value_keeps_the_rest_of_the_config() {
        let text = json!({
            "data_path": "C:/Users/me/.nightingale",
            "library_sources": [
                { "id": "", "label": "", "source": { "kind": "folder", "path": "D:/노래" } },
                { "id": "x", "label": "x", "source": { "kind": "newer_kind", "url": "u" } },
            ],
            "beam_size": "2",
            "custom_backgrounds": null,
            "dark_mode": true,
            "removed_setting": 1,
        })
        .to_string();
        assert!(serde_json::from_str::<AppConfig>(&text).is_err());

        let config = salvage_config(&text).unwrap().with_defaults();
        assert_eq!(config.library_sources.len(), 1);
        assert_eq!(
            config.library_source,
            Some(LibrarySource::Folder {
                path: PathBuf::from("D:/노래")
            })
        );
        assert_eq!(config.beam_size, None);
        assert_eq!(config.dark_mode, Some(true));
        assert_eq!(config.extra.get("removed_setting"), Some(&json!(1)));
        assert_eq!(
            config.data_path,
            Some(PathBuf::from("C:/Users/me/.nightingale"))
        );

        let blank: AppConfig = serde_json::from_value(json!({ "data_path": "" })).unwrap();
        assert_eq!(
            blank.with_defaults().data_path,
            Some(AppConfig::default_data_path())
        );

        assert!(salvage_config(r#"{"data_path": "C:/Us"#).is_none());
        assert!(salvage_config("").is_none());
    }

    #[test]
    fn heavy_transcription_settings() {
        let mut config: AppConfig = serde_json::from_value(json!({
            "whisper_model": "large-v3",
            "beam_size": 5,
            "batch_size": 8,
            "separator": "karaoke",
        }))
        .unwrap();
        assert!(config.has_heavy_transcription_settings());

        config.apply_light_transcription_settings();
        assert!(!config.has_heavy_transcription_settings());
        // The vocal separator is the user's choice and stays.
        assert_eq!(config.separator.as_deref(), Some("karaoke"));

        // Unset analysis settings mean large-v3 / beam 8 / batch 8.
        assert!(AppConfig::default().has_heavy_transcription_settings());

        let mut light = AppConfig::default();
        light.fill_light_analysis_defaults();
        assert!(!light.has_heavy_transcription_settings());
        assert_eq!(light.separator.as_deref(), Some("demucs"));
    }

    #[test]
    fn auto_tune_replaces_the_saved_beam_and_batch_size() {
        let config = |auto_tune: serde_json::Value| -> AppConfig {
            serde_json::from_value(json!({
                "beam_size": 16,
                "batch_size": 16,
                "auto_tune": auto_tune,
            }))
            .unwrap()
        };
        assert_eq!(config(json!(true)).whisper_load(|| (5, 4)), (5, 4));
        // Off, or a config from before the option existed: the user's own
        // choice, without looking at the hardware.
        for off in [json!(false), json!(null)] {
            assert_eq!(
                config(off).whisper_load(|| panic!("hardware read")),
                (16, 16)
            );
        }
        assert_eq!(AppConfig::default().whisper_load(|| (5, 4)), (8, 8));
    }

    #[test]
    fn a_fresh_install_tunes_itself_and_a_choice_is_kept() {
        for has_gpu in [false, true] {
            let mut fresh = AppConfig::default();
            assert!(fresh.analysis_settings_unset());
            fresh.fill_fresh_analysis_defaults(has_gpu);
            assert_eq!(fresh.auto_tune, Some(true));
            assert!(!fresh.analysis_settings_unset());
            assert_eq!(fresh.separator.is_some(), !has_gpu);
        }
        let turned_off = AppConfig {
            auto_tune: Some(false),
            ..AppConfig::default()
        };
        assert!(!turned_off.analysis_settings_unset());
    }

    #[test]
    fn a_tuned_beam_and_batch_size_is_never_heavy() {
        let config: AppConfig = serde_json::from_value(json!({
            "whisper_model": "large-v3-turbo",
            "beam_size": 16,
            "batch_size": 16,
            "auto_tune": true,
        }))
        .unwrap();
        assert!(!config.has_heavy_transcription_settings());
        let large = AppConfig {
            whisper_model: Some("large-v3".to_string()),
            ..config
        };
        assert!(large.has_heavy_transcription_settings());
    }

    #[test]
    fn restored_defaults_match_a_fresh_install() {
        let cpu = AnalysisDefaults::for_machine(false);
        let mut fresh = AppConfig::default();
        fresh.fill_light_analysis_defaults();
        assert!(cpu.cpu_only);
        assert_eq!(cpu.separator, "demucs");
        assert_eq!(cpu.whisper_model, "large-v3-turbo");
        assert_eq!((cpu.beam_size, cpu.batch_size), (2, 1));
        assert_eq!(fresh.separator(), cpu.separator);
        assert_eq!(fresh.whisper_model(), cpu.whisper_model);

        let gpu = AnalysisDefaults::for_machine(true);
        assert!(!gpu.cpu_only);
        assert_eq!(gpu.separator, "karaoke");
        assert_eq!(gpu.whisper_model, "large-v3");
        assert_eq!((gpu.beam_size, gpu.batch_size), (8, 8));
    }

    #[test]
    fn light_suggestion_covers_heavy_whisper_and_slow_separator() {
        const CAR_PC: Option<f64> = Some(7.7);
        let config =
            |value: serde_json::Value| -> AppConfig { serde_json::from_value(value).unwrap() };

        // Light Whisper settings, Roformer separator: the separator alone.
        let separator_only = config(json!({
            "whisper_model": "large-v3-turbo",
            "beam_size": 2,
            "batch_size": 1,
            "separator": "karaoke",
        }));
        assert_eq!(
            separator_only.light_analysis_suggestion(false, CAR_PC),
            Some(LightAnalysisSuggestion {
                heavy_transcription: false,
                slow_separator: true,
            })
        );

        let both = config(json!({ "whisper_model": "large-v3", "separator": "karaoke" }));
        assert_eq!(
            both.light_analysis_suggestion(false, CAR_PC),
            Some(LightAnalysisSuggestion {
                heavy_transcription: true,
                slow_separator: true,
            })
        );

        let whisper_only = config(json!({ "beam_size": 8, "separator": "demucs" }));
        assert_eq!(
            whisper_only.light_analysis_suggestion(false, CAR_PC),
            Some(LightAnalysisSuggestion {
                heavy_transcription: true,
                slow_separator: false,
            })
        );

        let mut light = AppConfig::default();
        light.fill_light_analysis_defaults();
        assert_eq!(light.light_analysis_suggestion(false, CAR_PC), None);

        // Not with a GPU, plenty or unknown memory, or once answered.
        assert_eq!(separator_only.light_analysis_suggestion(true, CAR_PC), None);
        assert_eq!(
            separator_only.light_analysis_suggestion(false, Some(15.8)),
            None
        );
        assert_eq!(separator_only.light_analysis_suggestion(false, None), None);
        let mut answered = separator_only.clone();
        answered.light_settings_notice_dismissed = Some(true);
        assert_eq!(answered.light_analysis_suggestion(false, CAR_PC), None);
    }

    #[test]
    fn a_window_opens_with_a_size_that_fits_the_screen() {
        let saved = |width, height| WindowState {
            width: Some(width),
            height: Some(height),
            maximized: false,
        };
        let default = (1280, 720);
        let room = (1904, 1023);
        assert_eq!(saved(1400, 800).content_size(default, room), (1400, 800));
        assert_eq!(WindowState::default().content_size(default, room), default);

        // Saved while the window was minimized.
        assert_eq!(saved(144, 22).content_size(default, room), default);
        assert_eq!(saved(0, 0).content_size(default, room), default);
        // Larger than the screen.
        assert_eq!(saved(1936, 1088).content_size(default, room), room);
        assert_eq!(saved(1000, 1080).content_size(default, room), (1000, 1023));
        // 1280x720 at 150 %.
        assert_eq!(
            WindowState::default().content_size((1920, 1080), room),
            room
        );
        // No monitor gave a size.
        assert_eq!(saved(1400, 800).content_size(default, (0, 0)), (1400, 800));
    }

    #[test]
    fn a_window_that_sticks_out_is_moved_onto_the_screen() {
        let screen = (1920, 1032);
        let put = |at, size| position_on_screen(at, size, (0, 0), screen);
        assert_eq!(put((26, 26), (1296, 729)), (26, 26));
        assert_eq!(put((26, 26), (1920, 1032)), (0, 0));
        assert_eq!(put((900, 500), (1296, 729)), (624, 303));
        assert_eq!(put((-8, -300), (1296, 729)), (0, 0));
        // A second monitor to the left, with its taskbar at the top.
        assert_eq!(
            position_on_screen((-1900, 0), (1296, 729), (-1920, 40), (1920, 1040)),
            (-1900, 40)
        );
        // Larger than the screen: the title bar stays reachable.
        assert_eq!(put((50, 50), (2000, 1100)), (0, 0));
    }

    #[test]
    fn fast_separator_only_on_request() {
        let mut config: AppConfig = serde_json::from_value(json!({
            "whisper_model": "large-v3",
            "separator": "karaoke",
        }))
        .unwrap();
        config.apply_light_transcription_settings();
        assert_eq!(config.separator.as_deref(), Some("karaoke"));
        assert!(config.has_slow_separator());

        config.apply_fast_separator();
        assert_eq!(config.separator.as_deref(), Some("demucs"));
        assert!(!config.has_slow_separator());
    }
}
