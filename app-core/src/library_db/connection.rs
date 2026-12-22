//! Process-wide SQLite connection guard.
//!
//! `LIBRARY_DB` is a `OnceLock<Mutex<SqliteConnection>>` set by
//! [`super::init_library`] and re-pointable by [`super::reconnect_library_at_root`].
//! Every operation goes through [`with_conn`] so the mutex scope stays tight.

use std::path::Path;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Mutex, MutexGuard, OnceLock};

use diesel::connection::{AnsiTransactionManager, SimpleConnection, TransactionManager};
use diesel::prelude::*;
use diesel::result::Error as DieselError;
use diesel::sqlite::SqliteConnection;

use crate::error::NightingaleError;

use super::migrations::{configure, run_migrations};
use super::sql_functions::{
    choseong_search, normalize_search, search_choseong_utils, search_normalize_utils,
};

static LIBRARY_DB: OnceLock<Mutex<SqliteConnection>> = OnceLock::new();

/// Set when [`open_connection_recovering`] had to start a new `songs.db`.
static REPLACED_CORRUPT_DATABASE: AtomicBool = AtomicBool::new(false);

/// Whether a corrupt `songs.db` was replaced by an empty one since the last
/// call, so the startup can scan the configured sources again.
pub(super) fn take_replaced_corrupt_database() -> bool {
    REPLACED_CORRUPT_DATABASE.swap(false, Ordering::SeqCst)
}

pub(super) fn is_initialised() -> bool {
    LIBRARY_DB.get().is_some()
}

pub(super) fn install(conn: SqliteConnection) -> Result<(), NightingaleError> {
    LIBRARY_DB
        .set(Mutex::new(conn))
        .map_err(|_| NightingaleError::from("library db already initialized"))
}

pub(super) fn replace_or_install(conn: SqliteConnection) -> Result<(), String> {
    if let Some(existing) = LIBRARY_DB.get() {
        // The old connection is thrown away, so whatever a panic left in it
        // does not matter.
        let mut guard = existing
            .lock()
            .unwrap_or_else(std::sync::PoisonError::into_inner);
        existing.clear_poison();
        *guard = conn;
        return Ok(());
    }
    LIBRARY_DB
        .set(Mutex::new(conn))
        .map_err(|_| "failed initializing library db connection".to_string())
}

pub(super) fn database_url(path: &Path) -> Result<String, NightingaleError> {
    if let Some(path) = path.to_str() {
        return Ok(path.to_string());
    }

    #[cfg(unix)]
    {
        use std::os::unix::ffi::OsStrExt;

        let mut url = String::from("file:");
        for byte in path.as_os_str().as_bytes() {
            if byte.is_ascii_alphanumeric() || matches!(byte, b'/' | b'.' | b'-' | b'_' | b'~') {
                url.push(char::from(*byte));
            } else {
                use std::fmt::Write;
                write!(url, "%{byte:02X}")
                    .map_err(|error| NightingaleError::from(error.to_string()))?;
            }
        }
        Ok(url)
    }

    #[cfg(not(unix))]
    Err(NightingaleError::from(
        "library db path cannot be represented as UTF-8",
    ))
}

pub(super) fn open_connection(path: &Path) -> Result<SqliteConnection, NightingaleError> {
    if let Some(parent) = path.parent() {
        std::fs::create_dir_all(parent)?;
    }
    let database_url = database_url(path)?;
    let mut conn = SqliteConnection::establish(&database_url)?;
    search_normalize_utils::register_impl(&mut conn, |input: String| normalize_search(&input))?;
    search_choseong_utils::register_impl(&mut conn, |input: String| choseong_search(&input))?;
    configure(&mut conn)?;
    run_migrations(&mut conn)?;
    Ok(conn)
}

/// [`open_connection`] for the start of the app. A `songs.db` that SQLite says is not a
/// database or is malformed (a power cut on a disk that ignored the flush, a
/// file cut short by a copy) is moved aside with its `-wal`/`-shm` files and a
/// new, empty one is made. The app used to fail to start at all; now it
/// starts, the song files and analysis caches are untouched, and a rescan of
/// the library folder (kept in `config.json`) brings the songs back. The old
/// file stays next to it as `songs.db.corrupt-<time>` for recovery.
///
/// The `-wal` file is then written into `songs.db`. SQLite does that by itself
/// only once the file reaches 4 MB or the connection is closed cleanly, so a
/// small library lived in `songs.db-wal` alone: a copy of `songs.db` was empty,
/// and one damaged block in the `-wal` lost every song.
pub(super) fn open_connection_recovering(
    path: &Path,
) -> Result<SqliteConnection, NightingaleError> {
    let mut conn = open_or_replace(path)?;
    if let Err(error) = conn.batch_execute("PRAGMA wal_checkpoint(TRUNCATE)") {
        tracing::warn!("[library_db] could not write the -wal file into songs.db: {error}");
    }
    Ok(conn)
}

fn open_or_replace(path: &Path) -> Result<SqliteConnection, NightingaleError> {
    match open_connection(path) {
        Err(error) if is_corrupt_database(&error) && path.is_file() => {
            tracing::warn!(
                "[library_db] {} is unreadable ({error}); starting a new one",
                path.display()
            );
            set_aside_corrupt_database(path)?;
            let conn = open_connection(path)?;
            REPLACED_CORRUPT_DATABASE.store(true, Ordering::SeqCst);
            Ok(conn)
        }
        result => result,
    }
}

fn is_corrupt_database(error: &NightingaleError) -> bool {
    let message = error.to_string();
    message.contains("file is not a database")
        || message.contains("database disk image is malformed")
}

fn set_aside_corrupt_database(path: &Path) -> Result<(), NightingaleError> {
    let stamp = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|elapsed| elapsed.as_secs())
        .unwrap_or(0);
    let file_name = path.file_name().unwrap_or_default().to_os_string();
    let mut aside = file_name.clone();
    aside.push(format!(".corrupt-{stamp}"));
    // The -wal and -shm files go too: a stale WAL left beside the new
    // database must not be read into it.
    for suffix in ["-wal", "-shm"] {
        let mut companion = file_name.clone();
        companion.push(suffix);
        let companion = path.with_file_name(companion);
        if companion.exists() {
            let mut target = aside.clone();
            target.push(suffix);
            std::fs::rename(&companion, path.with_file_name(target))?;
        }
    }
    std::fs::rename(path, path.with_file_name(aside))?;
    Ok(())
}

pub(crate) fn with_conn<T>(
    f: impl FnOnce(&mut SqliteConnection) -> Result<T, NightingaleError>,
) -> Result<T, NightingaleError> {
    let mutex = LIBRARY_DB
        .get()
        .ok_or_else(|| NightingaleError::from("init_library not called"))?;
    let mut guard = lock_recovering(mutex)?;
    f(&mut guard)
}

/// Most transactions a panic can leave open: `transaction` nests through
/// savepoints, and the code here nests at most two deep.
const MAX_OPEN_TRANSACTIONS: usize = 16;

/// Locks the connection, recovering from a panic in an earlier `with_conn`
/// callback. A poisoned lock used to fail every library query until the app
/// restarted. Diesel does not roll back a transaction whose closure panicked,
/// so it is rolled back here (every write in it is lost, as it should be); the
/// connection is used again only once it is back outside any transaction,
/// otherwise each later write would land in a transaction never committed.
fn lock_recovering(
    mutex: &Mutex<SqliteConnection>,
) -> Result<MutexGuard<'_, SqliteConnection>, NightingaleError> {
    let poisoned = match mutex.lock() {
        Ok(guard) => return Ok(guard),
        Err(poisoned) => poisoned,
    };
    let mut guard = poisoned.into_inner();
    for _ in 0..MAX_OPEN_TRANSACTIONS {
        match AnsiTransactionManager::rollback_transaction(&mut *guard) {
            Ok(()) => {}
            Err(DieselError::NotInTransaction) => {
                tracing::warn!("[library_db] recovered the connection after a panic");
                mutex.clear_poison();
                return Ok(guard);
            }
            Err(error) => {
                return Err(NightingaleError::from(format!(
                    "library db connection unusable after a panic: {error}"
                )));
            }
        }
    }
    Err(NightingaleError::from(
        "library db connection unusable after a panic: transaction still open",
    ))
}

pub(crate) fn with_conn_mut<T>(
    f: impl FnOnce(&mut SqliteConnection) -> Result<T, NightingaleError>,
) -> Result<T, NightingaleError> {
    with_conn(f)
}

#[cfg(test)]
#[allow(clippy::unwrap_used)]
mod tests {
    use super::*;

    fn scratch_dir(name: &str) -> std::path::PathBuf {
        let dir = std::env::temp_dir().join(format!("nightingale-{name}-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        dir
    }

    #[test]
    fn a_songs_db_that_is_not_a_database_is_set_aside_and_replaced() {
        let dir = scratch_dir("notadb");
        let path = dir.join("songs.db");
        let garbage = vec![0x5Au8; 8192];
        std::fs::write(&path, &garbage).unwrap();
        std::fs::write(dir.join("songs.db-wal"), b"stale").unwrap();

        assert!(open_connection(&path).is_err());
        let mut conn = open_connection_recovering(&path).unwrap();
        conn.batch_execute("SELECT COUNT(*) FROM songs").unwrap();
        drop(conn);
        assert!(
            take_replaced_corrupt_database(),
            "the startup is told to scan again"
        );

        let names: Vec<String> = std::fs::read_dir(&dir)
            .unwrap()
            .map(|entry| entry.unwrap().file_name().to_string_lossy().into_owned())
            .collect();
        let aside = names
            .iter()
            .find(|name| name.starts_with("songs.db.corrupt-") && !name.ends_with("-wal"))
            .expect("old file kept");
        assert_eq!(std::fs::read(dir.join(aside)).unwrap(), garbage);
        assert!(
            !dir.join("songs.db-wal").exists()
                || std::fs::read(dir.join("songs.db-wal")).unwrap() != b"stale"
        );
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn a_songs_db_cut_short_is_set_aside_and_replaced() {
        let dir = scratch_dir("cutdb");
        let path = dir.join("songs.db");
        {
            let mut conn = open_connection(&path).unwrap();
            conn.batch_execute("PRAGMA wal_checkpoint(TRUNCATE)")
                .unwrap();
        }
        let _ = std::fs::remove_file(dir.join("songs.db-wal"));
        let _ = std::fs::remove_file(dir.join("songs.db-shm"));
        let bytes = std::fs::read(&path).unwrap();
        // Keep a header-looking first page start but cut the rest off.
        std::fs::write(&path, &bytes[..50]).unwrap();
        assert!(open_connection(&path).is_err());

        let mut conn = open_connection_recovering(&path).unwrap();
        conn.batch_execute("SELECT COUNT(*) FROM songs").unwrap();
        let _ = std::fs::remove_dir_all(&dir);
    }

    /// The app is killed or the PC switched off, never closed cleanly: every
    /// change of a small library stayed in `songs.db-wal` for good, so a copy
    /// of `songs.db` alone, or a damaged `-wal`, was an empty library.
    #[test]
    fn a_start_moves_the_library_from_the_wal_into_songs_db() {
        #[derive(QueryableByName)]
        struct Folder {
            #[diesel(sql_type = diesel::sql_types::Text)]
            folder: String,
        }

        let dir = scratch_dir("wal");
        let path = dir.join("songs.db");
        let mut killed = open_connection(&path).unwrap();
        killed
            .batch_execute("UPDATE library_meta SET folder = 'songs folder'")
            .unwrap();
        std::mem::forget(killed);
        let wal_len = || std::fs::metadata(dir.join("songs.db-wal")).unwrap().len();
        assert!(wal_len() > 0);

        let mut started = open_connection_recovering(&path).unwrap();
        assert_eq!(wal_len(), 0);
        let copy = dir.join("copy.db");
        std::fs::copy(&path, &copy).unwrap();
        for conn in [&mut started, &mut open_connection(&copy).unwrap()] {
            let folder = diesel::sql_query("SELECT folder FROM library_meta")
                .get_result::<Folder>(conn)
                .unwrap()
                .folder;
            assert_eq!(folder, "songs folder");
        }
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn panic_inside_a_transaction_does_not_lock_the_library_for_good() {
        let mut conn = SqliteConnection::establish(":memory:").unwrap();
        conn.batch_execute("CREATE TABLE t (v INTEGER)").unwrap();
        let mutex = Mutex::new(conn);

        let crashed = std::thread::scope(|scope| {
            scope
                .spawn(|| {
                    let mut guard = lock_recovering(&mutex).unwrap();
                    let _ = guard.transaction::<(), DieselError, _>(|conn| {
                        conn.batch_execute("INSERT INTO t VALUES (1)")?;
                        panic!("bad song file");
                    });
                })
                .join()
        });
        assert!(crashed.is_err());
        assert!(mutex.is_poisoned());

        let mut guard = lock_recovering(&mutex).unwrap();
        assert!(!mutex.is_poisoned());
        guard
            .transaction::<(), DieselError, _>(|conn| {
                conn.batch_execute("INSERT INTO t VALUES (2)")
            })
            .unwrap();
        drop(guard);

        // Only the committed row is there: the half-done transaction was
        // rolled back, and the new one was really committed.
        let mut guard = mutex.lock().unwrap();
        #[derive(QueryableByName)]
        struct Count {
            #[diesel(sql_type = diesel::sql_types::BigInt)]
            n: i64,
        }
        let rows: Vec<Count> = diesel::sql_query("SELECT COUNT(*) AS n FROM t WHERE v = 2")
            .load(&mut *guard)
            .unwrap();
        assert_eq!(rows[0].n, 1);
        let rows: Vec<Count> = diesel::sql_query("SELECT COUNT(*) AS n FROM t")
            .load(&mut *guard)
            .unwrap();
        assert_eq!(rows[0].n, 1);
        assert!(
            guard.batch_execute("COMMIT").is_err(),
            "no transaction left open"
        );
    }
}
