use std::path::{Path, PathBuf};

use crate::cache::CacheDir;
use crate::config::AppConfig;
use crate::error::NightingaleError;
use crate::library_db;
use crate::nge_format::write_nge;
use crate::playback::is_mp4_compatible_source;
use crate::song::{NgeSongMeta, Song, compute_file_hash};

pub(crate) fn resolve_stem_files(song: &Song, cache: &CacheDir) -> Option<(PathBuf, PathBuf)> {
    let hash = &song.file_hash;
    if let Some(key) = song.key.as_deref() {
        let instrumental = cache.variant_instrumental_path(hash, key, 1.0);
        let vocals = cache.variant_vocals_path(hash, key, 1.0);
        if instrumental.is_file() && vocals.is_file() {
            return Some((instrumental, vocals));
        }
    }

    for (instrumental, vocals) in [
        (cache.instrumental_path(hash), cache.vocals_path(hash)),
        (
            cache.legacy_instrumental_path(hash),
            cache.legacy_vocals_path(hash),
        ),
    ] {
        if instrumental.is_file() && vocals.is_file() {
            return Some((instrumental, vocals));
        }
    }

    None
}

fn stem_entry_name(base: &str, path: &Path) -> String {
    let ext = path
        .extension()
        .and_then(|e| e.to_str())
        .map(|e| e.to_ascii_lowercase())
        .unwrap_or_else(|| "mp3".to_string());
    format!("{base}.{ext}")
}

fn nge_entries(song: &Song, cache: &CacheDir) -> Result<Vec<(String, PathBuf)>, NightingaleError> {
    let hash = &song.file_hash;
    let mut entries = Vec::new();

    if song.no_stems {
        if compute_file_hash(&song.path)? != song.file_hash {
            return Err(NightingaleError::Other(
                "audio file hash does not match the library record".into(),
            ));
        }
        entries.push((stem_entry_name("audio", &song.path), song.path.clone()));
    } else if let Some((inst, voc)) = resolve_stem_files(song, cache) {
        entries.push((stem_entry_name("instrumental", &inst), inst));
        entries.push((stem_entry_name("vocals", &voc), voc));
    } else {
        return Err(NightingaleError::Other(
            "original stems are missing; re-analyze before creating a bundle".into(),
        ));
    }

    if let Some(cover) = song.album_art_path.as_ref()
        && cover.is_file()
    {
        entries.push(("cover.jpg".to_string(), cover.clone()));
    }

    for (name, path) in [
        ("transcript.json", cache.transcript_path(hash)),
        ("lyrics.json", cache.lyrics_path(hash)),
    ] {
        if path.is_file() {
            entries.push((name.to_string(), path));
        }
    }

    let playable_video = cache.playable_video_path(hash);
    if playable_video.is_file() {
        entries.push(("video.mp4".to_string(), playable_video));
    } else if song.is_video && is_mp4_compatible_source(&song.path) && song.path.is_file() {
        entries.push(("video.mp4".to_string(), song.path.clone()));
    }
    Ok(entries)
}

/// Where the self-hosted adapter writes `.nge` exports before handing them out.
/// Desktop exports go to the folder the operator picked instead.
pub fn exports_dir() -> PathBuf {
    AppConfig::load().effective_data_path().join("exports")
}

pub fn export_song_nge(file_hash: &str, dest_dir: &Path) -> Result<PathBuf, NightingaleError> {
    let song = library_db::load_song_by_hash(file_hash)?
        .ok_or_else(|| NightingaleError::Other("song not found".into()))?;
    let cache = CacheDir::new();
    let entries = nge_entries(&song, &cache)?;
    let mut metadata = NgeSongMeta::from_song(&song);
    metadata.override_key = None;
    metadata.tempo = 1.0;
    metadata.key_offset = 0;
    let metadata = serde_json::to_value(metadata)?;

    std::fs::create_dir_all(dest_dir)?;
    let path = dest_dir.join(format!("{}.nge", slug_name(&song.title, &song.artist)));
    let temporary = path.with_extension("nge.part");
    let result = write_nge(&temporary, file_hash, metadata, &entries)
        .and_then(|()| std::fs::rename(&temporary, &path).map_err(NightingaleError::from));
    if result.is_err() {
        let _ = std::fs::remove_file(temporary);
    }
    result.map(|()| path)
}

/// Bytes each of the artist and title keeps in an export's file name. Windows
/// refuses a name over 255 UTF-16 units and Linux one over 255 bytes, so a
/// song with a long title and artist (a medley, a classical movement) could
/// not be exported; two parts this size, the suffix and `.nge.part` fit both.
const MAX_SLUG_PART_BYTES: usize = 100;

fn kebab(field: &str) -> String {
    let mut out = String::new();
    let mut prev_dash = false;
    for ch in field.chars() {
        if ch.is_alphanumeric() {
            for lower in ch.to_lowercase() {
                if out.len() + lower.len_utf8() > MAX_SLUG_PART_BYTES {
                    return out.trim_matches('-').to_string();
                }
                out.push(lower);
            }
            prev_dash = false;
        } else if !prev_dash && out.len() < MAX_SLUG_PART_BYTES {
            out.push('-');
            prev_dash = true;
        }
    }
    out.trim_matches('-').to_string()
}

fn slug_name(title: &str, artist: &str) -> String {
    const ALPHABET: &[u8] = b"abcdefghijklmnopqrstuvwxyz0123456789";
    let suffix: String = (0..6)
        .map(|_| ALPHABET[(rand::random::<u32>() as usize) % ALPHABET.len()] as char)
        .collect();

    let mut parts: Vec<String> = [kebab(artist), kebab(title)]
        .into_iter()
        .filter(|p| !p.is_empty())
        .collect();
    if parts.is_empty() {
        parts.push("song".to_string());
    }
    parts.push(suffix);
    parts.join("_")
}

#[cfg(test)]
#[allow(clippy::unwrap_used)]
mod tests {
    use super::slug_name;

    #[test]
    fn long_titles_still_make_a_file_name_every_system_takes() {
        let title = "아주 긴 메들리 제목 ".repeat(40);
        let artist = "Orchestra of a Very Long Name ".repeat(20);
        let name = format!("{}.nge.part", slug_name(&title, &artist));
        assert!(name.len() <= 255, "{} bytes", name.len());
        assert!(name.encode_utf16().count() <= 255);
        assert!(name.starts_with("orchestra-of-a-very-long-name-"));
        assert!(!name.contains("-_"));

        let dir = std::env::temp_dir().join(format!("nge-slug-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        let written = std::fs::write(dir.join(&name), b"");
        let _ = std::fs::remove_dir_all(&dir);
        assert!(written.is_ok(), "{written:?}");
    }

    #[test]
    fn short_names_are_unchanged() {
        let name = slug_name("좋은 날", "IU");
        assert!(name.starts_with("iu_좋은-날_"), "{name}");
    }
}
