mod ai_models;
mod analyzer;
mod backgrounds;
mod cache;
mod config;
mod error;
mod hardware;
mod library_db;
mod library_menu;
mod library_model;
mod log_file;
mod lrc;
mod lyrics;
mod lyrics_netease;
mod lyrics_search;
pub mod media_server;
pub mod nge_format;
mod playback;
mod playback_queue;
mod playback_session;
mod process_tree;
mod profile;
mod remote_control;
mod scanner;
mod secret;
mod single_instance;
mod song;
mod song_export;
mod song_finder;
mod song_pack;
mod source;
mod usdx;
mod vendor;
mod vendor_scripts;

pub use ai_models::{
    AiModel, AiModelError, AiModelOffer, AiModelProgress, AiModelsStatus, AiRole, ai_models_status,
    check_ai_models, go_back_to_previous_ai_model, stop_ai_model_update, update_ai_model,
};
pub use analyzer::{
    AnalysisQueue, cancel_analysis, delete_cache, enqueue, realign, reanalyze_force_transcribe,
    reanalyze_full, reanalyze_transcript, refresh_metadata, set_names_swapped, shutdown_server,
};
pub use backgrounds::{
    BackgroundSelection, CustomBackground, CustomBackgroundKind, CustomBackgroundSource,
    MAX_BACKGROUND_UPLOAD_BYTES, add_custom_background_url, custom_background_kind_for_name,
    custom_background_max_bytes, import_custom_background_file, load_custom_background_shader,
    remove_custom_background, resolve_custom_background_path,
};
pub use cache::{
    CacheDir, CachePaths, CacheStats, cache_roots, change_app_data_path, clear_models,
    clear_videos, default_nightingale_dir, nightingale_dir, normalized_target_path, same_path,
    set_default_data_path,
};
pub use config::{
    AnalysisDefaults, AppConfig, ConfigNotSaved, LibrarySource, LibrarySourceEntry,
    LightAnalysisSuggestion, WindowState, position_on_screen,
};
pub use hardware::{AnalysisTuning, analysis_tuning};
pub use library_db::{init_library, library_db_path};
pub use library_menu::{LibraryMenuItem, LibraryMenuItems, load_library_menu_items};
pub use library_model::{
    LibraryMenuFilters, LoadSongsParams, SongSort, SongSortColumn, SongTarget, SongsMeta,
    SongsStore, SortDirection,
};
pub use log_file::create_log_file;
pub use lyrics::{
    LineWindow, LrclibCandidate, LyricsFile, SidecarLrc, SidecarLrcKind, align_lrc_lyrics,
    apply_timed_lyrics, load_lyrics_file, load_sidecar_lrc, lyrics_timing, provide_lrc,
    save_lyrics_and_realign, search_lrclib_for_hash,
};
pub use media_server::{MediaEndpoint, local_media_roots};
pub use playback::{
    AudioPaths, PixabayVideoDownloaded, ShiftDone, ShiftResult, StemsReady,
    download_pixabay_videos, ensure_mp3_stems, ensure_mp3_stems_ready_payload,
    ensure_playable_source_video, get_audio_paths, get_cached_pixabay_videos, load_transcript,
    prefetch_one_per_flavor, shift_key, shift_key_done_payload, shift_tempo,
    shift_tempo_done_payload,
};
pub use playback_queue::{PlaybackQueue, PlaybackQueueEntry};
pub use playback_session::{PlaybackPlayer, PlaybackSession, PlaybackSessionStore};
pub use process_tree::{playback_active, set_playback_active};
pub use profile::ProfileStore;
pub use remote_control::{REMOTE_PORT, RemoteControl, RemoteInfo, lan_base, lan_ip};
pub use scanner::{CacheReconcileSummary, missing_library_folder, reconcile_cache, start_scan};
pub use single_instance::{InstanceLock, acquire_instance_lock};
pub use song::{Song, SongOrigin};
pub use song_export::{export_song_nge, exports_dir};
pub use song_finder::{
    AnalysisState, DownloadMode, EnvState, JobAnalysis, JobError, JobOrigin, JobStatus,
    RecognizeResponse, ReplacedSong, SearchResponse, SongFinderCandidate, SongFinderEnv,
    SongFinderFolder, SongFinderJob, SongFinderJobView, SongFinderSettings, SongFinderStatus,
    song_finder_add, song_finder_add_batch, song_finder_clear_finished, song_finder_prepare,
    song_finder_recognize, song_finder_remove, song_finder_replace, song_finder_retry,
    song_finder_search, song_finder_set_folder, song_finder_set_preferences, song_finder_status,
};
pub use song_pack::{
    SongPackEstimate, SongPackExportResult, SongPackFailure, SongPackImportResult, SongPackPhase,
    SongPackProgress, SongPackSkip, SongPackSkipReason, estimate_song_pack, export_song_pack,
    import_song_pack, list_song_hashes,
};
pub use source::{
    JellyfinAuth, JellyfinSource, MediaSource, NavidromeAuth, NavidromeSource, PlexAuth,
    PlexSource, SourceKind, active_source,
    jellyfin::{
        JellyfinHealth, JellyfinLibrary, JellyfinLoginResult, login as jellyfin_login,
        ping as jellyfin_ping, ping_current as jellyfin_ping_current,
    },
    navidrome::{
        NavidromeHealth, NavidromeLoginResult, login as navidrome_login, ping as navidrome_ping,
        ping_current as navidrome_ping_current,
    },
    plex::{
        PlexHealth, PlexPinPollResult, PlexPinStart, PlexSection, PlexServer,
        begin_pin as plex_begin_pin, manual_login as plex_manual_login, ping as plex_ping,
        ping_current as plex_ping_current, poll_pin as plex_poll_pin,
    },
};
pub use vendor::{
    SetupFolders, SetupProgress, SetupStep, clear_vendor_dir, is_ready, mark_ready,
    refresh_analyzer_scripts_if_ready, resolve_data_path_input, run_vendor_setup, step_create_venv,
    step_download_ffmpeg, step_download_uv, step_extract_scripts, step_install_packages,
    step_install_python,
};

fn sync_library_meta(config: &AppConfig) -> Result<(), String> {
    let label = config
        .library_sources
        .iter()
        .map(|entry| entry.label.as_str())
        .collect::<Vec<_>>()
        .join(", ");
    let count = library_db::count_songs().map_err(|error| error.to_string())?;
    library_db::update_library_meta(&label, count).map_err(|error| error.to_string())
}

pub fn replace_library_sources(sources: Vec<LibrarySource>) -> Result<AppConfig, String> {
    library_db::bump_scan_generation();
    let (config, previous) = AppConfig::try_update(|config| {
        let previous: Vec<String> = config
            .library_sources
            .iter()
            .map(|entry| entry.id.clone())
            .collect();
        config.replace_sources(sources);
        config.last_folder = None;
        Ok::<_, String>(previous)
    })?;

    for id in previous {
        if config.source_by_id(&id).is_none() {
            library_db::delete_songs_for_source(&id).map_err(|error| error.to_string())?;
            library_db::delete_playlists_for_source(&id).map_err(|error| error.to_string())?;
        }
    }
    library_db::analysis_queue_prune_orphans().map_err(|error| error.to_string())?;

    sync_library_meta(&config)?;
    start_scan();
    Ok(config)
}

pub fn set_library_source(source: LibrarySource) -> Result<AppConfig, String> {
    let (config, (previous, entry)) = AppConfig::try_update(|config| {
        let previous = config
            .library_sources
            .iter()
            .find(|entry| entry.source.kind() == source.kind())
            .map(|entry| entry.id.clone());
        let entry = config.upsert_source(source);
        config.last_folder = None;
        Ok::<_, String>((previous, entry))
    })?;

    if let Some(previous) = previous
        && previous != entry.id
    {
        library_db::bump_scan_generation();
        // The scan of the new folder removes the songs it does not find there.
        // Those it finds (the folder was moved, or copied to another drive)
        // keep the singer's key and tempo and their swapped names.
        if matches!(entry.source, LibrarySource::Folder { .. }) {
            library_db::move_songs_to_source(&previous, &entry.id)
        } else {
            library_db::delete_songs_for_source(&previous)
        }
        .map_err(|error| error.to_string())?;
        library_db::delete_playlists_for_source(&previous).map_err(|error| error.to_string())?;
        library_db::analysis_queue_prune_orphans().map_err(|error| error.to_string())?;
        sync_library_meta(&config)?;
    }

    start_scan();
    Ok(config)
}

pub fn remove_library_source(id: &str) -> Result<AppConfig, String> {
    library_db::bump_scan_generation();
    let (config, ()) = AppConfig::try_update(|config| {
        if config.remove_source(id) {
            Ok(())
        } else {
            Err("library source not found".to_string())
        }
    })?;
    library_db::delete_songs_for_source(id).map_err(|error| error.to_string())?;
    library_db::delete_playlists_for_source(id).map_err(|error| error.to_string())?;
    library_db::analysis_queue_prune_orphans().map_err(|error| error.to_string())?;
    sync_library_meta(&config)?;
    Ok(config)
}

pub fn clear_library_sources() -> Result<AppConfig, String> {
    library_db::bump_scan_generation();
    let (config, ()) = AppConfig::try_update(|config| {
        config.library_sources.clear();
        config.library_source = None;
        config.last_folder = None;
        Ok::<_, String>(())
    })?;
    library_db::replace_all_songs_sorted(&[]).map_err(|error| error.to_string())?;
    library_db::analysis_queue_clear().map_err(|error| error.to_string())?;
    library_db::clear_playlists().map_err(|error| error.to_string())?;
    library_db::update_library_meta("", 0).map_err(|error| error.to_string())?;
    Ok(config)
}

/// What to suggest, once, to a CPU-only PC with under 12 GB of memory whose
/// saved settings are heavier than a fresh install's there: lighter Whisper
/// settings, and/or (only as an opt-in) the faster vocal separator. A config
/// kept from an older install over a new build is the usual case. `None` once
/// the user answered the notice.
pub fn light_analysis_settings_suggested() -> Option<LightAnalysisSuggestion> {
    AppConfig::load()
        .light_analysis_suggestion(vendor::has_gpu_acceleration(), vendor::total_memory_gib())
}

/// Answers the light-settings notice: with `apply`, switches the Whisper
/// settings to the light ones; with `fast_separator`, which the user has to
/// pick on its own, the vocal separator to Demucs. Either way the notice is
/// not shown again.
pub fn answer_light_analysis_settings(
    apply: bool,
    fast_separator: bool,
) -> Result<AppConfig, ConfigNotSaved> {
    let (config, ()) = AppConfig::try_update(|config| {
        if apply {
            config.apply_light_transcription_settings();
        }
        if fast_separator {
            config.apply_fast_separator();
        }
        config.light_settings_notice_dismissed = Some(true);
        Ok::<_, ConfigNotSaved>(())
    })?;
    Ok(config)
}

/// The analysis settings a fresh install picks on this PC (light ones without
/// a GPU), for "Restore defaults" and the separator's speed note.
pub fn analysis_defaults() -> AnalysisDefaults {
    AnalysisDefaults::for_machine(vendor::has_gpu_acceleration())
}

pub fn startup() -> Result<(), String> {
    init_library().map_err(|e| e.to_string())?;

    // Before the queue is read: a re-timing cut off by the app closing gets
    // its previous timing back (and its song marked analyzed), so it is not
    // resumed as a song with no timing at all, unless it still has lyrics to
    // time.
    analyzer::settle_interrupted_retimings(&CacheDir::new());
    let interrupted_analysis = AnalysisQueue::take_interrupted();

    let mut config = AppConfig::load();
    if config.analysis_settings_unset() {
        let has_gpu = vendor::has_gpu_acceleration();
        (config, ()) = AppConfig::update(|config| {
            if config.analysis_settings_unset() {
                config.fill_fresh_analysis_defaults(has_gpu);
                if !has_gpu {
                    tracing::info!("No GPU found: using light analysis settings");
                }
            }
        });
    }

    if let Err(e) = library_db::backfill_source_ids(&config.library_sources) {
        tracing::warn!("Failed to backfill song source ids: {e}");
    }

    let cache = CacheDir::new();

    let cache_path = cache.path.clone();
    std::thread::spawn(move || {
        let removed = cache::sweep_stale_partial_files(&cache_path, cache::STALE_PARTIAL_AGE);
        if removed > 0 {
            tracing::info!("Removed {removed} partial file(s) left by interrupted writes");
        }
    });

    if let Err(e) = library_db::rewrite_legacy_jellyfin_paths(&cache.path) {
        tracing::warn!("Failed to migrate legacy Jellyfin paths: {e}");
    }

    if let Err(e) = refresh_analyzer_scripts_if_ready() {
        tracing::warn!("Failed to refresh analyzer scripts: {e}");
    }

    // After the scripts are refreshed: this may start the analyzer.
    analyzer::resume_interrupted_analysis(interrupted_analysis);

    // A corrupt songs.db was replaced by an empty one: the library page then
    // offered only to pick a folder, as on a first run, though the sources
    // are still configured. Name them again and scan them, which brings the
    // songs back with the analyses kept in the cache.
    if library_db::take_replaced_corrupt_database() && !config.library_sources.is_empty() {
        if let Err(e) = sync_library_meta(&config) {
            tracing::warn!("Failed to restore the library name after a new songs.db: {e}");
        }
        start_scan();
    }

    if config.auto_analyze() {
        let _ = enqueue(SongTarget::Filter {
            filters: Box::new(LibraryMenuFilters::default()),
        });
    }

    analyzer::resume_key_detection();

    song_finder::song_finder_resume();

    Ok(())
}
