# 곡 묶음 내보내기·가져오기 구현 계획

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 라이브러리에서 고른 곡을 원본 파일과 분석 결과째 `.ngepack` 파일 하나로 내보낸다. 다른 PC의 앱에서 그 파일을 가져오면 분석된 상태 그대로 들어온다.

**Architecture:**
- 도메인 로직은 `app-core/src/song_pack.rs` 한 모듈에 둔다. `app-api`는 명령 네 개와 진행 이벤트만 더한다.
- 클라이언트는 `bridge/song-pack.ts`를 쓴다. 라이브러리에 '곡 고르기' 모드와 가져오기 버튼을 붙인다.

**Tech Stack:**
- Rust: `zip` 4 (Stored, zip64), `blake3`, `serde`, `ts-rs`
- 클라이언트: React, react-query, zod, sonner 토스트, i18n 카탈로그 5개

**Spec:** `docs/superpowers/specs/2026-12-10-song-pack-transfer-design.md`

## Global Constraints

- 자동 테스트(Rust·TS)를 추가하지 않는다 (CLAUDE.md). 검증은 정적 검사와 스크래치 스크립트·Playwright로 한다.
- 매 작업 끝에 다음 검사를 돌린다.
  - `pnpm --dir client format`
  - `pnpm --dir client quality:web`
  - `pnpm --dir client format:rust:check`
  - `cargo clippy -p app-core -p app-api -p server --all-targets --all-features --locked -- -D warnings`
  - 클라이언트를 바꾼 작업은 `pnpm --dir client build`도 돌린다.
- 화면 문구는 `en.json` 포함 5개 카탈로그(en/de/fr/ko/zh-cn)에 넣고 `t`로 그린다. 백엔드 오류 원문은 자리값으로만 쓴다.
- 파일 형식:
  - 확장자는 `.ngepack`이다. 압축 없는 zip이고, 4GB 넘으면 zip64를 쓴다.
  - 항목 이름은 `manifest.json`과 `songs/<hash>/<kind>.<ext>`뿐이다.
  - `kind`는 `media`·`transcript`·`lyrics`·`instrumental`·`vocals`·`playable_video` 중 하나다.
- 묶음은 나누지 않는다 (사용자 결정).
- 가져오기는 기존 파일을 덮어쓰지 않는다. 노래 찾기 저장 폴더와 분석 저장소 밖에는 쓰지 않는다.
- 커밋 메시지는 `[skip ci]`로 끝나고, 정해진 두 줄 서명을 붙인다.

## Review Focus

1. **조작된 묶음:**
   - 바이트 하나가 바뀌었거나, manifest 이름에 `../`나 다른 kind가 있으면 아무 파일도 남지 않아야 한다.
   - 그 곡만 실패하고, 쓰던 파일은 지워져야 한다.
2. **폴더 라이브러리가 없는 새 PC:** 가져오면 `~/Music/노래방`이 만들어지고 등록되고, 곡이 거기 들어가야 한다.
3. **같은 묶음을 두 번 가져오기:** 두 번째는 전부 "이미 있음"이고, 파일이 하나도 더 생기지 않아야 한다.
4. **내보내기 사이에 파일이 지워지거나 바뀐 곡:** 그 곡만 이유와 함께 건너뛰고 나머지는 내보내야 한다.
5. **TJ 곡·뮤직비디오 곡 왕복:**
   - TJ 곡은 `Karaoke`(점수 없음, 바로 재생)로 돌아와야 한다.
   - 뮤직비디오 곡은 영상 배경, 반주·목소리, 키가 그대로 돌아와야 한다.

---

### Task 1: `.nge` 내보내기에 mp4 원본 영상 넣기

**Files:**
- Modify: `app-core/src/song_export.rs` (`nge_entries`)
- Modify: `app-core/src/playback.rs` (`is_mp4_compatible_source`를 `pub(crate)`로)

**Interfaces:**
- Produces: `pub(crate) fn is_mp4_compatible_source(path: &Path) -> bool`. Task 2가 재생용 영상을 고를 때 쓴다.

- [ ] **Step 1: RED 확인.** 스크래치 서버에서 TJ 곡(mp4)으로 `export_song_nge`를 부른다. `unzip -l`로 열면 `video.mp4`가 없어야 한다 (지금 상태).
- [ ] **Step 2: 고친다.** `nge_entries`의 `video.mp4` 순서는 이렇다.
  - `cache.playable_video_path(hash)`가 파일이면 그것을 쓴다.
  - 아니면 `song.is_video && is_mp4_compatible_source(&song.path)`일 때 `song.path`를 쓴다.
- [ ] **Step 3: GREEN.** 다시 내보낸다.
  - `video.mp4`가 들어 있어야 한다.
  - 그 `.nge`를 스크래치 음악 폴더에 두고 `trigger_scan`을 하면 행이 생기고 `is_video=1`이어야 한다.
- [ ] **Step 4:** 검사를 돌리고 커밋한다: `Include mp4 source videos in .nge exports [skip ci]`

### Task 2: 묶음 내보내기 (core + api)

**Files:**
- Create: `app-core/src/song_pack.rs`
- Modify: `app-core/src/lib.rs` (`mod song_pack;`, 공개 재수출)
- Modify: `app-core/src/library_db/queries.rs`, `library_db/mod.rs`
- Modify: `app-core/src/song_export.rs` (`resolve_stem_files`를 `pub(crate)`로)
- Modify: `app-api/src/lib.rs`
- Regenerate: `client/src/types/SongPack*.ts` (`cargo test -p app-core export_bindings`)

**Interfaces:**
- Consumes:
  - Task 1의 `is_mp4_compatible_source`
  - `song_export::resolve_stem_files(song, cache) -> Option<(PathBuf, PathBuf)>`
- Produces (모두 `#[derive(Serialize, Deserialize, TS)] #[serde(rename_all = "camelCase")] #[ts(export)]`):
  - `SongPackSkipReason` (`snake_case`): `Usdx | MissingFile | ChangedFile`
  - `SongPackSkip { title: String, artist: String, reason: SongPackSkipReason }`
  - `SongPackEstimate { songs: usize, bytes: u64, skipped: Vec<SongPackSkip> }`
  - `SongPackExportResult { path: String, songs: usize, bytes: u64, skipped: Vec<SongPackSkip> }`
  - `SongPackPhase` (`snake_case`): `Export | Import`
  - `SongPackProgress { phase: SongPackPhase, done: usize, total: usize, title: String }`
- Produces (함수):
  - `pub(crate) fn library_db::iter_file_hashes_matching(filters: &LibraryMenuFilters) -> Result<Vec<String>, NightingaleError>` (`ExtraFilter::None`)
  - `pub fn list_song_hashes(filters: &LibraryMenuFilters) -> Result<Vec<String>, NightingaleError>`
  - `pub fn estimate_song_pack(hashes: &[String]) -> Result<SongPackEstimate, NightingaleError>`
  - `pub fn export_song_pack(hashes: &[String], dest_dir: &Path, file_name: &str, progress: &dyn Fn(SongPackProgress)) -> Result<SongPackExportResult, NightingaleError>`
  - 오류 코드 문자열(클라이언트가 문구로 바꾼다): `"pack_busy"`, `"pack_file_too_large"`, `"pack_no_space"`, `"pack_empty"`
  - app-api 명령:
    - `list_song_hashes {filters}`
    - `estimate_song_pack {hashes}`
    - `export_song_pack {hashes, fileName, destDir?}`: `resolve_export_directory`를 쓰고, 진행 이벤트는 `"song-pack-progress"`이다.

- [ ] **Step 1: RED.** 스크래치 서버에 `curl -X POST /api/cmd/estimate_song_pack`을 보낸다. 기대: `unknown command estimate_song_pack` (404).
- [ ] **Step 2: 구현.** 정해진 값은 다음과 같다.
  - **곡 고르기:**
    - `hashes`는 순서를 지키며 중복을 뺀다. 없는 해시는 무시한다. 남은 곡이 0이면 `pack_empty`를 낸다.
    - `song.usdx.is_some()`이면 `Usdx`로 건너뛴다. `!song.path.is_file()`이면 `MissingFile`로 건너뛴다.
    - 내보내기에서만 `compute_file_hash(&song.path) != song.file_hash`면 `ChangedFile`로 건너뛴다. 추정은 파일 크기만 더한다.
  - **곡마다 넣는 항목:**
    - `media.<원본 확장자 소문자>`: 원본 파일이다.
    - `transcript.json`, `lyrics.json`: 있을 때만 넣는다.
    - `instrumental.<mp3|ogg>`, `vocals.<mp3|ogg>`: `resolve_stem_files` 결과다. `no_stems`면 넣지 않는다.
    - `playable_video.mp4`: `cache.playable_video_path(hash)`가 파일일 때만 넣는다.
  - **manifest:** `{ version: 1, songs: [{ fileHash, title, artist, mediaName, entries: [{ kind, name, length, blake3 }] }] }`
    - `blake3`는 `nge_format`과 같은 32자리 짧은 hex다.
  - **쓰기:** `dest_dir/<정리한 file_name>.ngepack`에 쓴다.
    - 이름이 있으면 ` (2)`, ` (3)`을 붙인다.
    - `.ngepack.part`로 쓰고 이름을 바꾼다. 실패하면 `.part`를 지운다.
    - 압축은 `CompressionMethod::Stored`이고, 항목 길이가 `u32::MAX` 이상이면 `large_file(true)`이다.
    - 곡을 하나 쓸 때마다 진행을 알린다.
  - **오류 바꾸기:** `ErrorKind::FileTooLarge`는 `pack_file_too_large`로, `ErrorKind::StorageFull`은 `pack_no_space`로 바꾼다.
  - **file_name 정리:** 경로 구분자, `<>:"/\|?*`, 제어문자는 `_`로 바꾼다. 앞뒤 공백·점을 없애고 80자로 자른다. 비면 `songs`를 쓴다.
  - **동시 실행:** `static PACK_BUSY: AtomicBool` 가드를 둔다. 이미 작업 중이면 `pack_busy`를 낸다. 가드는 드롭될 때 풀린다.
  - **app-api:** `spawn_blocking`으로 돌린다. 진행은 `events.emit("song-pack-progress", &p)`로 보낸다.
- [ ] **Step 3: GREEN** (`/tmp/.../scratchpad/pack/export.sh`)
  - **estimate:** TJ 곡과 미분석 MV 곡 해시를 넣으면 `songs=2`이고 `bytes`가 파일 크기 합과 같다.
  - **export:** 파일이 생긴다.
    - `unzip -l`로 보면 `manifest.json`과 `songs/<h>/media.mp4`, `songs/<h>/transcript.json`이 있다.
    - manifest의 blake3가 각 파일과 맞는다.
  - **변조 곡:** 행은 남기고 파일만 지운 곡을 넣으면 `MissingFile`로 건너뛰고, 나머지는 내보낸다.
  - **동시 실행:** export를 두 번 동시에 부르면 하나는 `pack_busy`다.
  - **바인딩:** `export_bindings` 결과에 SongPack 타입 파일이 새로 생긴다. 나머지 따옴표 변경은 되돌린다.
- [ ] **Step 4:** 검사를 돌리고 커밋한다: `Export picked songs as one .ngepack file [skip ci]`

### Task 3: 묶음 가져오기 (core + api)

**Files:**
- Modify: `app-core/src/song_pack.rs`
- Modify: `app-core/src/source/folder.rs` (`classify_media_file`, `MediaKind`을 `pub(crate)`로)
- Modify: `app-core/src/song_finder/library.rs`·`mod.rs`: 저장 폴더를 찾는 `pub(crate) fn import_folder() -> Result<(PathBuf, Option<String>), String>`을 낸다. 반환값은 (저장 폴더, 폴더 소스 id)다.
  - 노래 찾기 설정을 읽어 `ensure_folder`를 부른다.
  - 기본 폴더를 만들었으면 설정을 저장한다.
- Modify: `app-api/src/lib.rs`
- Regenerate: `SongPackImportResult.ts`, `SongPackFailure.ts`

**Interfaces:**
- Consumes:
  - Task 2의 manifest 타입, `SongPackProgress`, `PACK_BUSY`
  - `analyzer::resume_key_detection()`
- Produces:
  - `SongPackFailure { title: String, message: String }`
  - `SongPackImportResult { imported: Vec<String>, existing: Vec<String>, failed: Vec<SongPackFailure> }`
  - `pub fn import_song_pack(path: &Path, progress: &dyn Fn(SongPackProgress)) -> Result<SongPackImportResult, NightingaleError>`
  - 묶음 전체 오류 코드: `"pack_invalid"` (manifest 검증 실패), `"pack_busy"`
  - app-api: `import_song_pack {path}` (진행 이벤트는 같은 이름)

- [ ] **Step 1: RED.** `import_song_pack`을 부르면 `unknown command`가 나와야 한다.
- [ ] **Step 2: 구현.** 정해진 값은 다음과 같다.
  - **묶음 전체 검증** (하나라도 틀리면 `pack_invalid`, 아무것도 쓰지 않음)
    - 경로가 `.ngepack` 파일이어야 한다.
    - `manifest.json` ≤ 8 MiB, `version == 1`, 곡 수 1..=5000이어야 한다.
    - `fileHash`는 32자리 hex이고 중복이 없어야 한다.
    - 곡마다 항목은 ≤ 6개이고 kind가 겹치지 않으며, `media`가 정확히 1개여야 한다.
    - 확장자 허용 목록:
      - media: `AUDIO_EXTENSIONS ∪ VIDEO_EXTENSIONS ∪ {nge}`
      - instrumental·vocals: `mp3|ogg`
      - transcript·lyrics: `json`
      - playable_video: `mp4`
    - `name == format!("songs/{hash}/{kind}.{ext}")`이어야 하고, zip 안 항목이 있고 크기가 `length`와 같아야 한다.
  - **곡마다** (실패하면 `failed`에 넣고 다음 곡으로)
    - `load_song_by_hash`가 있으면 `existing`에 넣는다.
    - 분석 파일은 `CacheDir` 경로로 쓴다.
      - instrumental·vocals는 `.mp3`면 `instrumental_path`·`vocals_path`에, `.ogg`면 `legacy_*`에 쓴다.
      - transcript는 `transcript_path`, lyrics는 `lyrics_path`, playable_video는 `playable_video_path`에 쓴다.
      - 최종 파일이 이미 있으면 건너뛴다.
      - 그 외에는 `<최종>.part`에 복사하면서 blake3를 확인하고 이름을 바꾼다.
    - 미디어는 저장 폴더에 쓴다.
      - `mediaName`의 파일 이름만 쓴다. 금지 문자는 `_`로 바꾸고 120자로 자른다.
      - 확장자가 media 항목과 다르면 그 확장자로 맞춘다. 비면 `title`을 쓴다.
      - 이름이 있으면 ` (2)`를 붙인다.
      - `.part`에 복사하면서 blake3를 확인한다. 이 값은 `fileHash`와 같아야 한다.
    - 라이브러리에 넣는다.
      - `classify_media_file`로 `build_song(path, cache, kind == Video)` 또는 `build_nge_song`을 부른다.
      - `source_id`를 폴더 소스 id로 하고 `insert_song`한다.
    - 실패하면 이번에 새로 만든 파일만 지운다.
    - 곡마다 진행을 알린다.
  - 끝나고 `imported`가 비어 있지 않으면 `resume_key_detection()`을 부른다.
- [ ] **Step 3: GREEN** (`pack/import.sh`)
  - **새 PC:** 빈 데이터 폴더·빈 HOME으로 띄운 두 번째 서버에서 Task 2 묶음을 가져온다.
    - `imported=2`이고 `~/Music/노래방`이 생긴다.
    - DB 행: TJ 곡은 `transcript_source=karaoke`, `is_analyzed=1`이다.
    - 분석 저장소에 대본이 있다.
  - **두 번 가져오기:** 다시 가져오면 `existing=2`이고 폴더 파일 수가 그대로다.
  - **조작된 묶음:**
    - media 1바이트를 바꾼 묶음은 그 곡만 `failed`이고, 남은 `.part`와 새 파일이 없다.
    - manifest 이름을 `songs/<h>/../x`로 바꾼 묶음은 `pack_invalid`이고 아무것도 쓰지 않는다.
- [ ] **Step 4:** 검사를 돌리고 커밋한다: `Import .ngepack files into the library [skip ci]`

### Task 4: 클라이언트 — 곡 고르기와 내보내기

**Files:**
- Create: `client/src/bridge/song-pack.ts`
- Create: `client/src/features/library/hooks/use-song-picks.ts`
- Create: `client/src/features/library/components/song-pack/pick-bar.tsx`
- Modify: `library.tsx`, `library-toolbar.tsx`, `song-list/types.ts`, `song-list/views/song-table-row.tsx`, `song-list/views/song-grid-card.tsx` (또는 열 정의)
- Modify: i18n 5개

**Interfaces:**
- Consumes: Task 2 명령·타입
- Produces (bridge):
  - `listSongHashes(filters: LibraryMenuFilters): Promise<string[]>`
  - `estimateSongPack(hashes: readonly string[]): Promise<SongPackEstimate>`
  - `exportSongPack(hashes: readonly string[], fileName: string): Promise<SongPackExportResult | undefined>`
    - 데스크톱: `selectFolderPath()`로 폴더를 고른다. 취소하면 `undefined`다.
    - 웹: 결과 `path`를 내려받게 한다 (`.nge`와 같은 방식).
  - `onSongPackProgress(cb: (p: SongPackProgress) => void): Promise<UnlistenFn>`
  - 응답은 zod로 검증하고 `satisfies z.ZodType<...>`를 붙인다.
- Produces (hook): `useSongPicks()`
  - `active`, `picked: ReadonlySet<string>`, `start()`, `stop()`, `toggle(hash)`, `pickAllMatching(): Promise<void>`, `clear()`
- 문구 키 (`library.songPack.*`):
  - `pickSongs` "곡 선택", `pickAll` "모두 선택", `clearPicks` "선택 해제", `export` "내보내기", `close` "닫기"
  - `summary` "{{count}}곡 · 약 {{size}}" (tp 복수형), `skipped` "{{count}}곡은 내보낼 수 없어요" (tp)
  - `over4gb` "4GB가 넘어요. USB는 exFAT로 포맷돼 있어야 해요"
  - `fileName` "노래묶음_{{date}}_{{count}}곡"
  - `exporting` "내보내는 중 {{done}}/{{total}} · {{title}}"
  - `exported` "{{count}}곡을 내보냈어요"
  - `exportFailed` "내보내지 못했어요: {{error}}"
  - `fileTooLarge` "이 USB는 4GB가 넘는 파일을 담을 수 없어요 (FAT32). exFAT로 포맷하거나 곡을 줄여 주세요"
  - `noSpace` "저장 공간이 부족해요"
  - `busy` "다른 내보내기·가져오기가 진행 중이에요"
  - 건너뛴 이유: `reason.usdx` "UltraStar 곡", `reason.missingFile` "파일이 없어요", `reason.changedFile` "파일이 바뀌었어요"

- [ ] **Step 1: RED.** `pack/ui-export.cjs`(Playwright, ko, 1280·390)로 라이브러리 도구 모음에서 「곡 선택」 버튼을 찾는다. 0개여야 한다.
- [ ] **Step 2: 구현.**
  - **도구 모음:** 「곡 선택」 버튼은 고르기 모드를 켜고 끈다.
  - **고르기 모드의 줄 동작:**
    - 줄을 클릭하거나 Enter·Space·게임패드 A를 누르면 `toggle`한다 (상세 열기 대신). 기존 `onSelect` 자리를 바꾸면 된다.
    - 줄 앞에 shadcn `Checkbox`가 보이고 `aria-checked`가 있다.
  - **선택 막대:** 목록 아래 고정이다.
    - 곡 수와 `estimateSongPack` 결과(react-query, `picked` 키)를 보인다.
    - 4GB(4 294 967 295 바이트) 초과면 `over4gb` 문구를 보인다.
    - 버튼: 모두 선택, 선택 해제, 내보내기, 닫기. 고른 곡이 0이면 내보내기는 비활성이다.
  - **내보내기:**
    - 진행 중에는 `toast.loading(..., { id })`를 갱신한다.
    - 끝나면 성공 토스트를 띄운다. 파일 경로를 description으로 넣고, 건너뛴 곡이 있으면 이유를 함께 보인다.
    - 오류 코드는 문구로 바꾼다.
    - 성공하면 고르기 모드를 끈다.
- [ ] **Step 3: GREEN** (`pack/ui-export.cjs`)
  - 「곡 선택」 → 두 곡 클릭 → 막대에 "2곡 · 약 …"이 보인다.
  - 모두 선택 → 곡 수가 목록 수와 같다.
  - 내보내기(웹 모드)를 누르면 서버 `exports` 폴더에 `.ngepack`이 생긴다.
  - 390 폭에서도 막대가 넘치지 않는다. 스크린샷으로 확인한다.
- [ ] **Step 4:** 검사와 빌드를 돌리고 커밋한다: `Pick songs in the library and export them as one file [skip ci]`

### Task 5: 클라이언트 — 가져오기

**Files:**
- Modify: `client/src/bridge/song-pack.ts`, `library-toolbar.tsx` (또는 `library.tsx`), i18n 5개

**Interfaces:**
- Consumes: Task 3 명령·타입, Task 4 bridge
- Produces:
  - `pickSongPack(): Promise<string | undefined>`
    - 데스크톱: `open({ multiple: false, filters: [{ name, extensions: ['ngepack'] }] })`
    - 웹: `window.prompt(t('library.songPack.serverPathPrompt'))`
  - `importSongPack(path: string): Promise<SongPackImportResult>`
- 문구 키:
  - `import` "가져오기", `filterName` "노래 묶음"
  - `serverPathPrompt` "서버에서 보이는 .ngepack 파일 경로를 입력하세요"
  - `importing` "가져오는 중 {{done}}/{{total}} · {{title}}"
  - `imported` "{{count}}곡을 가져왔어요" (tp), `existing` "{{count}}곡은 이미 있어요" (tp), `failed` "{{count}}곡은 가져오지 못했어요" (tp)
  - `invalid` "노래 묶음 파일이 아니거나 손상됐어요", `importFailed` "가져오지 못했어요: {{error}}"

- [ ] **Step 1: RED.** `pack/ui-import.cjs`로 「가져오기」 버튼을 찾는다. 0개여야 한다.
- [ ] **Step 2: 구현.**
  - 도구 모음에 「가져오기」를 둔다. 누르면 `pickSongPack` → `importSongPack` 순서로 진행한다.
  - 진행 토스트와 결과 토스트를 띄운다. 결과에 실패한 곡 이름과 이유를 넣는다.
  - 끝나면 `SONGS`, `MENU`, `SONGS_META` 쿼리를 무효화한다.
- [ ] **Step 3: GREEN.** 빈 두 번째 서버(웹 모드)에서 가져오기를 누르고 묶음 경로를 입력한다.
  - 결과 토스트가 "2곡을 가져왔어요"다.
  - 라이브러리에 두 곡이 보이고, TJ 곡에 「노래방 영상」 배지가 있다.
  - TJ 곡을 재생하면 `/playback`으로 가고 영상이 재생된다.
- [ ] **Step 4:** 검사와 빌드를 돌리고 커밋한다: `Import song packs from the library [skip ci]`

### Task 6: 마무리

- [ ] **Step 1:** CHANGELOG `[Unreleased]` Features에 항목을 하나 추가한다. 곡을 골라 한 파일로 내보내고 다른 PC에서 분석된 그대로 가져온다는 내용이다. Fixes에는 ".nge 내보내기에 mp4 영상이 빠지던 문제" 항목을 넣는다.
- [ ] **Step 2:** 전체 검사, `cargo test -p app-core export_bindings`(SongPack 타입 말고는 변화 없음), `pnpm --dir client rules:check`, `pnpm --dir client build`를 돌린다.
- [ ] **Step 3:** 커밋하고 `git push -u origin korean-karaoke`를 한다 (`[skip ci]`).
