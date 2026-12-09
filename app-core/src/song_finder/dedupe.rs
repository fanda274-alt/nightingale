//! "Already have this song?" checks shared by search results and batch jobs.

use std::collections::HashSet;

use unicode_normalization::UnicodeNormalization;

use super::types::SongFinderCandidate;

/// NFKC, lowercase, letters and digits only. Mirrors `normalize` in
/// `song_finder.py` (which strips `[\W_]+`), so "좋은 날" and "좋은날" match.
pub(crate) fn normalize_key(text: &str) -> String {
    text.nfkc()
        .flat_map(char::to_lowercase)
        .filter(|c| c.is_alphanumeric())
        .collect()
}

pub(crate) fn song_key(artist: &str, title: &str) -> String {
    format!("{}|{}", normalize_key(artist), normalize_key(title))
}

/// Artist+title keys of every song already in the library.
#[derive(Debug, Default, Clone)]
pub(crate) struct LibraryKeys(HashSet<String>);

impl LibraryKeys {
    pub(crate) fn from_pairs(pairs: impl IntoIterator<Item = (String, String)>) -> Self {
        Self(
            pairs
                .into_iter()
                .filter(|(_, title)| !normalize_key(title).is_empty())
                .map(|(artist, title)| song_key(&artist, &title))
                .collect(),
        )
    }

    pub(crate) fn contains(&self, artist: &str, title: &str) -> bool {
        !normalize_key(title).is_empty() && self.0.contains(&song_key(artist, title))
    }
}

pub(crate) fn mark_already_have(
    cands: &mut [SongFinderCandidate],
    keys: &LibraryKeys,
    downloaded_ids: &[String],
) {
    for cand in cands {
        cand.already_have = downloaded_ids.iter().any(|id| id == &cand.id)
            || keys.contains(&cand.artist, &cand.song_title);
    }
}

#[cfg(test)]
#[allow(clippy::unwrap_used)]
mod tests {
    use super::*;

    fn cand(id: &str, artist: &str, title: &str) -> SongFinderCandidate {
        SongFinderCandidate {
            id: id.into(),
            url: format!("https://www.youtube.com/watch?v={id}"),
            title: format!("{artist} - {title}"),
            channel: "ch".into(),
            duration: Some(200.0),
            views: None,
            score: 1.0,
            notes: vec![],
            artist: artist.into(),
            song_title: title.into(),
            already_have: false,
        }
    }

    #[test]
    fn normalize_key_folds_width_case_and_symbols() {
        assert_eq!(normalize_key("ＩＵ (아이유)!"), "iu아이유");
    }

    #[test]
    fn library_keys_match_ignoring_spacing() {
        let keys = LibraryKeys::from_pairs([("아이유".to_string(), "좋은 날".to_string())]);
        assert!(keys.contains("아이유", "좋은날"));
        assert!(!keys.contains("IU", "좋은 날"));
    }

    #[test]
    fn mark_already_have_uses_ids_and_keys() {
        let keys = LibraryKeys::from_pairs([("아이유".to_string(), "좋은 날".to_string())]);
        let mut cands = vec![
            cand("a", "아이유", "좋은 날"),
            cand("b", "이문세", "붉은 노을"),
            cand("c", "소녀시대", "Lion Heart"),
        ];
        mark_already_have(&mut cands, &keys, &["b".to_string()]);
        assert_eq!(
            cands.iter().map(|c| c.already_have).collect::<Vec<_>>(),
            vec![true, true, false]
        );
    }
}
