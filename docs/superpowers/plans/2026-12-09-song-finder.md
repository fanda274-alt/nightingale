# 노래 찾기 (앱 안으로 통합) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Nightingale 왼쪽 메뉴의 「노래 찾기」 화면에서 유튜브 곡을 찾아 받고(한 곡씩 / 목록 한꺼번에), 받은 곡을 자동으로 라이브러리에 넣어 분석 대기줄에 올린다.

**Architecture:** 기존 도우미 `song_fetcher.py`의 검색·채점·받기 로직을 GUI 없이 옮긴 `song_finder.py`를 노래 찾기 전용 venv(uv 관리 Python 3.12)에서 하위 명령으로 실행하고, 결과는 JSON 줄로 받는다. Rust `app-core/src/song_finder/`가 작업 목록(JSON 파일에 저장), 한 번에 하나씩 도는 작업자 스레드, 라이브러리 추가·분석 등록을 맡고, `app-api::dispatch`에 `song_finder_*` 명령을 더한다. React 화면은 상태를 1초마다 불러와 그린다.

**Tech Stack:** Python 3.12 (yt-dlp[default], deno, mutagen, SpeechRecognition), Rust 2024 (app-core, app-api, serde, ts-rs, diesel), React + TypeScript + zod + @tanstack/react-query, node:test (음성 녹음 로직만).

**Spec:** `docs/superpowers/specs/2026-12-09-song-finder-design.md`

## Global Constraints

- 원본 로직: `/home/user/karaoke-song-fetcher/song_fetcher.py` (저장소 밖). Task 1에서 복사해 출발한다.
- 노래 찾기 Python 환경: `<vendor>/song-finder/` 아래 `python/`(uv 설치 위치), `venv/`, `song_finder.py`, `.ready`. Python `3.12`. 패키지 정확히 `yt-dlp[default]`, `deno`, `mutagen`, `SpeechRecognition`. 분석기 venv와 `step_install_packages`는 건드리지 않는다.
- yt-dlp는 앱 프로세스당 한 번 `--upgrade` 시도. 실패해도 계속한다.
- 유튜브 검색 개수 `12`. 받기는 한 번에 하나.
- 받기 형식(원본 그대로): 음원 `"bestaudio[ext=m4a]/bestaudio/best"` + `FFmpegExtractAudio` `m4a`. 뮤직비디오 `"bv*[height<=1080]+ba/b[height<=1080]/b"`, `format_sort ["vcodec:h264", "res:1080", "acodec:aac"]`, `merge_output_format "mp4"`.
- 파일 이름: 음원 `가수 - 제목.m4a`(가수가 없으면 `제목.m4a`), 뮤직비디오 `제목.mp4`. 같은 이름이 있으면 ` (2)`, ` (3)`….
- 저장 폴더는 항상 등록된 「폴더」 라이브러리 소스 **안**. 노래 찾기는 기존 폴더 소스를 바꾸지 않는다(`set_library_source`는 폴더 소스가 없을 때만 호출).
- 노래 찾기로 받은 곡은 `auto_analyze` 설정과 상관없이 `enqueue_one`.
- 작업 목록 파일: `nightingale_dir().join("song_finder.json")`.
- 예전 도우미 설정: `~/.nightingale-song-fetcher.json`의 `"folder"`.
- Rust 워크스페이스 lint(deny): `unwrap_used`, `print_stdout`, `print_stderr`, `dbg_macro`, `todo`, `unreachable_pub` 등. 로그는 `tracing`.
- 새 번역 키는 `client/src/i18n/translations/{en,de,fr,ko,zh-cn}.json` 다섯 곳 모두. ko는 제대로 된 한국어, 나머지는 영어 문구.
- 커밋은 작업마다 로컬로. **push는 Task 10에서 한 번만**(push하면 Windows 설치 파일 빌드가 돈다). 커밋 메시지 끝에:
  ```
  Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>
  Claude-Session: https://claude.ai/code/session_01DAtvt4fZXK6vTrqyNrGJqX
  ```

## Review Focus

1. **Windows 한글 경로·한글 출력** (`C:\Users\홍길동\Music\노래방\아이유 - 좋은 날.m4a`): Python 출력이 cp949가 아니라 UTF-8 JSON이어야 Rust가 읽는다. → Task 1 `test_emit_is_utf8_even_on_cp949_stdout`, Task 3 `parse_event_line_reads_korean_path`.
2. **받는 도중 앱을 닫음**: 다시 켜면 「받는 중/찾는 중/넣는 중」 작업이 「대기」로 돌아가 이어서 진행돼야 한다. → Task 2 `reset_interrupted_moves_in_progress_to_pending`.
3. **목록 30곡 중 한 줄 실패**(검색 결과 없음·연령 제한): 나머지는 계속. → Task 5 `batch_continues_after_failure`.
4. **같은 곡을 두 번 받음**(「그래도 받기」): 파일 이름 충돌은 ` (2)`, 같은 내용(같은 해시)은 라이브러리 삽입이 실패하지 않아야 한다. → Task 1 `test_unique_path_adds_counter`, Task 4 `insert_song`은 `insert_or_ignore`.
5. **음악 폴더를 바꾸거나 저장 폴더를 지움**: 저장해 둔 폴더가 새 음악 폴더 밖이거나 없으면 기본(음악 폴더 자체)으로. → Task 4 `resolve_folder_*` 테스트.

---

### Task 1: `song_finder.py` — GUI 없는 검색·받기·인식 명령

**Files:**
- Create: `app-core/analyzer/song_finder.py` (출발점: `/home/user/karaoke-song-fetcher/song_fetcher.py` 복사)
- Test: `app-core/analyzer/tests/test_song_finder.py`

**Interfaces:**
- Produces (CLI, stdout은 한 줄에 JSON 하나, UTF-8):
  - `python song_finder.py search --query Q --mode audio|video` → `{"event":"result","candidates":[Candidate…]}`
  - `python song_finder.py download --url U --mode audio|video --folder F --ffmpeg PATH` → `{"event":"progress","stage":"downloading"|"converting","percent":float|null}` 여러 줄, 끝에 `{"event":"done","path":str,"artist":str,"title":str,"videoId":str}`
  - `python song_finder.py recognize --pcm FILE` (16kHz mono s16le) → `{"event":"result","text":str}` (`clean_voice_text` 적용 후)
  - 실패: `{"event":"error","code":Code,"message":str}` 후 종료 코드 1. `Code ∈ {"no_results","age_restricted","geo_blocked","unavailable","network","not_understood","download_failed"}`
  - Candidate JSON: `{"id","url","title","channel","duration":float|null,"views":int|null,"score":float,"notes":[NoteCode],"artist","songTitle"}` — `artist/songTitle`은 그 항목에 `derive_meta`를 적용한 값.
  - NoteCode: `"official_audio","audio","music_video","lyric_video","cover","live","karaoke","edited","other_video","too_short","too_long","live_stream"` (원본의 한국어 메모 → 코드. 감점 5종은 `cover/live/karaoke/edited/other_video`).
- Python 함수(테스트가 씀): `derive_meta(info) -> tuple[str,str,str]`, `clean_voice_text(text) -> str`, `score_candidate(entry, query, video_mode, rank) -> Candidate`, `unique_path(folder, stem, ext) -> Path`, `classify_error(message: str) -> str`, `emit(obj: dict, stream=None) -> None`.

- [ ] **Step 1: 원본 복사 후 테스트 작성** — `cp /home/user/karaoke-song-fetcher/song_fetcher.py app-core/analyzer/song_finder.py`. 테스트 파일은 `sys.path.insert(0, str(Path(__file__).resolve().parents[1]))` 후 `import song_finder as sf`, 끝에 `unittest.main()`.

```python
class SongFinderTests(unittest.TestCase):
    def test_quoted_artist_title(self):
        self.assertEqual(sf.derive_meta({"title": "Girls' Generation 소녀시대 'Lion Heart' MV", "channel": "SMTOWN"})[:2],
                         ("Girls' Generation 소녀시대", "Lion Heart"))
    def test_topic_channel(self):
        self.assertEqual(sf.derive_meta({"title": "좋은 날", "channel": "IU - Topic"})[:2], ("IU", "좋은 날"))
    def test_voice_suffix_kept_for_title_word(self):
        self.assertEqual(sf.clean_voice_text("2AM 이 노래"), "2AM 이 노래")
        self.assertEqual(sf.clean_voice_text("아이유 좋은 날 틀어줘"), "아이유 좋은 날")
    def test_mr_dot_is_not_karaoke(self):
        c = sf.score_candidate({"id": "a", "title": "Apink 에이핑크 'Mr. Chu' MV", "channel": "Apink", "duration": 200}, "에이핑크 Mr. Chu", False, 0)
        self.assertEqual(c.notes, ["music_video"])
    def test_karaoke_upload_is_flagged(self):
        c = sf.score_candidate({"id": "b", "title": "[TJ노래방] Mr.Chu - 에이핑크", "channel": "TJ KARAOKE", "duration": 200}, "에이핑크 Mr. Chu", False, 1)
        self.assertIn("karaoke", c.notes)
    def test_topic_ranks_first_in_audio_mode(self):
        ranked = sf.rank_candidates([
            {"id": "mv", "title": "[MV] IU(아이유) _ Good Day(좋은 날)", "channel": "1theK", "duration": 240, "view_count": 50_000_000},
            {"id": "t", "title": "좋은 날", "channel": "IU - Topic", "duration": 233, "view_count": 1_000_000}], "아이유 좋은 날", False)
        self.assertEqual(ranked[0].id, "t")
        self.assertEqual(ranked[0].notes, ["official_audio"])
    def test_unique_path_adds_counter(self):  # Review Focus 4
        with tempfile.TemporaryDirectory() as d:
            Path(d, "아이유 - 좋은 날.m4a").write_bytes(b"x")
            self.assertEqual(sf.unique_path(Path(d), "아이유 - 좋은 날", "m4a").name, "아이유 - 좋은 날 (2).m4a")
    def test_classify_error(self):
        self.assertEqual(sf.classify_error("ERROR: Sign in to confirm your age"), "age_restricted")
        self.assertEqual(sf.classify_error("The uploader has not made this video available in your country"), "geo_blocked")
        self.assertEqual(sf.classify_error("Video unavailable. This video has been removed"), "unavailable")
        self.assertEqual(sf.classify_error("<urlopen error [Errno 11001] getaddrinfo failed>"), "network")
        self.assertEqual(sf.classify_error("something else"), "download_failed")
    def test_emit_is_utf8_even_on_cp949_stdout(self):  # Review Focus 1
        buf = io.BytesIO()
        stream = io.TextIOWrapper(buf, encoding="cp949")
        sf.emit({"event": "done", "path": "C:\\Users\\홍길동\\노래 ♪.m4a"}, stream)
        self.assertEqual(json.loads(buf.getvalue().decode("utf-8"))["path"], "C:\\Users\\홍길동\\노래 ♪.m4a")
```

- [ ] **Step 2: 실패 확인** — Run: `python3 -I app-core/analyzer/tests/test_song_finder.py -v` → Expected: 노트 코드·`classify_error`·`emit` 테스트가 FAIL (나머지는 원본 로직이라 통과해도 됨).
- [ ] **Step 3: 구현** — 원본에서 지운다: tkinter `run_gui`, `record_voice`/`MicSilent`(녹음은 프런트로 감), `load_settings/save_settings/SETTINGS_FILE/DEFAULT_FOLDER/choose_default_folder`, Nightingale 설정 읽기 함수들, `find_ffmpeg`(ffmpeg 경로는 인자로), 스크립트 헤더의 `imageio-ffmpeg/sounddevice/numpy` 의존성. 메모 문자열을 NoteCode로 바꾼다. `emit(obj, stream=None)`: `stream`이 없으면 `sys.stdout.buffer`에 쓰고, 있으면 `stream.buffer`에 `json.dumps(obj, ensure_ascii=False).encode("utf-8") + b"\n"`를 쓴 뒤 flush(인코딩 설정과 무관하게 UTF-8). `classify_error`: 소문자 메시지에 `"confirm your age"|"age-restricted"|"inappropriate for some users"` → age_restricted, `"in your country"|"geo"` → geo_blocked, `"unavailable"|"removed"|"private video"|"terminated"` → unavailable, `"getaddrinfo"|"timed out"|"connection"|"network is unreachable"|"name resolution"` → network, 그 밖 download_failed. `main(argv)`: argparse 하위 명령 3개, 각 예외를 잡아 `emit({"event":"error","code":…,"message":str(exc)})` 후 `return 1`(검색 결과 0개는 `no_results`, 인식 실패 `UnknownValueError`는 `not_understood`, `RequestError`는 `network`). 다운로드 진행률은 원본 `progress` 콜백 대신 `emit({"event":"progress",…})`.
- [ ] **Step 4: 통과 확인** — Run: `python3 -I app-core/analyzer/tests/test_song_finder.py -v` → Expected: 9 tests OK. 그리고 `python3 -I -m py_compile app-core/analyzer/song_finder.py`.
- [ ] **Step 5: Commit** — `git add app-core/analyzer/song_finder.py app-core/analyzer/tests/test_song_finder.py && git commit -m "feat(song-finder): headless search/download/recognize script"`

### Task 2: 작업 목록 타입과 저장소 (`store.rs`, `types.rs`, `dedupe.rs`)

**Files:**
- Create: `app-core/src/song_finder/mod.rs`, `app-core/src/song_finder/types.rs`, `app-core/src/song_finder/store.rs`, `app-core/src/song_finder/dedupe.rs`
- Modify: `app-core/src/lib.rs` (`mod song_finder;`)

**Interfaces:**
- Produces (`types.rs`; 모두 `Debug, Clone, PartialEq, Serialize, Deserialize, TS`, `#[ts(export)]`, 구조체는 `#[serde(rename_all = "camelCase")]`, 열거형은 `#[serde(rename_all = "snake_case")]`):
  - `pub enum DownloadMode { Audio, Video }` (Default = Audio)
  - `pub struct SongFinderCandidate { pub id: String, pub url: String, pub title: String, pub channel: String, pub duration: Option<f64>, pub views: Option<u64>, pub score: f64, pub notes: Vec<String>, pub artist: String, pub song_title: String, #[serde(default)] pub already_have: bool }`
  - `pub enum JobOrigin { Single, Batch }`
  - `pub enum JobStatus { Pending, Searching, Downloading, Adding, Done, Failed, Skipped }`
  - `pub struct JobError { pub code: String, pub message: String }`
  - `pub struct SongFinderJob { pub id: String, pub query: String, pub mode: DownloadMode, pub origin: JobOrigin, pub status: JobStatus, pub progress: Option<f32>, pub chosen: Option<SongFinderCandidate>, pub candidates: Vec<SongFinderCandidate>, pub file_path: Option<String>, pub file_hash: Option<String>, pub error: Option<JobError>, pub force: bool, pub created_at_ms: u64 }`
  - `pub struct SongFinderSettings { pub folder: Option<String>, pub mode: DownloadMode, pub auto_download: bool, pub legacy_imported: bool }` (Default: None, Audio, **true**, false)
  - `pub struct SongFinderStore { pub settings: SongFinderSettings, pub jobs: Vec<SongFinderJob>, pub downloaded_ids: Vec<String> }` (`#[serde(default)]`)
- Produces (`store.rs`, `impl SongFinderStore`):
  - `pub(crate) fn load_from(path: &Path) -> Self` (없거나 깨지면 Default, 읽은 뒤 `reset_interrupted` 호출) / `pub(crate) fn save_to(&self, path: &Path) -> std::io::Result<()>` (`.tmp`에 쓰고 rename)
  - `pub(crate) fn reset_interrupted(&mut self)`
  - `pub(crate) fn add_single(&mut self, query: &str, mode: DownloadMode, candidate: SongFinderCandidate, now_ms: u64) -> String`
  - `pub(crate) fn add_batch(&mut self, text: &str, mode: DownloadMode, now_ms: u64) -> Vec<String>`
  - `pub(crate) fn next_pending(&self) -> Option<String>`
  - `pub(crate) fn job_mut(&mut self, id: &str) -> Option<&mut SongFinderJob>`
  - `pub(crate) fn retry(&mut self, id: &str, force: bool) -> Result<(), String>`
  - `pub(crate) fn replace(&mut self, id: &str, candidate: SongFinderCandidate) -> Result<Option<(String, Option<String>)>, String>` (지울 옛 `(file_path, file_hash)`)
  - `pub(crate) fn remove(&mut self, id: &str) -> Result<SongFinderJob, String>`
  - `pub(crate) fn clear_finished(&mut self, is_playable: &dyn Fn(&str) -> bool)`
- Produces (`dedupe.rs`): `pub(crate) fn normalize_key(text: &str) -> String`, `pub(crate) fn song_key(artist: &str, title: &str) -> String`, `pub(crate) struct LibraryKeys` + `pub(crate) fn from_pairs(pairs: impl IntoIterator<Item = (String, String)>) -> LibraryKeys` + `pub(crate) fn contains(&self, artist: &str, title: &str) -> bool`, `pub(crate) fn mark_already_have(cands: &mut [SongFinderCandidate], keys: &LibraryKeys, downloaded_ids: &[String])`

- [ ] **Step 1: 실패하는 테스트 작성** (`store.rs`, `dedupe.rs` 안 `#[cfg(test)] mod tests`, 테스트 안에서는 `#[allow(clippy::unwrap_used)]`):
  - `add_batch_skips_blank_and_duplicate_lines`: `add_batch("아이유 좋은 날\n\n  아이유  좋은날 \n소녀시대 Lion Heart\n", Audio, 1)` → 2개, 쿼리 `["아이유 좋은 날", "소녀시대 Lion Heart"]`(공백 무시 정규화로 중복 판정, 첫 표기 유지), 둘 다 `Pending`, `origin == Batch`, `chosen == None`.
  - `add_single_sets_chosen`: `chosen == Some(candidate)`, `origin == Single`.
  - `reset_interrupted_moves_in_progress_to_pending` (Review Focus 2): Searching/Downloading/Adding → Pending, `progress == None`; Done/Failed/Skipped 그대로.
  - `next_pending_is_oldest`: 목록 순서상 첫 Pending의 id.
  - `retry_failed_with_force`: Failed → Pending, `force == true`, `error == None`; Downloading 작업 retry는 Err.
  - `replace_returns_old_file_and_resets`: Done 작업(`file_path=Some("a.m4a")`, `file_hash=Some("h")`)에 replace → `Ok(Some(("a.m4a", Some("h"))))`, 작업은 Pending, `chosen == Some(new)`, `force == true`, `file_path == None`.
  - `remove_refuses_running_job`: Downloading이면 Err.
  - `clear_finished_keeps_unplayable`: Skipped는 지움, Done은 `is_playable(hash)`가 true일 때만 지움, Pending/Failed는 남김.
  - `save_and_load_roundtrip`: tempdir에 저장 후 다시 읽으면 같다(진행 중 상태는 reset됨). 없는 파일 → Default, 깨진 JSON → Default.
  - `normalize_key_folds_width_case_and_symbols`: `normalize_key("ＩＵ (아이유)!")` == `"iu아이유"`.
  - `library_keys_match_ignoring_spacing`: `from_pairs([("아이유".into(), "좋은 날".into())]).contains("아이유", "좋은날")` == true, `contains("IU", "좋은 날")` == false.
  - `mark_already_have_uses_ids_and_keys`: id가 `downloaded_ids`에 있거나 (artist, song_title)이 키에 있으면 `already_have = true`.
- [ ] **Step 2: 실패 확인** — Run: `cargo test -p app-core song_finder` → Expected: 컴파일 에러(미정의) 또는 FAIL.
- [ ] **Step 3: 구현** — `normalize_key`: `unicode_normalization::UnicodeNormalization::nfkc` 후 `to_lowercase`, `char::is_alphanumeric`만 남김(Python `[\W_]+` 제거와 같은 효과). 작업 id는 `format!("{now_ms:x}-{:06x}", rand::random::<u32>() & 0xff_ffff)`.
- [ ] **Step 4: 통과 확인** — Run: `cargo test -p app-core song_finder` → Expected: 12 tests passed.
- [ ] **Step 5: Commit** — `git commit -m "feat(song-finder): job store, types and duplicate keys"`

### Task 3: 전용 Python 환경 준비와 실행기 (`env.rs`, `runner.rs`)

**Files:**
- Create: `app-core/src/song_finder/env.rs`, `app-core/src/song_finder/runner.rs`
- Modify: `app-core/src/vendor.rs` (`fn uv_path`, `fn vendor_dir`를 `pub(crate)`로)

**Interfaces:**
- Consumes: Task 1 CLI, Task 2 타입.
- Produces (`env.rs`):
  - `pub(crate) fn song_finder_dir() -> PathBuf` (= `vendor_dir().join("song-finder")`), `pub(crate) fn song_finder_python() -> PathBuf` (Windows `venv\Scripts\python.exe`, 그 외 `venv/bin/python`), `pub(crate) fn script_path() -> PathBuf` (`song_finder_dir().join("song_finder.py")`)
  - `#[derive(…, TS)] #[ts(export)] #[serde(rename_all = "snake_case")] pub enum EnvState { NeedsSetup, NotPrepared, Preparing, Ready, Failed }` 와 `pub struct SongFinderEnv { pub state: EnvState, pub message: Option<String> }` (camelCase)
  - `pub(crate) fn env_status() -> SongFinderEnv` (`vendor::is_ready()`가 false면 NeedsSetup, `.ready` 표시 파일과 python이 있으면 Ready, 준비 스레드가 돌면 Preparing, 마지막 실패면 Failed+메시지, 아니면 NotPrepared)
  - `pub(crate) fn start_prepare()` — NeedsSetup이거나 이미 Preparing이면 아무것도 안 함. Ready가 아니면 백그라운드 스레드에서 `prepare_blocking()`(상태 Preparing). **Ready여도 이번 앱 실행에서 yt-dlp 업그레이드를 아직 안 했으면** 백그라운드로 업그레이드만 돌린다(상태는 Ready 유지).
  - `pub(crate) fn ensure_script() -> Result<PathBuf, String>` — 앱 실행당 한 번 `script_path()`에 `include_str!("../../analyzer/song_finder.py")`를 쓴다(앱 업데이트 뒤 새 스크립트가 쓰이도록). `PythonRunner`가 매 호출 전에 부른다.
  - `pub(crate) fn prepare_blocking() -> Result<(), String>` — ① `ensure_script()` ② venv 없으면 `uv venv <dir>/venv --python 3.12 --managed-python` (env `UV_PYTHON_INSTALL_DIR=<dir>/python`) ③ `.ready`가 없으면 `uv pip install --python <py> yt-dlp[default] deno mutagen SpeechRecognition` 후 `.ready` 생성 ④ `upgrade_once(&UPGRADED, || uv pip install --python <py> --upgrade yt-dlp[default])` — 실패는 `warn!`만.
  - `pub(crate) fn upgrade_once(flag: &AtomicBool, f: impl FnOnce()) -> bool` (처음 한 번만 f 실행, 실행했으면 true)
- Produces (`runner.rs`):
  - `pub(crate) struct DownloadedFile { pub path: PathBuf, pub artist: String, pub title: String, pub video_id: String }`
  - `pub(crate) trait FinderRunner: Send + Sync { fn search(&self, query: &str, mode: DownloadMode) -> Result<Vec<SongFinderCandidate>, JobError>; fn download(&self, url: &str, mode: DownloadMode, folder: &Path, on_progress: &mut dyn FnMut(Option<f32>)) -> Result<DownloadedFile, JobError>; fn recognize(&self, pcm16k_le: &[u8]) -> Result<String, JobError>; }`
  - `pub(crate) enum RunnerEvent { Progress(Option<f32>), Candidates(Vec<SongFinderCandidate>), Text(String), Done(DownloadedFile), Error(JobError) }` 와 `pub(crate) fn parse_event_line(line: &str) -> Option<RunnerEvent>` (JSON이 아니거나 모르는 event면 None)
  - `pub(crate) struct PythonRunner;` — `silent_command(song_finder_python()).arg(script_path())`, env `PYTHONUTF8=1`, `PYTHONIOENCODING=utf-8`, stdout 줄마다 `parse_event_line`, stderr는 `tracing::info!`로. `download`에는 `--ffmpeg vendor::ffmpeg_path()`. `recognize`는 PCM을 임시 파일에 써서 `--pcm`으로 넘긴다. 프로세스가 결과 없이 끝나면 `JobError{code:"download_failed", message:<stderr 마지막 줄>}`.

- [ ] **Step 1: 실패하는 테스트 작성** (`runner.rs`, `env.rs` 안):
  - `parse_event_line_reads_candidates`: `{"event":"result","candidates":[{"id":"t","url":"u","title":"좋은 날","channel":"IU - Topic","duration":233.0,"views":null,"score":66.0,"notes":["official_audio"],"artist":"IU","songTitle":"좋은 날"}]}` → `Candidates` 1개, `already_have == false`.
  - `parse_event_line_reads_korean_path` (Review Focus 1): `{"event":"done","path":"C:\\Users\\홍길동\\노래방\\아이유 - 좋은 날.m4a","artist":"아이유","title":"좋은 날","videoId":"abc"}` → `Done`, path가 그 문자열과 같다.
  - `parse_event_line_reads_progress_and_error`: `{"event":"progress","stage":"downloading","percent":42.5}` → `Progress(Some(42.5))`; `{"event":"error","code":"age_restricted","message":"m"}` → `Error`.
  - `parse_event_line_ignores_noise`: `"[download] 10%"` → None.
  - `upgrade_once_runs_only_first_time`: 같은 flag로 두 번 → 실행 횟수 1, 반환값 true 다음 false.
- [ ] **Step 2: 실패 확인** — Run: `cargo test -p app-core song_finder` → Expected: 새 테스트 FAIL/컴파일 에러.
- [ ] **Step 3: 구현** — 위 Interfaces대로. 상태(Preparing/Failed 메시지)는 `static PREPARE: Mutex<PrepareState>`.
- [ ] **Step 4: 통과 확인** — Run: `cargo test -p app-core song_finder` → Expected: 이전 12 + 5 passed.
- [ ] **Step 5: 실제 준비 한 번 돌려 보기 (리눅스 개발 환경)** — 네트워크가 되면 임시 데이터 폴더로 `uv`만 있는 vendor를 흉내 내기 어려우므로, 대신 세션 scratchpad(`/tmp/claude-0/s/066040123113/scratchpad/sf-venv`, 아래 `$V`)에 `uv venv $V --python 3.12 --managed-python && uv pip install --python $V/bin/python "yt-dlp[default]" deno mutagen SpeechRecognition` 후 `$V/bin/python app-core/analyzer/song_finder.py search --query "아이유 좋은 날" --mode audio`를 실행해 `"event":"result"` 줄이 나오는지 본다. 유튜브가 막힌 환경이면 `"event":"error"` 줄(코드 있음)이 나오면 통과로 본다.
- [ ] **Step 6: Commit** — `git commit -m "feat(song-finder): dedicated python env and runner"`

### Task 4: 저장 폴더와 라이브러리 연결 (`library.rs`, `library_db`)

**Files:**
- Create: `app-core/src/song_finder/library.rs`
- Modify: `app-core/src/library_db/songs.rs` (함수 2개 추가), `app-core/src/library_db/mod.rs`(필요하면 re-export)

**Interfaces:**
- Consumes: Task 2 `SongFinderSettings`, `LibraryKeys`; 기존 `AppConfig::load().library_sources`, `LibrarySource::Folder{path}`, `crate::set_library_source`, `song::build_song(path, &CacheDir::new(), is_video)`, `library_db::load_song_by_hash_and_source`, `library_db::load_all_songs`, `analyzer::enqueue_one`, `analyzer::cancel_analysis`, `analyzer::delete_cache`, `AnalysisQueue::load()`.
- Produces:
  - `library_db::insert_song(song: &Song) -> Result<(), NightingaleError>` (`diesel::insert_or_ignore_into`, Review Focus 4)
  - `library_db::delete_song_by_path(source_id: &str, path: &str) -> Result<(), NightingaleError>`
  - `pub(crate) enum FolderChoice { Use(PathBuf), CreateDefault(PathBuf) }`
  - `pub(crate) fn resolve_folder(saved: Option<&Path>, library_root: Option<&Path>, default_dir: &Path) -> FolderChoice` (순수 함수)
  - `pub(crate) fn is_inside(child: &Path, root: &Path) -> bool` (경로 구성요소 단위 비교, Windows는 대소문자 무시, `root` 자체도 inside)
  - `#[derive(…, TS)] #[ts(export)] pub struct SongFinderFolder { pub path: String, pub library_root: String, pub created_default: bool }` (camelCase)
  - `pub(crate) fn ensure_folder(settings: &mut SongFinderSettings) -> Result<SongFinderFolder, String>` — 폴더 소스 없으면 `~/Music/노래방` 생성 + `set_library_source(Folder)`; `settings.legacy_imported == false`면 예전 도우미 폴더를 한 번 확인해 안쪽이면 `settings.folder`로 가져오고 `legacy_imported = true`
  - `pub(crate) trait LibraryOps: Send + Sync { fn keys(&self) -> LibraryKeys; fn add(&self, path: &Path, is_video: bool) -> Result<String, String>; }` 와 `pub(crate) struct RealLibrary;` (add = build_song → source_id 설정 → `insert_song` → `enqueue_one(hash)` → hash 반환)
  - `pub(crate) fn remove_downloaded(path: &Path, hash: Option<&str>)` — 분석 취소, 캐시 삭제, `delete_song_by_path`, 파일 삭제(실패는 `warn!`)
  - `#[derive(…, TS)] #[ts(export)] pub struct JobAnalysis { pub state: AnalysisState, pub percent: Option<u32>, pub message: Option<String> }`, `pub enum AnalysisState { None, Queued, Analyzing, Ready, Failed }`, `pub(crate) fn analysis_for(hash: Option<&str>) -> JobAnalysis`

- [ ] **Step 1: 실패하는 테스트 작성** (`library.rs` 순수 함수만):
  - `resolve_folder_without_library_creates_default`: `resolve_folder(None, None, d)` == `CreateDefault(d)`.
  - `resolve_folder_uses_saved_inside_root` (tempdir에 `root/노래방` 생성): `Use(root/노래방)`.
  - `resolve_folder_ignores_saved_outside_root` (Review Focus 5): saved가 다른 tempdir → `Use(root)`.
  - `resolve_folder_ignores_missing_saved`: saved가 root 안이지만 없는 폴더 → `Use(root)`.
  - `is_inside_rejects_sibling_prefix`: `is_inside("/m/Music2", "/m/Music")` == false, `is_inside("/m/Music/a", "/m/Music")` == true, `is_inside("/m/Music", "/m/Music")` == true.
- [ ] **Step 2: 실패 확인** — Run: `cargo test -p app-core song_finder` → FAIL.
- [ ] **Step 3: 구현** — 위대로. `analysis_for`: `AnalysisQueue::load().entries.get(hash)`가 `Queued`→Queued, `Analyzing(p)`→Analyzing+percent, `Failed(m)`→Failed+message; 없으면 `library_db::load_song_by_hash`의 `is_analyzed`가 true면 Ready, 아니면 None.
- [ ] **Step 4: 통과 확인** — Run: `cargo test -p app-core song_finder` → 5개 추가 통과.
- [ ] **Step 5: Commit** — `git commit -m "feat(song-finder): save folder and library integration"`

### Task 5: 작업자와 공개 API, app-api 명령

**Files:**
- Create: `app-core/src/song_finder/worker.rs`
- Modify: `app-core/src/song_finder/mod.rs` (공개 함수), `app-core/src/lib.rs` (`pub use song_finder::{…}`), `app-api/src/lib.rs` (`dispatch`에 명령 추가)
- Generated: `client/src/types/*.ts` (ts-rs)

**Interfaces:**
- Consumes: Task 2~4 전부.
- Produces (`worker.rs`):
  - `pub(crate) fn process_job(store: &Mutex<SongFinderStore>, id: &str, runner: &dyn FinderRunner, lib: &dyn LibraryOps, folder: &Path, persist: &dyn Fn(&SongFinderStore))` — `chosen`이 없으면 Searching → `runner.search` → 0개면 Failed(`no_results`) → `mark_already_have` → `candidates` 저장 → 1위를 `chosen` → `!force && already_have`면 Skipped. 그다음 Downloading(진행률은 메모리만, 상태 바뀔 때만 persist) → Adding → `lib.add` → `file_path/file_hash` 기록, `downloaded_ids`에 video_id 추가 → Done. 어떤 실패든 Failed(JobError).
  - `pub(crate) fn ensure_worker()` — 작업자 스레드가 없으면 하나 띄움: `next_pending` 반복, 없으면 종료.
- Produces (`mod.rs`, `pub`, lib.rs에서 re-export):
  - `pub struct SongFinderJobView { #[serde(flatten)] pub job: SongFinderJob, pub analysis: JobAnalysis }`, `pub struct SongFinderStatus { pub env: SongFinderEnv, pub settings: SongFinderSettings, pub folder: Option<SongFinderFolder>, pub jobs: Vec<SongFinderJobView> }` (TS export, camelCase)
  - `pub struct SearchResponse { pub candidates: Vec<SongFinderCandidate>, pub error: Option<JobError> }`, `pub struct RecognizeResponse { pub text: Option<String>, pub error: Option<JobError> }`
  - `pub fn song_finder_status() -> SongFinderStatus` (처음 부를 때 저장 파일을 읽고 Pending이 있으면 `ensure_worker`)
  - `pub fn song_finder_prepare()`
  - `pub fn song_finder_search(query: &str, mode: DownloadMode) -> SearchResponse` (결과에 `mark_already_have`)
  - `pub fn song_finder_add(query: &str, mode: DownloadMode, candidate: SongFinderCandidate) -> Result<String, String>`
  - `pub fn song_finder_add_batch(text: &str, mode: DownloadMode) -> Result<Vec<String>, String>`
  - `pub fn song_finder_retry(id: &str, force: bool) -> Result<(), String>`
  - `pub fn song_finder_replace(id: &str, candidate: SongFinderCandidate) -> Result<(), String>` (옛 파일은 `remove_downloaded`)
  - `pub fn song_finder_remove(id: &str) -> Result<(), String>` (목록에서만 지움, 파일은 그대로)
  - `pub fn song_finder_clear_finished() -> Result<(), String>`
  - `pub fn song_finder_recognize(pcm16k_le: Vec<u8>) -> RecognizeResponse`
  - `pub fn song_finder_set_folder(path: &str) -> Result<SongFinderFolder, String>` (음악 폴더 밖이면 `Err("outside_library")`)
  - `pub fn song_finder_set_preferences(mode: DownloadMode, auto_download: bool) -> Result<(), String>`
  - 환경이 Ready가 아닐 때 search/add/recognize는 `JobError{code:"not_ready"}` 또는 `Err("not_ready")`.
- Produces (app-api `dispatch`, 인자 camelCase): `song_finder_status`, `song_finder_prepare`, `song_finder_search {query, mode}`, `song_finder_add {query, mode, candidate}`, `song_finder_add_batch {text, mode}`, `song_finder_retry {id, force}`, `song_finder_replace {id, candidate}`, `song_finder_remove {id}`, `song_finder_clear_finished`, `song_finder_recognize {pcmBase64}`, `song_finder_set_folder {path}`, `song_finder_set_preferences {mode, autoDownload}`. 오래 걸리는 search/recognize는 `tokio::task::spawn_blocking`. `song_finder_set_folder`는 성공 시 `events.allow_directory(path)`도 호출. `Err(String)`은 `ApiError::bad_request`.

- [ ] **Step 1: 실패하는 테스트 작성** (`worker.rs`, 가짜 `FakeRunner`/`FakeLibrary`로; 가짜 search는 쿼리별 미리 정한 결과/에러, download는 `DownloadedFile` 반환 또는 에러, 호출 횟수 기록):
  - `single_job_with_chosen_skips_search`: search 호출 0번, 상태 Done, `file_hash == Some("hash-1")`, `downloaded_ids == ["vid"]`.
  - `batch_continues_after_failure` (Review Focus 3): 3줄 중 2번째 search가 빈 결과 → 상태 `[Done, Failed(no_results), Done]`.
  - `top_candidate_already_in_library_is_skipped`: 키에 있는 곡이 1위 → Skipped, download 0번; `retry(id, true)` 후 다시 process → Done.
  - `download_error_code_is_kept`: download가 `age_restricted` → Failed, `error.code == "age_restricted"`.
  - `progress_updates_do_not_persist_every_tick`: 진행률 10번 → persist 호출은 상태 전환 횟수(4번: Searching, Downloading, Adding, Done) 이하.
- [ ] **Step 2: 실패 확인** — Run: `cargo test -p app-core song_finder` → FAIL.
- [ ] **Step 3: 구현** — 위대로. 전역 상태: `static STORE: OnceLock<Mutex<SongFinderStore>>`, `static WORKER_RUNNING: AtomicBool`. persist는 `save_to(nightingale_dir().join("song_finder.json"))`.
- [ ] **Step 4: 통과 확인** — Run: `cargo test -p app-core song_finder` → 5개 추가 통과.
- [ ] **Step 5: TS 타입 생성과 Rust 검사** — Run: `cargo test -p app-core export_bindings` → `client/src/types/`에 `SongFinderStatus.ts`, `SongFinderJob.ts`, `SongFinderCandidate.ts` 등 생성. Run: `cargo clippy -p app-core -p app-api --all-targets -- -D warnings` → 경고 0.
- [ ] **Step 6: Commit** — `git add app-core app-api client/src/types && git commit -m "feat(song-finder): worker, public API and commands"`

### Task 6: 프런트 연결 — bridge, 경로, 사이드바, 준비 화면, 번역

**Files:**
- Create: `client/src/bridge/song-finder.ts`, `client/src/features/song-finder/song-finder-page.tsx`, `client/src/features/song-finder/queries/use-song-finder-status.ts`, `client/src/features/song-finder/components/prepare-gate.tsx`, `client/src/features/song-finder/lib/labels.ts`
- Modify: `client/src/app/app.tsx` (`<Route path="song-finder" element={<SongFinderPage />} />`를 `MenuLayout` 안에), `client/src/features/menu/components/sidebar/sidebar.tsx` (MainNavigation 위에 「노래 찾기」 버튼, 기존 사이드바 키보드/게임패드 이동에 한 줄로 참여), 번역 5개 파일

**Interfaces:**
- Consumes: Task 5 명령과 `client/src/types/` 생성 타입.
- Produces (`bridge/song-finder.ts`, `invoke` + zod 파싱): `loadSongFinderStatus(): Promise<SongFinderStatus>`, `prepareSongFinder()`, `searchSongs(query, mode): Promise<SearchResponse>`, `addSong(query, mode, candidate): Promise<string>`, `addSongBatch(text, mode): Promise<string[]>`, `retrySongJob(id, force)`, `replaceSongJob(id, candidate)`, `removeSongJob(id)`, `clearFinishedSongJobs()`, `recognizeVoice(pcm16k: Int16Array): Promise<RecognizeResponse>` (base64로 보냄), `setSongFinderFolder(path): Promise<SongFinderFolder>`, `setSongFinderPreferences(mode, autoDownload)`.
- Produces: `useSongFinderStatus()` — react-query key `['song-finder-status']`, `refetchInterval: 1000`. `SONG_FINDER_STATUS` 키 상수 export.
- Produces (`lib/labels.ts`): `noteLabelKey(code: string): TranslationKey`, `errorLabelKey(code: string): TranslationKey` (모르는 코드는 일반 실패 문구).
- 번역 키(전부 `songFinder.` 아래): `menuItem`, `title`, `tabs.single`, `tabs.batch`, `prepare.needsSetup`, `prepare.goToSetup`, `prepare.preparing`, `prepare.failed`, `prepare.retry`, 노트 12개 `notes.<code>`, 에러 8개 `errors.<code>`(+ `errors.not_ready`, `errors.outside_library`, `errors.generic`). 나머지 화면 문구 키는 Task 7~9가 같은 규칙으로 추가. ko 문구 예: `menuItem` "노래 찾기", `prepare.preparing` "노래 찾기 준비 중… (처음 한 번, 1분 정도)", `notes.live` "라이브?", `notes.karaoke` "MR·노래방?", `notes.official_audio` "공식 음원", `errors.age_restricted` "연령 제한 영상이라 받을 수 없어요", `errors.no_results` "검색 결과가 없어요. 가수 이름을 함께 넣어 보세요".

- [ ] **Step 1: 구현** — 페이지는 `prepare-gate`로 감싼다: 페이지가 열릴 때마다 `prepareSongFinder()`를 한 번 호출(준비가 안 됐으면 설치, 됐으면 이번 실행의 yt-dlp 업그레이드는 백엔드가 알아서 판단). `env.state`가 `needs_setup`이면 안내 + 기존 설정 화면으로 가는 버튼, `preparing`이면 진행 문구, `failed`면 메시지 + 「다시 시도」, `ready`면 탭 화면(이 단계에서는 빈 탭 두 개와 제목만).
- [ ] **Step 2: 검사** — Run: `pnpm --dir client typecheck && pnpm --dir client lint` → Expected: 에러 0 (번역 키가 다섯 파일에 모두 있어야 typecheck 통과).
- [ ] **Step 3: 화면 확인** — Run: `pnpm --dir client build` 성공. (가능하면 `run` 스킬로 웹 모드를 띄워 사이드바 맨 위 「노래 찾기」와 준비 화면 스크린샷 확인.)
- [ ] **Step 4: Commit** — `git commit -m "feat(song-finder): page shell, sidebar entry and translations"`

### Task 7: 한 곡씩 탭, 받는 곡 목록, 저장 폴더

**Files:**
- Create: `client/src/features/song-finder/components/single-search.tsx`, `candidate-table.tsx`, `job-list.tsx`, `job-row.tsx`, `replace-panel.tsx`, `save-folder.tsx`
- Modify: `song-finder-page.tsx`, 번역 5개 파일

**Interfaces:**
- Consumes: Task 6 bridge/hook/labels; 재생은 `usePlaybackLauncher()`(`features/playback/hooks/use-playback-launcher`)의 `reserveTarget`/`launch({ song, queuePlayback: false }, target)`, 곡은 `loadSongsByHashes([hash])`(bridge/songs.ts) — `song-list.tsx:51-56`과 같은 방식.

동작(스펙 6, 7.2, 7.4, 7.8, 7.9, 7.10):
- 검색칸 + 「검색」 + Enter. 모드 라디오(음원만 받기 (추천) / 뮤직비디오로 받기), 「검색되면 ★곡 바로 받기」 체크 — 바뀌면 `setSongFinderPreferences`. 초기값은 `status.settings`.
- 검색 중 버튼 비활성 + 문구. 결과 표: 추천(★=1위), 제목, 채널, 길이(`m:ss`), 메모(노트 라벨, `alreadyHave`면 「이미 있음」), 행마다 「받기」. 자동 받기가 켜져 있으면 결과가 오자마자 1위로 `addSong`. 에러면 `errorLabelKey(code)` 문구.
- 받는 곡 목록(두 탭 공용): 최신이 위. 줄마다 `query` → 고른 영상 제목·채널, 상태 문구(대기 / 찾는 중 / 받는 중 N% / 라이브러리에 넣는 중 / 분석 대기 / 분석 중 N% / 부를 수 있어요 / 실패: 이유 / 이미 있음, 건너뜀). Done 이후는 `analysis.state`로 표시. 버튼: 부를 수 있으면 「▶ 부르기」, Failed면 「다시」(`retry(id,false)`)와 「다른 결과」, Skipped면 「그래도 받기」(`retry(id,true)`), Done/Failed면 「다른 결과」. 목록 위에 「끝난 곡 지우기」.
- 「다른 결과」: 그 줄 아래 `replace-panel`이 `job.candidates`(비었으면 `searchSongs(job.query, job.mode)`)를 보여 주고, 고르면 「잘못 받은 곡을 지우고 이 곡으로 받을까요?」 확인 후 `replaceSongJob`.
- 저장 폴더 줄: `저장 폴더: <path>`, `createdDefault`면 「음악 폴더가 없어서 이 폴더를 만들어 Nightingale 음악 폴더로 등록했어요」. 데스크톱(`isTauri`)만 「폴더 바꾸기」(`@tauri-apps/plugin-dialog`의 `open({ directory: true, defaultPath })`, 결과 `outside_library`면 `errors.outside_library` 문구)와 「폴더 열기」(`bridge/opener.ts`).

- [ ] **Step 1: 구현** — 위대로. 상태는 서버 상태(`useSongFinderStatus`)만 믿고, 명령 뒤 `invalidateQueries(['song-finder-status'])`.
- [ ] **Step 2: 검사** — Run: `pnpm --dir client typecheck && pnpm --dir client lint && pnpm --dir client build` → 에러 0.
- [ ] **Step 3: 동작 확인** — 웹 모드로 띄울 수 있으면 「아이유 좋은 날」 검색 → 결과 표, 받기 → 목록 상태가 바뀌는지 확인(유튜브가 막힌 환경이면 실패 줄과 「다시」·「다른 결과」 버튼이 보이는지 확인).
- [ ] **Step 4: Commit** — `git commit -m "feat(song-finder): single search, job list and save folder"`

### Task 8: 목록 한꺼번에 탭

**Files:**
- Create: `client/src/features/song-finder/components/batch-input.tsx`
- Modify: `song-finder-page.tsx`, 번역 5개 파일

**Interfaces:**
- Consumes: `addSongBatch(text, mode)`, Task 7 `job-list`.

동작(스펙 6, 7.3): 안내 「한 줄에 한 곡씩 붙여 넣으세요. (가수와 제목을 함께 적으면 더 정확해요)」, 여러 줄 입력칸, 모드 라디오(한 곡씩 탭과 같은 설정 공유), 버튼 「N곡 모두 받기」 — N은 빈 줄을 뺀 줄 수, 0이면 비활성. 누르면 `addSongBatch` 후 입력칸을 비우고 「N곡을 받는 목록에 넣었어요」를 보여 준다. 아래 받는 곡 목록은 같은 컴포넌트.

- [ ] **Step 1: 구현**
- [ ] **Step 2: 검사** — Run: `pnpm --dir client typecheck && pnpm --dir client lint && pnpm --dir client build` → 에러 0.
- [ ] **Step 3: Commit** — `git commit -m "feat(song-finder): batch list input"`

### Task 9: 말로 찾기

**Files:**
- Create: `client/src/features/song-finder/lib/voice-recorder.ts`, `client/src/features/song-finder/lib/voice-recorder.test.ts`, `client/src/features/song-finder/hooks/use-voice-search.ts`, `client/src/features/song-finder/components/voice-button.tsx`
- Modify: `single-search.tsx`, 번역 5개 파일

**Interfaces:**
- Produces (`voice-recorder.ts`, import 없는 순수 TS — node 타입 제거 실행용):
  - `export type VoiceResult = { kind: 'audio'; pcm16k: Int16Array } | { kind: 'mic_silent' } | { kind: 'no_voice' }`
  - `export class VoiceRecorder { constructor(sampleRate: number); push(samples: Float32Array): boolean /* true = 멈출 때 */; finish(): VoiceResult }`
  - `export function resampleTo16k(samples: Float32Array, rate: number): Int16Array` (선형 보간, [-1,1] 자르고 ×32767)
  - 규칙(원본 `record_voice` 그대로): 0.1초 블록 RMS `level`; `floor = min`; 시작 전에는 `level > max(0.01, floor*3)` 또는 `(경과 <= 0.3초 && level > 0.02)`면 시작. 시작 후 `quiet = max(0.008, speechPeak*0.3)`, `floor < quiet`면 `quiet = max(quiet, floor*1.5)`; `level < quiet`인 블록이 연속 15개면 멈춤; 최대 10초. `finish`: `peak == 0` → mic_silent, `!started && peak < 0.005` → no_voice, 그 밖은 audio(시작 못 했어도 peak ≥ 0.005면 보냄).
- Produces (`use-voice-search.ts`): `useVoiceSearch(onText: (text: string) => void): { start(): void; state: 'idle'|'listening'|'recognizing'; error: TranslationKey | null }` — `microphoneAdapter.startCapture('song-finder', config.preferred_mic ?? null, { emit_audio: false })` + `subscribe`(설정 화면 `mic-test-field.tsx:145`와 같은 방식), 멈추면 `stopCapture('song-finder')`, `recognizeVoice` 결과 텍스트를 `onText`로. 에러: mic_silent → 「마이크 소리가 전혀 들어오지 않아요. 윈도우 설정 > 개인 정보 및 보안 > 마이크에서 '데스크톱 앱이 마이크에 액세스하도록 허용'을 켜 주세요.」, no_voice → 「목소리가 들리지 않았어요…」, `not_understood` → 「잘 못 알아들었어요…」, `network` → 「음성 인식 서버에 연결하지 못했어요…」(원본 문구 그대로).
- `single-search.tsx`: 「● 말로 찾기」 → 인식된 글자를 검색칸에 넣고 바로 검색(자동 받기 켜져 있으면 받기까지).

- [ ] **Step 1: 실패하는 테스트 작성** (`node:test` + `node:assert/strict`, `import { VoiceRecorder, resampleTo16k } from './voice-recorder.ts'`; 48kHz 가짜 신호 = 일정 진폭 사인파 블록):
  - `all zero samples → mic_silent`
  - `speech 1s then silence stops after ~1.5s of quiet`: 1초 0.1 진폭 후 무음 → push가 true를 돌려준 시점의 무음 길이가 1.5초(±0.1초), finish는 audio.
  - `speaking right away still starts`: 처음부터 0.1 진폭 → audio.
  - `quiet mic (rms 0.012 for 3s) is still sent`: audio.
  - `stops at 10 seconds`: 계속 소리 → 10초째 push가 true.
  - `resampleTo16k 48k→16k keeps length/3 and clamps`: 길이 4800 → 1600, 값 2.0 → 32767.
- [ ] **Step 2: 실패 확인** — Run: `node --test client/src/features/song-finder/lib/voice-recorder.test.ts` → FAIL(모듈 없음).
- [ ] **Step 3: 구현** — 위대로.
- [ ] **Step 4: 통과 확인** — Run: `node --test client/src/features/song-finder/lib/voice-recorder.test.ts` → 6 pass. Run: `pnpm --dir client typecheck && pnpm --dir client lint && pnpm --dir client build` → 에러 0.
- [ ] **Step 5: Commit** — `git commit -m "feat(song-finder): voice search"`

### Task 10: 마무리 검사, 변경 기록, push

**Files:**
- Modify: `CHANGELOG.md` (`korean-karaoke` 항목 아래 노래 찾기 한 단락), 필요하면 `.github/workflows/windows-build.yml`은 그대로

- [ ] **Step 1: 전체 검사** — Run: `python3 -I app-core/analyzer/tests/test_song_finder.py`, `cargo test -p app-core song_finder`, `cargo clippy --workspace --all-targets --all-features --locked -- -D warnings`(데스크톱 크레이트가 리눅스 GUI 라이브러리 없이 안 되면 `-p app-core -p app-api -p server`로 줄이고 그 사실을 기록), `node --test client/src/features/song-finder/lib/voice-recorder.test.ts`, `pnpm --dir client quality`(또는 위와 같은 이유로 `quality:web`), `pnpm --dir client build`. 모두 통과해야 다음 단계.
- [ ] **Step 2: CHANGELOG 작성 후 Commit** — `git commit -m "docs: changelog for song finder"`
- [ ] **Step 3: push** — Run: `git -c push.negotiate=true push -u origin korean-karaoke` → Windows build 워크플로가 시작되는지 `gh run list --repo fanda274-alt/nightingale --limit 1`로 확인하고, 끝나면 성공 여부와 새 릴리스(`windows-build-N`) 설치 파일 주소를 확인.
