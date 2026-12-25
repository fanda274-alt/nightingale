//! Parser for Standard LRC (line-level timestamps) and Enhanced LRC
//! (word-level timestamps) into the transcript segment shape used by playback.
//!
//! Standard:  `[00:12.00]First line of lyrics`
//! Enhanced:  `[00:12.00]<00:12.00>I <00:12.30>see <00:12.60>trees`
//!
//! Word-level lines produce one token per `<mm:ss.xx>` tag with exact timing.
//! Line-level lines produce a single token spanning the whole line, so the
//! renderer highlights the line as a unit.

use serde::Serialize;
use unicode_normalization::UnicodeNormalization;

/// Fallback duration (seconds) for the final segment, whose end cannot be
/// derived from a following line.
const LAST_SEGMENT_SECS: f64 = 4.0;

#[derive(Debug, Clone, Serialize)]
pub(crate) struct LrcWord {
    pub word: String,
    pub start: f64,
    pub end: f64,
}

#[derive(Debug, Clone, Serialize)]
pub(crate) struct LrcSegment {
    pub text: String,
    pub start: f64,
    pub end: f64,
    pub words: Vec<LrcWord>,
}

#[derive(Debug, Clone)]
pub(crate) struct ParsedLrc {
    pub segments: Vec<LrcSegment>,
    /// Lines dropped as a translation or romanization of the line sharing
    /// their timestamp ([`drop_companion_lines`]).
    pub companions_dropped: usize,
}

/// Whether `text` has Hangul or kana, the scripts a Korean or Japanese song
/// is sung in.
fn has_hangul_or_kana(text: &str) -> bool {
    text.chars().any(|c| {
        matches!(c,
            '\u{AC00}'..='\u{D7A3}'
            | '\u{1100}'..='\u{11FF}'
            | '\u{3130}'..='\u{318F}'
            | '\u{3040}'..='\u{30FF}')
    })
}

/// Lyrics sites (and NetEase uploads) put a translation or a romanization
/// under each Korean line with the same timestamp ("[00:10.12]어쩜 이렇게
/// 하늘은" then "[00:10.12]eojjeom ireoke haneureun" or "[00:10.12]天空怎么会").
/// Two sung lines never start at the same moment, so where a line written
/// in Hangul or kana shares its timestamp with lines that are not, those
/// others are dropped. `entries` must be sorted by start; returns how many
/// were dropped.
fn drop_companion_lines(entries: &mut Vec<RawEntry>) -> usize {
    let mut keep = vec![true; entries.len()];
    let mut i = 0;
    while i < entries.len() {
        let mut j = i + 1;
        while j < entries.len() && (entries[j].start - entries[i].start).abs() < 1e-6 {
            j += 1;
        }
        let group = &entries[i..j];
        if group.len() > 1 && group.iter().any(|e| has_hangul_or_kana(&e.text)) {
            for (k, entry) in group.iter().enumerate() {
                keep[i + k] = has_hangul_or_kana(&entry.text);
            }
        }
        i = j;
    }
    let before = entries.len();
    let mut flags = keep.into_iter();
    entries.retain(|_| flags.next().unwrap_or(true));
    before - entries.len()
}

/// Intermediate per-timestamp entry before segment ends are resolved.
struct RawEntry {
    start: f64,
    text: String,
    /// `Some` when the line was enhanced (word tokens parsed from `<...>` tags).
    word_tokens: Option<Vec<(f64, String)>>,
}

/// Parse a fractional part expressed as decimal digits (e.g. `"45"` -> 0.45).
fn parse_fraction(frac: &str) -> Option<f64> {
    if frac.is_empty() {
        return Some(0.0);
    }
    if !frac.chars().all(|c| c.is_ascii_digit()) {
        return None;
    }
    let n: f64 = frac.parse().ok()?;
    let denom = 10f64.powi(frac.len() as i32);
    Some(n / denom)
}

/// Parse a timestamp body like `mm:ss.xx`, `mm:ss`, `mm:ss.xxx` or `mm:ss:xx`
/// into seconds.
fn parse_timestamp(body: &str) -> Option<f64> {
    let body = body.trim();
    let first_colon = body.find(':')?;
    let minutes: f64 = body[..first_colon].trim().parse().ok()?;
    let rest = &body[first_colon + 1..];

    let seconds = if let Some(second_colon) = rest.find(':') {
        // `mm:ss:xx` colon-decimal form.
        let ss: f64 = rest[..second_colon].trim().parse().ok()?;
        ss + parse_fraction(rest[second_colon + 1..].trim())?
    } else {
        rest.trim().parse::<f64>().ok()?
    };

    Some(minutes * 60.0 + seconds)
}

/// Split enhanced-line content on `<mm:ss.xx>` tags into `(start, text)` tokens.
/// Text before the first tag (rare) is discarded, matching common LRC tooling.
fn parse_word_tokens(content: &str) -> Vec<(f64, String)> {
    let mut tokens: Vec<(f64, String)> = Vec::new();
    let mut cur_ts: Option<f64> = None;
    let mut cur_text = String::new();
    let mut i = 0;

    while i < content.len() {
        if content[i..].starts_with('<')
            && let Some(close_rel) = content[i..].find('>')
        {
            let inner = &content[i + 1..i + close_rel];
            if let Some(ts) = parse_timestamp(inner) {
                if let Some(prev_ts) = cur_ts {
                    let text = cur_text.trim().to_string();
                    if !text.is_empty() {
                        tokens.push((prev_ts, text));
                    }
                }
                cur_text.clear();
                cur_ts = Some(ts);
                i += close_rel + 1;
                continue;
            }
        }
        let Some(ch) = content[i..].chars().next() else {
            break;
        };
        cur_text.push(ch);
        i += ch.len_utf8();
    }

    if let Some(ts) = cur_ts {
        let text = cur_text.trim().to_string();
        if !text.is_empty() {
            tokens.push((ts, text));
        }
    }

    tokens
}

/// Extract leading `[...]` tags from a line, returning the parsed line-level
/// timestamps, the remaining content, and any `[offset:...]` in milliseconds.
pub(crate) fn split_line(line: &str) -> (Vec<f64>, String, Option<f64>) {
    let mut timestamps = Vec::new();
    let mut offset_ms = None;
    // A byte-order mark (from a file saved with one, or pasted from it) is
    // not whitespace to `trim`, and would hide the line's timestamp.
    let mut rest = line.trim().trim_start_matches('\u{feff}');

    while rest.starts_with('[') {
        let Some(close) = rest.find(']') else {
            break;
        };
        let inner = &rest[1..close];
        let after = rest[close + 1..].trim_start();

        // Timestamp tags begin with a digit; metadata tags (ar/ti/offset/...)
        // begin with a letter.
        if inner.chars().next().is_some_and(|c| c.is_ascii_digit()) {
            if let Some(ts) = parse_timestamp(inner) {
                timestamps.push(ts);
            }
        } else if let Some(value) = inner.strip_prefix("offset:").or_else(|| {
            inner
                .split_once(':')
                .filter(|(k, _)| k.eq_ignore_ascii_case("offset"))
                .map(|(_, v)| v)
        }) {
            offset_ms = value.trim().parse::<f64>().ok();
        }

        rest = after;
    }

    (timestamps, rest.to_string(), offset_ms)
}

/// Parse LRC / Enhanced LRC text into ordered segments. Returns an error when
/// no timestamped lyric lines are found.
pub(crate) fn parse_lrc(text: &str) -> Result<ParsedLrc, String> {
    let mut entries: Vec<RawEntry> = Vec::new();
    // Timestamps on empty lines (e.g. a trailing `[mm:ss.xx]`) don't produce a
    // segment; they mark where the previous line's highlight should stop.
    let mut breaks: Vec<f64> = Vec::new();
    let mut offset_secs = 0.0;

    // A file from a Mac has its Hangul syllables taken apart.
    let text: String = text.nfc().collect();
    for raw_line in text.lines() {
        let (timestamps, content, offset_ms) = split_line(raw_line);
        if let Some(ms) = offset_ms {
            // A positive offset makes the lyrics come sooner (LRC convention:
            // "+ shifts time up"), so it is subtracted from every timestamp.
            offset_secs = -ms / 1000.0;
        }
        if timestamps.is_empty() {
            continue;
        }
        if content.trim().is_empty() {
            for ts in &timestamps {
                breaks.push((ts + offset_secs).max(0.0));
            }
            continue;
        }

        let word_tokens = if content.contains('<') {
            let tokens = parse_word_tokens(&content);
            if tokens.is_empty() {
                None
            } else {
                Some(tokens)
            }
        } else {
            None
        };

        // Plain display text (word tags stripped) for the segment label.
        let display_text = match &word_tokens {
            Some(tokens) => tokens
                .iter()
                .map(|(_, w)| w.as_str())
                .collect::<Vec<_>>()
                .join(" "),
            None => content.trim().to_string(),
        };

        for ts in timestamps {
            entries.push(RawEntry {
                start: (ts + offset_secs).max(0.0),
                text: display_text.clone(),
                word_tokens: word_tokens.clone(),
            });
        }
    }

    if entries.is_empty() {
        return Err("No timestamped lyric lines found in the provided LRC".to_string());
    }

    entries.sort_by(|a, b| {
        a.start
            .partial_cmp(&b.start)
            .unwrap_or(std::cmp::Ordering::Equal)
    });
    let companions_dropped = drop_companion_lines(&mut entries);

    // A segment's highlight ends at the earliest boundary after its start: the
    // next line's start or an empty-timestamp marker, whichever comes first.
    let mut boundaries: Vec<f64> = entries.iter().map(|e| e.start).collect();
    boundaries.extend(breaks.iter().copied());
    boundaries.sort_by(|a, b| a.partial_cmp(b).unwrap_or(std::cmp::Ordering::Equal));

    let mut segments = Vec::with_capacity(entries.len());

    for entry in &entries {
        let seg_start = entry.start;
        let seg_end = boundaries
            .iter()
            .copied()
            .find(|&b| b > seg_start + 1e-6)
            .unwrap_or(seg_start + LAST_SEGMENT_SECS);

        let words = match &entry.word_tokens {
            Some(tokens) => {
                let mut words = Vec::with_capacity(tokens.len());
                for (i, (start, word)) in tokens.iter().enumerate() {
                    let start = (start + offset_secs).max(0.0);
                    let end = tokens
                        .get(i + 1)
                        .map(|(next, _)| (next + offset_secs).max(start))
                        .unwrap_or(seg_end.max(start));
                    words.push(LrcWord {
                        word: word.clone(),
                        start,
                        end,
                    });
                }
                words
            }
            None => vec![LrcWord {
                word: entry.text.clone(),
                start: seg_start,
                end: seg_end,
            }],
        };

        segments.push(LrcSegment {
            text: entry.text.clone(),
            start: seg_start,
            end: seg_end,
            words,
        });
    }

    Ok(ParsedLrc {
        segments,
        companions_dropped,
    })
}

#[cfg(test)]
#[allow(clippy::unwrap_used)]
mod tests {
    use super::parse_lrc;

    #[test]
    fn positive_offset_makes_lines_sooner() {
        let parsed = parse_lrc("[offset:+500]\n[00:10.00]하나\n[00:12.00]둘\n").unwrap();
        assert!((parsed.segments[0].start - 9.5).abs() < 1e-9);
        assert!((parsed.segments[1].start - 11.5).abs() < 1e-9);
        let parsed = parse_lrc("[offset:-250]\n[00:10.00]하나\n").unwrap();
        assert!((parsed.segments[0].start - 10.25).abs() < 1e-9);
    }

    #[test]
    fn repeated_and_unordered_timestamps_become_ordered_lines() {
        let parsed = parse_lrc("[00:30.00][00:10.00]후렴\n[00:20.00]절\n[00:25.00]\n").unwrap();
        let starts: Vec<f64> = parsed.segments.iter().map(|s| s.start).collect();
        assert_eq!(starts, vec![10.0, 20.0, 30.0]);
        assert_eq!(parsed.segments[0].text, "후렴");
        // The empty timestamp ends the line before it.
        assert!((parsed.segments[1].end - 25.0).abs() < 1e-9);
    }

    #[test]
    fn translation_or_romanization_under_a_korean_line_is_not_a_sung_line() {
        let parsed = parse_lrc(
            "[00:10.12]어쩜 이렇게 하늘은\n[00:10.12]eojjeom ireoke haneureun\n\
             [00:14.50]Baby 더 파란 건지\n[00:14.50]宝贝 天空为何更蓝\n\
             [00:18.00]Oh my love\n[00:21.00]\n",
        )
        .unwrap();
        let texts: Vec<&str> = parsed.segments.iter().map(|s| s.text.as_str()).collect();
        // A line with no Korean of its own and no twin at its timestamp
        // ("Oh my love") is still sung.
        assert_eq!(
            texts,
            vec!["어쩜 이렇게 하늘은", "Baby 더 파란 건지", "Oh my love"]
        );
        assert_eq!(parsed.companions_dropped, 2);
        assert!((parsed.segments[0].end - 14.5).abs() < 1e-9);
        // Two English lines at one timestamp (no Korean line to keep) stay.
        let parsed = parse_lrc("[00:05.00]Hey\n[00:05.00]Ho\n").unwrap();
        assert_eq!(parsed.segments.len(), 2);
        assert_eq!(parsed.companions_dropped, 0);
    }

    #[test]
    fn a_byte_order_mark_does_not_hide_the_first_line() {
        let parsed = parse_lrc("\u{feff}[00:01.00]첫 줄\r\n[00:03.00]둘째 줄\r\n").unwrap();
        let texts: Vec<&str> = parsed.segments.iter().map(|s| s.text.as_str()).collect();
        assert_eq!(texts, vec!["첫 줄", "둘째 줄"]);
        assert!((parsed.segments[0].start - 1.0).abs() < 1e-9);
    }
}
