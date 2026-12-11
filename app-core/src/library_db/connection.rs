//! Process-wide SQLite connection guard.
//!
//! `LIBRARY_DB` is a `OnceLock<Mutex<SqliteConnection>>` set by
//! [`super::init_library`] and re-pointable by [`super::reconnect_library_at_root`].
//! Every operation goes through [`with_conn`] so the mutex scope stays tight.

use std::path::Path;
use std::sync::{Mutex, MutexGuard, OnceLock};

use diesel::connection::{AnsiTransactionManager, TransactionManager};
use diesel::prelude::*;
use diesel::result::Error as DieselError;
use diesel::sqlite::SqliteConnection;

use crate::error::NightingaleError;

use super::migrations::{configure, run_migrations};
use super::sql_functions::{
    choseong_search, normalize_search, search_choseong_utils, search_normalize_utils,
};

static LIBRARY_DB: OnceLock<Mutex<SqliteConnection>> = OnceLock::new();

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
    use diesel::connection::SimpleConnection;

    use super::*;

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
            .transaction::<(), DieselError, _>(|conn| conn.batch_execute("INSERT INTO t VALUES (2)"))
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
        assert!(guard.batch_execute("COMMIT").is_err(), "no transaction left open");
    }
}
