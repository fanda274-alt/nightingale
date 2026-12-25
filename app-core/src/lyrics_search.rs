//! Picking a song's lyrics on LRCLIB from the title and artist its file carries.
//!
//! Tags taken from music video titles rarely match LRCLIB's entry word for
//! word: "Good Day(좋은 날)" by "IU(아이유)" is filed as "좋은 날" by "IU", and
//! one strict search for the tag finds nothing. This module builds the name
//! variants to search with, plans a short list of searches, and decides which
//! result really is the same song. Lyrics found this way are registered before
//! alignment, so speech recognition is only the fallback.

use std::collections::HashSet;

use unicode_normalization::UnicodeNormalization;

/// Words that mark a bracketed part of a name as a video or release tag rather
/// than part of the song's name.
const TAG_WORDS: [&str; 30] = [
    "mv",
    "m/v",
    "official",
    "audio",
    "video",
    "lyric",
    "lyrics",
    "가사",
    "뮤직비디오",
    "4k",
    "hd",
    "hq",
    "color coded",
    "eng",
    "sub",
    "subs",
    "자막",
    "teaser",
    "visualizer",
    "performance",
    "clip",
    "음원",
    "공식",
    "remaster",
    "remastered",
    "prod",
    "feat",
    "ft",
    "with",
    "live",
];

/// Words that are only a video title's decoration even outside brackets:
/// "꿈꾸던 어른이 되었나요? / Lyrics / 가사", "IM CHANG JUNG | K-pop",
/// a file name "밤편지 Lyrics 가사". A part of the name made of these words
/// alone is dropped (see [`drop_decoration`]).
const DECORATION_WORDS: [&str; 20] = [
    "mv",
    "m/v",
    "official",
    "audio",
    "video",
    "lyric",
    "lyrics",
    "가사",
    "뮤직비디오",
    "4k",
    "hd",
    "hq",
    "자막",
    "visualizer",
    "음원",
    "공식",
    "k-pop",
    "kpop",
    "가사포함",
    "lyricvideo",
];

/// Separators a video title puts between the song's name and its tags.
const SECTION_SEPARATORS: [&str; 4] = [" / ", "|", "｜", " ／ "];

/// Trailing words that mark a featured artist; everything from them on is
/// dropped when searching.
const FEATURE_MARKERS: [&str; 5] = [" feat.", " feat ", " ft.", " ft ", " featuring "];

const OPENERS: [char; 10] = ['(', '[', '{', '【', '「', '『', '<', '〈', '《', '（'];
const CLOSERS: [char; 10] = [')', ']', '}', '】', '」', '』', '>', '〉', '》', '）'];

/// Most searches one lookup sends to LRCLIB.
pub(crate) const MAX_SEARCHES: usize = 10;

/// A score at or below this is the same title, the same artist and nearly the
/// same length; no further search can find a better match.
pub(crate) const GOOD_ENOUGH: i64 = 60;

/// LRCLIB's line timings are sent to the analyzer as alignment windows only
/// when the entry is this close in length to the file. The analyzer checks
/// them against the vocals and moves them by the shift it finds (an intro the
/// file adds, a music video skit, say) or drops them when they don't fit
/// (`lrc_sync.py`), so this only rules out entries too different to be the
/// same recording.
const WINDOW_DURATION_TOLERANCE_SECS: f64 = 20.0;

/// How far a match by the same artist may differ in length. Music videos often
/// run longer than the track itself.
const SAME_ARTIST_MAX_DELTA_SECS: f64 = 90.0;

/// How far a match by another (or an unknown) artist may differ in length.
const OTHER_ARTIST_MAX_DELTA_SECS: f64 = 15.0;
/// Largest length difference for taking a result on its own when the artist
/// only partly matches or is unknown.
const AUTO_PICK_LOOSE_DELTA_SECS: f64 = 3.0;

/// Words in a bracketed or trailing part of a name ("Butter (Hotter Remix)",
/// "좋은 날 (Live)", "봄날 - Acoustic Ver.") that mark another recording of the
/// song than the one its plain name stands for. NetEase marks them in Chinese
/// too: "(伴奏)" accompaniment, "(现场)" live, "(DJ版)" or any other "…版"
/// version.
const VERSION_WORDS: [&str; 25] = [
    "live",
    "remix",
    "mix",
    "ver",
    "version",
    "acoustic",
    "inst",
    "instrumental",
    "mr",
    "karaoke",
    "edit",
    "demo",
    "unplugged",
    "sped up",
    "slowed",
    "라이브",
    "리믹스",
    "버전",
    "어쿠스틱",
    "반주",
    "remake",
    "리메이크",
    "伴奏",
    "现场",
    "版",
];

/// Words that mark a version sung in another language, whose lyrics are not
/// the song's ("Spring Day (Japanese ver.)", NetEase's "Ditto (中文版)").
const LANGUAGE_WORDS: [&str; 17] = [
    "japanese",
    "english",
    "chinese",
    "korean",
    "일본어",
    "영어",
    "중국어",
    "한국어",
    "中文",
    "国语",
    "粤语",
    "日语",
    "日文",
    "英文",
    "英语",
    "韩语",
    "韩文",
];

/// Extra cost of a result that is another version of the song than the file,
/// so the plain entry is preferred and a version never ends the search early.
const OTHER_VERSION_COST: i64 = 400;

/// What one song is searched by.
#[derive(Debug, Clone, PartialEq)]
pub(crate) struct SongQuery {
    pub titles: Vec<String>,
    pub artists: Vec<String>,
    pub album: String,
    pub duration_secs: f64,
    /// Version and language words of the name as tagged (see
    /// [`version_marks`]), before tags such as "(Live)" are cleaned away.
    pub marks: Vec<&'static str>,
}

impl SongQuery {
    pub(crate) fn new(title: &str, artist: &str, album: &str, duration_secs: f64) -> Self {
        let mut artists = if is_unknown_artist(artist) {
            Vec::new()
        } else {
            artist_variants(artist)
        };
        // The artist beside the title is no part of the song's name.
        let titles = match title_beside_artist(title, &artists) {
            Some((song, singer)) => {
                if artists.is_empty() {
                    artists = artist_variants(&singer);
                }
                name_variants(&song)
            }
            None => name_variants(title),
        };
        Self {
            titles,
            artists,
            album: album.to_string(),
            duration_secs,
            marks: version_marks(title),
        }
    }

    pub(crate) fn is_searchable(&self) -> bool {
        !self.titles.is_empty()
    }

    /// Takes in the song's other names that another lyrics site listed for
    /// a sure match ("Good Day" for "좋은 날"), so LRCLIB results under them
    /// count as this song.
    pub(crate) fn add_names(&mut self, titles: &[String], artists: &[String]) {
        let mut seen: HashSet<String> = self.titles.iter().map(|t| normalize_key(t)).collect();
        for title in titles {
            for name in name_variants(title) {
                push_unique(&mut self.titles, &mut seen, name);
            }
        }
        if self.artists.is_empty() {
            return;
        }
        let mut seen: HashSet<String> = self.artists.iter().map(|a| normalize_key(a)).collect();
        for artist in artists {
            for name in artist_variants(artist) {
                push_unique(&mut self.artists, &mut seen, name);
            }
        }
    }
}

/// The title and the artist of a name that carries both, "좋은 날 - IU" or
/// "[MV] 아이유 - 좋은 날" (a file name, a music video's title), when one side
/// is the song's artist (`artists`) or, with no artist tagged, a known artist.
fn title_beside_artist(title: &str, artists: &[String]) -> Option<(String, String)> {
    let clean = clean_name(title);
    let (left, right) = [" - ", " – "]
        .iter()
        .find_map(|sep| clean.split_once(sep))?;
    [(left, right), (right, left)]
        .into_iter()
        .find(|&(song, singer)| {
            let names = artist_variants(singer);
            let is_artist = if artists.is_empty() {
                names.iter().any(|n| known_artist_names(n).next().is_some())
            } else {
                name_rank(artists, &names) == Some(0)
            };
            is_artist && !normalize_key(song).is_empty()
        })
        .map(|(song, singer)| (tidy(song), tidy(singer)))
}

/// One result as far as matching is concerned.
#[derive(Debug, Clone, Copy)]
pub(crate) struct Found<'a> {
    pub track: &'a str,
    pub artist: &'a str,
    pub album: &'a str,
    pub duration_secs: f64,
    pub has_synced: bool,
}

fn is_unknown_artist(artist: &str) -> bool {
    let key = normalize_key(artist);
    key.is_empty() || key == "unknownartist" || key == "unknown" || key == "알수없음"
}

/// NFKC-folded, lower-cased letters and digits only: the form names are
/// compared in.
pub(crate) fn normalize_key(text: &str) -> String {
    text.nfkc()
        .flat_map(char::to_lowercase)
        .filter(|c| c.is_alphanumeric())
        .collect()
}

fn has_tag_word(inner: &str) -> bool {
    has_word(inner, &TAG_WORDS)
}

/// Whether `text` holds one of `words`, an ASCII word only as a whole word.
fn has_word(text: &str, words: &[&str]) -> bool {
    let lower = text.to_lowercase();
    words.iter().any(|word| {
        if word.is_ascii() {
            lower.match_indices(word).any(|(at, _)| {
                let before = lower[..at].chars().next_back();
                let after = lower[at + word.len()..].chars().next();
                !before.is_some_and(|c| c.is_ascii_alphanumeric())
                    && !after.is_some_and(|c| c.is_ascii_alphanumeric())
            })
        } else {
            lower.contains(word)
        }
    })
}

/// The version and language words in the decorated part of a name: from its
/// first bracket or " - " on, so a title such as "Live Your Life" has none.
pub(crate) fn version_marks(name: &str) -> Vec<&'static str> {
    let text: String = name.nfkc().collect();
    let start = [
        text.find(|c: char| OPENERS.contains(&c)),
        text.find(" - "),
        text.find(" – "),
    ]
    .into_iter()
    .flatten()
    .min();
    let Some(start) = start else {
        return Vec::new();
    };
    let decoration = &text[start..];
    VERSION_WORDS
        .iter()
        .chain(LANGUAGE_WORDS.iter())
        .copied()
        .filter(|word| has_word(decoration, &[word]))
        .collect()
}

/// `Some(true)` when the result is sung in another language than the file,
/// `Some(false)` when it is only another version (live, remix …), `None`
/// when it is the same version.
fn other_version(query: &SongQuery, found: &Found<'_>) -> Option<bool> {
    let theirs = version_marks(found.track);
    let language = |marks: &[&'static str]| {
        let mut words: Vec<&'static str> = marks
            .iter()
            .copied()
            .filter(|w| LANGUAGE_WORDS.contains(w))
            .collect();
        words.sort_unstable();
        words
    };
    if language(&query.marks) != language(&theirs) {
        return Some(true);
    }
    theirs
        .iter()
        .any(|w| !query.marks.contains(w))
        .then_some(false)
}

/// Byte ranges of bracketed groups (`(…)`, `[…]`, `【…】` …), outermost
/// only, in order.
fn bracket_groups(text: &str) -> Vec<(usize, usize)> {
    let mut groups = Vec::new();
    let mut open: Option<usize> = None;
    for (at, c) in text.char_indices() {
        if OPENERS.contains(&c) {
            if open.is_none() {
                open = Some(at);
            }
        } else if CLOSERS.contains(&c)
            && let Some(start) = open.take()
        {
            groups.push((start, at + c.len_utf8()));
        }
    }
    groups
}

fn remove_ranges(text: &str, ranges: &[(usize, usize)]) -> String {
    let mut out = String::with_capacity(text.len());
    let mut from = 0;
    for &(start, end) in ranges {
        out.push_str(&text[from..start]);
        out.push(' ');
        from = end;
    }
    out.push_str(&text[from..]);
    out
}

fn tidy(text: &str) -> String {
    text.split_whitespace()
        .collect::<Vec<_>>()
        .join(" ")
        .trim_matches(|c: char| " -_|·/:~".contains(c))
        .to_string()
}

/// The name with video tags, featured artists and stray separators removed.
pub(crate) fn clean_name(name: &str) -> String {
    let text: String = name.nfkc().collect();
    let tags: Vec<_> = bracket_groups(&text)
        .into_iter()
        .filter(|&(start, end)| has_tag_word(&text[start..end]))
        .collect();
    let mut text = remove_ranges(&text, &tags);

    let lower = text.to_lowercase();
    if let Some(cut) = FEATURE_MARKERS
        .iter()
        .filter_map(|marker| lower.find(marker))
        .min()
        && text.is_char_boundary(cut)
    {
        text.truncate(cut);
    }
    drop_decoration(&tidy(&text))
}

/// Whether `part` is made only of [`DECORATION_WORDS`] ("Lyrics", "K-pop",
/// "Official MV").
fn is_decoration(part: &str) -> bool {
    let words: Vec<String> = part
        .split_whitespace()
        .map(|w| w.trim_matches(|c: char| !c.is_alphanumeric()).to_lowercase())
        .filter(|w| !w.is_empty())
        .collect();
    !words.is_empty() && words.iter().all(|w| DECORATION_WORDS.contains(&w.as_str()))
}

/// The name without the decoration a video title adds outside brackets:
/// whole sections after a separator ("… / Lyrics / 가사", "… | K-pop") and
/// trailing tag words ("… Lyrics 가사"). Sections that are names stay, joined
/// by " - " so a title beside its artist is still found. A name that is only
/// decoration is left as it is.
fn drop_decoration(text: &str) -> String {
    let mut parts: Vec<&str> = vec![text];
    for sep in SECTION_SEPARATORS {
        parts = parts.iter().flat_map(|p| p.split(sep)).collect();
    }
    let kept: Vec<&str> = parts
        .iter()
        .copied()
        .filter(|p| !is_decoration(p) && !normalize_key(p).is_empty())
        .collect();
    if kept.is_empty() {
        return text.to_string();
    }
    let joined = if kept.len() == parts.len() {
        text.to_string()
    } else {
        kept.iter().copied().map(tidy).collect::<Vec<_>>().join(" - ")
    };

    let mut words: Vec<&str> = joined.split_whitespace().collect();
    while words.len() > 1
        && let Some(&last) = words.last()
        && (is_decoration(last) || normalize_key(last).is_empty())
    {
        words.pop();
    }
    tidy(&words.join(" "))
}

fn push_unique(out: &mut Vec<String>, seen: &mut HashSet<String>, name: String) {
    let key = normalize_key(&name);
    if !key.is_empty() && seen.insert(key) {
        out.push(name);
    }
}

/// Names to search a title by, best first: the cleaned name, then for a
/// two-language name such as "Good Day(좋은 날)" each language on its own, then
/// the name with every bracketed part removed.
pub(crate) fn name_variants(name: &str) -> Vec<String> {
    let mut out = Vec::new();
    let mut seen = HashSet::new();
    let clean = clean_name(name);
    if clean.is_empty() {
        return out;
    }
    push_unique(&mut out, &mut seen, clean.clone());

    let groups = bracket_groups(&clean);
    if let Some(&(start, end)) = groups.last() {
        let open_len = clean[start..].chars().next().map_or(1, char::len_utf8);
        let close_len = clean[..end].chars().next_back().map_or(1, char::len_utf8);
        let inner = tidy(&clean[start + open_len..end - close_len]);
        let outside = tidy(&remove_ranges(&clean, &[(start, end)]));
        if !inner.is_empty() && !outside.is_empty() {
            push_unique(&mut out, &mut seen, outside);
            push_unique(&mut out, &mut seen, inner);
        }
    }
    if !groups.is_empty() {
        push_unique(&mut out, &mut seen, tidy(&remove_ranges(&clean, &groups)));
    }
    out
}

/// Names to search an artist by: like [`name_variants`], plus the first of
/// several credited artists ("A, B", "A & B", "A x B").
pub(crate) fn artist_variants(artist: &str) -> Vec<String> {
    // A known artist's name is one name: "(여자)아이들" is not "여자" and
    // "아이들", "TOMORROW X TOGETHER" not "TOMORROW".
    let own_names = |name: &str| {
        if known_artist_names(name).next().is_some() {
            vec![clean_name(name)]
        } else {
            name_variants(name)
        }
    };
    let mut out = Vec::new();
    let mut seen = HashSet::new();
    for name in own_names(artist) {
        push_unique(&mut out, &mut seen, name);
    }
    let clean = clean_name(artist);
    let lower = clean.to_lowercase();
    let known_spans: Vec<(usize, usize)> = KNOWN_ARTISTS
        .iter()
        .flat_map(|row| row.iter())
        .filter_map(|name| {
            let name = name.to_lowercase();
            lower.find(&name).map(|at| (at, at + name.len()))
        })
        .collect();
    let first_cut = [",", " & ", " x ", " × ", " and ", "/"]
        .iter()
        .flat_map(|sep| lower.match_indices(sep).map(|(at, _)| at))
        .filter(|&at| {
            !known_spans
                .iter()
                .any(|&(start, end)| start < at && at < end)
        })
        .min();
    if let Some(cut) = first_cut.filter(|&cut| clean.is_char_boundary(cut)) {
        for name in own_names(&clean[..cut]) {
            push_unique(&mut out, &mut seen, name);
        }
    }
    let found: Vec<String> = out.clone();
    for name in found {
        for other in known_artist_names(&name) {
            push_unique(&mut out, &mut seen, (*other).to_string());
        }
    }
    out
}

/// Korean and English names of artists that song files and lyrics sites
/// often tag differently ("아이유" on a file, "IU" on LRCLIB). Each row is one
/// artist.
const KNOWN_ARTISTS: &[&[&str]] = &[
    &["아이유", "IU"],
    &["방탄소년단", "BTS"],
    &["블랙핑크", "BLACKPINK"],
    &["트와이스", "TWICE"],
    &["빅뱅", "BIGBANG"],
    &["소녀시대", "Girls' Generation", "SNSD"],
    &["엑소", "EXO"],
    &["레드벨벳", "Red Velvet"],
    &["뉴진스", "NewJeans"],
    &["아이브", "IVE"],
    &["르세라핌", "LE SSERAFIM"],
    &["에스파", "aespa"],
    &["세븐틴", "SEVENTEEN"],
    &["악뮤", "악동뮤지션", "AKMU"],
    &["마마무", "MAMAMOO"],
    &["태연", "TAEYEON"],
    &["지드래곤", "G-DRAGON"],
    &["싸이", "PSY"],
    &["임영웅", "Lim Young Woong"],
    &["볼빨간사춘기", "BOL4", "Bolbbalgan4"],
    &["여자아이들", "(여자)아이들", "(G)I-DLE", "i-dle"],
    &["있지", "ITZY"],
    &["스트레이 키즈", "Stray Kids"],
    &["샤이니", "SHINee"],
    &["슈퍼주니어", "Super Junior"],
    &["동방신기", "TVXQ!", "TVXQ"],
    &["투애니원", "2NE1"],
    &["원더걸스", "Wonder Girls"],
    &["카라", "KARA"],
    &["에일리", "Ailee"],
    &["백예린", "Yerin Baek"],
    &["성시경", "Sung Si Kyung"],
    &["이적", "Lee Juck"],
    &["윤하", "YOUNHA"],
    &["잔나비", "JANNABI"],
    &["십센치", "10cm"],
    &["폴킴", "Paul Kim"],
    &["멜로망스", "MeloMance"],
    &["아이콘", "iKON"],
    &["위너", "WINNER"],
    &["에픽하이", "Epik High"],
    &["다비치", "DAVICHI"],
    &["거미", "GUMMY"],
    &["박효신", "Park Hyo Shin"],
    &["김범수", "Kim Bum Soo"],
    &["이선희", "Lee Sun Hee"],
    &["브라운아이드소울", "Brown Eyed Soul"],
    &["엔시티 드림", "NCT DREAM"],
    &["엔시티 127", "NCT 127"],
    &["더보이즈", "THE BOYZ"],
    &["오마이걸", "OH MY GIRL"],
    &["에이핑크", "Apink"],
    &["우주소녀", "WJSN"],
    &["씨엔블루", "CNBLUE"],
    &["데이식스", "DAY6"],
    &["엔믹스", "NMIXX"],
    &["케플러", "Kep1er"],
    &["투모로우바이투게더", "TOMORROW X TOGETHER", "TXT"],
    &["엔하이픈", "ENHYPEN"],
    &["청하", "CHUNG HA"],
    &["선미", "SUNMI"],
    &["화사", "Hwa Sa"],
    &["헤이즈", "Heize"],
    &["이하이", "LEE HI"],
    &["로이킴", "Roy Kim"],
    &["정승환", "Jung Seung Hwan"],
    &["김연우", "Kim Yeon Woo"],
    &["이무진", "Lee Mujin"],
    &["장범준", "Jang Beom June"],
    &["버스커 버스커", "Busker Busker"],
    &["검정치마", "The Black Skirts"],
    &["혁오", "HYUKOH"],
    &["자우림", "Jaurim"],
    &["넬", "NELL"],
    &["체리필터", "Cherry Filter"],
    &["신승훈", "Shin Seung Hun"],
    &["조용필", "Cho Yong Pil"],
    &["김광석", "Kim Kwang Seok"],
];

/// The other names of a known artist ([`KNOWN_ARTISTS`]), compared in
/// [`normalize_key`] form.
fn known_artist_names(name: &str) -> impl Iterator<Item = &'static &'static str> {
    let key = normalize_key(name);
    KNOWN_ARTISTS
        .iter()
        .copied()
        .filter(move |row| !key.is_empty() && row.iter().any(|n| normalize_key(n) == key))
        .flat_map(|row| row.iter())
}

/// A name's [`normalize_key`] letters, with whether a word break (a space or
/// a mark) came before each letter and after the last one.
fn key_letters(name: &str) -> (Vec<char>, Vec<bool>) {
    let mut letters = Vec::new();
    let mut breaks = vec![true];
    let mut gap = false;
    for c in name.nfkc().flat_map(char::to_lowercase) {
        if c.is_alphanumeric() {
            if !letters.is_empty() {
                breaks.push(gap);
            }
            letters.push(c);
            gap = false;
        } else {
            gap = true;
        }
    }
    breaks.push(true);
    (letters, breaks)
}

/// Letters of scripts written with spaces between words, where a name joined
/// to more letters is part of another word ("IU" in "Julius").
fn spaced_letter(c: char) -> bool {
    c.is_ascii_alphanumeric() || ('\u{C0}'..='\u{24F}').contains(&c)
}

/// Whether `short` (at least two letters) is in `long`, not as part of a
/// longer Latin word: "IU" is in "IU 아이유" but not in "Julius", "Ailee" not
/// in "Hailee". Hangul has no reliable spaces, so "좋은날" is in "좋은날이야".
fn contains_name(short: &[char], (long, breaks): &(Vec<char>, Vec<bool>)) -> bool {
    let n = short.len();
    if n < 2 || n > long.len() {
        return false;
    }
    let joined = |a: char, b: char| spaced_letter(a) && spaced_letter(b);
    (0..=long.len() - n).any(|start| {
        let end = start + n;
        long[start..end] == *short
            && (breaks[start] || !joined(long[start - 1], long[start]))
            && (breaks[end] || !joined(long[end - 1], long[end]))
    })
}

/// 0 when one of our names equals one of theirs, 1 when one contains the other
/// (at least two letters, whole words in Latin script), `None` when they
/// share nothing.
fn name_rank(ours: &[String], theirs: &[String]) -> Option<u8> {
    let ours: Vec<(Vec<char>, Vec<bool>)> = ours.iter().map(|n| key_letters(n)).collect();
    let theirs: Vec<(Vec<char>, Vec<bool>)> = theirs.iter().map(|n| key_letters(n)).collect();
    if ours.iter().any(|a| theirs.iter().any(|b| a.0 == b.0)) {
        return Some(0);
    }
    let contains = ours.iter().any(|a| {
        theirs.iter().any(|b| {
            if a.0.len() <= b.0.len() {
                contains_name(&a.0, b)
            } else {
                contains_name(&b.0, a)
            }
        })
    });
    contains.then_some(1)
}

/// Whether `artist` is, by its exact name, one of `artists`.
pub(crate) fn artist_named(artists: &[String], artist: &str) -> bool {
    name_rank(artists, &artist_variants(artist)) == Some(0)
}

/// Whether a scored result is sure enough to be registered without anyone
/// choosing it. Looser matches stay in the editor's list only, because a
/// wrong song's lyrics are worse than transcribing the vocals.
pub(crate) fn auto_pick_ok(query: &SongQuery, found: &Found<'_>) -> bool {
    if name_rank(&query.titles, &name_variants(found.track)) != Some(0)
        || other_version(query, found) == Some(true)
    {
        return false;
    }
    let delta = (query.duration_secs > 0.0 && found.duration_secs > 0.0)
        .then(|| (query.duration_secs - found.duration_secs).abs());
    let artist = if query.artists.is_empty() {
        None
    } else {
        name_rank(&query.artists, &artist_variants(found.artist))
    };
    match artist {
        Some(0) => true,
        Some(_) => delta.is_some_and(|d| d <= AUTO_PICK_LOOSE_DELTA_SECS),
        None => {
            found.has_synced
                && delta.is_some_and(|d| d <= AUTO_PICK_LOOSE_DELTA_SECS)
                && !named_apart_in_hangul(&query.artists, found.artist)
                && !named_apart_from_known(&query.artists, found.artist)
                && !named_apart_in_latin(&query.artists, found.artist)
        }
    }
}

/// Whether one of our artist names is a known artist's ([`KNOWN_ARTISTS`])
/// and `theirs` (sharing nothing with ours, checked by the caller) is written
/// in Hangul or Latin letters: the known artist's names in both are then
/// among ours, so the result is another singer's song of the same name
/// ("Dynamite" by "Taio Cruz" for "방탄소년단"). A name in Chinese
/// characters ("少女时代" on NetEase) may still be the same artist.
fn named_apart_from_known(ours: &[String], theirs: &str) -> bool {
    ours.iter().any(|n| known_artist_names(n).next().is_some())
        && theirs
            .chars()
            .filter(|c| c.is_alphabetic())
            .all(|c| spaced_letter(c) || is_hangul(c))
}

fn is_hangul(c: char) -> bool {
    matches!(
        c,
        '\u{AC00}'..='\u{D7A3}' | '\u{1100}'..='\u{11FF}' | '\u{3130}'..='\u{318F}'
    )
}

fn has_hangul(name: &str) -> bool {
    name.chars().any(is_hangul)
}

/// Whether both sides name their artist in Hangul, and the names (checked
/// by the caller) share nothing: another singer for sure ("벤" for
/// "방탄소년단", a trot cover by "이찬원" of "임영웅"'s song), not the same
/// singer written in another script ("Han Dong Geun" for "한동근").
fn named_apart_in_hangul(ours: &[String], theirs: &str) -> bool {
    ours.iter().any(|n| has_hangul(n)) && artist_variants(theirs).iter().any(|n| has_hangul(n))
}

/// Whether one of our artist names is written in Hangul and `theirs` only in
/// Latin letters that cannot be a romanization of it: another singer
/// ("BEVY MACO" or "Halsoon" for "이기찬", seen with "감기"), not the same
/// one spelled out ("Lee Ki Chan", "Han Dong Geun" for "한동근").
fn named_apart_in_latin(ours_names: &[String], theirs: &str) -> bool {
    let ours: Vec<Vec<usize>> = ours_names
        .iter()
        .filter_map(|n| hangul_initials(n))
        .collect();
    if ours.is_empty()
        || has_hangul(theirs)
        || !theirs
            .chars()
            .filter(|c| c.is_alphabetic())
            .all(spaced_letter)
    {
        return false;
    }
    // One of several credited artists may be ours under another name
    // ("HIGH4 & IU" for "하이포, 아이유").
    let lower = theirs.to_lowercase();
    let credited = [
        ",", " & ", " x ", " × ", " and ", "/", " feat. ", " feat ", " ft. ",
    ]
    .iter()
    .fold(vec![lower.as_str()], |parts, sep| {
        parts.iter().flat_map(|p| p.split(sep)).collect()
    });
    if credited
        .iter()
        .any(|part| name_rank(ours_names, &artist_variants(part.trim())).is_some())
    {
        return false;
    }
    !artist_variants(theirs).iter().any(|name| {
        let letters: Vec<u8> = name
            .to_lowercase()
            .bytes()
            .filter(u8::is_ascii_lowercase)
            .collect();
        ours.iter().any(|initials| spells_out(initials, &letters))
    })
}

/// The initial consonant (0 = ㄱ … 18 = ㅎ) of each syllable of `name`, when
/// it is all Hangul syllables (spaces aside).
fn hangul_initials(name: &str) -> Option<Vec<usize>> {
    let mut out = Vec::new();
    for c in name.chars().filter(|c| !c.is_whitespace()) {
        let code = u32::from(c);
        if !(0xAC00..=0xD7A3).contains(&code) {
            return None;
        }
        out.push(usize::try_from((code - 0xAC00) / 588).ok()?);
    }
    (!out.is_empty()).then_some(out)
}

/// How a syllable starting with each initial consonant may begin when
/// romanized, in any common spelling ("Lee", "Yi" for 이; "Choi" for 최).
/// `""` (ㅇ) is a syllable starting with its vowel.
const ROMAN_STARTS: [&[&str]; 19] = [
    &["g", "k"],
    &["kk", "gg", "k", "g"],
    &["n"],
    &["d", "t"],
    &["tt", "dd", "t", "d"],
    &["r", "l", "n"],
    &["m"],
    &["b", "p"],
    &["pp", "bb", "p", "b"],
    &["s"],
    &["ss", "s"],
    &["", "l", "r"],
    &["j", "ch", "z"],
    &["jj", "j", "ch"],
    &["ch", "c"],
    &["k"],
    &["t"],
    &["p", "f"],
    &["h"],
];

/// Longest romanized syllable ("jjeong", "ssang" fit).
const ROMAN_SYLLABLE_MAX: usize = 7;

fn roman_vowel(b: u8) -> bool {
    matches!(b, b'a' | b'e' | b'i' | b'o' | b'u' | b'y' | b'w')
}

/// Whether `letters` (lowercase, no spaces) split into one piece per
/// syllable, each starting the way its initial allows and holding a vowel.
fn spells_out(initials: &[usize], letters: &[u8]) -> bool {
    let Some((&first, rest)) = initials.split_first() else {
        return letters.is_empty();
    };
    let starts = ROMAN_STARTS.get(first).copied().unwrap_or(&[]);
    starts.iter().any(|start| {
        let start = start.as_bytes();
        if !letters.starts_with(start)
            || (start.is_empty() && !letters.first().is_some_and(|&b| roman_vowel(b)))
        {
            return false;
        }
        let ends = start.len().max(1)..=letters.len().min(ROMAN_SYLLABLE_MAX);
        ends.into_iter().any(|end| {
            (rest.is_empty() == (end == letters.len()))
                && letters[start.len()..end].iter().any(|&b| roman_vowel(b))
                && spells_out(rest, &letters[end..])
        })
    })
}

/// Lower is better; `None` means the result is not this song.
pub(crate) fn score(query: &SongQuery, found: &Found<'_>) -> Option<i64> {
    let title = name_rank(&query.titles, &name_variants(found.track))?;
    let delta = (query.duration_secs > 0.0 && found.duration_secs > 0.0)
        .then(|| (query.duration_secs - found.duration_secs).abs());

    let artist = if query.artists.is_empty() {
        None
    } else {
        name_rank(&query.artists, &artist_variants(found.artist))
    };

    let artist_cost = match artist {
        Some(rank) => {
            if delta.is_some_and(|d| d > SAME_ARTIST_MAX_DELTA_SECS) {
                return None;
            }
            i64::from(rank) * 150
        }
        // Another or an unknown artist: only the very same title at the very
        // same length counts, so a different song with a common title is not
        // taken.
        None => {
            if title != 0 || !delta.is_some_and(|d| d <= OTHER_ARTIST_MAX_DELTA_SECS) {
                return None;
            }
            1000
        }
    };

    let duration_cost = delta.map_or(200, |d| (d * 10.0).round() as i64);
    let synced_bonus = if found.has_synced { -20 } else { 0 };
    let album_bonus =
        if !query.album.is_empty() && normalize_key(&query.album) == normalize_key(found.album) {
            -30
        } else {
            0
        };

    let version_cost = if other_version(query, found).is_some() {
        OTHER_VERSION_COST
    } else {
        0
    };

    Some(
        i64::from(title) * 300
            + artist_cost
            + duration_cost
            + synced_bonus
            + album_bonus
            + version_cost,
    )
}

/// The searches to send, best first, at most [`MAX_SEARCHES`]. Each is a list
/// of query parameters for LRCLIB's `/api/search`:
///
/// 1. each title name with the artist as tagged,
/// 2. the single-language names of title and artist together ("좋은 날" +
///    "IU"), since a two-language tag rarely matches as a whole,
/// 3. one free-text search of artist and title,
/// 4. a Korean title with spaces run together ("눈물샤워"),
/// 5. the title alone, which only counts when the length also matches.
pub(crate) fn search_plan(query: &SongQuery) -> Vec<Vec<(&'static str, String)>> {
    let mut plan: Vec<Vec<(&'static str, String)>> = Vec::new();
    let push = |plan: &mut Vec<Vec<(&'static str, String)>>, params| {
        if !plan.contains(&params) {
            plan.push(params);
        }
    };
    let fields = |title: &String, artist: &String| {
        vec![
            ("track_name", title.clone()),
            ("artist_name", artist.clone()),
        ]
    };

    let titles: Vec<&String> = query.titles.iter().take(3).collect();
    // The split names, or the only name when there is nothing to split.
    let short_titles: Vec<&String> = if titles.len() > 1 {
        titles[1..].to_vec()
    } else {
        titles.clone()
    };

    if let Some(artist) = query.artists.first() {
        for title in &titles {
            push(&mut plan, fields(title, artist));
        }
        let mut pairs = 0;
        for artist in query.artists.iter().skip(1).take(2) {
            for title in &short_titles {
                if pairs < 4 {
                    push(&mut plan, fields(title, artist));
                    pairs += 1;
                }
            }
        }
        if let Some(title) = titles.first() {
            push(&mut plan, vec![("q", format!("{artist} {title}"))]);
        }
        // LRCLIB matches words as written: "눈물 샤워" finds nothing where the
        // song is listed as "눈물샤워", so a spaced Korean title is also
        // searched run together.
        if let Some(title) = titles
            .first()
            .filter(|t| has_hangul(t) && t.contains(char::is_whitespace))
        {
            let joined: String = title.chars().filter(|c| !c.is_whitespace()).collect();
            push(&mut plan, vec![("q", joined)]);
        }
    }
    for title in titles.iter().rev().take(2) {
        push(&mut plan, vec![("track_name", (*title).clone())]);
    }

    plan.truncate(MAX_SEARCHES);
    plan
}

/// LRCLIB searches by the other names another lyrics site listed for the
/// song: each other title with the artist as listed there, then as tagged,
/// then alone.
pub(crate) fn alias_plan(
    query: &SongQuery,
    titles: &[String],
    artists: &[String],
) -> Vec<Vec<(&'static str, String)>> {
    let mut plan: Vec<Vec<(&'static str, String)>> = Vec::new();
    let mut seen_titles = HashSet::new();
    let titles: Vec<String> = titles
        .iter()
        .flat_map(|t| name_variants(t).into_iter().take(1))
        .filter(|t| seen_titles.insert(normalize_key(t)))
        .take(2)
        .collect();
    let mut seen_artists = HashSet::new();
    let artist_names: Vec<String> = artists
        .iter()
        .flat_map(|a| artist_variants(a))
        .chain(query.artists.iter().cloned())
        .filter(|a| seen_artists.insert(normalize_key(a)))
        .take(2)
        .collect();
    for title in &titles {
        for artist in &artist_names {
            let params = vec![
                ("track_name", title.clone()),
                ("artist_name", artist.clone()),
            ];
            if !plan.contains(&params) {
                plan.push(params);
            }
        }
    }
    for title in &titles {
        plan.push(vec![("track_name", title.clone())]);
    }
    plan
}

/// Share of a typed search that a result's title and artist must cover for
/// its length to count as this song's: "아이유 좋은 날" is covered by "좋은 날"
/// by "아이유", but "아이유 좋은 날 official audio" is left to the results'
/// own lengths.
const TYPED_QUERY_COVERAGE: f64 = 0.7;
/// Lengths of the same song on LRCLIB that are this close are one length.
const SAME_SONG_LENGTH_SECS: f64 = 2.0;

/// How much of the typed search (`query_key`, already [`normalize_key`]ed)
/// one title and artist cover, both found in it without overlapping, or
/// `None` when either is missing.
fn typed_coverage(query_key: &str, title: &str, artist: &str) -> Option<f64> {
    let mut best: Option<f64> = None;
    for title in name_variants(title).iter().map(|n| normalize_key(n)) {
        if title.chars().count() < 2 {
            continue;
        }
        let Some(at) = query_key.find(&title) else {
            continue;
        };
        let rest = format!("{}{}", &query_key[..at], &query_key[at + title.len()..]);
        for artist in artist_variants(artist).iter().map(|n| normalize_key(n)) {
            if artist.chars().count() < 2 || is_unknown_artist(&artist) || !rest.contains(&artist) {
                continue;
            }
            let covered = (title.chars().count() + artist.chars().count()) as f64
                / query_key.chars().count() as f64;
            best = Some(best.map_or(covered, |b: f64| b.max(covered)));
        }
    }
    best
}

/// The song's length for a search the user typed ("아이유 좋은 날"), from
/// LRCLIB results as (track, artist, length in seconds), or `None` unless one
/// length is clearly the song's: only results whose title and artist are both
/// in the search and cover most of it count, and their lengths must agree
/// (LRCLIB often lists the same recording a few times) or one length must
/// have at least twice the entries of any other. The song finder only uses
/// it to choose between the lengths its YouTube results have.
pub(crate) fn typed_song_length<'a>(
    query: &str,
    results: impl IntoIterator<Item = (&'a str, &'a str, f64)>,
) -> Option<f64> {
    let query_key = normalize_key(query);
    if query_key.is_empty() {
        return None;
    }
    let mut lengths: Vec<f64> = results
        .into_iter()
        .filter(|&(_, _, secs)| secs.is_finite() && secs > 0.0)
        .filter(|&(title, artist, _)| {
            typed_coverage(&query_key, title, artist).is_some_and(|c| c >= TYPED_QUERY_COVERAGE)
        })
        .map(|(_, _, secs)| secs)
        .collect();
    if lengths.is_empty() {
        return None;
    }
    lengths.sort_by(f64::total_cmp);
    let near = |secs: f64| {
        lengths
            .iter()
            .filter(|&&other| (other - secs).abs() <= SAME_SONG_LENGTH_SECS)
            .count()
    };
    let counts: Vec<usize> = lengths.iter().map(|&secs| near(secs)).collect();
    let most = counts.iter().copied().max()?;
    let top: Vec<f64> = lengths
        .iter()
        .zip(&counts)
        .filter(|&(_, &count)| count == most)
        .map(|(&secs, _)| secs)
        .collect();
    let length = top[(top.len() - 1) / 2];
    let rival = lengths
        .iter()
        .zip(&counts)
        .filter(|&(&secs, _)| (secs - length).abs() > 2.0 * SAME_SONG_LENGTH_SECS)
        .map(|(_, &count)| count)
        .max()
        .unwrap_or(0);
    (rival == 0 || most >= 2 * rival).then(|| (length * 10.0).round() / 10.0)
}

/// Whether LRCLIB's line timings can be trusted for this file: only when the
/// entry is as long as the file.
pub(crate) fn windows_fit(found_duration_secs: f64, song_duration_secs: f64) -> bool {
    found_duration_secs > 0.0
        && song_duration_secs > 0.0
        && (found_duration_secs - song_duration_secs).abs() <= WINDOW_DURATION_TOLERANCE_SECS
}

/// The language the lyrics are written in, when their script says so plainly:
/// "ko" when Hangul is at least about half of what is sung, "ja" for text
/// with kana. Alignment then uses the right model even when the singing
/// opens in English. A Hangul syllable is sung as one syllable while English
/// spends about three letters on one, so a K-pop song with English lines is
/// weighed by syllables, not letters: by letters even a quarter of English
/// would outweigh its Hangul.
pub(crate) fn script_language<S: AsRef<str>>(lines: &[S]) -> Option<&'static str> {
    let (mut letters, mut hangul, mut kana) = (0usize, 0usize, 0usize);
    for c in lines.iter().flat_map(|l| l.as_ref().chars()) {
        if !c.is_alphabetic() {
            continue;
        }
        letters += 1;
        if is_hangul(c) {
            hangul += 1;
        } else if is_kana(c) {
            kana += 1;
        }
    }
    if letters == 0 {
        None
    } else if hangul > 0 && hangul * 3 >= letters - hangul && hangul >= kana {
        Some("ko")
    } else if kana * 10 >= letters {
        Some("ja")
    } else {
        None
    }
}

fn is_kana(c: char) -> bool {
    matches!(c, '\u{3040}'..='\u{30FF}')
}

fn is_han(c: char) -> bool {
    matches!(c, '\u{4E00}'..='\u{9FFF}' | '\u{3400}'..='\u{4DBF}' | '\u{F900}'..='\u{FAFF}')
}

/// Whether lyrics could be sung in `language` at all: Korean lyrics have
/// Hangul, Japanese kana or kanji, Chinese Han characters. A language stored
/// from an earlier analysis that the lyrics' script rules out (a Korean song
/// whose lyrics are now its English version) would align every word with a
/// model that has none of its letters.
pub(crate) fn script_fits_language<S: AsRef<str>>(lines: &[S], language: &str) -> bool {
    let has = |wanted: fn(char) -> bool| lines.iter().any(|l| l.as_ref().chars().any(wanted));
    match language.trim().to_ascii_lowercase().as_str() {
        "ko" => has(is_hangul),
        "ja" => has(|c| is_kana(c) || is_han(c)),
        "zh" | "yue" => has(is_han),
        _ => true,
    }
}

/// Whether the lyrics hold any Hangul or kana.
pub(crate) fn script_has_korean_or_japanese<S: AsRef<str>>(lines: &[S]) -> bool {
    lines
        .iter()
        .flat_map(|l| l.as_ref().chars())
        .any(|c| is_hangul(c) || is_kana(c))
}

/// Whether `latin` reads as a romanization of the Korean line `korean`
/// ("어쩜 이렇게 하늘은" / "eojjeom ireoke haneureun"): Latin letters only,
/// beginning with the same sound, and about one vowel group (a, eo, ae, ui, …)
/// for each Hangul syllable.
/// English words of the Korean line ("Baby") are not counted on either side.
fn romanizes(korean: &str, latin: &str) -> bool {
    let syllables = korean
        .chars()
        .filter(|c| ('\u{AC00}'..='\u{D7A3}').contains(c))
        .count();
    if syllables < 2
        || !latin.chars().any(char::is_alphabetic)
        || latin
            .chars()
            .any(|c| c.is_alphabetic() && !(c.is_ascii_alphabetic() || "ŏŭŎŬ".contains(c)))
    {
        return false;
    }
    let korean_words: HashSet<String> = korean
        .split(|c: char| !c.is_ascii_alphabetic())
        .filter(|w| !w.is_empty())
        .map(str::to_lowercase)
        .collect();
    let words: Vec<String> = latin
        .split(|c: char| !c.is_alphabetic())
        .map(str::to_lowercase)
        .filter(|w| !w.is_empty() && !korean_words.contains(w))
        .collect();
    // An English line often has as many syllables, but seldom this sound.
    if !words.first().is_some_and(|word| starts_like(korean, word)) {
        return false;
    }
    let mut groups = 0;
    for word in words {
        let mut in_vowel = false;
        for c in word.chars() {
            let vowel = "aeiouŏŭ".contains(c);
            if vowel && !in_vowel {
                groups += 1;
            }
            in_vowel = vowel;
        }
    }
    // Vowels of neighbouring syllables run together ("아이" is "ai"), so a
    // romanization has somewhat fewer groups than syllables, never many more.
    groups * 10 >= syllables * 6 && groups <= syllables + 1 + syllables / 4
}

/// Whether `word` (lowercase) begins the way the first Hangul syllable of
/// `korean` is romanized.
fn starts_like(korean: &str, word: &str) -> bool {
    let initial = korean
        .chars()
        .find(|c| ('\u{AC00}'..='\u{D7A3}').contains(c))
        .and_then(|c| hangul_initials(&c.to_string())?.first().copied());
    let starts = initial.and_then(|i| ROMAN_STARTS.get(i)).copied();
    starts.unwrap_or(&[]).iter().any(|start| {
        word.starts_with(start)
            && (!start.is_empty() || word.starts_with(|c| "aeiouywŏŭ".contains(c)))
    })
}

/// Which lines are a romanization written under the Korean line before them,
/// on lyrics that put one under each line. Taken only when most Korean
/// lines have one, so an English line that happens to follow a Korean line
/// in a song is never taken for one.
pub(crate) fn romanization_lines<S: AsRef<str>>(lines: &[S]) -> Vec<bool> {
    let mut marks = vec![false; lines.len()];
    let has_hangul = |text: &str| text.chars().any(|c| ('\u{AC00}'..='\u{D7A3}').contains(&c));
    let korean_lines = lines.iter().filter(|l| has_hangul(l.as_ref())).count();
    let mut found = 0;
    for i in 1..lines.len() {
        if !marks[i - 1] && romanizes(lines[i - 1].as_ref(), lines[i].as_ref()) {
            marks[i] = true;
            found += 1;
        }
    }
    if found >= 3 && found * 3 >= korean_lines * 2 {
        marks
    } else {
        vec![false; lines.len()]
    }
}

#[cfg(test)]
mod tests {
    use super::{
        Found, GOOD_ENOUGH, MAX_SEARCHES, SongQuery, alias_plan, artist_variants, auto_pick_ok,
        clean_name, hangul_initials, name_variants, normalize_key, romanization_lines, score,
        script_fits_language, script_language, search_plan, spells_out, typed_song_length,
        windows_fit,
    };
    use unicode_normalization::UnicodeNormalization;

    fn found<'a>(track: &'a str, artist: &'a str, duration_secs: f64) -> Found<'a> {
        Found {
            track,
            artist,
            album: "",
            duration_secs,
            has_synced: false,
        }
    }

    #[test]
    fn clean_name_drops_video_tags_and_features() {
        assert_eq!(
            clean_name("Good Day(좋은 날) (Official Video)"),
            "Good Day(좋은 날)"
        );
        assert_eq!(clean_name("[MV] 밤편지"), "밤편지");
        assert_eq!(clean_name("Love wins all [가사]"), "Love wins all");
        assert_eq!(clean_name("Celebrity feat. Somebody"), "Celebrity");
        assert_eq!(clean_name("Hype Boy (Prod. 250)"), "Hype Boy");
        // "Lovelive" is a word of its own, not the tag "live".
        assert_eq!(clean_name("Song (Lovelive)"), "Song (Lovelive)");
    }

    #[test]
    fn clean_name_drops_decoration_outside_brackets() {
        assert_eq!(
            clean_name("꿈꾸던 어른이 되었나요? / Lyrics / 가사"),
            "꿈꾸던 어른이 되었나요?"
        );
        assert_eq!(clean_name("IM CHANG JUNG | K-pop"), "IM CHANG JUNG");
        assert_eq!(
            clean_name("꿈꾸던 어른이 되었나요 Lyrics 가사"),
            "꿈꾸던 어른이 되었나요"
        );
        assert_eq!(clean_name("좋은 날 / 아이유 | Official MV"), "좋은 날 - 아이유");
        // Names are kept: separators without tags, a one-word title.
        assert_eq!(clean_name("AC / DC"), "AC / DC");
        assert_eq!(clean_name("Video"), "Video");
        assert_eq!(clean_name("Lyrics / 가사"), "Lyrics / 가사");
    }

    #[test]
    fn two_language_titles_search_each_language() {
        assert_eq!(
            name_variants("Good Day(좋은 날)"),
            vec!["Good Day(좋은 날)", "Good Day", "좋은 날"]
        );
        assert_eq!(name_variants("밤편지"), vec!["밤편지"]);
        assert!(name_variants("  (Official MV) ").is_empty());
    }

    #[test]
    fn artist_variants_split_languages_and_credits() {
        assert_eq!(
            artist_variants("IU(아이유)"),
            vec!["IU(아이유)", "IU", "아이유"]
        );
        assert_eq!(
            artist_variants("BTS (방탄소년단), Halsey"),
            vec![
                "BTS (방탄소년단), Halsey",
                "BTS , Halsey",
                "방탄소년단",
                "BTS (방탄소년단)",
                "BTS"
            ]
        );
    }

    #[test]
    fn only_a_sure_match_is_taken_without_asking() {
        let query = SongQuery::new("사랑", "IU", "", 200.0);
        // Same artist, title only contained: listed, never registered by itself.
        assert!(!auto_pick_ok(&query, &found("사랑이 잘", "IU", 230.0)));
        assert!(auto_pick_ok(&query, &found("사랑", "IU", 230.0)));
        // Unknown artist: needs synced lyrics and nearly the same length.
        let unknown = SongQuery::new("Stay", "", "", 200.0);
        assert!(!auto_pick_ok(&unknown, &found("Stay", "Someone", 201.0)));
        let synced = Found {
            has_synced: true,
            ..found("Stay", "Someone", 201.0)
        };
        assert!(auto_pick_ok(&unknown, &synced));
    }

    #[test]
    fn music_video_tags_find_the_plain_entry() {
        let query = SongQuery::new("Good Day(좋은 날)", "IU(아이유)", "", 233.0);
        let exact = score(&query, &found("좋은 날", "IU", 233.0));
        assert!(exact.is_some_and(|s| s <= GOOD_ENOUGH));
        let english = score(&query, &found("Good Day", "IU", 233.0));
        assert!(english.is_some_and(|s| s <= GOOD_ENOUGH));
    }

    #[test]
    fn longer_music_video_still_matches_the_same_artist() {
        let query = SongQuery::new("밤편지", "아이유", "", 300.0);
        assert!(score(&query, &found("밤편지", "IU (아이유)", 253.0)).is_some());
        // But not a whole different length.
        assert!(score(&query, &found("밤편지", "아이유", 120.0)).is_none());
    }

    #[test]
    fn other_artists_need_the_same_title_and_length() {
        let query = SongQuery::new("Spring Day", "BTS", "", 274.0);
        assert!(score(&query, &found("Spring Day", "Someone Else", 300.0)).is_none());
        assert!(score(&query, &found("Spring Day", "Someone Else", 276.0)).is_some());
        assert!(score(&query, &found("Spring Day Remix", "Someone Else", 274.0)).is_none());
    }

    #[test]
    fn different_title_is_never_taken() {
        let query = SongQuery::new("좋은 날", "IU", "", 233.0);
        assert!(score(&query, &found("너의 의미", "IU", 233.0)).is_none());
    }

    #[test]
    fn unknown_artist_searches_by_title_but_checks_length() {
        let query = SongQuery::new("좋은 날", "Unknown Artist", "", 233.0);
        assert!(query.artists.is_empty());
        assert!(score(&query, &found("좋은 날", "IU", 234.0)).is_some());
        assert!(score(&query, &found("좋은 날", "IU", 180.0)).is_none());
    }

    #[test]
    fn closer_length_and_synced_lyrics_rank_first() {
        let query = SongQuery::new("좋은 날", "IU", "", 233.0);
        let near = score(&query, &found("좋은 날", "IU", 234.0));
        let far = score(&query, &found("좋은 날", "IU", 250.0));
        assert!(near < far);
        let synced = Found {
            has_synced: true,
            ..found("좋은 날", "IU", 234.0)
        };
        assert!(score(&query, &synced) < near);
    }

    #[test]
    fn plan_tries_each_language_then_free_text_then_title_alone() {
        let query = SongQuery::new("Good Day(좋은 날)", "IU(아이유)", "", 233.0);
        let plan = search_plan(&query);
        assert!(plan.len() <= MAX_SEARCHES);
        assert_eq!(
            plan[0],
            vec![
                ("track_name", "Good Day(좋은 날)".to_string()),
                ("artist_name", "IU(아이유)".to_string())
            ]
        );
        assert!(plan.contains(&vec![
            ("track_name", "좋은 날".to_string()),
            ("artist_name", "IU".to_string())
        ]));
        assert!(plan.contains(&vec![("q", "IU(아이유) Good Day(좋은 날)".to_string())]));
        assert!(plan.contains(&vec![("track_name", "좋은 날".to_string())]));
        let unique: std::collections::HashSet<_> = plan.iter().collect();
        assert_eq!(unique.len(), plan.len());
    }

    #[test]
    fn plan_also_searches_a_spaced_korean_title_run_together() {
        let plan = search_plan(&SongQuery::new("눈물 샤워", "배치기", "", 236.0));
        assert!(
            plan.contains(&vec![("q", "눈물샤워".to_string())]),
            "{plan:?}"
        );
        let plan = search_plan(&SongQuery::new("Stay With Me", "Sam Smith", "", 172.0));
        assert!(!plan.contains(&vec![("q", "StayWithMe".to_string())]));
    }

    #[test]
    fn plan_without_artist_searches_titles_only() {
        let query = SongQuery::new("좋은 날", "Unknown Artist", "", 0.0);
        assert_eq!(
            search_plan(&query),
            vec![vec![("track_name", "좋은 날".to_string())]]
        );
        assert!(!SongQuery::new("(MV)", "IU", "", 0.0).is_searchable());
    }

    #[test]
    fn line_timings_only_for_the_same_length() {
        assert!(windows_fit(233.0, 234.5));
        assert!(windows_fit(233.0, 248.0));
        assert!(!windows_fit(233.0, 260.0));
        assert!(!windows_fit(0.0, 233.0));
    }

    #[test]
    fn lyrics_script_sets_the_language() {
        assert_eq!(
            script_language(&["Hey you", "오늘 같은 밤이면 좋겠어"]),
            Some("ko")
        );
        assert_eq!(
            script_language(&["夜に駆ける", "沈むように溶けてゆくように"]),
            Some("ja")
        );
        assert_eq!(script_language(&["Hello darkness my old friend"]), None);
        assert_eq!(script_language::<&str>(&[]), None);
        // Half the lines in English, half in Korean: a Korean song.
        assert_eq!(
            script_language(&[
                "Hey boy, look at me now",
                "오늘 밤 너에게 말할게",
                "I want you to know my heart",
                "네 곁에 있고 싶어",
            ]),
            Some("ko")
        );
        // One Korean word in an English song does not make it Korean.
        assert_eq!(
            script_language(&[
                "Hello darkness my old friend",
                "I've come to talk with you again",
                "사랑해",
            ]),
            None
        );
    }

    #[test]
    fn a_romanization_under_each_korean_line_is_found() {
        let lines = [
            "어쩜 이렇게 하늘은",
            "eojjeom ireoke haneureun",
            "더 파란 건지",
            "deo paran geonji",
            "Baby 오늘은 너와 함께",
            "Baby oneureun neowa hamkke",
            "너무 좋은 날",
            "neomu joeun nal",
            "Oh my love",
        ];
        assert_eq!(
            romanization_lines(&lines),
            vec![false, true, false, true, false, true, false, true, false]
        );
        // English lines sung between Korean ones are not a romanization.
        let sung = [
            "어쩜 이렇게 하늘은",
            "Why is the sky so blue",
            "더 파란 건지",
            "Baby you know",
            "너무 좋은 날",
            "Oh my love",
            "오늘은 너와 함께",
            "I want you",
        ];
        assert!(romanization_lines(&sung).iter().all(|m| !m));
        // Not even when each has about as many syllables as the line before.
        let answered = [
            "창밖에 비가 내려와",
            "Falling down on the window",
            "우산도 없이 걸었어",
            "Walking alone in the city",
            "그대가 보고 싶어서",
            "Missing your smile every day",
            "오늘도 잠이 안 와요",
            "Counting the stars up above",
        ];
        assert!(romanization_lines(&answered).iter().all(|m| !m));
        // Too few pairs to tell.
        assert!(
            romanization_lines(&["사랑해", "saranghae", "Hey"])
                .iter()
                .all(|m| !m)
        );
    }

    #[test]
    fn korean_song_with_english_lines_is_korean() {
        // Half the lines in English, as K-pop often has: a Hangul syllable is
        // one sung syllable, the English takes several letters for each.
        let kpop = [
            "We're on the highway tonight yeah",
            "끝없이 달려가 너에게로",
            "Hold on tight, don't let me go",
            "우리만의 세상 속으로",
            "Baby, baby, you're my everything",
            "눈부신 밤하늘 아래 춤을 춰",
        ];
        assert_eq!(script_language(&kpop), Some("ko"));
        // An English song with one Korean word stays unknown.
        let english = [
            "Under the summer rain I call your name",
            "사랑해, I'll never let you go",
            "Dancing in the moonlight all night long",
        ];
        assert_eq!(script_language(&english), None);
    }

    #[test]
    fn stored_language_must_fit_the_lyrics_script() {
        let korean = ["너의 이름을 부르면", "Oh my love"];
        let english = ["Under the summer rain I call your name"];
        assert!(script_fits_language(&korean, "ko"));
        assert!(!script_fits_language(&english, "ko"));
        assert!(!script_fits_language(&english, "ja"));
        assert!(script_fits_language(&["夜に駆ける"], "ja"));
        assert!(!script_fits_language(&korean, "zh"));
        assert!(script_fits_language(&english, "en"));
        assert!(script_fits_language(&korean, "en"));
    }

    #[test]
    fn typed_search_takes_the_length_of_its_song() {
        let results = [
            ("좋은 날", "IU (아이유)", 233.0),
            ("좋은 날", "아이유", 234.0),
            ("좋은 날 (Live)", "Someone", 260.0),
            ("Good Day", "Other Band", 199.0),
        ];
        assert_eq!(typed_song_length("아이유 좋은 날", results), Some(233.0));
        assert_eq!(typed_song_length("좋은날 IU", results), Some(233.0));
    }

    #[test]
    fn typed_search_needs_title_and_artist() {
        let results = [("좋은 날", "IU", 233.0)];
        // The title alone could be any song called "좋은 날".
        assert_eq!(typed_song_length("좋은 날", results), None);
        // Most of the search is something else.
        assert_eq!(
            typed_song_length("IU 좋은 날 3단 고음 콘서트 라이브", results),
            None
        );
        assert_eq!(typed_song_length("", results), None);
        assert_eq!(
            typed_song_length("IU 좋은 날", [("좋은 날", "IU", 0.0)]),
            None
        );
    }

    #[test]
    fn typed_search_length_must_be_clear() {
        let tie = [("Butter", "BTS", 164.0), ("Butter", "BTS", 182.0)];
        assert_eq!(typed_song_length("BTS Butter", tie), None);
        let clear = [
            ("Butter", "BTS", 164.0),
            ("Butter", "BTS", 165.0),
            ("Butter (Hotter Remix)", "BTS", 182.0),
        ];
        assert_eq!(typed_song_length("BTS Butter", clear), Some(164.0));
        let close = [
            ("Butter", "BTS", 164.0),
            ("Butter", "BTS", 165.0),
            ("Butter", "BTS", 182.0),
            ("Butter", "BTS", 183.0),
            ("Butter", "BTS", 184.0),
        ];
        assert_eq!(typed_song_length("BTS Butter", close), None);
    }

    #[test]
    fn another_language_version_is_never_taken_for_the_song() {
        let query = SongQuery::new("Spring Day", "BTS", "", 274.0);
        let japanese = Found {
            has_synced: true,
            ..found("Spring Day (Japanese ver.)", "BTS", 274.0)
        };
        let korean = found("Spring Day", "BTS", 276.0);
        assert!(!auto_pick_ok(&query, &japanese));
        assert!(score(&query, &korean) < score(&query, &japanese));
        // And the other way round: a Japanese version's file.
        let query = SongQuery::new("Spring Day (Japanese ver.)", "BTS", "", 274.0);
        assert!(!auto_pick_ok(&query, &korean));
        assert!(auto_pick_ok(&query, &japanese));
    }

    #[test]
    fn live_and_remix_entries_rank_below_the_studio_song() {
        let query = SongQuery::new("좋은 날", "IU", "", 233.0);
        let live = Found {
            has_synced: true,
            ..found("좋은 날 (Live)", "IU", 233.0)
        };
        let studio = found("좋은 날", "IU", 238.0);
        assert!(score(&query, &studio) < score(&query, &live));
        assert!(score(&query, &live).is_some_and(|s| s > GOOD_ENOUGH));
        let query = SongQuery::new("Butter", "BTS", "", 164.0);
        let remix = Found {
            has_synced: true,
            ..found("Butter (Hotter Remix)", "BTS", 164.0)
        };
        assert!(score(&query, &found("Butter", "BTS", 166.0)) < score(&query, &remix));
        // A file that is itself the remix or the live recording keeps it.
        let query = SongQuery::new("Butter (Hotter Remix)", "BTS", "", 164.0);
        assert!(score(&query, &remix).is_some_and(|s| s <= GOOD_ENOUGH));
        let query = SongQuery::new("좋은 날 (Live)", "IU", "", 233.0);
        assert!(score(&query, &live).is_some_and(|s| s <= GOOD_ENOUGH));
        // A plain word of the title is no version mark.
        let query = SongQuery::new("Live Your Life", "Someone", "", 200.0);
        assert!(
            score(&query, &found("Live Your Life", "Someone", 200.0))
                .is_some_and(|s| s <= GOOD_ENOUGH)
        );
    }

    #[test]
    fn another_korean_singers_song_of_the_same_name_is_only_listed() {
        // "봄날" by BTS against NetEase's title search, which lists every
        // "봄날" with synced lyrics: another singer's song of that name and
        // nearly that length is not taken on its own.
        let query = SongQuery::new("봄날", "방탄소년단", "", 274.0);
        let other_singer = Found {
            has_synced: true,
            ..found("봄날", "벤", 275.0)
        };
        assert!(score(&query, &other_singer).is_some());
        assert!(!auto_pick_ok(&query, &other_singer));
        // A trot cover by another singer, and a group's song by a member.
        let query = SongQuery::new("사랑은 늘 도망가", "임영웅", "", 237.0);
        let cover = Found {
            has_synced: true,
            ..found("사랑은 늘 도망가", "이찬원", 236.0)
        };
        assert!(!auto_pick_ok(&query, &cover));
        let query = SongQuery::new("Gee", "소녀시대", "", 200.0);
        let member = Found {
            has_synced: true,
            ..found("Gee", "태연", 201.0)
        };
        assert!(!auto_pick_ok(&query, &member));
        // The singer's own entry, under either name, still is.
        let own = Found {
            has_synced: true,
            ..found("봄날", "BTS (방탄소년단)", 275.0)
        };
        assert!(auto_pick_ok(
            &SongQuery::new("봄날", "방탄소년단", "", 274.0),
            &own
        ));
        // A singer named only in another script may be the same one
        // ("한동근" on the file, "Han Dong Geun" on the site).
        let romanized = Found {
            has_synced: true,
            ..found("그대라서", "Han Dong Geun", 251.0)
        };
        assert!(auto_pick_ok(
            &SongQuery::new("그대라서", "한동근", "", 250.0),
            &romanized
        ));
    }

    #[test]
    fn another_singer_named_in_latin_letters_is_only_listed() {
        // LRCLIB for "감기" by 이기찬: other singers' "감기" at nearly the
        // length of the file were taken on their own.
        let query = SongQuery::new("감기", "이기찬", "", 200.0);
        for theirs in ["BEVY MACO", "Halsoon", "ZENE THE ZILLA"] {
            let other = Found {
                has_synced: true,
                ..found("감기", theirs, 201.0)
            };
            assert!(score(&query, &other).is_some(), "{theirs}");
            assert!(!auto_pick_ok(&query, &other), "{theirs}");
        }
        // The singer's own name spelled out still is.
        for own in ["Lee Ki Chan", "Lee Ki-chan", "Yi Gi-chan", "LEE KICHAN"] {
            let found = Found {
                has_synced: true,
                ..found("감기", own, 201.0)
            };
            assert!(auto_pick_ok(&query, &found), "{own}");
        }
    }

    #[test]
    fn romanized_names_follow_the_syllables() {
        let initials = |n: &str| hangul_initials(n).expect("hangul");
        assert!(spells_out(&initials("이기찬"), b"leekichan"));
        assert!(spells_out(&initials("한동근"), b"handonggeun"));
        assert!(spells_out(&initials("아이유"), b"aiyu"));
        assert!(spells_out(&initials("최유리"), b"choiyuri"));
        assert!(!spells_out(&initials("이기찬"), b"bevymaco"));
        assert!(!spells_out(&initials("이기찬"), b"halsoon"));
        assert!(hangul_initials("IU").is_none());
    }

    #[test]
    fn chinese_marked_versions_on_netease_are_not_the_song() {
        // NetEase lists Chinese covers and other recordings of K-pop songs
        // under the same name with a Chinese mark.
        let query = SongQuery::new("Ditto", "NewJeans", "", 186.0);
        let chinese = Found {
            has_synced: true,
            ..found("Ditto (中文版)", "某歌手", 186.0)
        };
        assert!(!auto_pick_ok(&query, &chinese));
        let japanese = Found {
            has_synced: true,
            ..found("Ditto (日语版)", "NewJeans", 186.0)
        };
        assert!(!auto_pick_ok(&query, &japanese));
        let studio = found("Ditto", "NewJeans", 189.0);
        assert!(score(&query, &studio) < score(&query, &japanese));
        // Accompaniment, DJ and live versions rank below the studio entry.
        for name in [
            "Ditto (伴奏)",
            "Ditto (DJ版)",
            "Ditto (现场)",
            "Ditto (반주)",
        ] {
            let version = Found {
                has_synced: true,
                ..found(name, "NewJeans", 186.0)
            };
            assert!(score(&query, &studio) < score(&query, &version), "{name}");
        }
    }

    #[test]
    fn keys_ignore_width_case_and_punctuation() {
        assert_eq!(normalize_key("ＩＵ (아이유)!"), "iu아이유");
    }

    #[test]
    fn known_artists_match_in_either_language() {
        let names = artist_variants("아이유");
        assert!(names.iter().any(|n| n == "IU"));
        let names = artist_variants("BTS");
        assert!(names.iter().any(|n| n == "방탄소년단"));
        // An artist not in the list keeps only its own names.
        assert_eq!(artist_variants("한동근"), vec!["한동근"]);

        let query = SongQuery::new("좋은 날", "아이유", "", 234.0);
        let found = Found {
            track: "좋은 날",
            artist: "IU",
            album: "",
            duration_secs: 234.0,
            has_synced: true,
        };
        assert!(auto_pick_ok(&query, &found));
    }

    #[test]
    fn mac_jamo_width_and_spacing_forms_are_one_name() {
        let nfd: String = "좋은 날".nfd().collect();
        assert_ne!(nfd, "좋은 날");
        assert_eq!(normalize_key(&nfd), "좋은날");
        assert_eq!(normalize_key("좋은날"), normalize_key("좋은 날"));
        assert_eq!(normalize_key("ＢＴＳ（방탄소년단）"), "bts방탄소년단");
        // Compatibility jamo fold to the same letters as conjoining jamo.
        assert_eq!(normalize_key("ㅋㅋ"), normalize_key("\u{110F}\u{110F}"));
        let query = SongQuery::new(&nfd, &"아이유".nfd().collect::<String>(), "", 233.0);
        assert!(auto_pick_ok(&query, &found("좋은날", "IU", 234.0)));
        let query = SongQuery::new("밤편지 (Through the Night)", "IU", "", 253.0);
        assert!(auto_pick_ok(&query, &found("밤편지", "아이유", 253.0)));
    }

    #[test]
    fn a_short_latin_name_inside_another_word_is_not_the_artist() {
        // "IU" is in "Julius" and "Delirium", "Ailee" in "Hailee Steinfeld",
        // "PSY" in "Psychic Fever": none of them is the artist.
        for (title, ours, theirs) in [
            ("Love", "아이유", "Julius"),
            ("Love", "IU", "Delirium"),
            ("Home", "에일리", "Hailee Steinfeld"),
            ("Gentleman", "싸이", "PSYCHIC FEVER"),
        ] {
            let query = SongQuery::new(title, ours, "", 200.0);
            let other = found(title, theirs, 201.0);
            assert!(!auto_pick_ok(&query, &other), "{ours} / {theirs}");
            assert!(score(&query, &found(title, theirs, 230.0)).is_none());
        }
        // A whole word of the other name still counts as a partial match.
        let query = SongQuery::new("좋은 날", "IU", "", 233.0);
        assert!(score(&query, &found("좋은 날", "IU 아이유", 260.0)).is_some());
        assert!(auto_pick_ok(&query, &found("좋은 날", "IU 아이유", 234.0)));
        // Titles too: "Butterfly" is not "Butter".
        let query = SongQuery::new("Butter", "BTS", "", 164.0);
        assert!(score(&query, &found("Butterfly", "BTS", 230.0)).is_none());
    }

    #[test]
    fn a_known_artist_name_is_not_split_into_other_artists() {
        let names = artist_variants("TOMORROW X TOGETHER");
        assert!(!names.iter().any(|n| n == "TOMORROW"), "{names:?}");
        assert!(names.iter().any(|n| n == "투모로우바이투게더"));
        let query = SongQuery::new("Sugar Rush Ride", "TOMORROW X TOGETHER", "", 190.0);
        assert!(
            !search_plan(&query)
                .iter()
                .any(|params| params.contains(&("artist_name", "TOMORROW".to_string())))
        );
        assert!(!auto_pick_ok(
            &query,
            &found("Sugar Rush Ride", "Tomorrow", 200.0)
        ));

        let names = artist_variants("(여자)아이들");
        assert!(
            !names.iter().any(|n| n == "여자" || n == "아이들"),
            "{names:?}"
        );
        assert!(names.iter().any(|n| n == "(G)I-DLE"));
        // GFRIEND (여자친구) is another group.
        let query = SongQuery::new("Love", "(여자)아이들", "", 200.0);
        assert!(!auto_pick_ok(&query, &found("Love", "여자친구", 201.0)));
        // So is a Latin-named singer of a song of the same name and length.
        let synced = |track, artist, duration_secs| Found {
            has_synced: true,
            ..found(track, artist, duration_secs)
        };
        let query = SongQuery::new("Dynamite", "방탄소년단", "", 199.0);
        assert!(!auto_pick_ok(
            &query,
            &synced("Dynamite", "Taio Cruz", 202.0)
        ));
        assert!(score(&query, &synced("Dynamite", "Taio Cruz", 202.0)).is_some());
        // A name in Chinese characters may be the group's own.
        let query = SongQuery::new("Gee", "소녀시대", "", 200.0);
        assert!(auto_pick_ok(&query, &synced("Gee", "少女时代", 201.0)));
        // An artist not in the list may be romanized in any way.
        let query = SongQuery::new("그대라는 사치", "한동근", "", 250.0);
        assert!(auto_pick_ok(
            &query,
            &synced("그대라는 사치", "Han Dong Geun", 251.0)
        ));
        assert!(!artist_variants("(G)I-DLE").iter().any(|n| n == "G"));
        // Credited with another artist, the known name stays whole.
        let names = artist_variants("TOMORROW X TOGETHER, Jonas Brothers");
        assert!(!names.iter().any(|n| n == "TOMORROW"), "{names:?}");
        assert!(names.iter().any(|n| n == "TOMORROW X TOGETHER"));
        assert!(names.iter().any(|n| n == "TXT"));
    }

    #[test]
    fn a_title_that_carries_the_artist_finds_the_song() {
        // Tagged artist beside the title.
        let query = SongQuery::new("좋은 날 - IU", "IU", "", 233.0);
        assert_eq!(query.titles, vec!["좋은 날"]);
        assert!(auto_pick_ok(&query, &found("좋은 날", "IU", 234.0)));
        assert!(search_plan(&query).contains(&vec![
            ("track_name", "좋은 날".to_string()),
            ("artist_name", "아이유".to_string())
        ]));
        // An untagged file named "[MV] 아이유 - 좋은 날": the artist is known.
        let query = SongQuery::new("[MV] 아이유 - 좋은 날", "Unknown Artist", "", 233.0);
        assert_eq!(query.titles, vec!["좋은 날"]);
        assert!(query.artists.iter().any(|a| a == "IU"));
        assert!(auto_pick_ok(&query, &found("좋은 날", "IU", 240.0)));
        // A version after the dash is no artist.
        let query = SongQuery::new("봄날 - Acoustic Ver.", "BTS", "", 280.0);
        assert_eq!(query.titles, vec!["봄날 - Acoustic Ver."]);
        assert_eq!(query.marks, vec!["ver", "acoustic"]);
        // A two-language title beside the artist keeps both languages.
        let query = SongQuery::new("BTS - 봄날 (Spring Day)", "방탄소년단", "", 274.0);
        assert_eq!(
            query.titles,
            vec!["봄날 (Spring Day)", "봄날", "Spring Day"]
        );
        // An unknown name beside the title is left alone.
        let query = SongQuery::new("한동근 - 그대라는 사치", "Unknown Artist", "", 250.0);
        assert!(query.artists.is_empty());
        assert_eq!(query.titles, vec!["한동근 - 그대라는 사치"]);
    }

    #[test]
    fn other_names_from_another_site_widen_the_query() {
        let mut query = SongQuery::new("좋은 날", "아이유", "", 234.0);
        let found = Found {
            track: "Good Day",
            artist: "IU",
            album: "",
            duration_secs: 234.0,
            has_synced: true,
        };
        assert!(score(&query, &found).is_none());
        query.add_names(&["Good Day".to_string()], &["IU".to_string()]);
        assert!(auto_pick_ok(&query, &found));

        let plan = alias_plan(
            &SongQuery::new("좋은 날", "아이유", "", 234.0),
            &["Good Day".to_string()],
            &["IU".to_string()],
        );
        assert_eq!(
            plan[0],
            vec![
                ("track_name", "Good Day".to_string()),
                ("artist_name", "IU".to_string())
            ]
        );
        assert_eq!(
            plan.last(),
            Some(&vec![("track_name", "Good Day".to_string())])
        );
    }
}
