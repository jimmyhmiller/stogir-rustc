//! Optional phase measurement at the actual object emission boundary.
//! Each codegen worker has its own CPU clock. Summing elapsed times instead
//! would count overlapping work more than once on a multi-CGU build.
use std::ffi::OsString;
use std::fs::OpenOptions;
use std::io::Write;
use std::path::Path;
use std::time::Instant;

fn thread_ns() -> u64 {
    let mut ts = libc::timespec {
        tv_sec: 0,
        tv_nsec: 0,
    };
    let rc = unsafe { libc::clock_gettime(libc::CLOCK_THREAD_CPUTIME_ID, &mut ts) };
    assert_eq!(rc, 0, "reading codegen worker CPU clock");
    ts.tv_sec as u64 * 1_000_000_000 + ts.tv_nsec as u64
}

pub(super) struct Emission<'a> {
    output: &'a Path,
    trace: Option<OsString>,
    start: Instant,
    cpu: u64,
}

impl<'a> Emission<'a> {
    pub(super) fn start(output: &'a Path) -> Option<Self> {
        let trace = std::env::var_os("SG_TIMINGS")?;
        Some(Self {
            output,
            trace: Some(trace),
            start: Instant::now(),
            cpu: thread_ns(),
        })
    }

    pub(super) fn cancel(&mut self) {
        self.trace = None;
    }
}

impl Drop for Emission<'_> {
    fn drop(&mut self) {
        let Some(trace) = &self.trace else { return };
        let cpu = thread_ns() - self.cpu;
        let wall = self.start.elapsed().as_nanos();
        let path = self
            .output
            .to_str()
            .expect("SG_TIMINGS requires UTF-8 paths");
        assert!(
            !path.contains(['\t', '\n', '\r']),
            "invalid SG_TIMINGS path"
        );
        let line = format!("{path}\t{cpu}\t{wall}\n");
        let mut log = OpenOptions::new()
            .create(true)
            .append(true)
            .open(trace)
            .expect("opening SG_TIMINGS");
        log.write_all(line.as_bytes()).expect("writing SG_TIMINGS");
    }
}
