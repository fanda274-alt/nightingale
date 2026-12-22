//! Song row CRUD.

use std::collections::HashSet;

use diesel::QueryResult;
use diesel::prelude::*;
use diesel::sqlite::SqliteConnection;

use crate::config::LibrarySourceEntry;
use crate::error::NightingaleError;
use crate::song::{Song, TranscriptSource};

use super::connection::{with_conn, with_conn_mut};
use super::scan_generation_is_current;
use super::schema::{analysis_queue, library_meta, songs};
use super::sql_functions::NoCase;

#[derive(Insertable)]
#[diesel(table_name = songs)]
struct NewSongRow {
    path: String,
    file_hash: String,
    source_id: Option<String>,
    title: String,
    artist: String,
    album: String,
    genre: Option<String>,
    duration_secs: f64,
    album_art_path: Option<String>,
    is_analyzed: bool,
    language: Option<String>,
    transcript_source: Option<String>,
    is_video: bool,
    payload: String,
}

impl NewSongRow {
    fn from_song(song: &Song) -> Result<Self, NightingaleError> {
        Ok(Self {
            path: song.path.to_string_lossy().into_owned(),
            file_hash: song.file_hash.clone(),
            source_id: song.source_id.clone(),
            title: song.title.clone(),
            artist: song.artist.clone(),
            album: song.album.clone(),
            genre: song.genre.clone(),
            duration_secs: song.duration_secs,
            album_art_path: song
                .album_art_path
                .as_ref()
                .map(|path| path.to_string_lossy().into_owned()),
            is_analyzed: song.is_analyzed,
            language: song.language.clone(),
            transcript_source: transcript_source_to_db(song.transcript_source),
            is_video: song.is_video,
            payload: song_to_payload(song)?,
        })
    }
}

pub(crate) fn song_to_payload(song: &Song) -> Result<String, NightingaleError> {
    Ok(serde_json::to_string(song)?)
}

pub(crate) fn transcript_source_to_db(t: Option<TranscriptSource>) -> Option<String> {
    t.map(|source| match source {
        TranscriptSource::Lyrics => "lyrics".to_string(),
        TranscriptSource::Generated => "generated".to_string(),
        TranscriptSource::Usdx => "usdx".to_string(),
        TranscriptSource::Lrc => "lrc".to_string(),
        TranscriptSource::Karaoke => "karaoke".to_string(),
    })
}

fn deserialize_songs(payloads: Vec<String>) -> Result<Vec<Song>, NightingaleError> {
    Ok(deserialize_songs_lossy(payloads))
}

/// One row whose payload no longer parses (a corrupt page after a power cut,
/// or a row written by a newer version) used to fail the whole load, and the
/// callers' `unwrap_or_default` then showed an empty library. Skip such rows.
pub(super) fn deserialize_songs_lossy(payloads: Vec<String>) -> Vec<Song> {
    payloads
        .into_iter()
        .filter_map(|payload| match serde_json::from_str::<Song>(&payload) {
            Ok(song) => Some(song),
            Err(error) => {
                tracing::warn!("[library_db] skipping unreadable song row: {error}");
                None
            }
        })
        .collect()
}

fn insert_song_row(conn: &mut SqliteConnection, row: &NewSongRow) -> QueryResult<()> {
    diesel::insert_into(songs::table)
        .values(row)
        .execute(conn)?;
    Ok(())
}

pub(crate) fn read_library_meta() -> Result<(String, usize), NightingaleError> {
    with_conn(|conn| {
        let (folder, scan_count) = library_meta::table
            .find(1_i64)
            .select((library_meta::folder, library_meta::scan_count))
            .first::<(String, i64)>(conn)?;
        Ok((folder, scan_count as usize))
    })
}

pub(crate) fn update_library_meta(folder: &str, scan_count: usize) -> Result<(), NightingaleError> {
    with_conn_mut(|conn| {
        diesel::update(library_meta::table.find(1_i64))
            .set((
                library_meta::folder.eq(folder),
                library_meta::scan_count.eq(scan_count as i64),
                library_meta::scan_source_id.eq(None::<String>),
            ))
            .execute(conn)?;
        Ok(())
    })
}

pub(crate) fn update_source_scan_meta(
    source_id: &str,
    folder: &str,
    scan_count: usize,
) -> Result<(), NightingaleError> {
    with_conn_mut(|conn| {
        diesel::update(library_meta::table.find(1_i64))
            .set((
                library_meta::folder.eq(folder),
                library_meta::scan_count.eq(scan_count as i64),
                library_meta::scan_source_id.eq(Some(source_id)),
            ))
            .execute(conn)?;
        Ok(())
    })
}

pub(crate) fn load_song_path_strings(source_id: &str) -> Result<HashSet<String>, NightingaleError> {
    with_conn(|conn| {
        Ok(songs::table
            .filter(songs::source_id.eq(source_id))
            .select(songs::path)
            .load::<String>(conn)?
            .into_iter()
            .collect())
    })
}

pub(crate) fn count_songs() -> Result<usize, NightingaleError> {
    with_conn(|conn| Ok(songs::table.count().get_result::<i64>(conn)? as usize))
}

pub(crate) fn song_path_exists(path: &str) -> Result<bool, NightingaleError> {
    with_conn(|conn| {
        Ok(songs::table
            .filter(songs::path.eq(path))
            .count()
            .get_result::<i64>(conn)?
            > 0)
    })
}

pub(crate) fn delete_songs_for_source(source_id: &str) -> Result<(), NightingaleError> {
    with_conn_mut(|conn| {
        diesel::delete(songs::table.filter(songs::source_id.eq(source_id))).execute(conn)?;
        Ok(())
    })
}

/// Hands the songs of a source to another one, which the next scan then prunes
/// and fills like its own.
pub(crate) fn move_songs_to_source(from: &str, to: &str) -> Result<(), NightingaleError> {
    with_conn_mut(|conn| move_songs_to_source_on(conn, from, to))
}

fn move_songs_to_source_on(
    conn: &mut SqliteConnection,
    from: &str,
    to: &str,
) -> Result<(), NightingaleError> {
    diesel::sql_query(
        "UPDATE songs SET source_id = ?, payload = CASE WHEN json_valid(payload) \
         THEN json_set(payload, '$.source_id', ?) ELSE payload END WHERE source_id = ?",
    )
    .bind::<diesel::sql_types::Text, _>(to)
    .bind::<diesel::sql_types::Text, _>(to)
    .bind::<diesel::sql_types::Text, _>(from)
    .execute(conn)?;
    Ok(())
}

/// Imports the legacy `songs.json` rows in ONE transaction, so a migration
/// cut off by a power cut or a kill leaves no rows behind. Committing per
/// batch used to leave a partial library that the next launch (which saw rows
/// and skipped the migration) never completed.
///
/// Rows already in the table are kept as they are. When every one of them is
/// a `songs.json` song, they are what an older version's cut-off migration
/// left, so the missing songs are added. When the table holds songs that are
/// not in `songs.json` (the user scanned since), nothing is changed and
/// `Ok(false)` is returned. A path listed twice is imported once instead of
/// failing the whole import on the UNIQUE constraint. `progress` is told how
/// many rows are done, first those already present, then after each `batch`.
pub(super) fn import_legacy_songs(
    input: &[Song],
    batch: usize,
    progress: impl FnMut(usize),
) -> Result<bool, NightingaleError> {
    with_conn_mut(|conn| import_legacy_songs_on(conn, input, batch, progress))
}

pub(super) fn import_legacy_songs_on(
    conn: &mut SqliteConnection,
    input: &[Song],
    batch: usize,
    mut progress: impl FnMut(usize),
) -> Result<bool, NightingaleError> {
    let mut seen = HashSet::new();
    let mut rows = Vec::with_capacity(input.len());
    for song in input {
        let row = NewSongRow::from_song(song)?;
        if seen.insert(row.path.clone()) {
            rows.push(row);
        }
    }
    conn.immediate_transaction::<_, NightingaleError, _>(|conn| {
        let existing: HashSet<String> = songs::table
            .select(songs::path)
            .load::<String>(conn)?
            .into_iter()
            .collect();
        if existing.iter().any(|path| !seen.contains(path)) {
            return Ok(false);
        }
        progress(existing.len());
        let missing: Vec<&NewSongRow> = rows
            .iter()
            .filter(|row| !existing.contains(&row.path))
            .collect();
        for chunk in missing.chunks(batch.max(1)) {
            for row in chunk {
                insert_song_row(conn, row)?;
            }
            progress(chunk.len());
        }
        Ok(true)
    })
}

pub(crate) fn append_songs_for_scan(
    input: &[Song],
    generation: u64,
) -> Result<(), NightingaleError> {
    if input.is_empty() || !scan_generation_is_current(generation) {
        return Ok(());
    }
    let rows = input
        .iter()
        .map(NewSongRow::from_song)
        .collect::<Result<Vec<_>, _>>()?;
    with_conn_mut(|conn| {
        append_rows_for_scan_on(conn, &rows, || scan_generation_is_current(generation))
    })
}

fn append_rows_for_scan_on(
    conn: &mut SqliteConnection,
    rows: &[NewSongRow],
    scan_is_current: impl Fn() -> bool,
) -> Result<(), NightingaleError> {
    let result = conn.transaction::<_, diesel::result::Error, _>(|conn| {
        for row in rows {
            if !scan_is_current() {
                return Err(diesel::result::Error::RollbackTransaction);
            }
            // A song added meanwhile (a Find Songs download, a pack import)
            // keeps its row; the rest of the batch still goes in.
            diesel::insert_or_ignore_into(songs::table)
                .values(row)
                .execute(conn)?;
        }
        if !scan_is_current() {
            return Err(diesel::result::Error::RollbackTransaction);
        }
        Ok(())
    });
    match result {
        Ok(()) | Err(diesel::result::Error::RollbackTransaction) => Ok(()),
        Err(error) => Err(error.into()),
    }
}

pub(crate) fn replace_all_songs_sorted(input: &[Song]) -> Result<(), NightingaleError> {
    let rows = input
        .iter()
        .map(NewSongRow::from_song)
        .collect::<Result<Vec<_>, _>>()?;
    with_conn_mut(|conn| {
        conn.transaction::<_, NightingaleError, _>(|conn| {
            diesel::delete(songs::table).execute(conn)?;
            for row in &rows {
                insert_song_row(conn, row)?;
            }
            Ok(())
        })
    })
}

/// Deletes the source's rows at `paths` and returns them, so a file that was
/// only renamed or moved can keep its settings.
pub(crate) fn delete_songs_at_paths(
    source_id: &str,
    paths: &[String],
) -> Result<Vec<Song>, NightingaleError> {
    with_conn_mut(|conn| delete_songs_at_paths_on(conn, source_id, paths))
}

/// Rows deleted per statement; far below SQLite's bound-parameter limit.
const DELETE_CHUNK: usize = 500;

/// The rows are matched here rather than with `path IN (...)`: binding one
/// parameter per path exceeded SQLite's 32766-variable limit on large karaoke
/// folders, the delete failed (silently, at the call site) and songs removed
/// from disk were never pruned.
fn delete_songs_at_paths_on(
    conn: &mut SqliteConnection,
    source_id: &str,
    paths: &[String],
) -> Result<Vec<Song>, NightingaleError> {
    let doomed: HashSet<&str> = paths.iter().map(String::as_str).collect();
    conn.transaction::<_, NightingaleError, _>(|conn| {
        let stale: Vec<i64> = songs::table
            .filter(songs::source_id.eq(source_id))
            .select((songs::id, songs::path))
            .load::<(i64, String)>(conn)?
            .into_iter()
            .filter(|(_, path)| doomed.contains(path.as_str()))
            .map(|(id, _)| id)
            .collect();
        let mut removed = Vec::new();
        for chunk in stale.chunks(DELETE_CHUNK) {
            removed.extend(
                songs::table
                    .filter(songs::id.eq_any(chunk))
                    .select(songs::payload)
                    .load::<String>(conn)?,
            );
            diesel::delete(songs::table.filter(songs::id.eq_any(chunk))).execute(conn)?;
        }
        Ok(deserialize_songs_lossy(removed))
    })
}

/// Adds one song; a row already at that path (e.g. from a concurrent scan)
/// is kept.
/// Adds the song unless a row already has its path; `false` when nothing was added.
pub(crate) fn insert_song(song: &Song) -> Result<bool, NightingaleError> {
    let row = NewSongRow::from_song(song)?;
    with_conn_mut(|conn| {
        let inserted = diesel::insert_or_ignore_into(songs::table)
            .values(&row)
            .execute(conn)?;
        Ok(inserted > 0)
    })
}

pub(crate) fn delete_song_by_path(source_id: &str, path: &str) -> Result<(), NightingaleError> {
    with_conn_mut(|conn| {
        diesel::delete(
            songs::table.filter(songs::source_id.eq(source_id).and(songs::path.eq(path))),
        )
        .execute(conn)?;
        Ok(())
    })
}

pub(crate) fn load_song_by_hash(file_hash: &str) -> Result<Option<Song>, NightingaleError> {
    with_conn(|conn| {
        let payload = songs::table
            .filter(songs::file_hash.eq(file_hash))
            .select(songs::payload)
            .first::<String>(conn)
            .optional()?;
        payload
            .map(|payload| serde_json::from_str(&payload).map_err(NightingaleError::from))
            .transpose()
    })
}

pub(crate) fn load_song_by_hash_and_source(
    file_hash: &str,
    source_id: Option<&str>,
) -> Result<Option<Song>, NightingaleError> {
    with_conn(|conn| {
        let mut query = songs::table
            .filter(songs::file_hash.eq(file_hash))
            .into_boxed();
        if let Some(source_id) = source_id {
            query = query.filter(songs::source_id.eq(source_id));
        }
        let payload = query
            .select(songs::payload)
            .first::<String>(conn)
            .optional()?;
        payload
            .map(|payload| serde_json::from_str(&payload).map_err(NightingaleError::from))
            .transpose()
    })
}

pub(crate) fn load_songs_by_hashes(file_hashes: &[String]) -> Result<Vec<Song>, NightingaleError> {
    if file_hashes.is_empty() {
        return Ok(Vec::new());
    }
    with_conn(|conn| {
        // Chunked: exporting a whole large library passed more hashes than
        // SQLite's bound-parameter limit and failed outright.
        let mut seen = HashSet::new();
        let unique: Vec<&String> = file_hashes
            .iter()
            .filter(|hash| seen.insert(hash.as_str()))
            .collect();
        let mut payloads = Vec::new();
        for chunk in unique.chunks(DELETE_CHUNK) {
            payloads.extend(
                songs::table
                    .filter(songs::file_hash.eq_any(chunk))
                    .select(songs::payload)
                    .load::<String>(conn)?,
            );
        }
        deserialize_songs(payloads)
    })
}

pub(crate) fn rekey_song(
    old_hash: &str,
    new_hash: &str,
    new_song: &Song,
) -> Result<(), NightingaleError> {
    let row = NewSongRow::from_song(new_song)?;
    with_conn_mut(|conn| {
        conn.transaction::<_, NightingaleError, _>(|conn| {
            diesel::update(songs::table.filter(songs::file_hash.eq(old_hash)))
                .set((
                    songs::file_hash.eq(new_hash),
                    songs::path.eq(&row.path),
                    songs::source_id.eq(&row.source_id),
                    songs::payload.eq(&row.payload),
                    songs::album_art_path.eq(&row.album_art_path),
                    songs::title.eq(&row.title),
                    songs::artist.eq(&row.artist),
                    songs::album.eq(&row.album),
                    songs::genre.eq(&row.genre),
                    songs::duration_secs.eq(row.duration_secs),
                    songs::is_analyzed.eq(row.is_analyzed),
                    songs::language.eq(&row.language),
                    songs::transcript_source.eq(&row.transcript_source),
                    songs::is_video.eq(row.is_video),
                ))
                .execute(conn)?;
            diesel::delete(analysis_queue::table.filter(analysis_queue::file_hash.eq(new_hash)))
                .execute(conn)?;
            diesel::update(analysis_queue::table.filter(analysis_queue::file_hash.eq(old_hash)))
                .set(analysis_queue::file_hash.eq(new_hash))
                .execute(conn)?;
            Ok(())
        })
    })
}

fn copy_mutable_fields(target: &mut Song, source: &Song) {
    // Another file with the same content keeps what its own name and folder
    // say: without tags, the title is the file name.
    if target.path == source.path {
        // Otherwise the names were swapped after `source` was read: a key
        // change or a media server's answer takes seconds.
        if target.names_swapped == source.names_swapped {
            target.title = source.title.clone();
            target.artist = source.artist.clone();
        }
        target.album = source.album.clone();
        target.genre = source.genre.clone();
        target.album_art_path = source.album_art_path.clone();
    }
    target.duration_secs = source.duration_secs;
    target.is_analyzed = source.is_analyzed;
    target.language = source.language.clone();
    target.transcript_source = source.transcript_source;
    target.key = source.key.clone();
    target.override_key = source.override_key.clone();
    target.tempo = source.tempo;
    target.key_offset = source.key_offset;
    target.is_video = source.is_video;
    target.usdx = source.usdx.clone();
    target.no_stems = source.no_stems;
}

/// Update shared, content-derived fields for every row with this hash while
/// preserving each row's own path, names, origin, and source id. Duplicate audio from
/// two libraries therefore stays two independently routable entries.
pub(crate) fn update_song_fields(file_hash: &str, song: &Song) -> Result<(), NightingaleError> {
    with_conn_mut(|conn| update_song_fields_on(conn, file_hash, song))
}

fn update_song_fields_on(
    conn: &mut SqliteConnection,
    file_hash: &str,
    song: &Song,
) -> Result<(), NightingaleError> {
    let rows = songs::table
        .filter(songs::file_hash.eq(file_hash))
        .select((songs::id, songs::payload))
        .load::<(i64, String)>(conn)?;
    conn.transaction::<_, NightingaleError, _>(|conn| {
        for (id, payload) in rows {
            let Ok(mut existing) = serde_json::from_str::<Song>(&payload) else {
                continue;
            };
            copy_mutable_fields(&mut existing, song);
            let row = NewSongRow::from_song(&existing)?;
            diesel::update(songs::table.filter(songs::id.eq(id)))
                .set((
                    songs::title.eq(&row.title),
                    songs::artist.eq(&row.artist),
                    songs::album.eq(&row.album),
                    songs::genre.eq(&row.genre),
                    songs::duration_secs.eq(row.duration_secs),
                    songs::album_art_path.eq(&row.album_art_path),
                    songs::is_analyzed.eq(row.is_analyzed),
                    songs::language.eq(&row.language),
                    songs::transcript_source.eq(&row.transcript_source),
                    songs::is_video.eq(row.is_video),
                    songs::payload.eq(&row.payload),
                ))
                .execute(conn)?;
        }
        Ok(())
    })
}

/// Swaps title and artist of every row with this hash that is not in the asked
/// state yet, so asking twice (two presses on a remote) swaps once. `false`
/// when the library has no such song.
pub(crate) fn set_names_swapped(file_hash: &str, swapped: bool) -> Result<bool, NightingaleError> {
    with_conn_mut(|conn| set_names_swapped_on(conn, file_hash, swapped))
}

fn set_names_swapped_on(
    conn: &mut SqliteConnection,
    file_hash: &str,
    swapped: bool,
) -> Result<bool, NightingaleError> {
    conn.immediate_transaction::<_, NightingaleError, _>(|conn| {
        let rows = songs::table
            .filter(songs::file_hash.eq(file_hash))
            .select((songs::id, songs::payload))
            .load::<(i64, String)>(conn)?;
        for (id, payload) in &rows {
            let mut song: Song = serde_json::from_str(payload)?;
            if song.set_names_swapped(swapped) {
                diesel::update(songs::table.filter(songs::id.eq(id)))
                    .set((
                        songs::title.eq(&song.title),
                        songs::artist.eq(&song.artist),
                        songs::payload.eq(song_to_payload(&song)?),
                    ))
                    .execute(conn)?;
            }
        }
        Ok(!rows.is_empty())
    })
}

/// Analyzed songs that play over their original mix (provided LRC or a karaoke
/// video): the only ones whose key is detected off the analysis queue.
pub(crate) fn load_original_mix_songs() -> Result<Vec<Song>, NightingaleError> {
    with_conn(|conn| {
        let payloads = songs::table
            .filter(songs::is_analyzed.eq(true))
            .filter(songs::transcript_source.eq_any(["lrc", "karaoke"]))
            .select(songs::payload)
            .load::<String>(conn)?;
        deserialize_songs(payloads)
    })
}

pub(crate) fn load_all_songs() -> Result<Vec<Song>, NightingaleError> {
    with_conn(|conn| {
        let payloads = songs::table
            .select(songs::payload)
            .order((NoCase::new(songs::artist), NoCase::new(songs::title)))
            .load::<String>(conn)?;
        deserialize_songs(payloads)
    })
}

/// One-time upgrade for rows written before `Song.source_id` existed. Fills
/// both the indexed column and the JSON payload so filters and source routing
/// agree. Remote rows can only be attributed when their provider kind is
/// unique; folder rows are attributed by path prefix.
pub(crate) fn backfill_source_ids(
    sources: &[LibrarySourceEntry],
) -> Result<usize, NightingaleError> {
    let mut updated = 0usize;
    with_conn_mut(|conn| {
        for entry in sources {
            let kind_count = sources
                .iter()
                .filter(|candidate| candidate.source.kind() == entry.source.kind())
                .count();
            let count = match &entry.source {
                crate::config::LibrarySource::Folder { path } => {
                    let mut root = path.to_string_lossy().into_owned();
                    if !root.ends_with(std::path::MAIN_SEPARATOR) {
                        root.push(std::path::MAIN_SEPARATOR);
                    }
                    diesel::sql_query(
                        "UPDATE songs SET source_id = ?, payload = json_set(payload, '$.source_id', ?) \
                         WHERE source_id IS NULL AND instr(path, ?) = 1",
                    )
                    .bind::<diesel::sql_types::Text, _>(&entry.id)
                    .bind::<diesel::sql_types::Text, _>(&entry.id)
                    .bind::<diesel::sql_types::Text, _>(&root)
                    .execute(conn)?
                }
                _ if kind_count == 1 => diesel::sql_query(
                    "UPDATE songs SET source_id = ?, payload = json_set(payload, '$.source_id', ?) \
                     WHERE source_id IS NULL \
                       AND json_extract_text(payload, '$.origin.kind') = ?",
                )
                .bind::<diesel::sql_types::Text, _>(&entry.id)
                .bind::<diesel::sql_types::Text, _>(&entry.id)
                .bind::<diesel::sql_types::Text, _>(entry.source.kind())
                .execute(conn)?,
                _ => 0,
            };
            updated += count;
        }
        Ok(updated)
    })
}

#[cfg(test)]
#[allow(clippy::unwrap_used)]
mod tests {
    use diesel::connection::SimpleConnection;

    use super::*;

    #[test]
    fn one_unreadable_row_does_not_hide_the_library() {
        let valid = r#"{"path":"/usb/a.mp3","file_hash":"a","title":"A","artist":"",
            "album":"","duration_secs":1.0,"album_art_path":null,"is_analyzed":false,
            "language":null,"is_video":false}"#;
        let songs = deserialize_songs_lossy(vec![
            valid.to_string(),
            "{\"path\":".to_string(),
            valid.replace("\"a\"", "\"b\""),
        ]);
        let hashes: Vec<_> = songs.iter().map(|song| song.file_hash.as_str()).collect();
        assert_eq!(hashes, ["a", "b"]);
    }

    fn legacy_song(path: &str) -> Song {
        let json = format!(
            r#"{{"path":"{path}","file_hash":"{path}","title":"T","artist":"",
            "album":"","duration_secs":1.0,"album_art_path":null,"is_analyzed":false,
            "language":null,"is_video":false}}"#
        );
        serde_json::from_str(&json).unwrap()
    }

    fn temp_library(name: &str) -> (SqliteConnection, std::path::PathBuf) {
        let path = std::env::temp_dir().join(format!(
            "nightingale-legacy-{name}-{}.db",
            std::process::id()
        ));
        for suffix in ["", "-wal", "-shm"] {
            let _ = std::fs::remove_file(format!("{}{suffix}", path.display()));
        }
        let conn = super::super::connection::open_connection(&path).unwrap();
        (conn, path)
    }

    fn drop_library(conn: SqliteConnection, path: &std::path::Path) {
        drop(conn);
        for suffix in ["", "-wal", "-shm"] {
            let _ = std::fs::remove_file(format!("{}{suffix}", path.display()));
        }
    }

    fn swapped_song(path: &str) -> Song {
        let mut song = legacy_song(path);
        song.title = "배치기".into();
        song.artist = "반갑습니다".into();
        song
    }

    fn names(conn: &mut SqliteConnection) -> Vec<(String, String, bool)> {
        songs::table
            .order(songs::path)
            .select((songs::title, songs::artist, songs::payload))
            .load::<(String, String, String)>(conn)
            .unwrap()
            .into_iter()
            .map(|(title, artist, payload)| {
                let song: Song = serde_json::from_str(&payload).unwrap();
                assert_eq!((&song.title, &song.artist), (&title, &artist));
                (title, artist, song.names_swapped)
            })
            .collect()
    }

    #[test]
    fn swapping_the_names_twice_in_a_row_swaps_them_once() {
        let (mut conn, path) = temp_library("swap-names");
        let row = NewSongRow::from_song(&swapped_song("/m/a.mp3")).unwrap();
        insert_song_row(&mut conn, &row).unwrap();
        let fixed = [("반갑습니다".to_string(), "배치기".to_string(), true)];

        assert!(set_names_swapped_on(&mut conn, "/m/a.mp3", true).unwrap());
        assert_eq!(names(&mut conn), fixed);
        assert!(set_names_swapped_on(&mut conn, "/m/a.mp3", true).unwrap());
        assert_eq!(names(&mut conn), fixed);

        assert!(set_names_swapped_on(&mut conn, "/m/a.mp3", false).unwrap());
        assert_eq!(
            names(&mut conn),
            [("배치기".to_string(), "반갑습니다".to_string(), false)]
        );
        assert!(!set_names_swapped_on(&mut conn, "/m/gone.mp3", true).unwrap());
        drop_library(conn, &path);
    }

    #[test]
    fn two_files_with_the_same_content_keep_their_own_titles() {
        let (mut conn, path) = temp_library("same-content");
        for name in ["노래", "노래 사본"] {
            let mut song = legacy_song(&format!("/m/{name}.mp3"));
            song.file_hash = "same".into();
            song.title = name.into();
            insert_song_row(&mut conn, &NewSongRow::from_song(&song).unwrap()).unwrap();
        }
        let mut analyzed = legacy_song("/m/노래 사본.mp3");
        analyzed.title = "노래 사본".into();
        analyzed.is_analyzed = true;
        analyzed.key = Some("Am".into());

        update_song_fields_on(&mut conn, "same", &analyzed).unwrap();

        let titles: Vec<String> = names(&mut conn).into_iter().map(|row| row.0).collect();
        assert_eq!(titles, ["노래 사본", "노래"]);
        let analyzed_rows = songs::table
            .filter(songs::is_analyzed.eq(true))
            .count()
            .get_result::<i64>(&mut conn)
            .unwrap();
        assert_eq!(analyzed_rows, 2, "the analysis belongs to the content");
        drop_library(conn, &path);
    }

    #[test]
    fn songs_keep_their_settings_when_their_folder_is_moved() {
        let (mut conn, path) = temp_library("moved-folder");
        let mut song = legacy_song("/old/a.mp3");
        song.source_id = Some("old".into());
        song.key_offset = -2;
        insert_song_row(&mut conn, &NewSongRow::from_song(&song).unwrap()).unwrap();

        // The new folder's scan now finds the file elsewhere and prunes this
        // row, as after a move inside one folder.
        move_songs_to_source_on(&mut conn, "old", "new").unwrap();
        let removed = delete_songs_at_paths_on(&mut conn, "new", &["/old/a.mp3".into()]).unwrap();

        assert_eq!(removed.len(), 1);
        assert_eq!(removed[0].source_id.as_deref(), Some("new"));
        assert_eq!(removed[0].key_offset, -2);
        drop_library(conn, &path);
    }

    #[test]
    fn a_key_change_that_was_running_does_not_undo_a_swap() {
        let mut before = swapped_song("/m/a.mp3");
        let mut now = before.clone();
        now.set_names_swapped(true);

        before.key_offset = 2;
        copy_mutable_fields(&mut now, &before);

        assert_eq!(
            (now.title.as_str(), now.artist.as_str()),
            ("반갑습니다", "배치기")
        );
        assert!(now.names_swapped);
        assert_eq!(now.key_offset, 2);
    }

    #[test]
    fn a_song_already_added_does_not_keep_the_rest_of_a_scan_batch_out() {
        let (mut conn, path) = temp_library("scan-batch");
        // A Find Songs download lands while the scan walks the folder.
        let download = NewSongRow::from_song(&legacy_song("/m/b.mp3")).unwrap();
        insert_song_row(&mut conn, &download).unwrap();
        let batch: Vec<NewSongRow> = ["/m/a.mp3", "/m/b.mp3", "/m/c.mp3"]
            .iter()
            .map(|path| NewSongRow::from_song(&legacy_song(path)).unwrap())
            .collect();

        append_rows_for_scan_on(&mut conn, &batch, || true).unwrap();

        assert_eq!(paths(&mut conn), ["/m/a.mp3", "/m/b.mp3", "/m/c.mp3"]);
        drop_library(conn, &path);
    }

    fn paths(conn: &mut SqliteConnection) -> Vec<String> {
        let mut paths = songs::table
            .select(songs::path)
            .load::<String>(conn)
            .unwrap();
        paths.sort();
        paths
    }

    #[test]
    fn legacy_import_cut_off_midway_leaves_no_rows() {
        let (mut conn, path) = temp_library("cut");
        let legacy: Vec<Song> = (0..5).map(|i| legacy_song(&format!("/m/{i}.mp3"))).collect();
        let mut calls = 0;
        let result = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
            import_legacy_songs_on(&mut conn, &legacy, 2, |_| {
                calls += 1;
                if calls == 3 {
                    panic!("power cut after the second batch");
                }
            })
        }));
        assert!(result.is_err());
        // The process dies here: nothing was committed.
        drop(conn);
        let mut reopened = super::super::connection::open_connection(&path).unwrap();
        assert!(paths(&mut reopened).is_empty(), "no partial library is committed");
        drop_library(reopened, &path);
    }

    #[test]
    fn legacy_import_completes_what_an_older_cut_off_import_left() {
        let (mut conn, path) = temp_library("resume");
        let legacy: Vec<Song> = (0..5).map(|i| legacy_song(&format!("/m/{i}.mp3"))).collect();
        // An older version committed the first batch, then was killed.
        import_legacy_songs_on(&mut conn, &legacy[..2], 50, |_| {}).unwrap();

        let mut done = 0;
        let finished = import_legacy_songs_on(&mut conn, &legacy, 2, |n| done += n).unwrap();

        assert!(finished);
        assert_eq!(done, 5);
        assert_eq!(paths(&mut conn).len(), 5);
        drop_library(conn, &path);
    }

    #[test]
    fn legacy_import_leaves_a_rescanned_library_alone_and_skips_repeats() {
        let (mut conn, path) = temp_library("rescanned");
        let scanned = [legacy_song("/new/a.mp3")];
        import_legacy_songs_on(&mut conn, &scanned, 50, |_| {}).unwrap();
        let legacy = [legacy_song("/m/1.mp3"), legacy_song("/m/1.mp3")];

        assert!(!import_legacy_songs_on(&mut conn, &legacy, 50, |_| {}).unwrap());
        assert_eq!(paths(&mut conn), ["/new/a.mp3"]);

        let (mut fresh, fresh_path) = temp_library("repeats");
        assert!(import_legacy_songs_on(&mut fresh, &legacy, 50, |_| {}).unwrap());
        assert_eq!(paths(&mut fresh), ["/m/1.mp3"]);
        drop_library(conn, &path);
        drop_library(fresh, &fresh_path);
    }

    #[test]
    fn prune_returns_the_removed_songs_so_a_renamed_file_keeps_its_settings() {
        let (mut conn, path) = temp_library("renamed");
        let mut song = legacy_song("/usb/old name.mp3");
        song.source_id = Some("usb".into());
        song.key_offset = -2;
        insert_song_row(&mut conn, &NewSongRow::from_song(&song).unwrap()).unwrap();

        let removed =
            delete_songs_at_paths_on(&mut conn, "usb", &["/usb/old name.mp3".into()]).unwrap();

        assert_eq!(removed.len(), 1);
        assert_eq!(removed[0].file_hash, song.file_hash);
        assert_eq!(removed[0].key_offset, -2);
        assert!(paths(&mut conn).is_empty());
        drop_library(conn, &path);
    }

    #[test]
    fn a_song_added_while_the_folder_is_walked_is_not_pruned() {
        let (mut conn, path) = temp_library("added-mid-scan");
        let add = |conn: &mut SqliteConnection, path: &str| {
            let mut song = legacy_song(path);
            song.source_id = Some("usb".into());
            insert_song_row(conn, &NewSongRow::from_song(&song).unwrap()).unwrap();
        };
        add(&mut conn, "/usb/kept.mp3");
        add(&mut conn, "/usb/deleted.mp3");
        // The walk finds kept.mp3 only; meanwhile the song finder adds a
        // download to a folder the walk has already passed. Of the rows
        // listed before the walk, the one not found goes.
        add(&mut conn, "/usb/A/downloaded.mp4");

        delete_songs_at_paths_on(&mut conn, "usb", &["/usb/deleted.mp3".into()]).unwrap();

        assert_eq!(paths(&mut conn), ["/usb/A/downloaded.mp4", "/usb/kept.mp3"]);
        drop_library(conn, &path);
    }

    #[test]
    fn prune_handles_more_paths_than_sqlite_variables() {
        let path = std::env::temp_dir().join(format!(
            "nightingale-prune-{}.db",
            std::process::id()
        ));
        for suffix in ["", "-wal", "-shm"] {
            let _ = std::fs::remove_file(format!("{}{suffix}", path.display()));
        }
        let mut conn = super::super::connection::open_connection(&path).unwrap();
        conn.batch_execute(
            "INSERT INTO songs (path, file_hash, source_id, title, artist, album,
                duration_secs, is_analyzed, is_video, payload) VALUES
             ('/usb/a.mp3', 'a', 'usb', 'a', '', '', 1.0, 0, 0, '{}'),
             ('/usb/b.mp3', 'b', 'usb', 'b', '', '', 1.0, 0, 0, '{}'),
             ('/usb/gone.mp3', 'c', 'usb', 'c', '', '', 1.0, 0, 0, '{}'),
             ('/other/gone.mp3', 'd', 'other', 'd', '', '', 1.0, 0, 0, '{}');",
        )
        .unwrap();
        let mut stale: Vec<String> = (0..40_000).map(|i| format!("/usb/{i}.mp3")).collect();
        stale.push("/usb/gone.mp3".into());
        stale.push("/other/gone.mp3".into());

        let removed = delete_songs_at_paths_on(&mut conn, "usb", &stale).unwrap();
        assert_eq!(removed.len(), 0, "rows with an unreadable payload are not returned");

        let mut remaining: Vec<String> = songs::table
            .select(songs::path)
            .load::<String>(&mut conn)
            .unwrap();
        remaining.sort();
        assert_eq!(remaining, ["/other/gone.mp3", "/usb/a.mp3", "/usb/b.mp3"]);
        drop(conn);
        for suffix in ["", "-wal", "-shm"] {
            let _ = std::fs::remove_file(format!("{}{suffix}", path.display()));
        }
    }
}
