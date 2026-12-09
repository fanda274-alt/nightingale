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

/// The text itself, and for "IU(아이유)" also "IU" and "아이유": music video
/// titles often write names in two languages.
fn name_variants(text: &str) -> Vec<String> {
    let text: String = text.nfkc().collect();
    let mut variants = vec![text.clone()];
    if let (Some(open), Some(close)) = (text.find('('), text.rfind(')'))
        && open < close
    {
        let outside = format!("{}{}", &text[..open], &text[close + 1..]);
        let inside = text[open + 1..close].to_owned();
        variants.extend(
            [outside, inside]
                .into_iter()
                .filter(|variant| !normalize_key(variant).is_empty()),
        );
    }
    variants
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
        let titles = name_variants(title);
        name_variants(artist).iter().any(|artist| {
            titles.iter().any(|title| {
                !normalize_key(title).is_empty() && self.0.contains(&song_key(artist, title))
            })
        })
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
