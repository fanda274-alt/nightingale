//! The real length of a typed song, from LRCLIB, so the search can prefer the
//! upload that is the whole song. `song_finder.py` only uses it to choose
//! between lengths its YouTube results have, so a wrong length changes little.

use std::collections::HashMap;
use std::sync::mpsc;
use std::sync::{Mutex, OnceLock};
use std::time::{Duration, Instant};

use tracing::info;

use crate::lyrics_search::normalize_key;

/// The search never waits longer than this for LRCLIB; past it the song is
/// searched without a length and the lookup's answer is kept for next time.
const LOOKUP_WAIT: Duration = Duration::from_secs(5);

/// After LRCLIB failed or was too slow, searches go without a length for
/// this long instead of each waiting again.
const FAILURE_PAUSE: Duration = Duration::from_secs(120);

/// Answers kept, so searching the same song again (the list's own search, an
/// audio fallback, a retry) asks LRCLIB once.
const CACHE_SIZE: usize = 256;

fn cache() -> &'static Mutex<HashMap<String, Option<f64>>> {
    static CACHE: OnceLock<Mutex<HashMap<String, Option<f64>>>> = OnceLock::new();
    CACHE.get_or_init(|| Mutex::new(HashMap::new()))
}

fn remember(key: String, length: Option<f64>) {
    let mut cache = cache()
        .lock()
        .unwrap_or_else(std::sync::PoisonError::into_inner);
    if cache.len() >= CACHE_SIZE {
        cache.clear();
    }
    cache.insert(key, length);
}

fn last_failure() -> &'static Mutex<Option<Instant>> {
    static LAST_FAILURE: Mutex<Option<Instant>> = Mutex::new(None);
    &LAST_FAILURE
}

/// `lookup` on its own thread, waited for at most `wait`. An answer (also
/// "no clear length") is cached by `key`; a failed request is not, so a later
/// search asks again. `Err` when the lookup failed or took too long.
fn cached(key: &str) -> Option<Option<f64>> {
    cache()
        .lock()
        .unwrap_or_else(std::sync::PoisonError::into_inner)
        .get(key)
        .copied()
}

fn cached_lookup(
    key: String,
    wait: Duration,
    lookup: impl FnOnce() -> Result<Option<f64>, ()> + Send + 'static,
) -> Result<Option<f64>, ()> {
    if let Some(length) = cached(&key) {
        return Ok(length);
    }
    let (tx, rx) = mpsc::channel();
    let spawned = std::thread::Builder::new()
        .name("song-length".into())
        .spawn(move || {
            let answer = lookup();
            if let Ok(length) = answer {
                remember(key, length);
            }
            let _ = tx.send(answer);
        });
    if spawned.is_err() {
        return Err(());
    }
    rx.recv_timeout(wait).unwrap_or(Err(()))
}

/// The song's length for a typed search, when LRCLIB clearly knows it, or
/// `None` (also when LRCLIB is slow or unreachable).
pub(super) fn typed_song_length(query: &str) -> Option<f64> {
    let key = normalize_key(query);
    if key.is_empty() {
        return None;
    }
    // A known answer needs no request, so the pause after a failure does not
    // apply to it (a lookup that was too slow is usually kept by then).
    if let Some(length) = cached(&key) {
        return length;
    }
    let mut failed = last_failure()
        .lock()
        .unwrap_or_else(std::sync::PoisonError::into_inner);
    if failed.is_some_and(|at| at.elapsed() < FAILURE_PAUSE) {
        return None;
    }
    drop(failed);
    let owned = query.to_string();
    let answer = cached_lookup(key, LOOKUP_WAIT, move || {
        crate::lyrics::lrclib_typed_song_length(&owned)
    });
    info!("[song-finder] LRCLIB length for {query:?}: {answer:?}");
    failed = last_failure()
        .lock()
        .unwrap_or_else(std::sync::PoisonError::into_inner);
    *failed = answer.is_err().then(Instant::now);
    answer.ok().flatten()
}

#[cfg(test)]
mod tests {
    use std::sync::Arc;
    use std::sync::atomic::{AtomicUsize, Ordering};
    use std::time::{Duration, Instant};

    use super::{cached_lookup, last_failure, normalize_key, remember, typed_song_length};

    fn unique_key(name: &str) -> String {
        format!("{name}{:08x}", rand::random::<u32>())
    }

    #[test]
    fn an_answer_is_asked_for_once() {
        let calls = Arc::new(AtomicUsize::new(0));
        let key = unique_key("answer");
        for _ in 0..2 {
            let calls = Arc::clone(&calls);
            let length = cached_lookup(key.clone(), Duration::from_secs(5), move || {
                calls.fetch_add(1, Ordering::SeqCst);
                Ok(Some(233.0))
            });
            assert_eq!(length, Ok(Some(233.0)));
        }
        assert_eq!(calls.load(Ordering::SeqCst), 1);
    }

    #[test]
    fn a_failed_lookup_is_asked_again() {
        let calls = Arc::new(AtomicUsize::new(0));
        let key = unique_key("failed");
        for _ in 0..2 {
            let calls = Arc::clone(&calls);
            let length = cached_lookup(key.clone(), Duration::from_secs(5), move || {
                calls.fetch_add(1, Ordering::SeqCst);
                Err(())
            });
            assert_eq!(length, Err(()));
        }
        assert_eq!(calls.load(Ordering::SeqCst), 2);
    }

    #[test]
    fn a_slow_lookup_is_not_waited_for_but_kept() {
        let key = unique_key("slow");
        let started = Instant::now();
        let length = cached_lookup(key.clone(), Duration::from_millis(50), || {
            std::thread::sleep(Duration::from_millis(300));
            Ok(Some(201.0))
        });
        assert_eq!(length, Err(()));
        assert!(started.elapsed() < Duration::from_millis(250));
        std::thread::sleep(Duration::from_millis(500));
        let again = cached_lookup(key, Duration::from_millis(50), || Ok(Some(1.0)));
        assert_eq!(again, Ok(Some(201.0)));
    }

    #[test]
    fn a_known_length_is_used_during_the_failure_pause() {
        let query = unique_key("아이유 좋은 날 ");
        remember(normalize_key(&query), Some(233.0));
        *last_failure()
            .lock()
            .unwrap_or_else(std::sync::PoisonError::into_inner) = Some(Instant::now());
        assert_eq!(typed_song_length(&query), Some(233.0));
    }
}
