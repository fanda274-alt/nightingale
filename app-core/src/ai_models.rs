//! The AI models of the analyzer, and getting a newer one from inside the app.
//!
//! The versions offered come from `ai-models.json`: built into the program, and
//! read again from the repository when there is internet, so a new model needs
//! no new installer. A model is added there only after it was tried on songs.

use std::{
    collections::BTreeMap,
    path::{Path, PathBuf},
    sync::{
        Arc, LazyLock, Mutex, MutexGuard, PoisonError,
        atomic::{AtomicBool, Ordering},
    },
    time::{Duration, Instant},
};

use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use tracing::{info, warn};
use ts_rs::TS;

use crate::cache::models_dir;
use crate::config::{AppConfig, write_atomic};
use crate::vendor::{
    DOWNLOAD_STOPPED, DRIVE_FULL, download_until_stopped, file_len, free_bytes,
    has_gpu_acceleration, partial_path, python_path, total_memory_gib,
};

const BUILT_IN_LIST: &str = include_str!("../ai-models.json");
const LIST_URL: &str = "https://raw.githubusercontent.com/fanda274-alt/nightingale/\
                        korean-karaoke/app-core/ai-models.json";
/// Raised when a model needs an analyzer that older programs do not have.
const KNOWN_FORMAT: u32 = 1;
/// Left free on the drive after a download.
const SPARE_BYTES: u64 = 500 * 1024 * 1024;

/// The analyzer's `LOW_TOTAL_GB`: below it a PC without a GPU leaves out Qwen.
const LOW_MEMORY_GIB: f64 = 15.0;

fn low_memory() -> bool {
    static LOW: LazyLock<bool> = LazyLock::new(|| {
        !has_gpu_acceleration() && total_memory_gib().is_none_or(|gib| gib < LOW_MEMORY_GIB)
    });
    *LOW
}

/// What a model is for. Its name is the folder the model is kept in and the
/// key the analyzer looks it up by.
#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Serialize, Deserialize, TS)]
#[serde(rename_all = "snake_case")]
#[ts(export)]
pub enum AiRole {
    KaraokeSeparator,
    QwenAligner,
    KoreanAligner,
    WhisperLarge,
    WhisperTurbo,
}

impl AiRole {
    const ALL: [Self; 5] = [
        Self::KaraokeSeparator,
        Self::QwenAligner,
        Self::KoreanAligner,
        Self::WhisperLarge,
        Self::WhisperTurbo,
    ];

    fn key(self) -> &'static str {
        match self {
            Self::KaraokeSeparator => "karaoke_separator",
            Self::QwenAligner => "qwen_aligner",
            Self::KoreanAligner => "korean_aligner",
            Self::WhisperLarge => "whisper_large",
            Self::WhisperTurbo => "whisper_turbo",
        }
    }

    /// The model the program comes with, and when it was published.
    fn built_in(self) -> (&'static str, &'static str) {
        match self {
            Self::KaraokeSeparator => ("Mel-Band RoFormer Karaoke", "2024-10"),
            Self::QwenAligner => ("Qwen3 ForcedAligner 0.6B", "2026-06"),
            Self::KoreanAligner => ("wav2vec2 XLSR Korean", "2022-03"),
            Self::WhisperLarge => ("Whisper large-v3", "2023-11"),
            Self::WhisperTurbo => ("Whisper large-v3-turbo", "2024-10"),
        }
    }

    /// Whether songs are analyzed with it under these settings.
    fn used(self, config: &AppConfig, low_memory: bool) -> bool {
        let whisper = config.asr_engine() == "whisper";
        match self {
            Self::KaraokeSeparator => config.separator() == "karaoke",
            // Without the memory for it the analyzer aligns with wav2vec2.
            Self::QwenAligner => config.align_backend() == "qwen" && !low_memory,
            Self::KoreanAligner => true,
            Self::WhisperLarge => whisper && config.whisper_model() == "large-v3",
            Self::WhisperTurbo => whisper && config.whisper_model() == "large-v3-turbo",
        }
    }
}

#[derive(Debug, Clone, Serialize, TS)]
#[serde(rename_all = "camelCase")]
#[ts(export)]
pub struct AiModelsStatus {
    /// The last look for newer versions got no answer.
    pub offline: bool,
    pub models: Vec<AiModel>,
}

#[derive(Debug, Clone, PartialEq, Serialize, TS)]
#[serde(rename_all = "camelCase")]
#[ts(export)]
pub struct AiModel {
    pub role: AiRole,
    /// The version songs are analyzed with now.
    pub name: String,
    pub released: String,
    /// False when this PC's settings do not use this model.
    pub used: bool,
    pub update: Option<AiModelOffer>,
    /// The version "go back" returns to, `None` before the first update.
    pub previous: Option<String>,
    pub progress: Option<AiModelProgress>,
    pub error: Option<AiModelError>,
}

#[derive(Debug, Clone, PartialEq, Serialize, TS)]
#[serde(rename_all = "camelCase")]
#[ts(export)]
pub struct AiModelOffer {
    pub name: String,
    pub released: String,
    /// What is still to be downloaded.
    #[ts(type = "number")]
    pub bytes: u64,
}

#[derive(Debug, Clone, PartialEq, Serialize, TS)]
#[serde(rename_all = "camelCase")]
#[ts(export)]
pub struct AiModelProgress {
    #[ts(type = "number")]
    pub done: u64,
    #[ts(type = "number")]
    pub total: u64,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, TS)]
#[serde(rename_all = "snake_case")]
#[ts(export)]
pub enum AiModelError {
    NoSpace,
    Failed,
}

#[derive(Debug, Clone, Deserialize)]
struct ModelFile {
    path: String,
    url: String,
    size: u64,
    sha256: String,
}

/// One entry of the list.
#[derive(Debug, Clone, Deserialize)]
struct OfferedModel {
    #[serde(default = "first_format")]
    format: u32,
    role: AiRole,
    id: String,
    name: String,
    released: String,
    files: Vec<ModelFile>,
}

fn first_format() -> u32 {
    1
}

impl OfferedModel {
    /// The list comes over the network: a name in it must not lead out of the
    /// models folder.
    fn usable(&self) -> bool {
        let plain = |name: &str| {
            !name.is_empty()
                && !name.starts_with('.')
                && name
                    .chars()
                    .all(|c| c.is_ascii_alphanumeric() || "._-".contains(c))
        };
        self.format <= KNOWN_FORMAT
            && plain(&self.id)
            && !self.files.is_empty()
            && self
                .files
                .iter()
                .all(|file| plain(&file.path) && file.url.starts_with("https://"))
    }

    fn bytes(&self) -> u64 {
        self.files.iter().map(|file| file.size).sum()
    }
}

#[derive(Debug, Clone, Default)]
struct ModelList {
    serial: u64,
    models: Vec<OfferedModel>,
}

/// An entry that this program does not understand is left out, so a list made
/// for a later program still offers the rest.
fn parse_list(text: &str) -> Option<ModelList> {
    let raw: serde_json::Value = serde_json::from_str(text).ok()?;
    let models = raw["models"].as_array()?;
    Some(ModelList {
        serial: raw["serial"].as_u64()?,
        models: models
            .iter()
            .filter_map(|entry| OfferedModel::deserialize(entry).ok())
            .filter(OfferedModel::usable)
            .collect(),
    })
}

#[derive(Debug, Clone, Serialize, Deserialize)]
struct InstalledFile {
    path: String,
    size: u64,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
struct InstalledModel {
    id: String,
    name: String,
    released: String,
    files: Vec<InstalledFile>,
}

/// The downloaded versions of one model, oldest first.
#[derive(Debug, Clone, Default, Serialize, Deserialize)]
struct Versions {
    downloaded: Vec<InstalledModel>,
    /// How many of them count: the last of those is in use, and with 0 it is
    /// the model the program comes with.
    active: usize,
}

impl Versions {
    fn in_use(&self) -> Option<&InstalledModel> {
        self.downloaded[..self.active].last()
    }

    fn switch_to(&mut self, new: InstalledModel) {
        if self.in_use().is_some_and(|model| model.id == new.id) {
            return;
        }
        self.downloaded.truncate(self.active);
        self.downloaded.push(new);
        // Two versions of over 1 GB are enough to be able to go back.
        let too_many = self.downloaded.len().saturating_sub(2);
        self.downloaded.drain(..too_many);
        self.active = self.downloaded.len();
    }
}

/// `models/ai`: a folder per role with a folder per version in it, and beside
/// them which versions are in use and the last list from the repository.
struct Store {
    dir: PathBuf,
}

/// Held while the note of the versions in use is read and written back.
static VERSIONS: Mutex<()> = Mutex::new(());

fn lock<T>(mutex: &Mutex<T>) -> MutexGuard<'_, T> {
    mutex.lock().unwrap_or_else(PoisonError::into_inner)
}

impl Store {
    fn open() -> Self {
        Self {
            dir: models_dir().join("ai"),
        }
    }

    fn kept_list(&self) -> PathBuf {
        self.dir.join("list.json")
    }

    fn list(&self, built_in: &str) -> ModelList {
        let built_in = parse_list(built_in).unwrap_or_default();
        std::fs::read_to_string(self.kept_list())
            .ok()
            .and_then(|text| parse_list(&text))
            .filter(|kept| kept.serial > built_in.serial)
            .unwrap_or(built_in)
    }

    fn keep_list(&self, text: &str) -> Result<(), String> {
        parse_list(text).ok_or("not a list of AI models")?;
        std::fs::create_dir_all(&self.dir)
            .and_then(|()| write_atomic(&self.kept_list(), text.as_bytes()))
            .map_err(|e| format!("cannot keep the list of AI models: {e}"))
    }

    fn folder(&self, role: AiRole, id: &str) -> PathBuf {
        self.dir.join(role.key()).join(id)
    }

    fn installed(&self) -> PathBuf {
        self.dir.join("installed.json")
    }

    /// The versions whose files are all there. The models folder can be
    /// cleared or lose files behind the app's back.
    fn versions(&self) -> BTreeMap<AiRole, Versions> {
        let mut all: BTreeMap<AiRole, Versions> = std::fs::read_to_string(self.installed())
            .ok()
            .and_then(|text| serde_json::from_str(&text).ok())
            .unwrap_or_default();
        for (role, versions) in &mut all {
            let whole = |model: &InstalledModel| {
                let folder = self.folder(*role, &model.id);
                model
                    .files
                    .iter()
                    .all(|file| file_len(&folder.join(&file.path)) == file.size)
            };
            let active = versions.downloaded.iter().take(versions.active);
            versions.active = active.filter(|model| whole(model)).count();
            versions.downloaded.retain(whole);
        }
        all
    }

    fn change_versions(
        &self,
        role: AiRole,
        change: impl FnOnce(&mut Versions),
    ) -> Result<Versions, String> {
        let _guard = lock(&VERSIONS);
        let mut all = self.versions();
        let versions = all.entry(role).or_default();
        change(versions);
        let changed = versions.clone();
        let json = serde_json::to_string_pretty(&all).map_err(|e| e.to_string())?;
        write_atomic(&self.installed(), json.as_bytes())
            .map_err(|e| format!("cannot note which AI model is in use: {e}"))?;
        Ok(changed)
    }

    /// The folder of each model that replaces the one the program comes with.
    fn folders(&self) -> BTreeMap<String, PathBuf> {
        self.versions()
            .into_iter()
            .filter_map(|(role, versions)| {
                let model = versions.in_use()?;
                Some((role.key().to_string(), self.folder(role, &model.id)))
            })
            .collect()
    }

    /// What is still to be downloaded of `offer`.
    fn missing_bytes(&self, offer: &OfferedModel) -> u64 {
        let folder = self.folder(offer.role, &offer.id);
        let missing = |file: &ModelFile| {
            let path = folder.join(&file.path);
            let there = file_len(&path).max(file_len(&partial_path(&path)));
            file.size.saturating_sub(there)
        };
        offer.files.iter().map(missing).sum()
    }

    fn model(&self, role: AiRole, list: &ModelList, config: &AppConfig) -> AiModel {
        let versions = self.versions().remove(&role).unwrap_or_default();
        let built_in = role.built_in();
        let in_use = versions.in_use();
        let previous = versions.active.checked_sub(1).map(|before| {
            versions.downloaded[..before]
                .last()
                .map_or_else(|| built_in.0.to_string(), |model| model.name.clone())
        });
        let update = list
            .models
            .iter()
            .find(|offer| offer.role == role)
            .filter(|offer| in_use.is_none_or(|model| model.id != offer.id))
            .map(|offer| AiModelOffer {
                name: offer.name.clone(),
                released: offer.released.clone(),
                bytes: self.missing_bytes(offer),
            });
        let (name, released) = in_use.map_or(built_in, |model| (&model.name, &model.released));
        AiModel {
            role,
            name: name.to_string(),
            released: released.to_string(),
            used: role.used(config, low_memory()),
            update,
            previous,
            progress: None,
            error: None,
        }
    }

    /// Gets the files of `offer` that are not there yet with `get(url, dest)`
    /// and switches to it once all of them are what the list says.
    fn install(
        &self,
        offer: &OfferedModel,
        get: &dyn Fn(&str, &Path) -> Result<(), String>,
    ) -> Result<(), String> {
        let folder = self.folder(offer.role, &offer.id);
        std::fs::create_dir_all(&folder)
            .map_err(|e| format!("cannot create {}: {e}", folder.display()))?;
        for file in &offer.files {
            let dest = folder.join(&file.path);
            let mut tries = 0;
            while !is_file(&dest, file) {
                match tries {
                    0 => {}
                    // A power cut can leave zeros in the part that was carried on.
                    // Left there, the damaged file counts as downloaded and
                    // the drive has to hold it twice.
                    1 => {
                        warn!(
                            "[ai-models] {} is damaged; getting it again",
                            dest.display()
                        );
                        let _ = std::fs::remove_file(&dest);
                    }
                    _ => {
                        let _ = std::fs::remove_file(&dest);
                        return Err(format!("{} is not the file it should be", file.url));
                    }
                }
                get(&file.url, &dest)?;
                tries += 1;
            }
        }
        let versions = self.change_versions(offer.role, |versions| {
            versions.switch_to(InstalledModel {
                id: offer.id.clone(),
                name: offer.name.clone(),
                released: offer.released.clone(),
                files: offer
                    .files
                    .iter()
                    .map(|file| InstalledFile {
                        path: file.path.clone(),
                        size: file.size,
                    })
                    .collect(),
            });
        })?;
        self.remove_other_versions(offer.role, &versions);
        Ok(())
    }

    fn remove_other_versions(&self, role: AiRole, versions: &Versions) {
        let Ok(folders) = std::fs::read_dir(self.dir.join(role.key())) else {
            return;
        };
        for folder in folders.filter_map(Result::ok) {
            let name = folder.file_name();
            if versions.downloaded.iter().all(|model| name != *model.id)
                && let Err(e) = std::fs::remove_dir_all(folder.path())
            {
                // In use by a song that is being analyzed; the next update removes it.
                warn!("[ai-models] {} stays: {e}", folder.path().display());
            }
        }
    }

    fn go_back(&self, role: AiRole) -> Result<(), String> {
        self.change_versions(role, |versions| {
            versions.active = versions.active.saturating_sub(1);
        })?;
        Ok(())
    }
}

fn hex(bytes: &[u8]) -> String {
    bytes.iter().map(|byte| format!("{byte:02x}")).collect()
}

fn is_file(path: &Path, file: &ModelFile) -> bool {
    if file_len(path) != file.size {
        return false;
    }
    let mut digest = Sha256::new();
    std::fs::File::open(path)
        .and_then(|mut content| std::io::copy(&mut content, &mut digest))
        .is_ok_and(|_| hex(&digest.finalize()).eq_ignore_ascii_case(&file.sha256))
}

struct Update {
    offer: OfferedModel,
    stop: Arc<AtomicBool>,
}

static UPDATE: Mutex<Option<Update>> = Mutex::new(None);
static ERRORS: Mutex<BTreeMap<AiRole, AiModelError>> = Mutex::new(BTreeMap::new());
static OFFLINE: AtomicBool = AtomicBool::new(false);

pub fn ai_models_status() -> AiModelsStatus {
    let store = Store::open();
    let list = store.list(BUILT_IN_LIST);
    let config = AppConfig::load();
    let update = lock(&UPDATE);
    let errors = lock(&ERRORS);
    let models = AiRole::ALL
        .into_iter()
        .map(|role| AiModel {
            progress: update
                .as_ref()
                .filter(|update| update.offer.role == role)
                .map(|Update { offer, .. }| AiModelProgress {
                    done: offer.bytes().saturating_sub(store.missing_bytes(offer)),
                    total: offer.bytes(),
                }),
            error: errors.get(&role).copied(),
            ..store.model(role, &list, &config)
        })
        .collect();
    AiModelsStatus {
        offline: OFFLINE.load(Ordering::Relaxed),
        models,
    }
}

/// Reads the list from the repository again.
pub fn check_ai_models() -> AiModelsStatus {
    let checked = fetch_list().and_then(|text| Store::open().keep_list(&text));
    if let Err(error) = &checked {
        warn!("[ai-models] no answer about newer AI models: {error}");
    }
    OFFLINE.store(checked.is_err(), Ordering::Relaxed);
    ai_models_status()
}

fn fetch_list() -> Result<String, String> {
    let config = ureq::Agent::config_builder()
        .timeout_global(Some(Duration::from_secs(15)))
        .build();
    ureq::Agent::from(config)
        .get(LIST_URL)
        .call()
        .and_then(|response| response.into_body().read_to_string())
        .map_err(|e| e.to_string())
}

/// Starts getting the version offered for `role`; the status tells how far it is.
pub fn update_ai_model(role: AiRole) -> Result<(), String> {
    let store = Store::open();
    let offer = store
        .list(BUILT_IN_LIST)
        .models
        .into_iter()
        .find(|offer| offer.role == role)
        .ok_or("no newer version is offered")?;
    let stop = Arc::new(AtomicBool::new(false));
    {
        let mut update = lock(&UPDATE);
        if let Some(running) = update.as_ref() {
            // The button was pressed twice.
            return if running.offer.role == role {
                Ok(())
            } else {
                Err("another AI model is being updated".into())
            };
        }
        *update = Some(Update {
            offer: offer.clone(),
            stop: Arc::clone(&stop),
        });
    }
    lock(&ERRORS).remove(&role);
    std::thread::spawn(move || {
        let error = run_update(&store, &offer, &stop);
        if let Some(error) = error {
            lock(&ERRORS).insert(role, error);
        }
        *lock(&UPDATE) = None;
    });
    Ok(())
}

fn run_update(store: &Store, offer: &OfferedModel, stop: &AtomicBool) -> Option<AiModelError> {
    info!("[ai-models] getting {}", offer.name);
    let need = store.missing_bytes(offer) + SPARE_BYTES;
    let _ = std::fs::create_dir_all(&store.dir);
    if let Some(free) = free_bytes(&python_path(), &store.dir)
        && free < need
    {
        warn!("[ai-models] {need} bytes needed, {free} free");
        return Some(AiModelError::NoSpace);
    }
    let stopped = || stop.load(Ordering::Relaxed);
    match store.install(offer, &|url, dest| {
        download_until_stopped(url, dest, &stopped)
    }) {
        Ok(()) => {
            info!("[ai-models] {} is in use now", offer.name);
            None
        }
        Err(e) if e == DOWNLOAD_STOPPED => {
            info!("[ai-models] stopped getting {}", offer.name);
            None
        }
        Err(e) => {
            warn!("[ai-models] could not get {}: {e}", offer.name);
            Some(if e.contains(DRIVE_FULL) {
                AiModelError::NoSpace
            } else {
                AiModelError::Failed
            })
        }
    }
}

pub fn stop_ai_model_update() {
    if let Some(update) = lock(&UPDATE).as_ref() {
        update.stop.store(true, Ordering::Relaxed);
    }
}

/// Stops a running update and waits for it to let go of its files.
pub(crate) fn end_ai_model_update() {
    stop_ai_model_update();
    let until = Instant::now() + Duration::from_secs(5);
    while lock(&UPDATE).is_some() && Instant::now() < until {
        std::thread::sleep(Duration::from_millis(50));
    }
}

pub fn go_back_to_previous_ai_model(role: AiRole) -> Result<(), String> {
    Store::open().go_back(role)
}

/// What the analyzer uses in place of its own models, by role.
pub(crate) fn ai_model_folders() -> BTreeMap<String, PathBuf> {
    Store::open().folders()
}

#[cfg(test)]
mod tests {
    use std::cell::RefCell;

    use super::*;

    const NEW: &[u8] = b"the new weights";
    const NEW_CONFIG: &[u8] = b"{}";

    fn store() -> Store {
        let dir = std::env::temp_dir().join(format!(
            "nightingale-ai-models-test-{}-{}",
            std::process::id(),
            rand::random::<u64>()
        ));
        std::fs::create_dir_all(&dir).expect("tempdir");
        Store { dir }
    }

    fn file(path: &str, content: &[u8]) -> serde_json::Value {
        serde_json::json!({
            "path": path,
            "url": format!("https://example.com/{path}"),
            "size": content.len(),
            "sha256": hex(&Sha256::digest(content)),
        })
    }

    fn entry(id: &str) -> serde_json::Value {
        serde_json::json!({
            "role": "qwen_aligner",
            "id": id,
            "name": id.to_uppercase(),
            "released": "2026-12",
            "files": [file("model.bin", NEW), file("config.json", NEW_CONFIG)],
        })
    }

    fn list(serial: u32, models: Vec<serde_json::Value>) -> String {
        serde_json::json!({ "serial": serial, "models": models }).to_string()
    }

    fn offered(id: &str) -> OfferedModel {
        parse_list(&list(1, vec![entry(id)])).expect("list").models[0].clone()
    }

    /// Serves the files of [`entry`] and notes which were asked for.
    struct Site {
        asked: RefCell<Vec<String>>,
        bad_replies: RefCell<u32>,
    }

    impl Site {
        fn new(bad_replies: u32) -> Self {
            Self {
                asked: RefCell::default(),
                bad_replies: RefCell::new(bad_replies),
            }
        }

        fn get(&self, url: &str, dest: &Path) -> Result<(), String> {
            let name = url.rsplit('/').next().expect("name");
            self.asked.borrow_mut().push(name.to_string());
            let mut bad = self.bad_replies.borrow_mut();
            let content = match name {
                _ if *bad > 0 => {
                    *bad -= 1;
                    b"damaged" as &[u8]
                }
                "model.bin" => NEW,
                _ => NEW_CONFIG,
            };
            std::fs::write(dest, content).map_err(|e| e.to_string())
        }
    }

    fn install(store: &Store, id: &str) {
        let site = Site::new(0);
        store
            .install(&offered(id), &|url, dest| site.get(url, dest))
            .expect("install");
    }

    fn row(store: &Store, list: &str) -> AiModel {
        let list = parse_list(list).expect("list");
        store.model(AiRole::QwenAligner, &list, &AppConfig::default())
    }

    #[test]
    fn the_built_in_list_can_be_read_whole() {
        let raw: serde_json::Value = serde_json::from_str(BUILT_IN_LIST).expect("json");
        let list = parse_list(BUILT_IN_LIST).expect("list");
        assert_eq!(
            list.models.len(),
            raw["models"].as_array().expect("models").len(),
            "an entry this program itself does not understand"
        );
        for role in AiRole::ALL {
            assert_eq!(serde_json::json!(role), role.key());
        }
    }

    #[test]
    fn entries_this_program_cannot_use_are_left_out() {
        let with = |change: &dyn Fn(&mut serde_json::Value)| {
            let mut entry = entry("new");
            change(&mut entry);
            entry
        };
        let odd = vec![
            with(&|e| e["role"] = "lip_reader".into()),
            with(&|e| e["format"] = (KNOWN_FORMAT + 1).into()),
            with(&|e| e["id"] = "../../cache".into()),
            with(&|e| e["id"] = "".into()),
            with(&|e| e["files"][0]["path"] = "..\\..\\nightingale.exe".into()),
            with(&|e| e["files"][0]["path"] = "..".into()),
            with(&|e| e["files"][0]["url"] = "http://example.com/model.bin".into()),
            with(&|e| e["files"] = serde_json::json!([])),
            entry("good"),
        ];
        let ids: Vec<_> = parse_list(&list(1, odd))
            .expect("list")
            .models
            .into_iter()
            .map(|model| model.id)
            .collect();
        assert_eq!(ids, ["good"]);
        assert!(parse_list("<html>log in to this hotspot</html>").is_none());
    }

    #[test]
    fn the_newer_list_counts() {
        let store = store();
        let built_in = list(3, vec![entry("built-in")]);
        assert_eq!(store.list(&built_in).models[0].id, "built-in");
        for (serial, expected) in [(2, "built-in"), (3, "built-in"), (4, "from-site")] {
            store
                .keep_list(&list(serial, vec![entry("from-site")]))
                .expect("keep");
            assert_eq!(store.list(&built_in).models[0].id, expected, "{serial}");
        }
        assert!(store.keep_list("<html>").is_err());
        assert_eq!(store.list(&built_in).models[0].id, "from-site");
    }

    #[test]
    fn a_newer_model_is_offered_until_it_is_installed() {
        let store = store();
        let offer = list(1, vec![entry("new")]);
        let before = row(&store, &offer);
        assert_eq!(before.name, AiRole::QwenAligner.built_in().0);
        assert_eq!(
            before.update,
            Some(AiModelOffer {
                name: "NEW".into(),
                released: "2026-12".into(),
                bytes: (NEW.len() + NEW_CONFIG.len()) as u64,
            })
        );
        assert_eq!(before.previous, None);
        assert!(store.folders().is_empty());

        install(&store, "new");

        let after = row(&store, &offer);
        assert_eq!((after.name.as_str(), after.update), ("NEW", None));
        assert_eq!(
            after.previous.as_deref(),
            Some(AiRole::QwenAligner.built_in().0)
        );
        let folder = store.dir.join("qwen_aligner").join("new");
        assert_eq!(
            store.folders(),
            BTreeMap::from([("qwen_aligner".to_string(), folder.clone())])
        );
        assert_eq!(std::fs::read(folder.join("model.bin")).expect("read"), NEW);
    }

    #[test]
    fn a_damaged_file_is_fetched_once_more_and_never_used() {
        let store = store();
        let site = Site::new(1);
        store
            .install(&offered("new"), &|url, dest| {
                assert!(!dest.exists(), "the drive would have to hold it twice");
                site.get(url, dest)
            })
            .expect("the second try is good");
        assert_eq!(
            *site.asked.borrow(),
            ["model.bin", "model.bin", "config.json"]
        );

        let store = self::store();
        let site = Site::new(2);
        let result = store.install(&offered("new"), &|url, dest| site.get(url, dest));
        assert!(result.is_err());
        assert!(store.folders().is_empty());
        assert!(!store.dir.join("qwen_aligner/new/model.bin").exists());
    }

    #[test]
    fn an_update_that_broke_off_keeps_the_old_model_and_the_finished_files() {
        let store = store();
        install(&store, "old");
        let site = Site::new(0);
        let cut_off = store.install(&offered("new"), &|url, dest| {
            if url.ends_with("config.json") {
                return Err(DOWNLOAD_STOPPED.into());
            }
            site.get(url, dest)
        });
        assert!(cut_off.is_err());
        let offer = list(1, vec![entry("new")]);
        let row = row(&store, &offer);
        assert_eq!(row.name, "OLD");
        assert_eq!(
            row.update.expect("still offered").bytes,
            NEW_CONFIG.len() as u64
        );

        let site = Site::new(0);
        store
            .install(&offered("new"), &|url, dest| site.get(url, dest))
            .expect("install");
        assert_eq!(*site.asked.borrow(), ["config.json"]);
    }

    #[test]
    fn going_back_returns_to_the_version_before() {
        let store = store();
        let offer = |id: &str| list(1, vec![entry(id)]);
        install(&store, "first");
        install(&store, "second");
        let second = row(&store, &offer("second"));
        assert_eq!(second.previous.as_deref(), Some("FIRST"));

        store.go_back(AiRole::QwenAligner).expect("go back");
        let first = row(&store, &offer("second"));
        assert_eq!(first.name, "FIRST");
        assert_eq!(first.update.expect("offered again").bytes, 0);
        assert_eq!(
            first.previous.as_deref(),
            Some(AiRole::QwenAligner.built_in().0)
        );

        store.go_back(AiRole::QwenAligner).expect("go back");
        let built_in = row(&store, &offer("second"));
        assert_eq!(built_in.name, AiRole::QwenAligner.built_in().0);
        assert_eq!(built_in.previous, None);
        assert!(store.folders().is_empty());
    }

    #[test]
    fn only_the_version_in_use_and_the_one_before_it_stay_on_the_drive() {
        let store = store();
        for id in ["first", "second", "third"] {
            install(&store, id);
        }
        let kept = |id: &str| store.dir.join("qwen_aligner").join(id).exists();
        assert_eq!(
            [kept("first"), kept("second"), kept("third")],
            [false, true, true]
        );
    }

    #[test]
    fn a_model_whose_files_are_gone_is_not_used() {
        let store = store();
        install(&store, "new");
        std::fs::remove_file(store.dir.join("qwen_aligner/new/model.bin")).expect("remove");
        assert!(store.folders().is_empty());
        let row = row(&store, &list(1, vec![entry("new")]));
        assert_eq!(row.name, AiRole::QwenAligner.built_in().0);
        assert_eq!(row.update.expect("offered").bytes, NEW.len() as u64);
        assert_eq!(row.previous, None);
    }

    #[test]
    fn a_half_downloaded_file_counts_for_what_is_there() {
        let store = store();
        let folder = store.dir.join("qwen_aligner").join("new");
        std::fs::create_dir_all(&folder).expect("dir");
        std::fs::write(partial_path(&folder.join("model.bin")), &NEW[..5]).expect("write");
        assert_eq!(
            store.missing_bytes(&offered("new")),
            (NEW.len() - 5 + NEW_CONFIG.len()) as u64
        );
    }

    #[test]
    fn the_models_this_pc_uses_follow_its_settings() {
        let used = |config: serde_json::Value, low_memory: bool| -> Vec<&'static str> {
            let config: AppConfig = serde_json::from_value(config).expect("config");
            AiRole::ALL
                .into_iter()
                .filter(|role| role.used(&config, low_memory))
                .map(AiRole::key)
                .collect()
        };
        assert_eq!(
            used(
                serde_json::json!({
                    "separator": "karaoke",
                    "align_backend": "qwen",
                    "whisper_model": "large-v3-turbo",
                }),
                false
            ),
            [
                "karaoke_separator",
                "qwen_aligner",
                "korean_aligner",
                "whisper_turbo"
            ]
        );
        assert_eq!(
            used(
                serde_json::json!({
                    "separator": "demucs",
                    "align_backend": "whisperx",
                    "asr_engine": "parakeet",
                }),
                false
            ),
            ["korean_aligner"]
        );
        let qwen = serde_json::json!({ "align_backend": "qwen" });
        assert!(!used(qwen, true).contains(&"qwen_aligner"));
    }
}
