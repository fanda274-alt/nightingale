//! Local-folder media source. Walks a directory tree with `walkdir`, classifies
//! audio/video/USDX files, and feeds the results into the library DB. This is
//! a direct refactor of the original `scanner.rs` logic.

use std::collections::{HashMap, HashSet};
use std::path::{Path, PathBuf};

use tracing::warn;
use walkdir::WalkDir;

use crate::cache::CacheDir;
use crate::error::NightingaleError;
use crate::library_db::{self, PlaylistDefinition, PlaylistSongKeyKind};
use crate::song::{Song, SongOrigin, build_nge_song, build_song};
use crate::usdx;

use super::{MediaSource, SCAN_BATCH_SIZE, ScanContext, SourceKind, flush_batch};

pub(crate) const AUDIO_EXTENSIONS: &[&str] = &[
    "mp3", "flac", "ogg", "opus", "wav", "m4a", "aac", "wma", "aiff", "aif",
];
pub(crate) const VIDEO_EXTENSIONS: &[&str] = &["mp4", "mkv", "avi", "webm", "mov", "m4v"];

#[derive(Debug, Clone, Copy)]
pub(crate) enum MediaKind {
    Audio,
    Video,
    Usdx,
    Nge,
}

pub(crate) struct FolderSource {
    id: String,
    root: PathBuf,
}

impl FolderSource {
    pub(crate) fn new(id: String, root: PathBuf) -> Self {
        Self { id, root }
    }
}

impl MediaSource for FolderSource {
    fn id(&self) -> &str {
        &self.id
    }

    fn kind(&self) -> SourceKind {
        SourceKind::Folder
    }

    fn label(&self) -> String {
        self.root.to_string_lossy().into_owned()
    }

    fn scan(&self, ctx: &ScanContext<'_>) -> Result<(), NightingaleError> {
        ensure_root_available(&self.root)?;
        // Only rows listed before the walk may be pruned: a song added while
        // it runs (a song finder download, a song pack import) to a folder
        // it had already passed was not found and used to be deleted again.
        let listed_before_walk = library_db::load_song_path_strings(&self.id).unwrap_or_default();
        let (media_files, unreadable_dirs) = collect_media_paths(&self.root);
        // Checked again after the walk: a USB drive pulled mid-scan yields a
        // partial (or empty) list that must not be used to prune the library.
        ensure_root_available(&self.root)?;
        let folder_label = self.label();

        let already_processed: HashSet<String> =
            library_db::load_song_path_strings(&self.id).unwrap_or_default();

        // Source-switch wipes are handled centrally in `scanner::start_scan`;
        // here we only need to prune rows whose paths disappeared between
        // scans of the same folder.
        let stale = paths_to_prune(&media_files, &listed_before_walk, &unreadable_dirs);
        let removed: HashMap<String, Song> = library_db::delete_songs_at_paths(&self.id, &stale)
            .unwrap_or_default()
            .into_iter()
            .map(|song| (song.file_hash.clone(), song))
            .collect();
        let _ = library_db::update_source_scan_meta(&self.id, &folder_label, media_files.len());

        let pending: Vec<_> = media_files
            .into_iter()
            .filter(|(p, _)| !already_processed.contains(&p.to_string_lossy().into_owned()))
            .collect();

        let mut batch: Vec<Song> = Vec::new();
        let generation = ctx.generation;

        for (i, (path, kind)) in pending.iter().enumerate() {
            if !library_db::scan_generation_is_current(generation) {
                return Ok(());
            }
            let result = read_media_file(path, *kind, ctx.cache);
            match result {
                Ok(mut song) => {
                    song.source_id = Some(self.id.clone());
                    if let Some(previous) = removed.get(&song.file_hash) {
                        keep_song_settings(&mut song, previous);
                    }
                    batch.push(song);
                }
                Err(e) => {
                    warn!("Failed to process {}: {e}", path.display());
                }
            }
            if (i + 1) % SCAN_BATCH_SIZE == 0 {
                flush_batch(&mut batch, generation);
            }
        }

        flush_batch(&mut batch, generation);

        if library_db::scan_generation_is_current(generation) {
            // Not at the prune: a moved file's place in the queue would go too.
            if !stale.is_empty() {
                let _ = library_db::analysis_queue_prune_orphans();
            }
            sync_folder_playlists(&self.id, &self.root);
        }
        Ok(())
    }

    fn refresh_metadata(&self, song: &mut Song, cache: &CacheDir) -> Result<(), NightingaleError> {
        if !matches!(song.origin, SongOrigin::LocalFile) {
            return Err(NightingaleError::Other(
                "folder source asked to refresh a remote song".into(),
            ));
        }
        song.refresh_metadata(cache)
    }

    fn ensure_local_media(
        &self,
        song: &Song,
        _cache: &CacheDir,
    ) -> Result<PathBuf, NightingaleError> {
        Ok(song.path.clone())
    }
}

/// A damaged file can make a tag reader panic, which ended the scan there: no
/// file after it was ever added.
fn read_media_file(
    path: &Path,
    kind: MediaKind,
    cache: &CacheDir,
) -> Result<Song, NightingaleError> {
    std::panic::catch_unwind(|| read_media(path, kind, cache))
        .unwrap_or_else(|_| Err(NightingaleError::Other("the file is damaged".into())))
}

/// The library row for one file the walk found.
///
/// A zero-byte file is a copy that is still running or was cut off (the car
/// turned off while songs were copied to the USB drive). It used to become a
/// song with no duration under the hash of empty content, shared by every
/// such file, and as its path then counted as scanned it was never read
/// again once the copy finished. It is skipped until it has content.
fn read_media(path: &Path, kind: MediaKind, cache: &CacheDir) -> Result<Song, NightingaleError> {
    if std::fs::metadata(path)?.len() == 0 {
        return Err(NightingaleError::Other(
            "the file is empty; it is added once it has content".into(),
        ));
    }
    match kind {
        MediaKind::Audio => build_song(path, cache, false),
        MediaKind::Video => build_song(path, cache, true),
        MediaKind::Usdx => usdx::build_usdx_song(path, cache),
        MediaKind::Nge => build_nge_song(path, cache),
    }
}

/// A renamed or moved file is pruned at its old path and found again at the
/// new one. Its analysis follows by content hash, but the key and tempo the
/// singer set for it lived only on the old row and were reset, and so did
/// swapped names.
fn keep_song_settings(song: &mut Song, previous: &Song) {
    song.override_key = previous.override_key.clone();
    song.key_offset = previous.key_offset;
    song.tempo = previous.tempo;
    song.set_names_swapped(previous.names_swapped);
}

/// A folder source whose root is gone (USB drive unplugged, not yet mounted
/// at boot, network share offline) walks as an empty tree, and the prune step
/// then deleted every song of that source together with its playlists. Fail
/// the scan instead so the rows survive until the drive comes back.
fn ensure_root_available(root: &Path) -> Result<(), NightingaleError> {
    if std::fs::read_dir(root).is_ok() {
        Ok(())
    } else {
        Err(NightingaleError::Other(format!(
            "library folder {} is not available; keeping its songs",
            root.display()
        )))
    }
}

pub(crate) fn classify_media_file(path: &Path) -> Option<MediaKind> {
    let ext = path
        .extension()
        .and_then(|e| e.to_str())
        .map(|e| e.to_lowercase());

    let ext_str = ext.as_deref()?;

    if ext_str == "nge" {
        Some(MediaKind::Nge)
    } else if AUDIO_EXTENSIONS.contains(&ext_str) {
        Some(MediaKind::Audio)
    } else if VIDEO_EXTENSIONS.contains(&ext_str) {
        Some(MediaKind::Video)
    } else if ext_str == "usdx" || ext_str == "txt" && usdx::looks_like_usdx(path) {
        Some(MediaKind::Usdx)
    } else {
        None
    }
}

fn sync_folder_playlists(source_id: &str, root: &Path) {
    let playlist_paths = collect_playlist_paths(root);
    // Resolving every song path opens each file on Windows: only worth it
    // when the folder has a playlist to match them against.
    let canonical_song_paths: HashMap<PathBuf, String> = if playlist_paths.is_empty() {
        HashMap::new()
    } else {
        library_db::load_song_path_strings(source_id)
            .unwrap_or_default()
            .into_iter()
            .filter_map(|stored| {
                std::fs::canonicalize(&stored)
                    .ok()
                    .map(|canonical| (canonical, stored))
            })
            .collect()
    };

    let mut playlists = Vec::new();
    for path in playlist_paths {
        let Ok(bytes) = std::fs::read(&path) else {
            warn!("Failed to read playlist {}", path.display());
            continue;
        };
        let extension = path
            .extension()
            .and_then(|ext| ext.to_str())
            .unwrap_or_default()
            .to_ascii_lowercase();
        // `.m3u8` is UTF-8 by definition; `.m3u` and `.pls` from Windows
        // players are saved in the system code page (CP949 on Korean
        // Windows), and their Korean file names no longer matched a song.
        let content = if extension == "m3u8" {
            String::from_utf8_lossy(&bytes).into_owned()
        } else {
            usdx::decode_text(&bytes)
        };
        let entries = if extension == "pls" {
            parse_pls_entries(&content)
        } else {
            parse_m3u_entries(&content)
        };
        let base = path.parent().unwrap_or(root);
        let song_keys = entries
            .into_iter()
            .filter_map(|entry| resolve_playlist_entry(base, &entry))
            .filter_map(|canonical| canonical_song_paths.get(&canonical).cloned())
            .collect();
        let id_path = std::fs::canonicalize(&path).unwrap_or_else(|_| path.clone());
        let name = path
            .file_stem()
            .and_then(|stem| stem.to_str())
            .unwrap_or("Playlist")
            .to_string();
        playlists.push(PlaylistDefinition {
            id: format!("folder:{}", id_path.to_string_lossy()),
            name,
            song_keys,
        });
    }

    if let Err(error) =
        library_db::replace_all_playlists(source_id, &playlists, PlaylistSongKeyKind::LocalPath)
    {
        warn!("Failed to sync folder playlists: {error}");
    }
}

fn collect_playlist_paths(folder: &Path) -> Vec<PathBuf> {
    let mut paths: Vec<_> = WalkDir::new(folder)
        .follow_links(true)
        .into_iter()
        .filter_map(|entry| entry.ok())
        .filter(|entry| entry.file_type().is_file())
        .filter_map(|entry| {
            let extension = entry.path().extension()?.to_str()?.to_ascii_lowercase();
            matches!(extension.as_str(), "m3u" | "m3u8" | "pls").then(|| entry.path().to_path_buf())
        })
        .collect();
    paths.sort();
    paths
}

fn parse_m3u_entries(content: &str) -> Vec<String> {
    content
        .lines()
        .map(|line| line.trim().trim_start_matches('\u{feff}'))
        .filter(|line| !line.is_empty() && !line.starts_with('#'))
        .map(str::to_string)
        .collect()
}

fn parse_pls_entries(content: &str) -> Vec<String> {
    let mut entries: Vec<(usize, String)> = content
        .lines()
        .filter_map(|line| {
            let (key, value) = line.trim().split_once('=')?;
            let key = key.to_ascii_lowercase();
            let index = key.strip_prefix("file")?.parse::<usize>().ok()?;
            let value = value.trim();
            (!value.is_empty()).then(|| (index, value.to_string()))
        })
        .collect();
    entries.sort_by_key(|(index, _)| *index);
    entries.into_iter().map(|(_, value)| value).collect()
}

fn resolve_playlist_entry(base: &Path, entry: &str) -> Option<PathBuf> {
    let entry = entry.trim().trim_matches('"');
    let path = Path::new(entry);
    let candidate = if path.is_absolute() {
        path.to_path_buf()
    } else {
        if entry.contains("://") {
            return None;
        }
        base.join(path)
    };
    std::fs::canonicalize(candidate).ok()
}

/// Library rows the prune step deletes: those of `listed` the walk did not
/// find, except under a directory the walk could not read. A folder that
/// fails to list (a flaky USB stick, a share that drops for a moment, a
/// folder locked by another program) walks as if it were empty, and its
/// songs, with their playlists, used to be deleted from the library.
fn paths_to_prune(
    media_files: &[(PathBuf, MediaKind)],
    listed: &HashSet<String>,
    unreadable_dirs: &[PathBuf],
) -> Vec<String> {
    let found: HashSet<String> = media_files
        .iter()
        .map(|(p, _)| p.to_string_lossy().into_owned())
        .collect();
    listed
        .iter()
        .filter(|stored| !found.contains(*stored))
        .filter(|stored| {
            !unreadable_dirs
                .iter()
                .any(|dir| Path::new(stored.as_str()).starts_with(dir))
        })
        .cloned()
        .collect()
}

/// Media files under `folder`, and the paths the walk failed to read.
fn collect_media_paths(folder: &Path) -> (Vec<(PathBuf, MediaKind)>, Vec<PathBuf>) {
    let mut unreadable = Vec::new();
    let mut paths: Vec<(PathBuf, MediaKind)> = WalkDir::new(folder)
        .follow_links(true)
        .into_iter()
        .filter_map(|e| match e {
            Ok(entry) => Some(entry),
            Err(error) => {
                if let Some(path) = error.path() {
                    warn!("[scanner] Could not read {}: {error}", path.display());
                    unreadable.push(path.to_path_buf());
                }
                None
            }
        })
        // The walk already knows the type (of a link's target, as links are
        // followed); asking the file system again cost one more open per
        // file on Windows, thousands per rescan of a USB library.
        .filter(|e| e.file_type().is_file())
        .filter_map(|e| {
            let kind = classify_media_file(e.path())?;
            Some((e.path().to_path_buf(), kind))
        })
        .collect();

    let claimed: HashSet<String> = paths
        .iter()
        .filter(|&(_p, kind)| matches!(kind, MediaKind::Usdx))
        .map(|(p, _kind)| p.clone())
        .filter_map(|usdx_path| usdx::read_siblings(&usdx_path))
        .flat_map(|s| {
            [Some(s.audio), s.vocals, s.instrumental, s.video]
                .into_iter()
                .flatten()
        })
        .map(|path| sibling_key(&path, cfg!(windows)))
        .collect();

    paths.retain(|(p, kind)| {
        matches!(kind, MediaKind::Usdx) || !claimed.contains(&sibling_key(p, cfg!(windows)))
    });
    (paths, unreadable)
}

/// Windows file names ignore case and take either slash, so `#MP3:Song.MP3`
/// or `#VIDEO:clips/Song.mp4` names the file the walk found as `song.mp3` or
/// `clips\Song.mp4`; compared as written, that file was listed a second time
/// as a song of its own next to the UltraStar song.
fn sibling_key(path: &Path, windows: bool) -> String {
    let text = path.to_string_lossy();
    if windows {
        text.replace('/', "\\").to_lowercase()
    } else {
        text.into_owned()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn usdx_siblings_match_the_walk_like_windows_does() {
        let walked = Path::new(r"D:\Songs\IU\song.mp3");
        let named = Path::new(r"D:\Songs\IU\Song.MP3");
        assert_eq!(sibling_key(named, true), sibling_key(walked, true));
        let video = Path::new(r"D:\Songs\IU\clips\Song.mp4");
        let named_video = Path::new(r"D:\Songs\IU").join("clips/Song.mp4");
        assert_eq!(sibling_key(&named_video, true), sibling_key(video, true));
        // Case matters elsewhere.
        assert_ne!(sibling_key(named, false), sibling_key(walked, false));
    }

    #[test]
    fn a_file_the_tag_reader_panics_on_does_not_end_the_scan() {
        // An Opus file whose channel count was damaged to 0.
        let damaged: &[u8] =
            b"OggS\x00\x02\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\
              \x02(\xb5r\x01\x13OpusHead\x01\x008\x01\x80\xbb\x00\x00\x00\x00\x00OggS\x00\
              \x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x01\x00\x00\x00I\x95\
              \xbeT\x01.OpusTags\x06\x00\x00\x00ffmpeg\x01\x00\x00\x00\x14\x00\x00\x00enco\
              der=Lavc libopusOggS\x00\x04\xf8\x04\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\
              \x02\x00\x00\x00\xdbZs\xd5\x02\x07\x06\x08\x0b\xe6;#\xab`\x08\x08\xac\xb3\
              \x0e\xc6";
        let dir = std::env::temp_dir().join(format!("nightingale-damaged-{}", std::process::id()));
        std::fs::create_dir_all(&dir).expect("dir");
        let path = dir.join("song.opus");
        std::fs::write(&path, damaged).expect("write");
        let cache = CacheDir { path: dir.clone() };
        assert!(read_media_file(&path, MediaKind::Audio, &cache).is_err());
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn missing_root_fails_the_scan_instead_of_pruning() {
        let missing = std::env::temp_dir().join(format!(
            "nightingale-unplugged-usb-{}/Karaoke",
            std::process::id()
        ));
        assert!(ensure_root_available(&missing).is_err());
        assert!(ensure_root_available(&std::env::temp_dir()).is_ok());
    }

    #[test]
    fn songs_under_an_unreadable_folder_are_not_pruned() {
        let root = Path::new("/usb/Karaoke");
        let found = vec![(root.join("a.mp3"), MediaKind::Audio)];
        let existing: HashSet<String> = [
            root.join("a.mp3"),
            root.join("Ballad/b.mp3"),
            root.join("Ballad/sub/c.mp3"),
            root.join("Ballads/deleted.mp3"),
            root.join("deleted.mp3"),
        ]
        .iter()
        .map(|p| p.to_string_lossy().into_owned())
        .collect();

        let mut pruned = paths_to_prune(&found, &existing, &[root.join("Ballad")]);
        pruned.sort();

        let expected: Vec<String> = [root.join("Ballads/deleted.mp3"), root.join("deleted.mp3")]
            .iter()
            .map(|p| p.to_string_lossy().into_owned())
            .collect();
        assert_eq!(pruned, expected);
    }

    #[test]
    fn a_moved_file_keeps_its_swapped_names() {
        let read: Song = serde_json::from_value(serde_json::json!({
            "path": "/m/a.mp3", "file_hash": "a", "title": "배치기", "artist": "반갑습니다",
            "album": "", "duration_secs": 1.0, "album_art_path": null, "is_analyzed": false,
            "language": null, "is_video": false,
        }))
        .unwrap_or_else(|e| panic!("{e}"));
        let mut previous = read.clone();
        previous.set_names_swapped(true);

        let mut moved = read.clone();
        keep_song_settings(&mut moved, &previous);
        assert_eq!(
            (moved.title.as_str(), moved.artist.as_str()),
            ("반갑습니다", "배치기")
        );
        assert!(moved.names_swapped);

        let mut untouched = read.clone();
        keep_song_settings(&mut untouched, &read);
        assert_eq!(untouched.title, "배치기");
    }

    #[test]
    fn an_empty_file_is_not_added_until_it_has_content() {
        let dir = std::env::temp_dir().join(format!("nightingale-empty-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap_or_else(|e| panic!("{e}"));
        let cache = CacheDir { path: dir.clone() };
        let song = dir.join("copy cut off.mp3");
        std::fs::write(&song, b"").unwrap_or_else(|e| panic!("{e}"));

        assert!(read_media_file(&song, MediaKind::Audio, &cache).is_err());

        std::fs::write(&song, b"not really audio").unwrap_or_else(|e| panic!("{e}"));
        let read = read_media_file(&song, MediaKind::Audio, &cache);
        assert_eq!(
            read.map(|song| song.title).ok().as_deref(),
            Some("copy cut off")
        );
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[cfg(unix)]
    #[test]
    fn walk_reports_the_paths_it_could_not_read() {
        let root = std::env::temp_dir().join(format!("nightingale-walk-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&root);
        std::fs::create_dir_all(&root).unwrap_or_else(|e| panic!("{e}"));
        std::fs::write(root.join("a.mp3"), b"x").unwrap_or_else(|e| panic!("{e}"));
        // A link that cannot be followed fails like an unreadable folder.
        std::os::unix::fs::symlink(root.join("gone"), root.join("Ballad"))
            .unwrap_or_else(|e| panic!("{e}"));

        let (found, unreadable) = collect_media_paths(&root);

        assert_eq!(found.len(), 1);
        assert_eq!(unreadable, vec![root.join("Ballad")]);
        let _ = std::fs::remove_dir_all(&root);
    }
}
