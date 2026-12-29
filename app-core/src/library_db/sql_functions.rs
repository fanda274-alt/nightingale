use diesel::sql_types::{BigInt, Double, Nullable, Text};
use unicode_normalization::{UnicodeNormalization, char::is_combining_mark};

pub(crate) type NullableText = Nullable<Text>;

diesel::postfix_operator!(NoCase, " COLLATE NOCASE", Text, backend: diesel::sqlite::Sqlite);
diesel::prefix_operator!(CastOpen, "CAST(", Double, backend: diesel::sqlite::Sqlite);
diesel::postfix_operator!(CastInteger, " AS INTEGER)", BigInt, backend: diesel::sqlite::Sqlite);

/// The form titles and queries are compared in: compatibility-decomposed
/// (Hangul syllables become jamo, so a syllable the IME is still composing,
/// such as "좋은ㄴ" on the way to "좋은날", already matches), accents dropped,
/// lower-cased and without whitespace, so "좋은 날" and "좋은날" find each
/// other whichever way the tag or the query is spaced. Apostrophes are left
/// out too: keyboards type "It's" where many titles say "It’s".
pub(super) fn normalize_search(input: &str) -> String {
    const APOSTROPHES: [char; 4] = ['\'', '\u{2018}', '\u{2019}', '`'];
    input
        .nfkd()
        .filter(|character| {
            !is_combining_mark(*character)
                && !character.is_whitespace()
                && !APOSTROPHES.contains(character)
        })
        .flat_map(char::to_lowercase)
        .collect()
}

const HANGUL_SYLLABLES: std::ops::RangeInclusive<u32> = 0xAC00..=0xD7A3;
/// Syllables sharing one initial consonant (21 vowels × 28 finals).
const SYLLABLES_PER_INITIAL: u32 = 21 * 28;
const CHOSEONG_FIRST: u32 = 0x1100;
const CHOSEONG_LAST: u32 = 0x1112;

/// [`normalize_search`] of `input` with every Hangul syllable reduced to its
/// initial consonant, for 초성 search: "ㅈㅇㄴ" finds "좋은날".
pub(super) fn choseong_search(input: &str) -> String {
    let initials: String = input
        .chars()
        .map(|character| {
            let code = u32::from(character);
            if HANGUL_SYLLABLES.contains(&code) {
                char::from_u32(CHOSEONG_FIRST + (code - 0xAC00) / SYLLABLES_PER_INITIAL)
                    .unwrap_or(character)
            } else {
                character
            }
        })
        .collect();
    normalize_search(&initials)
}

/// Whether a normalized query word is made only of initial consonants, as a
/// 초성 query ("ㅈㅇㄴ") is once [`normalize_search`] has decomposed it.
pub(super) fn is_choseong_query(normalized: &str) -> bool {
    !normalized.is_empty()
        && normalized
            .chars()
            .all(|character| (CHOSEONG_FIRST..=CHOSEONG_LAST).contains(&u32::from(character)))
}

diesel::define_sql_function! {
    fn search_normalize(input: Text) -> Text;
}

diesel::define_sql_function! {
    fn search_choseong(input: Text) -> Text;
}

diesel::define_sql_function! {
    fn instr(haystack: Text, needle: Text) -> BigInt;
}

diesel::define_sql_function! {
    #[sql_name = "json_extract"]
    fn json_extract_text(json: Text, path: Text) -> NullableText;
}

#[cfg(test)]
mod tests {
    use super::*;

    fn found(haystack: &str, query: &str) -> bool {
        query.split_whitespace().all(|word| {
            let word = normalize_search(word);
            normalize_search(haystack).contains(&word)
                || is_choseong_query(&word) && choseong_search(haystack).contains(&word)
        })
    }

    #[test]
    fn korean_titles_are_found_whatever_the_spacing() {
        assert!(found("좋은 날", "좋은날"));
        assert!(found("좋은날", "좋은 날"));
        assert!(found("너의 의미", "너의의미"));
        assert!(found("Love Poem", "lovepoem"));
    }

    #[test]
    fn apostrophes_match_however_they_are_typed() {
        assert!(found("It\u{2019}s Me", "It's Me"));
        assert!(found("It's Me", "It\u{2019}s Me"));
        assert!(found("It\u{2019}s Me", "Its me"));
    }

    #[test]
    fn decomposed_file_names_match_composed_queries() {
        let nfd: String = "아이유 - 좋은날".nfd().collect();
        assert!(found(&nfd, "좋은날"));
        let nfd_query: String = "좋은날".nfd().collect();
        assert!(found("아이유 - 좋은날", &nfd_query));
    }

    #[test]
    fn a_syllable_still_being_composed_matches() {
        assert!(found("좋은날", "좋은ㄴ"));
    }

    #[test]
    fn choseong_queries_match_initial_consonants() {
        assert!(found("좋은날", "ㅈㅇㄴ"));
        assert!(found("아이유 - 좋은 날", "ㅇㅇㅇ ㅈㅇㄴ"));
        assert!(found("Bad (feat. 아이유)", "ㅇㅇㅇ"));
        assert!(!found("좋은날", "ㄱㅇㄴ"));
        assert!(!is_choseong_query(&normalize_search("좋은")));
        assert!(!is_choseong_query(""));
    }
}
