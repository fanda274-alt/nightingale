# 가벼운 분석 기본값 + TJ노래방 영상 받기 — 작업 계획

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 그래픽카드 없는 PC는 처음부터 가벼운 분석 설정을 쓰고, 노래 찾기에서 TJ노래방 영상을 받아 분석·채점 없이 바로 부를 수 있게 한다.

**Architecture:** 가벼운 기본값은 `app_core::startup()`에서 한 번 설정 파일에 채운다. TJ 곡은 새 대본 종류 `karaoke`로 구분한다. 재생은 기존 '스템 없이 원곡 재생' 길을 재사용한다. 노래 찾기에 받는 방식 `karaoke`를 추가한다. 화면은 `transcript_source === 'Karaoke'`로 점수와 분석 작업을 끈다.

**Tech Stack:** Rust (app-core, app-api), Python 3.10+ yt-dlp (`song_finder.py`), React + zod + react-query, ts-rs.

**Spec:** `docs/superpowers/specs/2026-12-10-light-analysis-and-tj-karaoke-design.md`

## Global Constraints

- **자동 테스트 금지 (CLAUDE.md).** TDD의 "실패하는 테스트" 대신 다음으로 확인한다. 저장소에 테스트를 남기지 않는다.
  - 정적 검사
  - 스크래치 폴더의 임시 스크립트로 확인하는 손 검증
  - Playwright 화면 확인
- 검증 명령 (이 컨테이너 기준):
  - `pnpm --dir client format`
  - `pnpm --dir client quality:web`
  - `pnpm --dir client format:rust:check`
  - `pnpm --dir client rules:check`
  - `cargo clippy -p app-core -p app-api -p server --all-targets --all-features --locked -- -D warnings`
  - `pnpm --dir client build`
- ts-rs 타입 다시 만들기: `cargo test -p app-core export_bindings`
- 모든 화면 문구는 `en.json`에 키를 두고, ko/de/fr/zh-cn 카탈로그에도 같은 키를 넣는다.
- 커밋 메시지 끝에 `[skip ci]`를 붙이고, 첨부 줄 두 개를 단다 (세션의 지시).
- 설치 파일 빌드(workflow dispatch)는 사용자가 요청할 때만 한다.
- 값 고정:
  - 가벼운 설정: `whisper_model = "large-v3-turbo"`, `beam_size = 2`, `batch_size = 1`, `separator = "demucs"`
  - TJ 채널: `https://www.youtube.com/@TJ%EB%85%B8%EB%9E%98%EB%B0%A9TJKaraoke`
  - TJ 영상: 최대 720p, 앨범 태그 `TJ노래방`
  - 대본 종류: 문자열 `"karaoke"` / enum `TranscriptSource::Karaoke`
  - 받는 방식: `DownloadMode::Karaoke` / `"karaoke"`

## Review Focus

1. **사용자가 바꾼 분석 설정:** 네 값 중 하나라도 `Some`이면 그대로 둔다.
2. **'모두 다시 분석'·'다시 맞추기' 일괄 작업:** TJ 곡은 대상에서 빠져야 한다.
3. **TJ 곡 다시 스캔:** 대본의 `"source": "karaoke"`가 `TranscriptSource::Karaoke`로 복원되고 재생 가능해야 한다.
4. **대기열 재생 중 TJ 곡 끝:** 점수 저장 없이 다음 곡으로 넘어갈 수 있어야 한다. 대기열이 아니면 결과 창 없이 나간다.
5. **이미 있는 곡 판정:**
   - 원곡이 라이브러리에 있어도 TJ 검색 결과는 "이미 있음"이 아니어야 한다.
   - TJ 곡이 있어도 원곡 검색 결과는 "이미 있음"이 아니어야 한다.

---

### Task 1: 가벼운 분석 기본값

**Files:**
- Modify: `app-core/src/vendor.rs` (`detect_gpu` 근처)
- Modify: `app-core/src/config.rs` (`AppConfig` impl)
- Modify: `app-core/src/lib.rs:191-220` (`startup`)

**Interfaces:**
- Produces:
  - `vendor::has_gpu_acceleration() -> bool` (pub(crate))
    - macOS: x86_64가 아니면 true
    - 그 밖: `nvidia_smi_path().is_some()`
  - `AppConfig::fill_light_analysis_defaults(&mut self) -> bool`
    - 네 필드가 모두 `None`일 때만 채우고 true를 돌려준다.

- [ ] **Step 1:** 위 두 함수를 만든다.
  - `startup()`의 `let config = AppConfig::load();`를 `let mut config`로 바꾼다.
  - 네 필드가 모두 `None`이고 `!vendor::has_gpu_acceleration()`이면 `fill_light_analysis_defaults()` 후 `config.save()`를 부르고 `info!` 로그를 남긴다.
  - 네 필드 확인은 `has_gpu_acceleration()`보다 먼저 한다 (GPU PC에서 매번 nvidia-smi를 실행하지 않게).
- [ ] **Step 2:** `cargo clippy …`를 실행한다. Expected: 경고 0.
- [ ] **Step 3: 손 검증.** 스크래치 데이터 폴더(`NIGHTINGALE_DATA` 등 기존 테스트 방법)로 server를 띄우고 config.json을 확인한다. nvidia-smi가 없는 이 컨테이너에서 확인할 것:
  - 빈 config → 네 값이 채워진다.
  - `beam_size: 8`만 있는 config → 그대로다.
- [ ] **Step 4:** 커밋한다: `Use light analysis settings on PCs without a GPU [skip ci]`

### Task 2: 대본 종류 `Karaoke`와 TJ 곡 준비

**Files:**
- Modify: `app-core/src/song.rs` (`TranscriptSource`에 `Karaoke`, `read_transcript_meta`에 `Some("karaoke")`)
- Modify: `app-core/src/library_db/songs.rs` (`transcript_source_to_db` → `"karaoke"`)
- Modify: `app-core/src/library_db/queries.rs:250,255` (`Realignable`, `FullReanalyzable`에서 `"karaoke"` 제외)
- Modify: `app-core/src/analyzer.rs:1106` (`prepare_lrc_no_stems(file_hash)` → `prepare_no_stems(file_hash, source: TranscriptSource)`)
- Modify: `app-core/src/lyrics.rs` (호출부 수정, 새 함수)
- Regenerate: `client/src/types/TranscriptSource.ts`
- Modify: `client/src/bridge/schemas.ts:243` (zod enum에 `'Karaoke'`)

**Interfaces:**
- Produces:
  - `lyrics::provide_karaoke_video(file_hash: &str) -> Result<(), String>` (pub(crate))
    - 대본 `{"language": null, "source": "karaoke", "key": null, "tempo": 1.0, "no_stems": true, "segments": []}`를 쓴다.
    - 그다음 `prepare_no_stems(file_hash, TranscriptSource::Karaoke)`를 부른다.
  - 쓰는 함수는 기존 `write_transcript_json`이다.

- [ ] **Step 1:** 위 변경을 한다.
  - `prepare_no_stems`는 기존 본문 그대로이고, `TranscriptSource::Lrc` 대신 인자 `source`를 쓴다.
  - 컴파일러가 알려 주는 다른 match도 모두 채운다.
- [ ] **Step 2:** `cargo test -p app-core export_bindings`와 `cargo clippy …`를 실행한다. Expected: `TranscriptSource.ts`에 `"Karaoke"`, 경고 0.
- [ ] **Step 3:** 커밋한다: `Add a karaoke-video transcript type [skip ci]`

### Task 3: `song_finder.py` TJ 모드

**Files:**
- Modify: `app-core/analyzer/song_finder.py`

**Interfaces:**
- Produces:
  - CLI: `search --mode karaoke`, `download --mode karaoke`
  - `karaoke_meta(title: str) -> tuple[str, str]` → (가수, 곡명)
  - `search_karaoke(query, tools, log) -> list[Candidate]`
  - `download_song(url, mode: str, …)`: `video_mode: bool` 인자를 `mode`로 바꾼다.

- [ ] **Step 1: 검색**
  - `TJ_CHANNEL_SEARCH = "https://www.youtube.com/@TJ%EB%85%B8%EB%9E%98%EB%B0%A9TJKaraoke/search?query="`
  - `extract_flat="in_playlist"`, `playlistend=SEARCH_COUNT`로 `urllib.parse.quote(query)`를 붙여 가져온다.
  - 예외가 나거나 결과가 0개면 `ytsearch{N}:TJ노래방 {query}`로 다시 찾는다. 제목에 `tj노래방`이 있거나(NFKC 소문자) 채널에 `tj`가 있는 항목만 남긴다.
  - 채널 이름이 비면 `"TJ노래방"`으로 채운다.
- [ ] **Step 2: 순위**
  - `score = max(0, 12 - 2*rank) + 15 * 검색어 토큰 일치 비율`
  - 60초 미만이면 −40과 `too_short`, 생방송이면 −100과 `live_stream`.
  - 다른 감점이나 메모는 없다.
  - `artist, song_title = karaoke_meta(title)`
- [ ] **Step 3: `karaoke_meta`**
  - 대괄호 묶음 중 `tj` 또는 `노래방`을 담은 것을 지운다.
  - 끝의 `/ TJ Karaoke`(대소문자 무시)를 지운다.
  - ` - `로 한 번 나눠 앞을 곡명, 뒤를 가수로 본다. 나뉘지 않으면 `("", 전체)`.
- [ ] **Step 4: 받기**
  - 형식: `"bv*[height<=720]+ba/b[height<=720]/b"`, `format_sort ["vcodec:h264","res:720","acodec:aac"]`, `merge_output_format: "mp4"`
  - 메타: `karaoke_meta(info["title"])`, 앨범 `"TJ노래방"`
  - 파일 이름은 곡명이다.
  - `cmd_download`의 `done` 이벤트도 같은 메타를 쓴다.
  - `part_share`는 `mode != "audio"`면 영상 규칙을 쓴다.
  - argparse choices에 `"karaoke"`를 넣는다.
- [ ] **Step 5: 손 검증.** 스크래치 스크립트(`python -I`)로 함수를 불러 확인한다.
  - `karaoke_meta("[TJ노래방] 좋은날 - 아이유 / TJ Karaoke") == ("아이유", "좋은날")`
  - `karaoke_meta("[TJ노래방 / 멜로디제거] 감기 - 이기찬 / TJ Karaoke") == ("이기찬", "감기")`
  - 가짜 entries로 `rank_karaoke`의 순위와 감점
  - `build_parser().parse_args(["search","--query","x","--mode","karaoke"])`가 통과한다.
- [ ] **Step 6:** 커밋한다: `Search and download TJ karaoke videos in song_finder.py [skip ci]`

### Task 4: 노래 찾기 백엔드 `DownloadMode::Karaoke`

**Files:**
- Modify: `app-core/src/song_finder/types.rs` (`Karaoke` 변형; `download_mode`: `Karaoke` → `Karaoke`)
- Modify: `app-core/src/song_finder/runner.rs` (`mode_arg` → `"karaoke"`; `search_for_mode`: Karaoke는 Audio처럼 그대로 돌려줌)
- Modify: `app-core/src/song_finder/library.rs` (`LibraryOps`)
- Modify: `app-core/src/song_finder/worker.rs`, `app-core/src/song_finder/mod.rs:174`
- Regenerate: `client/src/types/DownloadMode.ts`

**Interfaces:**
- Consumes: `lyrics::provide_karaoke_video` (Task 2)
- Produces:
  - `LibraryOps::keys(&self, karaoke: bool) -> LibraryKeys`
    - `transcript_source == Some(Karaoke)`가 `karaoke`와 같은 곡만 담는다.
  - `LibraryOps::add(&self, path: &Path, mode: DownloadMode) -> Result<String, String>`
    - Karaoke: `build_song(…, is_video = true)`, `insert_song`, `provide_karaoke_video(hash)`. 분석 대기줄에는 넣지 않는다.
    - Video: 기존대로 `is_video = true` + `enqueue_one`.
    - Audio: 기존대로 `is_video = false` + `enqueue_one`.

- [ ] **Step 1:** 위 변경을 하고 호출부를 맞춘다.
  - `run_job`과 `song_finder_search`는 `keys(mode == DownloadMode::Karaoke)`를 쓴다.
  - `audio_fallback`은 `keys(false)`를 쓴다.
  - `lib.add(&file.path, download_mode)`
- [ ] **Step 2:** `cargo test -p app-core export_bindings`, `cargo clippy …`를 실행한다. Expected: `DownloadMode.ts`에 `"karaoke"`, 경고 0.
- [ ] **Step 3: 손 검증 (가짜 venv).** 이전 리뷰 때 쓴 스크래치 fake-venv 방식을 쓴다. 가짜 `song_finder.py`가 karaoke 검색 결과와 mp4 경로를 돌려주게 한다. server 명령으로 다음을 확인한다.
  - `song_finder_add_batch("좋은 날", "karaoke")` → 작업이 `done`이 된다.
  - 곡 행이 `is_analyzed = true`, `transcript_source = "karaoke"`, `no_stems = true`다.
  - `analysis_queue`에 행이 없다.
  - 원곡(audio 곡)이 있어도 TJ 후보의 `alreadyHave`가 false다.
- [ ] **Step 4:** 커밋한다: `Add the TJ karaoke download mode to Find Songs [skip ci]`

### Task 5: 노래 찾기 화면

**Files:**
- Modify: `client/src/bridge/song-finder.ts:18` (zod enum에 `'karaoke'`)
- Modify: `client/src/features/song-finder/components/download-mode-picker.tsx` (세 번째 옵션 `songFinder.mode.karaoke`)
- Modify: `client/src/features/song-finder/components/job-row.tsx`
- Modify: `client/src/i18n/translations/{en,ko,de,fr,zh-cn}.json`

**Interfaces:**
- Consumes: `useAddSongBatch()` (`{ text, mode }`)
- Produces (새 i18n 키):
  - `songFinder.mode.karaoke`: ko "TJ노래방", en "TJ Karaoke"
  - `songFinder.actions.getKaraokeVersion`: ko "TJ 버전 받기", en "Get TJ version"

- [ ] **Step 1:** 피커에 옵션을 추가한다.
  - `job.analysis.state === 'failed' && job.mode !== 'karaoke'`인 줄의 `JobActions`에 outline 버튼을 둔다.
  - 버튼은 `addBatch({ text: job.query, mode: 'karaoke' })`를 부르고, 대기 중에는 비활성이다.
- [ ] **Step 2:** `pnpm --dir client format && pnpm --dir client quality:web`를 실행한다. Expected: 통과.
- [ ] **Step 3: Playwright 확인.**
  - 세 버튼 피커와 분석 실패 줄의 「TJ 버전 받기」를 1280px와 390px에서 본다.
  - 버튼을 누르면 karaoke 작업이 생기는지 확인한다.
- [ ] **Step 4:** 커밋한다: `Offer TJ karaoke videos in Find Songs [skip ci]`

### Task 6: 라이브러리에서 TJ 곡 다루기

**Files:**
- Modify: `client/src/features/library/components/song/song-status.ts` (`'Karaoke'` → `library.songStatus.karaokeVideo`)
- Modify: `client/src/features/library/components/library-toolbar.tsx` (필터에 `value="karaoke"`, 같은 키)
- Modify: `client/src/features/library/components/song-details/song-actions.ts` (`supportsProvideLyrics`에서 Karaoke 제외)
- Modify: `client/src/features/library/components/song-details/song-details-sidebar.tsx`
  - `deriveAnalysisCaps`: Karaoke는 `supportsAnalysisActions = false`
  - 89행 keyPending: `Lrc`이거나 `Karaoke`
- Modify: i18n 5개 (`library.songStatus.karaokeVideo`: ko "노래방 영상", en "Karaoke video")

- [ ] **Step 1:** 위 변경을 한다.
- [ ] **Step 2:** format + quality:web를 실행한다. Expected: 통과.
- [ ] **Step 3: Playwright 확인.** Task 4에서 만든 TJ 곡으로 다음을 본다.
  - 상태 배지가 「노래방 영상」이다.
  - 필터로 그 곡만 나온다.
  - 곡 상세에 다시 분석·가사 작업이 없다.
- [ ] **Step 4:** 커밋한다: `Keep karaoke videos out of analysis actions in the library [skip ci]`

### Task 7: 재생에서 점수 끄기

**Files:**
- Create: `client/src/features/playback/lib/song-scoring.ts` — `export const songHasScoring = (song: Song): boolean => song.transcript_source !== 'Karaoke';`
- Modify: `client/src/features/playback/providers/index.tsx` (`PlaybackMicProvider`에 `scoring={songHasScoring(song)}`)
- Modify: `client/src/features/playback/providers/playback-mic-context.tsx`
  - `PitchScoringSource.isReady`를 `isReady && scoring`으로 한다.
  - mic 상태에 `scoring: boolean`을 노출한다.
- Modify: `client/src/features/playback/components/playback-hud.tsx`
  - `!scoring`이면 `SoloScore`/`MultiplayerScores`와 그 구분선을 숨긴다.
  - `Disclaimer`는 `source === 'karaoke'`면 `null`이다.
- Modify: `client/src/features/playback/playback-inner.tsx:243` (`mic.scoring`일 때만 `PitchGraph`)
- Modify: `client/src/features/playback/hooks/use-playback-result.ts`
  - `!scoring`이면 `addScore`를 하지 않는다.
  - `shouldShowResult = queuePlayback`, 결과 점수는 저장하지 않는다.
- Modify: `client/src/features/playback/components/dialogs/result.tsx`
  - `scored: boolean` prop을 추가한다.
  - false면 Solo/Multiplayer 결과 대신 `playback.dialogs.result.notScored`를 보인다.
- Modify: i18n 5개 (`playback.dialogs.result.notScored`: ko "이 곡은 점수를 매기지 않아요", en "This song isn't scored")

- [ ] **Step 1:** 위 변경을 한다.
  - `ResultDialog` 호출부(`playback-inner.tsx`)에 `scored={mic.scoring}`를 넘긴다.
- [ ] **Step 2:** format + quality:web + build를 실행한다. Expected: 통과.
- [ ] **Step 3: Playwright 확인.** 웹 서버로 TJ 곡(무음 mp4 또는 짧은 영상)을 재생해 다음을 본다.
  - 점수와 음정 그래프가 없다.
  - 안내 문구가 없다.
  - 영상 배경이 나온다.
  - 끝나면 바로 라이브러리로 돌아간다.
  - 일반 곡은 이전처럼 점수가 보인다.
- [ ] **Step 4:** 커밋한다: `Play karaoke videos without scoring [skip ci]`

### Task 8: 마무리

- [ ] **Step 1:** CHANGELOG `[Unreleased]`를 정리한다.
  - 기존 "Added Find Songs…" 항목에 TJ노래방 영상 받기를 덧붙인다.
  - Changed에 "그래픽카드 없는 PC는 처음부터 가벼운 분석 설정 사용" 항목을 추가한다.
- [ ] **Step 2:** 전체 검증 명령(Global Constraints)과 `cargo test -p app-core export_bindings`를 실행한다. 바인딩에 변화가 없어야 한다.
- [ ] **Step 3:** 커밋하고 `git push -u origin korean-karaoke`를 한다 (`[skip ci]`).
