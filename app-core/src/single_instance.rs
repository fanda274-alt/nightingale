use std::fs::{File, OpenOptions, TryLockError};
use std::path::Path;

use crate::cache::default_nightingale_dir;

/// Held while this copy of the app runs; the operating system lets go of it
/// when the process ends, however it ends.
pub struct InstanceLock {
    _file: File,
}

/// Takes the lock that only one running copy of the app can hold, or `None`
/// when another copy already has it. A second tap on the icon while the first
/// window was still starting ran two copies on the same data: both queued the
/// same songs for analysis and downloaded the same Find Songs jobs.
pub fn acquire_instance_lock() -> std::io::Result<Option<InstanceLock>> {
    acquire_at(&default_nightingale_dir().join("nightingale.lock"))
}

fn acquire_at(path: &Path) -> std::io::Result<Option<InstanceLock>> {
    if let Some(parent) = path.parent() {
        std::fs::create_dir_all(parent)?;
    }
    let file = OpenOptions::new()
        .create(true)
        .write(true)
        .truncate(false)
        .open(path)?;
    match file.try_lock() {
        Ok(()) => Ok(Some(InstanceLock { _file: file })),
        Err(TryLockError::WouldBlock) => Ok(None),
        Err(TryLockError::Error(error)) => Err(error),
    }
}

#[cfg(test)]
#[allow(clippy::unwrap_used)]
mod tests {
    use super::acquire_at;

    #[test]
    fn only_one_copy_holds_the_lock_until_it_ends() {
        let dir = std::env::temp_dir().join(format!("nightingale-instance-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        let path = dir.join("nightingale.lock");

        let first = acquire_at(&path).unwrap();
        assert!(first.is_some());
        assert!(acquire_at(&path).unwrap().is_none());

        drop(first);
        assert!(acquire_at(&path).unwrap().is_some());
        let _ = std::fs::remove_dir_all(&dir);
    }
}
