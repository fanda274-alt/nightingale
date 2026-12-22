use std::collections::VecDeque;
use std::sync::Mutex;
use std::sync::atomic::{AtomicU64, Ordering};

use serde::{Deserialize, Serialize};

use crate::{Song, SongsStore};

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct PlaybackQueueEntry {
    pub id: String,
    pub song: Song,
    pub tempo: f64,
    pub key_offset: i32,
}

#[derive(Debug, Default)]
pub struct PlaybackQueue {
    entries: Mutex<VecDeque<PlaybackQueueEntry>>,
    next_id: AtomicU64,
}

impl PlaybackQueue {
    pub fn entries(&self) -> Result<Vec<PlaybackQueueEntry>, String> {
        self.entries
            .lock()
            .map(|entries| entries.iter().cloned().collect())
            .map_err(|_| "playback queue lock poisoned".to_string())
    }

    pub fn add(
        &self,
        file_hash: &str,
        source_id: Option<&str>,
        tempo: f64,
        key_offset: i32,
        add_to_front: bool,
    ) -> Result<Vec<PlaybackQueueEntry>, String> {
        let song = SongsStore::load_by_hash(file_hash, source_id)
            .ok_or_else(|| "song not found".to_string())?;
        if !song.is_analyzed {
            return Err("song must be analyzed before it can be queued".to_string());
        }
        let id = self.next_id.fetch_add(1, Ordering::Relaxed).to_string();
        let mut entries = self
            .entries
            .lock()
            .map_err(|_| "playback queue lock poisoned".to_string())?;

        let entry = PlaybackQueueEntry {
            id,
            song,
            tempo,
            key_offset,
        };
        if add_to_front {
            entries.push_front(entry);
        } else {
            entries.push_back(entry);
        }

        Ok(entries.iter().cloned().collect())
    }

    pub fn move_entry(
        &self,
        id: &str,
        target_index: usize,
    ) -> Result<Vec<PlaybackQueueEntry>, String> {
        let mut entries = self
            .entries
            .lock()
            .map_err(|_| "playback queue lock poisoned".to_string())?;
        let source_index = entries
            .iter()
            .position(|entry| entry.id == id)
            .ok_or_else(|| "queue entry not found".to_string())?;

        if target_index >= entries.len() {
            return Err("queue position out of range".to_string());
        }

        let entry = entries
            .remove(source_index)
            .ok_or_else(|| "queue entry not found".to_string())?;
        let target_index = target_index.min(entries.len());
        entries.insert(target_index, entry);

        Ok(entries.iter().cloned().collect())
    }

    pub fn remove(&self, id: &str) -> Result<Vec<PlaybackQueueEntry>, String> {
        let mut entries = self
            .entries
            .lock()
            .map_err(|_| "playback queue lock poisoned".to_string())?;

        entries.retain(|entry| entry.id != id);

        Ok(entries.iter().cloned().collect())
    }

    /// Removes the entry to start it, once: `None` when it is no longer in
    /// the queue because another start (the phone, the host, the end of the
    /// last song) took it while its song was being prepared, or it was
    /// removed meanwhile.
    pub fn take(&self, id: &str) -> Result<Option<Vec<PlaybackQueueEntry>>, String> {
        let mut entries = self
            .entries
            .lock()
            .map_err(|_| "playback queue lock poisoned".to_string())?;

        let Some(index) = entries.iter().position(|entry| entry.id == id) else {
            return Ok(None);
        };
        entries.remove(index);

        Ok(Some(entries.iter().cloned().collect()))
    }

    /// Shows a song whose title and artist were swapped under its new names.
    /// `None` when that changes nothing in the queue.
    pub fn set_names_swapped(
        &self,
        file_hash: &str,
        swapped: bool,
    ) -> Result<Option<Vec<PlaybackQueueEntry>>, String> {
        let mut entries = self
            .entries
            .lock()
            .map_err(|_| "playback queue lock poisoned".to_string())?;

        let mut changed = false;
        for entry in entries.iter_mut() {
            if entry.song.file_hash == file_hash {
                changed |= entry.song.set_names_swapped(swapped);
            }
        }

        Ok(changed.then(|| entries.iter().cloned().collect()))
    }

    pub fn clear(&self) -> Result<Vec<PlaybackQueueEntry>, String> {
        let mut entries = self
            .entries
            .lock()
            .map_err(|_| "playback queue lock poisoned".to_string())?;

        entries.clear();

        Ok(Vec::new())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn entry(id: &str) -> PlaybackQueueEntry {
        PlaybackQueueEntry {
            id: id.to_string(),
            song: serde_json::from_value(serde_json::json!({
                "path": "/music/a.mp3",
                "file_hash": id,
                "title": "a",
                "artist": "b",
                "album": "",
                "duration_secs": 200.0,
                "album_art_path": null,
                "is_analyzed": true,
                "language": null,
                "is_video": false,
            }))
            .expect("song"),
            tempo: 1.0,
            key_offset: 0,
        }
    }

    #[test]
    fn a_waiting_song_shows_its_swapped_names() {
        let queue = PlaybackQueue::default();
        if let Ok(mut entries) = queue.entries.lock() {
            entries.extend([entry("0"), entry("1")]);
        }

        let changed = queue.set_names_swapped("1", true).expect("lock");
        let titles = changed.map(|entries| {
            entries
                .into_iter()
                .map(|entry| (entry.song.title, entry.song.artist))
                .collect::<Vec<_>>()
        });
        let pair = |title: &str, artist: &str| (title.to_string(), artist.to_string());
        assert_eq!(titles, Some(vec![pair("a", "b"), pair("b", "a")]));

        let again = queue.set_names_swapped("1", true).expect("lock");
        assert!(again.is_none(), "nothing left to change");
    }

    #[test]
    fn an_entry_started_twice_at_once_is_taken_once() {
        let queue = PlaybackQueue::default();
        if let Ok(mut entries) = queue.entries.lock() {
            entries.extend([entry("0"), entry("1")]);
        }

        // The phone and the host both asked for the next song.
        let first = queue.take("0").expect("lock");
        let second = queue.take("0").expect("lock");
        assert_eq!(
            first.map(|entries| entries.into_iter().map(|e| e.id).collect::<Vec<_>>()),
            Some(vec!["1".to_string()])
        );
        assert!(second.is_none(), "the second start finds it gone");
        assert_eq!(queue.entries().expect("lock").len(), 1);
    }
}
