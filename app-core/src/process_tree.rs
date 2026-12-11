//! Stopping a child process together with everything it started.
//!
//! Killing `python.exe` on Windows leaves its own children (ffmpeg, yt-dlp)
//! running, and when the app itself is killed (the car PC losing power, a
//! crash, Task Manager) nothing stops the Pythons at all. On Windows each child
//! goes into a job object of its own with `KILL_ON_JOB_CLOSE`: the processes it
//! starts join the job too, [`ChildTree::kill`] ends all of them at once, and
//! Windows itself ends them when the app's handle closes, however the app
//! exits. On other platforms the callers already stop process groups, so this
//! is a no-op there.

use std::process::Child;

pub(crate) struct ChildTree {
    #[cfg(windows)]
    job: Option<job::Job>,
    #[cfg(windows)]
    pid: u32,
}

impl ChildTree {
    /// Puts `child` (and what it starts from now on) in a job of its own.
    /// Call it right after spawning.
    #[cfg_attr(not(windows), allow(unused_variables))]
    pub(crate) fn attach(child: &Child) -> Self {
        #[cfg(windows)]
        {
            let job = match job::Job::for_child(child) {
                Ok(job) => Some(job),
                Err(error) => {
                    tracing::warn!(
                        "[process] could not put process {} in a job object: {error}",
                        child.id()
                    );
                    None
                }
            };
            Self {
                job,
                pid: child.id(),
            }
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
            if self.job.as_ref().is_some_and(job::Job::terminate) {
                return;
            }
            // No job (it could not be created or assigned): taskkill /T walks
            // the parent links instead.
            let _ = crate::vendor::silent_command("taskkill")
                .args(["/PID", &self.pid.to_string(), "/T", "/F"])
                .stdout(std::process::Stdio::null())
                .stderr(std::process::Stdio::null())
                .status();
        }
    }
}

#[cfg(windows)]
#[allow(unsafe_code)]
mod job {
    use std::os::windows::io::AsRawHandle;
    use std::process::Child;

    use windows_sys::Win32::Foundation::{CloseHandle, HANDLE};
    use windows_sys::Win32::System::JobObjects::{
        AssignProcessToJobObject, CreateJobObjectW, JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE,
        JOBOBJECT_EXTENDED_LIMIT_INFORMATION, JobObjectExtendedLimitInformation,
        SetInformationJobObject, TerminateJobObject,
    };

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
