//! Finds the TJ노래방 karaoke video of a song before analysis, so the analyzer
//! can read the lyric timing from the colour wipe in its picture.
//!
//! Nothing here may hold analysis back: every problem is logged and the song
//! is analyzed without the video (the analyzer then aligns the lyrics with
//! its speech model as before).

use std::path::{Path, PathBuf};

use tracing::{info, warn};

use super::runner::{FinderRunner, PythonRunner};

/// Album tag the song finder writes on TJ노래방 downloads.
const TJ_ALBUM: &str = "TJ노래방";

/// What the analyzer knows about the song it is about to analyze.
pub(crate) struct TjSong<'a> {
    pub(crate) title: &'a str,
    pub(crate) artist: &'a str,
    pub(crate) album: &'a str,
    pub(crate) duration_secs: f64,
    pub(crate) is_video: bool,
    /// The song's own media file.
    pub(crate) media_path: &'a Path,
}

/// The cached TJ video of song `hash`.
pub(crate) fn tj_video_path(cache_dir: &Path, hash: &str) -> PathBuf {
    cache_dir.join(format!("{hash}_tj.mp4"))
}

/// Left when TJ노래방 has no video of the song, so the search is not repeated
/// on every analysis. It holds the title and artist that were looked up: a
/// song whose tags changed is searched again.
pub(crate) fn tj_none_path(cache_dir: &Path, hash: &str) -> PathBuf {
    cache_dir.join(format!("{hash}_tj.none"))
}

/// Left when a downloaded TJ video could not be read (the lyrics were aligned
/// with AI instead), so later analyses do not download its 10-30 MB again. It
/// holds the title and artist that were looked up (a song whose tags changed
/// is searched again), then the video id and the reason. "Realign with TJ",
/// refetching the lyrics and a cache delete forget it.
fn tj_unreadable_path(cache_dir: &Path, hash: &str) -> PathBuf {
    cache_dir.join(format!("{hash}_tj.unreadable"))
}

/// Left when the user chose the song's lyric timing themselves (realign with
/// AI, or line timings pasted with "align LRC"): later analyses of its lyrics
/// leave the TJ video out until they ask for it again (realign with TJ,
/// refetch lyrics, full reanalysis or a cache delete).
fn tj_off_path(cache_dir: &Path, hash: &str) -> PathBuf {
    cache_dir.join(format!("{hash}_tj.off"))
}

/// Whether the lyrics of song `hash` may be timed from a TJ video.
pub(crate) fn tj_allowed(cache_dir: &Path, hash: &str) -> bool {
    !tj_off_path(cache_dir, hash).exists()
}

/// Lets later analyses of song `hash` use a TJ video, or keeps them from it.
/// Allowing also forgets an earlier "no TJ video" or "could not read it"
/// answer, so the search (and download) runs again.
pub(crate) fn set_tj_allowed(cache_dir: &Path, hash: &str, allowed: bool) {
    let off = tj_off_path(cache_dir, hash);
    if allowed {
        let _ = std::fs::remove_file(off);
        let _ = std::fs::remove_file(tj_none_path(cache_dir, hash));
        let _ = std::fs::remove_file(tj_unreadable_path(cache_dir, hash));
    } else if let Err(error) = std::fs::write(&off, b"") {
        warn!("[tj] Could not remember to skip the TJ video: {error}");
    }
}

/// Drops the downloaded TJ video of song `hash` once its analysis is over,
/// finished, failed or cancelled. At 10-30 MB a song it would soon fill a
/// small disk, and only a new analysis needs it, which can download it again.
/// Only call it when no download for the song is running (the analysis that
/// looked for the video has its answer).
pub(crate) fn discard_tj_video(cache_dir: &Path, hash: &str) {
    let video = tj_video_path(cache_dir, hash);
    if video.is_file() {
        match std::fs::remove_file(&video) {
            Ok(()) => info!("[tj] Removed the TJ video used for the analysis"),
            Err(error) => warn!("[tj] Could not remove {}: {error}", video.display()),
        }
    }
    // Left by a download cut off by a cancel.
    let _ = std::fs::remove_file(cache_dir.join(format!("{hash}_tj.mp4.part")));
}

/// The analyzer could not read the lyric timing from `video`, the TJ video
/// downloaded for song `hash` (it aligned the lyrics with AI instead): drop it
/// and remember not to download it on later analyses. A song's own TJ노래방
/// media costs no download and is left alone. A video left in the cache by
/// an analysis that was cut off (the power went with the car) is only
/// dropped: it may be the file the cut-off left damaged, so the next analysis
/// downloads it again and only that download's verdict is remembered.
pub(crate) fn note_tj_video_unreadable(
    cache_dir: &Path,
    hash: &str,
    song: &TjSong<'_>,
    video: &TjVideo,
    reason: &str,
) {
    if video.path != tj_video_path(cache_dir, hash) {
        return;
    }
    let reason = reason.lines().next().unwrap_or("").trim();
    if video.video_id.is_none() {
        warn!(
            "[tj] Could not read the TJ video left by an earlier analysis: {reason}; dropping it"
        );
        discard_tj_video(cache_dir, hash);
        return;
    }
    warn!(
        "[tj] Could not read the TJ video {}: {reason}; not downloading it again",
        video.video_id.as_deref().unwrap_or("?")
    );
    let text = format!(
        "{}{}\n{reason}\n",
        none_marker_text(song),
        video.video_id.as_deref().unwrap_or("")
    );
    if let Err(error) = std::fs::write(tj_unreadable_path(cache_dir, hash), text) {
        warn!("[tj] Could not remember the unreadable TJ video: {error}");
    }
    discard_tj_video(cache_dir, hash);
}

/// Every TJ file kept for song `hash`, for cache cleanup.
pub(crate) fn tj_cache_files(cache_dir: &Path, hash: &str) -> [PathBuf; 5] {
    [
        tj_video_path(cache_dir, hash),
        cache_dir.join(format!("{hash}_tj.mp4.part")),
        tj_none_path(cache_dir, hash),
        tj_unreadable_path(cache_dir, hash),
        tj_off_path(cache_dir, hash),
    ]
}

fn none_marker_text(song: &TjSong<'_>) -> String {
    format!("{}\n{}\n", song.artist.trim(), song.title.trim())
}

/// A song downloaded from TJ노래방 is its own TJ video.
fn is_tj_download(song: &TjSong<'_>) -> bool {
    song.is_video && song.album.trim() == TJ_ALBUM
}

/// A TJ video to time a song's lyrics with.
#[derive(Debug, Clone, PartialEq, Eq)]
pub(crate) struct TjVideo {
    pub(crate) path: PathBuf,
    /// The YouTube id, when it was downloaded just now (not for the song's own
    /// media or a video left in the cache by an earlier analysis).
    pub(crate) video_id: Option<String>,
}

impl TjVideo {
    fn at(path: PathBuf) -> Self {
        Self {
            path,
            video_id: None,
        }
    }
}

/// The TJ video to time the lyrics of `song` (cache key `hash`) with, or
/// `None` to analyze without one. Downloads it into `cache_dir` when needed;
/// `should_stop` is polled meanwhile so a cancelled analysis stops waiting.
pub(crate) fn tj_video_for_song(
    song: &TjSong<'_>,
    cache_dir: &Path,
    hash: &str,
    should_stop: &(dyn Fn() -> bool + Sync),
) -> Option<TjVideo> {
    find_tj_video(
        song,
        cache_dir,
        hash,
        &PythonRunner,
        super::env_ready(),
        should_stop,
    )
}

fn find_tj_video(
    song: &TjSong<'_>,
    cache_dir: &Path,
    hash: &str,
    runner: &dyn FinderRunner,
    env_ready: bool,
    should_stop: &(dyn Fn() -> bool + Sync),
) -> Option<TjVideo> {
    if is_tj_download(song) && song.media_path.is_file() {
        info!("[tj] The song is a TJ노래방 video; timing the lyrics from its own picture");
        return Some(TjVideo::at(song.media_path.to_path_buf()));
    }
    let out = tj_video_path(cache_dir, hash);
    if std::fs::read_to_string(tj_unreadable_path(cache_dir, hash))
        .is_ok_and(|text| text.starts_with(&none_marker_text(song)))
    {
        info!("[tj] The TJ video of this song could not be read before; not downloading it again");
        discard_tj_video(cache_dir, hash);
        return None;
    }
    if out.is_file() {
        info!("[tj] Using the cached TJ video {}", out.display());
        return Some(TjVideo::at(out));
    }
    let none_path = tj_none_path(cache_dir, hash);
    if std::fs::read_to_string(&none_path).is_ok_and(|text| text == none_marker_text(song)) {
        info!("[tj] TJ노래방 had no video of this song before; not searching again");
        return None;
    }
    if song.title.trim().is_empty() {
        return None;
    }
    if !env_ready {
        info!("[tj] The song finder is not prepared; analyzing without a TJ video");
        return None;
    }
    let duration =
        (song.duration_secs.is_finite() && song.duration_secs > 0.0).then_some(song.duration_secs);
    info!(
        "[tj] Looking for the TJ노래방 video of \"{}\" by \"{}\"",
        song.title, song.artist
    );
    match runner.tj_video(song.title, song.artist, duration, &out, should_stop) {
        Ok(file) => {
            // The script saves to `out`; take the path it reports only if
            // the file is really there.
            let found = [file.path, out].into_iter().find(|path| path.is_file());
            match &found {
                Some(path) => {
                    let _ = std::fs::remove_file(&none_path);
                    info!(
                        "[tj] Found \"{}\" ({}) at {}",
                        file.title,
                        file.video_id,
                        path.display()
                    );
                }
                None => warn!("[tj] The TJ video download left no file"),
            }
            found.map(|path| TjVideo {
                path,
                video_id: Some(file.video_id).filter(|id| !id.is_empty()),
            })
        }
        Err(error) if error.code == "tj_not_found" => {
            info!("[tj] No TJ노래방 video: {}", error.message);
            if let Err(write_error) = std::fs::write(&none_path, none_marker_text(song)) {
                warn!("[tj] Could not remember the missing TJ video: {write_error}");
            }
            None
        }
        Err(error) => {
            // Network trouble, a timeout or a cancel: try again next time.
            warn!(
                "[tj] Analyzing without a TJ video ({}): {}",
                error.code, error.message
            );
            None
        }
    }
}

#[cfg(test)]
mod tests {
    use std::path::{Path, PathBuf};
    use std::sync::Mutex;

    use super::super::runner::{DownloadedFile, FinderRunner};
    use super::super::types::{DownloadMode, JobError, SongFinderCandidate};
    use super::{
        TjSong, TjVideo, discard_tj_video, note_tj_video_unreadable, set_tj_allowed, tj_allowed,
        tj_cache_files, tj_none_path, tj_unreadable_path, tj_video_path,
    };

    /// The path `super::find_tj_video` answers with.
    fn find_tj_video(
        song: &TjSong<'_>,
        cache_dir: &Path,
        hash: &str,
        runner: &dyn FinderRunner,
        env_ready: bool,
        should_stop: &(dyn Fn() -> bool + Sync),
    ) -> Option<PathBuf> {
        super::find_tj_video(song, cache_dir, hash, runner, env_ready, should_stop)
            .map(|video| video.path)
    }

    #[derive(Debug, Clone, PartialEq)]
    struct Call {
        title: String,
        artist: String,
        duration: Option<f64>,
        out: PathBuf,
    }

    /// Answers `tj_video` with `answer`, writing the file first when the
    /// answer is a download.
    struct MockRunner {
        answer: Result<(), JobError>,
        write_file: bool,
        calls: Mutex<Vec<Call>>,
    }

    impl MockRunner {
        fn new(answer: Result<(), JobError>) -> Self {
            Self {
                answer,
                write_file: true,
                calls: Mutex::new(Vec::new()),
            }
        }

        fn calls(&self) -> Vec<Call> {
            self.calls.lock().expect("calls lock").clone()
        }
    }

    impl FinderRunner for MockRunner {
        fn search(
            &self,
            _query: &str,
            _mode: DownloadMode,
            _song_length: Option<f64>,
        ) -> Result<Vec<SongFinderCandidate>, JobError> {
            Err(JobError::new("search_failed", "not in this test"))
        }

        fn download(
            &self,
            _url: &str,
            _mode: DownloadMode,
            _folder: &Path,
            _on_progress: &mut dyn FnMut(Option<f32>),
        ) -> Result<DownloadedFile, JobError> {
            Err(JobError::new("download_failed", "not in this test"))
        }

        fn recognize(&self, _pcm16k_le: &[u8]) -> Result<String, JobError> {
            Err(JobError::new("voice_failed", "not in this test"))
        }

        fn tj_video(
            &self,
            title: &str,
            artist: &str,
            duration_secs: Option<f64>,
            out: &Path,
            _should_stop: &(dyn Fn() -> bool + Sync),
        ) -> Result<DownloadedFile, JobError> {
            self.calls.lock().expect("calls lock").push(Call {
                title: title.to_string(),
                artist: artist.to_string(),
                duration: duration_secs,
                out: out.to_path_buf(),
            });
            self.answer.clone()?;
            if self.write_file {
                std::fs::write(out, b"video").expect("write video");
            }
            Ok(DownloadedFile {
                path: out.to_path_buf(),
                artist: artist.to_string(),
                title: title.to_string(),
                video_id: "abcdefghijk".to_string(),
            })
        }
    }

    struct TempDir(PathBuf);

    impl TempDir {
        fn new(name: &str) -> Self {
            let path = std::env::temp_dir().join(format!(
                "nightingale-tj-test-{name}-{}-{:08x}",
                std::process::id(),
                rand::random::<u32>()
            ));
            std::fs::create_dir_all(&path).expect("create temp dir");
            Self(path)
        }
    }

    impl Drop for TempDir {
        fn drop(&mut self) {
            let _ = std::fs::remove_dir_all(&self.0);
        }
    }

    const HASH: &str = "abc123";

    fn song(media_path: &Path) -> TjSong<'_> {
        TjSong {
            title: "좋은 날",
            artist: "아이유",
            album: "Real",
            duration_secs: 233.4,
            is_video: false,
            media_path,
        }
    }

    fn never() -> bool {
        false
    }

    #[test]
    fn downloads_into_the_cache_and_passes_the_song_details() {
        let dir = TempDir::new("download");
        let media = dir.0.join("song.mp3");
        let runner = MockRunner::new(Ok(()));
        let found = find_tj_video(&song(&media), &dir.0, HASH, &runner, true, &never);
        let out = tj_video_path(&dir.0, HASH);
        assert_eq!(found, Some(out.clone()));
        assert_eq!(
            runner.calls(),
            vec![Call {
                title: "좋은 날".to_string(),
                artist: "아이유".to_string(),
                duration: Some(233.4),
                out,
            }]
        );
    }

    #[test]
    fn a_cached_video_is_used_without_searching() {
        let dir = TempDir::new("cached");
        let media = dir.0.join("song.mp3");
        let out = tj_video_path(&dir.0, HASH);
        std::fs::write(&out, b"video").expect("write");
        let runner = MockRunner::new(Ok(()));
        let found = find_tj_video(&song(&media), &dir.0, HASH, &runner, true, &never);
        assert_eq!(found, Some(out));
        assert!(runner.calls().is_empty());
    }

    #[test]
    fn a_tj_download_is_its_own_video() {
        let dir = TempDir::new("own");
        let media = dir.0.join("tj.mp4");
        std::fs::write(&media, b"video").expect("write");
        let mut tj_song = song(&media);
        tj_song.album = "TJ노래방";
        tj_song.is_video = true;
        let runner = MockRunner::new(Ok(()));
        let found = find_tj_video(&tj_song, &dir.0, HASH, &runner, false, &never);
        assert_eq!(found, Some(media));
        assert!(runner.calls().is_empty());
    }

    #[test]
    fn not_found_is_remembered_until_the_tags_change() {
        let dir = TempDir::new("none");
        let media = dir.0.join("song.mp3");
        let runner = MockRunner::new(Err(JobError::new("tj_not_found", "nothing")));
        assert_eq!(
            find_tj_video(&song(&media), &dir.0, HASH, &runner, true, &never),
            None
        );
        assert!(tj_none_path(&dir.0, HASH).is_file());
        assert_eq!(
            find_tj_video(&song(&media), &dir.0, HASH, &runner, true, &never),
            None
        );
        assert_eq!(runner.calls().len(), 1, "the search is not repeated");

        let mut retitled = song(&media);
        retitled.title = "좋은 날 (Good Day)";
        let _ = find_tj_video(&retitled, &dir.0, HASH, &runner, true, &never);
        assert_eq!(runner.calls().len(), 2, "new tags search again");
    }

    #[test]
    fn network_trouble_is_not_remembered() {
        for code in [
            "network",
            "rate_limited",
            "timeout",
            "cancelled",
            "env_busy",
        ] {
            let dir = TempDir::new(code);
            let media = dir.0.join("song.mp3");
            let runner = MockRunner::new(Err(JobError::new(code, "offline")));
            assert_eq!(
                find_tj_video(&song(&media), &dir.0, HASH, &runner, true, &never),
                None
            );
            assert!(!tj_none_path(&dir.0, HASH).exists(), "{code}");
        }
    }

    #[test]
    fn nothing_is_searched_while_the_song_finder_is_not_ready() {
        let dir = TempDir::new("notready");
        let media = dir.0.join("song.mp3");
        let runner = MockRunner::new(Ok(()));
        assert_eq!(
            find_tj_video(&song(&media), &dir.0, HASH, &runner, false, &never),
            None
        );
        assert!(runner.calls().is_empty());
    }

    #[test]
    fn a_song_without_title_or_length_is_handled() {
        let dir = TempDir::new("blank");
        let media = dir.0.join("song.mp3");
        let runner = MockRunner::new(Ok(()));
        let mut untitled = song(&media);
        untitled.title = "  ";
        assert_eq!(
            find_tj_video(&untitled, &dir.0, HASH, &runner, true, &never),
            None
        );
        assert!(runner.calls().is_empty());

        let mut unknown_length = song(&media);
        unknown_length.duration_secs = f64::NAN;
        let _ = find_tj_video(&unknown_length, &dir.0, HASH, &runner, true, &never);
        assert_eq!(runner.calls()[0].duration, None);
    }

    #[test]
    fn a_download_without_a_file_is_not_used() {
        let dir = TempDir::new("nofile");
        let media = dir.0.join("song.mp3");
        let mut runner = MockRunner::new(Ok(()));
        runner.write_file = false;
        assert_eq!(
            find_tj_video(&song(&media), &dir.0, HASH, &runner, true, &never),
            None
        );
    }

    #[test]
    fn cache_files_cover_video_partial_and_marker() {
        let dir = Path::new("/cache");
        let names: Vec<String> = tj_cache_files(dir, HASH)
            .iter()
            .filter_map(|path| path.file_name()?.to_str().map(str::to_string))
            .collect();
        assert_eq!(
            names,
            [
                "abc123_tj.mp4",
                "abc123_tj.mp4.part",
                "abc123_tj.none",
                "abc123_tj.unreadable",
                "abc123_tj.off"
            ]
        );
    }

    #[test]
    fn the_user_can_turn_the_tj_video_off_and_on_per_song() {
        let dir = TempDir::new("off");
        assert!(tj_allowed(&dir.0, HASH));
        set_tj_allowed(&dir.0, HASH, false);
        assert!(!tj_allowed(&dir.0, HASH));
        assert!(tj_allowed(&dir.0, "other"));

        std::fs::write(tj_none_path(&dir.0, HASH), "artist\ntitle\n").expect("write marker");
        set_tj_allowed(&dir.0, HASH, true);
        assert!(tj_allowed(&dir.0, HASH));
        assert!(
            !tj_none_path(&dir.0, HASH).exists(),
            "asking for TJ again searches again"
        );
    }

    /// The TJ files of one song across analyze → realign with AI → realign
    /// with TJ, as `analyzer.rs` drives them (`tj_allowed` gates the lookup,
    /// `discard_tj_video` runs once the analysis is over).
    #[test]
    fn analyze_then_realign_with_ai_then_with_tj() {
        let dir = TempDir::new("lifecycle");
        let media = dir.0.join("song.mp3");
        let found = MockRunner::new(Ok(()));

        // First analysis: downloaded, used, then dropped.
        assert!(tj_allowed(&dir.0, HASH));
        let video = find_tj_video(&song(&media), &dir.0, HASH, &found, true, &never);
        assert_eq!(video, Some(tj_video_path(&dir.0, HASH)));
        discard_tj_video(&dir.0, HASH);
        assert!(!tj_video_path(&dir.0, HASH).exists());

        // Realign with AI: later analyses leave the video out.
        set_tj_allowed(&dir.0, HASH, false);
        assert!(!tj_allowed(&dir.0, HASH));

        // Realign with TJ: allowed again and downloaded anew.
        set_tj_allowed(&dir.0, HASH, true);
        assert!(tj_allowed(&dir.0, HASH));
        let again = find_tj_video(&song(&media), &dir.0, HASH, &found, true, &never);
        assert_eq!(again, Some(tj_video_path(&dir.0, HASH)));
        assert_eq!(found.calls().len(), 2);
    }

    #[test]
    fn realign_with_tj_searches_again_after_not_found() {
        let dir = TempDir::new("none-realign");
        let media = dir.0.join("song.mp3");
        let missing = MockRunner::new(Err(JobError::new("tj_not_found", "nothing")));
        assert_eq!(
            find_tj_video(&song(&media), &dir.0, HASH, &missing, true, &never),
            None
        );
        assert!(tj_none_path(&dir.0, HASH).is_file());

        // Uploaded since: "realign with TJ" must not stop at the old marker.
        set_tj_allowed(&dir.0, HASH, true);
        let uploaded = MockRunner::new(Ok(()));
        assert_eq!(
            find_tj_video(&song(&media), &dir.0, HASH, &uploaded, true, &never),
            Some(tj_video_path(&dir.0, HASH))
        );
        assert_eq!(uploaded.calls().len(), 1);
        assert!(!tj_none_path(&dir.0, HASH).exists());
    }

    #[test]
    fn a_video_left_by_an_interrupted_analysis_is_reused_not_downloaded_twice() {
        // The app was closed mid-analysis: the video stayed in the cache.
        let dir = TempDir::new("restart");
        let media = dir.0.join("song.mp3");
        std::fs::write(tj_video_path(&dir.0, HASH), b"mp4").expect("left video");
        let runner = MockRunner::new(Ok(()));
        assert_eq!(
            find_tj_video(&song(&media), &dir.0, HASH, &runner, true, &never),
            Some(tj_video_path(&dir.0, HASH))
        );
        assert!(runner.calls().is_empty());
        assert_eq!(
            crate::cache::sweep_stale_partial_files(&dir.0, std::time::Duration::ZERO),
            0,
            "the startup sweep keeps the video"
        );
        assert!(tj_video_path(&dir.0, HASH).is_file());
    }

    #[test]
    fn only_the_downloaded_video_is_discarded() {
        let dir = TempDir::new("discard");
        let video = tj_video_path(&dir.0, HASH);
        std::fs::write(&video, b"mp4").expect("write video");
        std::fs::write(tj_none_path(&dir.0, "other"), "x").expect("write marker");
        discard_tj_video(&dir.0, HASH);
        assert!(!video.exists());
        assert!(tj_none_path(&dir.0, "other").exists());
        discard_tj_video(&dir.0, HASH);
    }

    #[test]
    fn a_downloaded_video_names_its_id_and_a_cached_one_does_not() {
        let dir = TempDir::new("video-id");
        let media = dir.0.join("song.mp3");
        let runner = MockRunner::new(Ok(()));
        let downloaded = super::find_tj_video(&song(&media), &dir.0, HASH, &runner, true, &never);
        assert_eq!(
            downloaded,
            Some(TjVideo {
                path: tj_video_path(&dir.0, HASH),
                video_id: Some("abcdefghijk".into()),
            })
        );
        let cached = super::find_tj_video(&song(&media), &dir.0, HASH, &runner, true, &never);
        assert_eq!(cached.and_then(|video| video.video_id), None);
    }

    /// A downloaded video the analyzer could not read is dropped and not
    /// downloaded again by later analyses; "realign with TJ" tries again.
    #[test]
    fn an_unreadable_video_is_not_downloaded_again_until_asked() {
        let dir = TempDir::new("unreadable");
        let media = dir.0.join("song.mp3");
        let runner = MockRunner::new(Ok(()));
        let video = super::find_tj_video(&song(&media), &dir.0, HASH, &runner, true, &never)
            .expect("downloaded");

        note_tj_video_unreadable(
            &dir.0,
            HASH,
            &song(&media),
            &video,
            "TjTranscriptError: only 10% of the lyric lines were on screen\nmore",
        );
        assert!(
            !tj_video_path(&dir.0, HASH).exists(),
            "the video is dropped"
        );
        assert_eq!(
            std::fs::read_to_string(tj_unreadable_path(&dir.0, HASH)).expect("marker"),
            "아이유\n좋은 날\nabcdefghijk\n\
             TjTranscriptError: only 10% of the lyric lines were on screen\n"
        );

        // A later analysis (new tempo, failed retry...) does not download it.
        assert_eq!(
            find_tj_video(&song(&media), &dir.0, HASH, &runner, true, &never),
            None
        );
        assert_eq!(runner.calls().len(), 1);
        // Neither does a video left in the cache by an interrupted analysis.
        std::fs::write(tj_video_path(&dir.0, HASH), b"mp4").expect("left video");
        assert_eq!(
            find_tj_video(&song(&media), &dir.0, HASH, &runner, true, &never),
            None
        );
        assert!(!tj_video_path(&dir.0, HASH).exists());

        // New tags are a new search.
        let mut retitled = song(&media);
        retitled.title = "나쁜 날";
        assert!(find_tj_video(&retitled, &dir.0, HASH, &runner, true, &never).is_some());
        assert_eq!(runner.calls().len(), 2);
        discard_tj_video(&dir.0, HASH);

        // "Realign with TJ" forgets the marker and downloads it again.
        set_tj_allowed(&dir.0, HASH, true);
        assert!(!tj_unreadable_path(&dir.0, HASH).exists());
        assert!(find_tj_video(&song(&media), &dir.0, HASH, &runner, true, &never).is_some());
        assert_eq!(runner.calls().len(), 3);
    }

    /// A video the app found in the cache after a cut-off analysis (power
    /// lost mid-analysis) may be the damaged one: it is dropped, not taken
    /// as proof that the TJ video cannot be read.
    #[test]
    fn an_unreadable_video_left_by_a_cut_off_analysis_is_downloaded_again() {
        let dir = TempDir::new("unreadable-left");
        let media = dir.0.join("song.mp3");
        std::fs::write(tj_video_path(&dir.0, HASH), [0_u8; 64]).expect("left video");
        let runner = MockRunner::new(Ok(()));
        let left = super::find_tj_video(&song(&media), &dir.0, HASH, &runner, true, &never)
            .expect("cached");
        assert_eq!(left.video_id, None);
        note_tj_video_unreadable(&dir.0, HASH, &song(&media), &left, "no video stream");
        assert!(
            !tj_video_path(&dir.0, HASH).exists(),
            "the video is dropped"
        );
        assert!(!tj_unreadable_path(&dir.0, HASH).exists());

        let fresh = super::find_tj_video(&song(&media), &dir.0, HASH, &runner, true, &never)
            .expect("downloaded again");
        assert_eq!(runner.calls().len(), 1);
        note_tj_video_unreadable(&dir.0, HASH, &song(&media), &fresh, "no video stream");
        assert!(
            tj_unreadable_path(&dir.0, HASH).is_file(),
            "a fresh download's verdict holds"
        );
    }

    #[test]
    fn the_songs_own_tj_media_is_never_marked_or_removed() {
        let dir = TempDir::new("own-media");
        let media = dir.0.join("song.mp4");
        std::fs::write(&media, b"mp4").expect("media");
        let own = TjVideo {
            path: media.clone(),
            video_id: None,
        };
        note_tj_video_unreadable(&dir.0, HASH, &song(&media), &own, "unreadable");
        assert!(media.is_file());
        assert!(!tj_unreadable_path(&dir.0, HASH).exists());
    }

    #[test]
    fn discarding_also_drops_a_cut_off_download() {
        let dir = TempDir::new("discard-part");
        let part = dir.0.join(format!("{HASH}_tj.mp4.part"));
        std::fs::write(&part, b"half").expect("part");
        discard_tj_video(&dir.0, HASH);
        assert!(!part.exists());
    }
}
