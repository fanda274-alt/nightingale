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

/// "눈물샤워 (feat. 에일리)" as "눈물샤워". Other brackets stay: a live version
/// is another recording.
fn without_featured(text: &str) -> String {
    const MARKERS: [&str; 5] = ["feat.", "feat ", "ft.", "ft ", "featuring "];

    let text: String = text.nfkc().collect();
    let lower = text.to_ascii_lowercase();
    let marker = lower.match_indices([' ', '(', '[']).find(|(at, _)| {
        MARKERS
            .iter()
            .any(|marker| lower[at + 1..].starts_with(marker))
    });
    let Some((start, before)) = marker else {
        return text;
    };

    let rest = &text[start..];
    let length = if before == " " {
        rest.find(" (")
    } else {
        let mut depth = 0;
        rest.char_indices().find_map(|(at, c)| {
            match c {
                '(' | '[' => depth += 1,
                ')' | ']' => depth -= 1,
                _ => {}
            }
            (depth == 0).then_some(at + 1)
        })
    };
    format!(
        "{}{}",
        &text[..start],
        &rest[length.unwrap_or(rest.len())..]
    )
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
                .flat_map(|(artist, title)| {
                    [
                        song_key(&artist, &title),
                        song_key(&without_featured(&artist), &without_featured(&title)),
                    ]
                })
                .collect(),
        )
    }

    pub(crate) fn contains(&self, artist: &str, title: &str) -> bool {
        let variants = |text: &str| {
            let mut names = name_variants(text);
            names.extend(name_variants(&without_featured(text)));
            names
        };
        let titles = variants(title);
        variants(artist).iter().any(|artist| {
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

#[cfg(test)]
mod tests {
    use super::LibraryKeys;

    #[test]
    fn a_featured_singer_does_not_hide_a_song_we_have() {
        let keys = |artist: &str, title: &str| {
            LibraryKeys::from_pairs([(artist.to_owned(), title.to_owned())])
        };

        let library = keys("배치기", "눈물샤워 (feat. 에일리)");
        assert!(library.contains("배치기", "눈물샤워"));
        assert!(library.contains("배치기", "Shower Of Tears(눈물샤워) (Feat. Ailee(에일리))"));
        assert!(library.contains("배치기", "눈물 샤워 [ft. 에일리] "));
        assert!(library.contains("배치기 feat. 에일리", "눈물샤워"));
        assert!(keys("배치기", "눈물샤워").contains("배치기", "눈물샤워 Feat. 에일리"));

        // Another recording is another song.
        assert!(!keys("BTS", "봄날 (Live)").contains("BTS", "봄날"));
        assert!(!keys("BTS", "봄날 (feat. RM) (Live)").contains("BTS", "봄날"));
        assert!(!keys("BTS", "봄날 feat. RM (Live)").contains("BTS", "봄날"));
        assert!(!keys("이수", "Feat").contains("이수", "봄날"));
        assert!(!keys("이수", "Left. Right").contains("이수", "Le"));
    }
}
