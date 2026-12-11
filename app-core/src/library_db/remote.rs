//! Helpers for songs keyed by remote `origin.item_id` values.

use std::collections::{HashMap, HashSet};
use std::path::PathBuf;

use diesel::prelude::*;

use crate::error::NightingaleError;
use crate::song::Song;

use super::connection::{with_conn, with_conn_mut};
use super::schema::songs;
use super::songs::update_song_fields;
use super::sql_functions::json_extract_text;

pub(crate) fn load_remote_item_ids(
    source_id: &str,
    kind: &str,
) -> Result<HashSet<String>, NightingaleError> {
    with_conn(|conn| {
        let ids = songs::table
            .filter(songs::source_id.eq(source_id))
            .filter(json_extract_text(songs::payload, "$.origin.kind").eq(kind))
            .select(json_extract_text(songs::payload, "$.origin.item_id"))
            .load::<Option<String>>(conn)?;
        Ok(ids.into_iter().flatten().collect())
    })
}

pub(crate) fn load_remote_cover_tags(
    source_id: &str,
    kind: &str,
) -> Result<HashMap<String, Option<String>>, NightingaleError> {
    with_conn(|conn| {
        let rows = songs::table
            .filter(songs::source_id.eq(source_id))
            .filter(json_extract_text(songs::payload, "$.origin.kind").eq(kind))
            .select((
                json_extract_text(songs::payload, "$.origin.item_id"),
                json_extract_text(songs::payload, "$.origin.cover_tag"),
            ))
            .load::<(Option<String>, Option<String>)>(conn)?;
        Ok(rows
            .into_iter()
            .filter_map(|(id, tag)| id.map(|id| (id, tag)))
            .collect())
    })
}

pub(crate) fn refresh_remote_cover_for_item<F>(
    source_id: &str,
    kind: &str,
    item_id: &str,
    fetch: F,
) -> Result<(), NightingaleError>
where
    F: FnOnce(&str) -> Option<PathBuf>,
{
    let song_row = with_conn(|conn| {
        Ok(songs::table
            .filter(songs::source_id.eq(source_id))
            .filter(json_extract_text(songs::payload, "$.origin.kind").eq(kind))
            .filter(json_extract_text(songs::payload, "$.origin.item_id").eq(item_id))
            .select((songs::file_hash, songs::payload))
            .first::<(String, String)>(conn)
            .optional()?)
    })?;
    let Some((file_hash, payload)) = song_row else {
        return Ok(());
    };
    let mut song: Song = match serde_json::from_str(&payload) {
        Ok(song) => song,
        Err(_) => return Ok(()),
    };
    let new_cover = fetch(item_id);
    if new_cover.is_none()
        && let Some(slot) = song.origin.cover_tag_mut()
    {
        *slot = None;
    }
    song.album_art_path = new_cover;
    update_song_fields(&file_hash, &song)
}

pub(crate) fn delete_remote_songs_not_in_item_ids(
    source_id: &str,
    kind: &str,
    item_ids: &[String],
) -> Result<(), NightingaleError> {
    // Diffed here, not as `item_id NOT IN (...)`: one bound parameter per
    // remote item failed with "too many SQL variables" past 32766 items, so
    // big remote libraries were never pruned.
    let keep: HashSet<&str> = item_ids.iter().map(String::as_str).collect();
    with_conn_mut(|conn| {
        conn.transaction::<_, NightingaleError, _>(|conn| {
            let stale: Vec<i64> = songs::table
                .filter(songs::source_id.eq(source_id))
                .filter(json_extract_text(songs::payload, "$.origin.kind").eq(kind))
                .select((
                    songs::id,
                    json_extract_text(songs::payload, "$.origin.item_id"),
                ))
                .load::<(i64, Option<String>)>(conn)?
                .into_iter()
                .filter(|(_, item_id)| match item_id {
                    // Matches the old SQL: with no items every row goes, and a
                    // row without an item id never compared unequal.
                    Some(item_id) => !keep.contains(item_id.as_str()),
                    None => item_ids.is_empty(),
                })
                .map(|(id, _)| id)
                .collect();
            for chunk in stale.chunks(500) {
                diesel::delete(songs::table.filter(songs::id.eq_any(chunk))).execute(conn)?;
            }
            Ok(())
        })
    })
}
