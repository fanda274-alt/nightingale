use std::fs::File;
use std::path::Path;

use crate::cache::default_nightingale_dir;

pub(crate) const LOG_FILE: &str = "nightingale.log";
pub(crate) const PREVIOUS_LOG_FILE: &str = "nightingale.previous.log";

/// Starts this run's log. The one of the run before is kept beside it: a crash
/// is usually looked into after a restart.
pub fn create_log_file() -> std::io::Result<File> {
    create_in(&default_nightingale_dir())
}

fn create_in(dir: &Path) -> std::io::Result<File> {
    std::fs::create_dir_all(dir)?;
    let log = dir.join(LOG_FILE);
    let _ = std::fs::rename(&log, dir.join(PREVIOUS_LOG_FILE));
    File::create(log)
}

#[cfg(test)]
mod tests {
    use std::io::Write;

    use super::{LOG_FILE, PREVIOUS_LOG_FILE, create_in};

    #[test]
    fn the_log_of_the_run_before_is_kept() {
        let dir = std::env::temp_dir().join(format!("nightingale-log-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        let read = |name: &str| std::fs::read_to_string(dir.join(name)).ok();

        write!(create_in(&dir).expect("log"), "first run").expect("written");
        assert_eq!(read(PREVIOUS_LOG_FILE), None);
        write!(create_in(&dir).expect("log"), "second run").expect("written");
        assert_eq!(read(PREVIOUS_LOG_FILE).as_deref(), Some("first run"));
        drop(create_in(&dir).expect("log"));
        assert_eq!(read(PREVIOUS_LOG_FILE).as_deref(), Some("second run"));
        assert_eq!(read(LOG_FILE).as_deref(), Some(""));
        let _ = std::fs::remove_dir_all(&dir);
    }
}
