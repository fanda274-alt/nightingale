//! Stopping a child process together with everything it started, and keeping
//! it from competing with playback.
//!
//! Killing `python.exe` on Windows leaves its own children (ffmpeg, yt-dlp)
//! running, and when the app itself is killed (the car PC losing power, a
//! crash, Task Manager) nothing stops the Pythons at all. On Windows each child
//! goes into a job object of its own with `KILL_ON_JOB_CLOSE`: the processes it
//! starts join the job too, [`ChildTree::kill`] ends all of them at once, and
//! Windows itself ends them when the app's handle closes, however the app
//! exits. On other platforms the callers already stop process groups, so this
//! is a no-op there.
//!
//! The analyzer and the song finder are background work: separating the next
//! songs uses every core, and the singer's audio, video and pitch scoring must
//! not wait for it. [`run_in_background`] starts them below normal priority
//! (their children inherit it), and while a song plays
//! [`set_playback_active`] drops every running tree to idle priority, so they
//! only get the CPU time playback leaves over.

use std::process::{Child, Command, Output, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};

/// How much CPU a background process tree may take.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
#[cfg_attr(not(windows), allow(dead_code))]
pub(crate) enum BackgroundPriority {
    /// Below normal: the UI and other apps go first, but the work still gets
    /// any core they leave free.
    Low,
    /// Idle: runs only when nothing else wants the CPU (while a song plays).
    Idle,
}

#[cfg_attr(not(windows), allow(dead_code))]
impl BackgroundPriority {
    fn for_playback(playback_active: bool) -> Self {
        if playback_active {
            Self::Idle
        } else {
            Self::Low
        }
    }
}

/// Niceness the background processes start with on Unix (0 is normal, 19
/// the lowest). An unprivileged process cannot lower its niceness again, so
/// Unix stays at this level during playback too; only Windows switches.
#[cfg(unix)]
const BACKGROUND_NICENESS: i32 = 10;

static PLAYBACK_ACTIVE: AtomicBool = AtomicBool::new(false);

/// Whether a song is playing, as last reported by [`set_playback_active`].
pub fn playback_active() -> bool {
    PLAYBACK_ACTIVE.load(Ordering::SeqCst)
}

/// Tells the background process trees whether a song is playing: while it
/// is, the analyzer and the song finder run at idle priority; afterwards they
/// go back to below normal. Only a change does any work. Trees started later
/// pick the current level up when they attach.
pub fn set_playback_active(active: bool) {
    #[cfg(windows)]
    {
        // Under the registry lock, so a tree attaching at the same time ends
        // up at the newest level.
        let mut trees = windows::registry();
        if PLAYBACK_ACTIVE.swap(active, Ordering::SeqCst) == active {
            return;
        }
        let priority = BackgroundPriority::for_playback(active);
        tracing::info!("[process] background work priority: {priority:?}");
        trees.retain(|tree| match tree.upgrade() {
            Some(tree) => {
                tree.apply(priority);
                true
            }
            None => false,
        });
    }
    #[cfg(not(windows))]
    PLAYBACK_ACTIVE.store(active, Ordering::SeqCst);
}

/// Makes `command` start as background work: hidden and below normal
/// priority on Windows, niceness 10 on Unix. The processes it starts inherit
/// the priority. On Windows this replaces the command's creation flags, and
/// keeps the hidden window `silent_command` asks for.
///
/// On Windows the process also starts suspended, and only
/// [`ChildTree::attach`] lets it run, so every spawn of such a command must
/// be attached. A venv's `python.exe` is a launcher that starts the real
/// interpreter as a child of its own; suspended, the launcher cannot start it
/// before it is in the job, so the real interpreter (and what it starts)
/// always ends up in the job too, with its kill-on-close and the idle
/// priority during playback.
pub(crate) fn run_in_background(command: &mut Command) {
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        use windows_sys::Win32::System::Threading::{
            BELOW_NORMAL_PRIORITY_CLASS, CREATE_NO_WINDOW, CREATE_SUSPENDED,
        };
        command.creation_flags(CREATE_NO_WINDOW | BELOW_NORMAL_PRIORITY_CLASS | CREATE_SUSPENDED);
    }
    #[cfg(unix)]
    {
        nice::lower_on_exec(command, BACKGROUND_NICENESS);
    }
}

#[cfg(unix)]
#[allow(unsafe_code)]
mod nice {
    use std::os::unix::process::CommandExt;
    use std::process::Command;

    unsafe extern "C" {
        // POSIX, in the C library std already links.
        fn nice(increment: std::ffi::c_int) -> std::ffi::c_int;
    }

    pub(super) fn lower_on_exec(command: &mut Command, increment: i32) {
        // SAFETY: the closure runs in the forked child before exec and only
        // makes the `nice` system call, which is async-signal-safe; it
        // touches no memory of the parent. A failure (already at the lowest
        // level) is not worth failing the start for, so it is ignored.
        unsafe {
            command.pre_exec(move || {
                nice(increment);
                Ok(())
            });
        }
    }
}

/// Runs `command` to the end and collects its output, like
/// [`Command::output`], but in a job of its own (see [`ChildTree`]): if the
/// app closes or is killed first, Windows ends it and what it started instead
/// of leaving them running with nobody waiting for them. For long work the
/// app starts in the foreground, such as setup's package installs; unlike
/// [`run_in_background`] it starts at the command's own priority, though
/// like every tree it drops to idle while a song plays (and to below normal
/// after it).
pub(crate) fn output_ending_with_app(command: &mut Command) -> std::io::Result<Output> {
    let child = command
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()?;
    // Kept until the child is reaped; dropping it then ends only what the
    // child left running.
    let _tree = ChildTree::attach_running(&child);
    child.wait_with_output()
}

#[derive(Clone)]
pub(crate) struct ChildTree {
    #[cfg(windows)]
    tree: std::sync::Arc<windows::Tree>,
}

impl ChildTree {
    /// Puts `child` (and what it starts from now on) in a job of its own,
    /// at the background priority playback currently allows, and then lets
    /// it run (a child of [`run_in_background`] starts suspended on
    /// Windows). Call it right after spawning.
    pub(crate) fn attach(child: &Child) -> Self {
        Self::attach_with(child, true)
    }

    /// [`ChildTree::attach`] for a child that was not started suspended (not
    /// through [`run_in_background`]): it is already running, so its threads
    /// are left alone. Resuming them could start a thread the child itself
    /// created suspended, and a failed thread lookup (Toolhelp can fail when
    /// memory runs short) must not end a child that runs fine.
    fn attach_running(child: &Child) -> Self {
        Self::attach_with(child, false)
    }

    #[cfg_attr(not(windows), allow(unused_variables))]
    fn attach_with(child: &Child, started_suspended: bool) -> Self {
        #[cfg(windows)]
        {
            let job = match windows::Job::for_child(child) {
                Ok(job) => Some(job),
                Err(error) => {
                    tracing::warn!(
                        "[process] could not put process {} in a job object: {error}",
                        child.id()
                    );
                    None
                }
            };
            let tree = std::sync::Arc::new(windows::Tree {
                job,
                pid: child.id(),
            });
            let mut trees = windows::registry();
            trees.retain(|weak| weak.strong_count() > 0);
            if playback_active() {
                tree.apply(BackgroundPriority::Idle);
            }
            trees.push(std::sync::Arc::downgrade(&tree));
            drop(trees);
            if !started_suspended {
                return Self { tree };
            }
            if let Err(error) = windows::resume(child) {
                // A process that cannot start would only hang; ending it lets
                // the caller see it exit.
                tracing::warn!("[process] could not resume process {}: {error}", child.id());
                if !tree.job.as_ref().is_some_and(windows::Job::terminate) {
                    windows::terminate(child);
                }
            }
            Self { tree }
        }
        #[cfg(not(windows))]
        {
            Self {}
        }
    }

    /// Ends the child and every process it started. The caller still waits
    /// for (reaps) the child itself.
    pub(crate) fn kill(&self) {
        #[cfg(windows)]
        {
            if self.tree.job.as_ref().is_some_and(windows::Job::terminate) {
                return;
            }
            // No job (it could not be created or assigned): taskkill /T walks
            // the parent links instead.
            let _ = crate::vendor::silent_command("taskkill")
                .args(["/PID", &self.tree.pid.to_string(), "/T", "/F"])
                .stdout(Stdio::null())
                .stderr(Stdio::null())
                .status();
        }
    }
}

#[cfg(windows)]
#[allow(unsafe_code)]
mod windows {
    use std::os::windows::io::AsRawHandle;
    use std::process::Child;
    use std::sync::{Mutex, MutexGuard, Weak};

    use windows_sys::Win32::Foundation::{
        CloseHandle, ERROR_MORE_DATA, GetLastError, HANDLE, INVALID_HANDLE_VALUE,
    };
    use windows_sys::Win32::System::Diagnostics::ToolHelp::{
        CreateToolhelp32Snapshot, TH32CS_SNAPTHREAD, THREADENTRY32, Thread32First, Thread32Next,
    };
    use windows_sys::Win32::System::JobObjects::{
        AssignProcessToJobObject, CreateJobObjectW, JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE,
        JOBOBJECT_EXTENDED_LIMIT_INFORMATION, JobObjectBasicProcessIdList,
        JobObjectExtendedLimitInformation, QueryInformationJobObject, SetInformationJobObject,
        TerminateJobObject,
    };
    use windows_sys::Win32::System::Threading::{
        BELOW_NORMAL_PRIORITY_CLASS, IDLE_PRIORITY_CLASS, OpenProcess, OpenThread,
        PROCESS_SET_INFORMATION, ResumeThread, SetPriorityClass, THREAD_SUSPEND_RESUME,
        TerminateProcess,
    };

    use super::BackgroundPriority;

    /// The trees alive now, for [`super::set_playback_active`]. Weak, so a
    /// dropped `ChildTree` still closes its job at once.
    static TREES: Mutex<Vec<Weak<Tree>>> = Mutex::new(Vec::new());

    pub(super) fn registry() -> MutexGuard<'static, Vec<Weak<Tree>>> {
        TREES
            .lock()
            .unwrap_or_else(std::sync::PoisonError::into_inner)
    }

    pub(super) struct Tree {
        pub(super) job: Option<Job>,
        pub(super) pid: u32,
    }

    impl Tree {
        /// Sets the priority class of every process in the tree. Lowering a
        /// class, or raising it back up to below normal, needs no privilege.
        /// Processes started afterwards inherit their parent's class, as
        /// Windows does for idle and below-normal parents.
        pub(super) fn apply(&self, priority: BackgroundPriority) {
            let class = match priority {
                BackgroundPriority::Low => BELOW_NORMAL_PRIORITY_CLASS,
                BackgroundPriority::Idle => IDLE_PRIORITY_CLASS,
            };
            let pids = self
                .job
                .as_ref()
                .and_then(Job::process_ids)
                .unwrap_or_else(|| vec![self.pid]);
            for pid in pids {
                if let Err(error) = set_priority_class(pid, class) {
                    // Most likely the process has just exited.
                    tracing::debug!("[process] could not set priority of {pid}: {error}");
                }
            }
        }
    }

    fn set_priority_class(pid: u32, class: u32) -> std::io::Result<()> {
        // SAFETY: plain call; a null handle is checked below.
        let process = unsafe { OpenProcess(PROCESS_SET_INFORMATION, 0, pid) };
        if process.is_null() {
            return Err(std::io::Error::last_os_error());
        }
        // SAFETY: `process` is a valid handle opened above, closed right after.
        let ok = unsafe { SetPriorityClass(process, class) };
        let result = if ok == 0 {
            Err(std::io::Error::last_os_error())
        } else {
            Ok(())
        };
        // SAFETY: owned here and closed once.
        unsafe {
            CloseHandle(process);
        }
        result
    }

    /// Lets a process created suspended run: resumes its threads (a new
    /// process has just its first one). Resuming a thread that is not
    /// suspended does nothing, so this is safe on any process.
    pub(super) fn resume(child: &Child) -> std::io::Result<()> {
        let pid = child.id();
        // SAFETY: plain call; the result is checked below.
        let snapshot = unsafe { CreateToolhelp32Snapshot(TH32CS_SNAPTHREAD, 0) };
        if snapshot == INVALID_HANDLE_VALUE {
            return Err(std::io::Error::last_os_error());
        }
        let mut entry = THREADENTRY32 {
            dwSize: size_of::<THREADENTRY32>() as u32,
            ..THREADENTRY32::default()
        };
        let mut resumed = 0;
        let mut last_error = None;
        // SAFETY: `snapshot` is valid and `entry` is a THREADENTRY32 with
        // its size set, as the call requires.
        let mut more = unsafe { Thread32First(snapshot, &mut entry) } != 0;
        while more {
            // `child` is borrowed, so its process (and its id) stays alive.
            if entry.th32OwnerProcessID == pid {
                // SAFETY: plain call; a null handle is checked below.
                let thread = unsafe { OpenThread(THREAD_SUSPEND_RESUME, 0, entry.th32ThreadID) };
                if thread.is_null() {
                    last_error = Some(std::io::Error::last_os_error());
                } else {
                    // SAFETY: `thread` is a valid handle opened above.
                    if unsafe { ResumeThread(thread) } == u32::MAX {
                        last_error = Some(std::io::Error::last_os_error());
                    } else {
                        resumed += 1;
                    }
                    // SAFETY: owned here and closed once.
                    unsafe {
                        CloseHandle(thread);
                    }
                }
            }
            // SAFETY: as for `Thread32First`.
            more = unsafe { Thread32Next(snapshot, &mut entry) } != 0;
        }
        // SAFETY: owned here and closed once.
        unsafe {
            CloseHandle(snapshot);
        }
        if resumed > 0 {
            Ok(())
        } else {
            Err(last_error
                .unwrap_or_else(|| std::io::Error::other("no thread of the process found")))
        }
    }

    /// Ends `child` alone, for when it has no job to end it with.
    pub(super) fn terminate(child: &Child) {
        // SAFETY: `child` is borrowed, so its process handle is valid.
        unsafe {
            TerminateProcess(child.as_raw_handle(), 1);
        }
    }

    /// `JOBOBJECT_BASIC_PROCESS_ID_LIST` with room for more than one id:
    /// the same two counts followed by the `ULONG_PTR` ids.
    #[repr(C)]
    struct ProcessIdList {
        _assigned: u32,
        listed: u32,
        ids: [usize; 64],
    }

    /// An owned job handle, kept as an integer so the owner stays `Send`.
    /// Closing it ends every process still in the job.
    pub(super) struct Job(usize);

    impl Job {
        pub(super) fn for_child(child: &Child) -> std::io::Result<Self> {
            // SAFETY: null attributes and name create an unnamed job whose
            // handle is not inherited by child processes.
            let handle = unsafe { CreateJobObjectW(std::ptr::null(), std::ptr::null()) };
            if handle.is_null() {
                return Err(std::io::Error::last_os_error());
            }
            // From here on, dropping `job` closes the handle.
            let job = Self(handle as usize);

            let mut limits = JOBOBJECT_EXTENDED_LIMIT_INFORMATION::default();
            limits.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
            // SAFETY: `job` is a valid job handle, and the pointer and size
            // describe `limits`, which outlives the call.
            let ok = unsafe {
                SetInformationJobObject(
                    job.handle(),
                    JobObjectExtendedLimitInformation,
                    std::ptr::from_ref(&limits).cast(),
                    size_of::<JOBOBJECT_EXTENDED_LIMIT_INFORMATION>() as u32,
                )
            };
            if ok == 0 {
                return Err(std::io::Error::last_os_error());
            }

            // SAFETY: both handles are valid: `child` is borrowed, so its
            // process handle stays open for the call.
            let ok = unsafe { AssignProcessToJobObject(job.handle(), child.as_raw_handle()) };
            if ok == 0 {
                return Err(std::io::Error::last_os_error());
            }
            Ok(job)
        }

        fn handle(&self) -> HANDLE {
            self.0 as HANDLE
        }

        /// The processes in the job now; `None` if the job cannot be read.
        fn process_ids(&self) -> Option<Vec<u32>> {
            let mut list = ProcessIdList {
                _assigned: 0,
                listed: 0,
                ids: [0; 64],
            };
            // SAFETY: `job` is a valid job handle (with all access rights,
            // as created), and the pointer and size describe `list`, which
            // has the layout of `JOBOBJECT_BASIC_PROCESS_ID_LIST`.
            let ok = unsafe {
                QueryInformationJobObject(
                    self.handle(),
                    JobObjectBasicProcessIdList,
                    std::ptr::from_mut(&mut list).cast(),
                    size_of::<ProcessIdList>() as u32,
                    std::ptr::null_mut(),
                )
            };
            // More processes than fit still fills the list: use those.
            // SAFETY: plain call.
            if ok == 0 && unsafe { GetLastError() } != ERROR_MORE_DATA {
                return None;
            }
            let listed = (list.listed as usize).min(list.ids.len());
            Some(
                list.ids[..listed]
                    .iter()
                    .filter_map(|&id| u32::try_from(id).ok())
                    .collect(),
            )
        }

        /// Ends every process in the job; false if that failed.
        pub(super) fn terminate(&self) -> bool {
            // SAFETY: the handle is valid until `drop`.
            unsafe { TerminateJobObject(self.handle(), 1) != 0 }
        }
    }

    impl Drop for Job {
        fn drop(&mut self) {
            // SAFETY: the handle is owned by `self` and closed only here.
            unsafe {
                CloseHandle(self.handle());
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn playback_asks_for_idle_and_the_rest_for_low() {
        assert_eq!(
            BackgroundPriority::for_playback(true),
            BackgroundPriority::Idle
        );
        assert_eq!(
            BackgroundPriority::for_playback(false),
            BackgroundPriority::Low
        );
    }

    #[test]
    fn playback_state_follows_the_last_report() {
        set_playback_active(true);
        assert!(playback_active());
        // Repeating a report changes nothing.
        set_playback_active(true);
        assert!(playback_active());
        set_playback_active(false);
        assert!(!playback_active());
    }

    #[cfg(unix)]
    fn niceness_seen_by(mut command: Command) -> i32 {
        let output = command.output().expect("run nice");
        assert!(output.status.success());
        String::from_utf8_lossy(&output.stdout)
            .trim()
            .parse()
            .expect("nice prints a number")
    }

    #[cfg(unix)]
    #[test]
    fn background_commands_and_their_children_run_nicer() {
        // `nice` without arguments prints its own niceness; run through
        // `sh` it shows what a grandchild inherits.
        let mut normal = Command::new("sh");
        normal.args(["-c", "nice"]);
        let base = niceness_seen_by(normal);

        let mut background = Command::new("sh");
        background.args(["-c", "nice"]);
        run_in_background(&mut background);
        let lowered = niceness_seen_by(background);

        assert_eq!(lowered, (base + BACKGROUND_NICENESS).min(19));
    }

    #[test]
    fn output_ending_with_app_collects_the_output_and_status() {
        let mut command = Command::new(if cfg!(windows) { "cmd" } else { "sh" });
        if cfg!(windows) {
            command.args(["/C", "echo out& echo err 1>&2& exit 3"]);
        } else {
            command.args(["-c", "echo out; echo err >&2; exit 3"]);
        }
        let output = output_ending_with_app(&mut command).expect("run");
        assert_eq!(output.status.code(), Some(3));
        assert_eq!(String::from_utf8_lossy(&output.stdout).trim(), "out");
        assert_eq!(String::from_utf8_lossy(&output.stderr).trim(), "err");
    }

    #[test]
    fn attaching_and_dropping_a_tree_leaves_the_child_running() {
        let mut command = Command::new(if cfg!(windows) { "cmd" } else { "sh" });
        if cfg!(windows) {
            command.args(["/C", "exit 0"]);
        } else {
            command.args(["-c", "exit 0"]);
        }
        run_in_background(&mut command);
        let mut child = command.spawn().expect("spawn");
        {
            let _tree = ChildTree::attach(&child);
        }
        assert!(child.wait().expect("wait").success());
    }
}
