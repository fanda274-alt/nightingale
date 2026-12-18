use std::path::Path;
use std::sync::Mutex;

use serde::{Deserialize, Serialize};
use ts_rs::TS;

use crate::cache::profiles_path;

/// Serializes read-modify-write of `profiles.json`. Each command loads its own
/// copy, so without this two singers' scores saved at once (the client sends
/// them with `Promise.all`) raced and the last save dropped the other score.
static PROFILES_LOCK: Mutex<()> = Mutex::new(());

#[derive(Debug, Clone, Serialize, Deserialize, TS)]
#[ts(export)]
pub struct ScoreRecord {
    pub profile: String,
    pub song_hash: String,
    pub score: u32,
    pub played_at: u64,
}

#[derive(Debug, Clone, Serialize, Deserialize, Default, TS)]
#[ts(export)]
pub struct ProfileStore {
    pub active: Option<String>,
    pub profiles: Vec<String>,
    #[serde(default)]
    pub scores: Vec<ScoreRecord>,
}

impl ProfileStore {
    pub fn load() -> Self {
        Self::load_from(&profiles_path())
    }

    fn load_from(path: &Path) -> Self {
        Self::read_from(path).unwrap_or_else(|error| {
            tracing::warn!("profiles.json could not be read ({error}); showing none");
            Self::default()
        })
    }

    /// The stored profiles; an error when the file is there but could not be
    /// read, so that nothing is saved over it.
    fn read_from(path: &Path) -> std::io::Result<Self> {
        let Some(bytes) = crate::config::read_settings_file(path)? else {
            return Ok(Self::default());
        };
        Ok(match serde_json::from_slice(&bytes) {
            Ok(store) => store,
            Err(error) => {
                // The next score or profile change saves over this file, which
                // dropped every profile and score in it (a file cut short by a
                // build that still wrote in place, say). Keep it aside first,
                // as `config.json` does.
                tracing::warn!("profiles.json could not be read ({error}); starting empty");
                if !bytes.trim_ascii().is_empty() {
                    let backup = path.with_extension("json.unreadable");
                    if let Err(error) = crate::config::write_atomic(&backup, &bytes) {
                        tracing::warn!("failed keeping the unreadable profiles: {error}");
                    }
                }
                Self::default()
            }
        })
    }

    pub fn save(&self) {
        if let Err(error) = self.save_to(&profiles_path()) {
            tracing::warn!("failed writing profiles: {error}");
        }
    }

    fn save_to(&self, path: &Path) -> std::io::Result<()> {
        if let Some(parent) = path.parent() {
            let _ = std::fs::create_dir_all(parent);
        }

        let json = serde_json::to_string_pretty(self)?;
        crate::config::write_atomic(path, json.as_bytes())
    }

    /// Applies `change` to the stored profiles under [`PROFILES_LOCK`], saves
    /// them when it reports a change, and leaves `self` equal to what is on
    /// disk. The change is applied to a fresh read, not to `self`, so a
    /// concurrent command's save is never overwritten with a stale copy. An
    /// error when the stored profiles could not be read or saved; `self` is
    /// then left as it was.
    fn update_at(
        &mut self,
        path: &Path,
        change: impl FnOnce(&mut Self) -> bool,
    ) -> std::io::Result<()> {
        let _guard = PROFILES_LOCK
            .lock()
            .unwrap_or_else(std::sync::PoisonError::into_inner);
        let mut fresh = Self::read_from(path)?;
        if change(&mut fresh) {
            fresh.save_to(path)?;
        }
        *self = fresh;
        Ok(())
    }

    pub fn create_profile(&mut self, name: String) -> std::io::Result<()> {
        self.update_at(&profiles_path(), |store| store.apply_create_profile(name))
    }

    fn apply_create_profile(&mut self, name: String) -> bool {
        if !self.profiles.contains(&name) {
            self.profiles.push(name.clone());
        }

        self.active = Some(name);
        true
    }

    pub fn switch_profile(&mut self, name: &str) -> std::io::Result<()> {
        self.update_at(&profiles_path(), |store| {
            if store.profiles.contains(&name.to_string()) {
                store.active = Some(name.to_string());
                true
            } else {
                false
            }
        })
    }

    pub fn delete_profile(&mut self, name: &str) -> std::io::Result<()> {
        self.update_at(&profiles_path(), |store| {
            store.profiles.retain(|n| n != name);

            store.scores.retain(|r| r.profile != name);

            if store.active.as_deref() == Some(name) {
                store.active = store.profiles.first().cloned();
            }
            true
        })
    }

    pub fn add_score(
        &mut self,
        song_hash: &str,
        score: u32,
        profile: Option<&str>,
    ) -> std::io::Result<()> {
        self.update_at(&profiles_path(), |store| {
            store.apply_add_score(song_hash, score, profile)
        })
    }

    fn apply_add_score(&mut self, song_hash: &str, score: u32, profile: Option<&str>) -> bool {
        let profile = match profile.or(self.active.as_deref()) {
            Some(profile) if self.profiles.iter().any(|candidate| candidate == profile) => {
                profile.to_string()
            }
            _ => return false,
        };
        let played_at = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .map(|d| d.as_secs())
            .unwrap_or(0);
        self.scores.push(ScoreRecord {
            profile,
            song_hash: song_hash.to_string(),
            score,
            played_at,
        });
        true
    }

    pub fn best_score(&self, song_hash: &str, profile: &str) -> Option<u32> {
        self.scores
            .iter()
            .filter(|r| r.song_hash == song_hash && r.profile == profile)
            .map(|r| r.score)
            .max()
    }

    pub fn top_scores_for_song(&self, song_hash: &str, limit: usize) -> Vec<(String, u32)> {
        let mut best: std::collections::HashMap<&str, u32> = std::collections::HashMap::new();
        for record in &self.scores {
            if record.song_hash == song_hash {
                let entry = best.entry(&record.profile).or_insert(0);
                if record.score > *entry {
                    *entry = record.score;
                }
            }
        }
        let mut sorted: Vec<(String, u32)> = best
            .into_iter()
            .map(|(name, score)| (name.to_string(), score))
            .collect();
        sorted.sort_by(|a, b| b.1.cmp(&a.1));
        sorted.truncate(limit);
        sorted
    }
}

#[cfg(test)]
#[allow(clippy::unwrap_used)]
mod tests {
    use super::*;

    #[cfg(unix)]
    #[test]
    fn a_store_that_cannot_be_read_is_not_saved_over() {
        // A link to itself exists but never reads, as a file a virus scanner
        // holds open does on Windows.
        let dir = std::env::temp_dir().join(format!(
            "nightingale-profiles-unreadable-{}",
            std::process::id()
        ));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        let path = dir.join("profiles.json");
        std::os::unix::fs::symlink("profiles.json", &path).unwrap();
        let mut store = ProfileStore {
            active: Some("mom".to_string()),
            profiles: vec!["mom".to_string(), "dad".to_string()],
            scores: Vec::new(),
        };

        let changed = store.update_at(&path, |store| store.apply_create_profile("kid".to_string()));

        assert!(changed.is_err(), "a change that was not stored is an error");
        assert!(path.symlink_metadata().unwrap().file_type().is_symlink());
        assert_eq!(store.profiles, ["mom", "dad"]);
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[cfg(unix)]
    #[test]
    fn a_profile_change_that_could_not_be_written_is_an_error() {
        // The folder `profiles.json` goes in is a link to one that is gone:
        // the profiles read as none, and no save can be written there.
        let dir = std::env::temp_dir().join(format!(
            "nightingale-profiles-unwritable-{}",
            std::process::id()
        ));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        let folder = dir.join("settings");
        std::os::unix::fs::symlink("gone", &folder).unwrap();
        let mut store = ProfileStore::default();

        let changed = store.update_at(&folder.join("profiles.json"), |store| {
            store.apply_create_profile("kid".to_string())
        });

        assert!(changed.is_err(), "a change that was not stored is an error");
        assert!(store.profiles.is_empty());
        assert!(!dir.join("gone").exists());
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn concurrent_scores_are_all_kept() {
        let dir = std::env::temp_dir().join(format!("nightingale-profiles-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        let path = dir.join("profiles.json");
        let singers: Vec<String> = (0..8).map(|i| format!("singer{i}")).collect();
        let mut seed = ProfileStore::default();
        for singer in &singers {
            seed.update_at(&path, |store| store.apply_create_profile(singer.clone()))
                .unwrap();
        }

        std::thread::scope(|scope| {
            for singer in &singers {
                let path = &path;
                scope.spawn(move || {
                    let mut store = ProfileStore::load_from(path);
                    store
                        .update_at(path, |store| {
                            store.apply_add_score("song", 90, Some(singer.as_str()))
                        })
                        .unwrap();
                });
            }
        });

        let stored = ProfileStore::load_from(&path);
        assert_eq!(stored.scores.len(), singers.len());
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn a_cut_off_profiles_file_is_kept_aside_before_it_is_replaced() {
        let dir = std::env::temp_dir().join(format!("nightingale-cut-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        let path = dir.join("profiles.json");
        let cut = br#"{"active":"a","profiles":["a"],"scores":[{"profile":"a","so"#;
        std::fs::write(&path, cut).unwrap();

        ProfileStore::default()
            .update_at(&path, |store| store.apply_create_profile("b".into()))
            .unwrap();

        assert_eq!(
            std::fs::read(dir.join("profiles.json.unreadable")).unwrap(),
            cut
        );
        assert_eq!(ProfileStore::load_from(&path).profiles, vec!["b".to_string()]);
        let _ = std::fs::remove_dir_all(&dir);
    }
}
