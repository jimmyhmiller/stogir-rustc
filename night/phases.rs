//! Optional phase trace for a single rustc invocation. Record coarse process
//! boundaries and fine-grained worker CPU separately. Codegen workers overlap
//! each other and the main rustc thread.
use rustc_middle::util::Providers;
use std::cell::Cell;
use std::fs::{File, OpenOptions};
use std::io::Write;
use std::sync::OnceLock;
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};

fn file() -> Option<&'static File> {
    static TRACE: OnceLock<Option<File>> = OnceLock::new();
    TRACE
        .get_or_init(|| {
            std::env::var_os("SG_PHASES").map(|path| {
                OpenOptions::new()
                    .create(true)
                    .append(true)
                    .open(path)
                    .expect("opening SG_PHASES")
            })
        })
        .as_ref()
}

fn clock(id: libc::clockid_t) -> u64 {
    let mut t = libc::timespec {
        tv_sec: 0,
        tv_nsec: 0,
    };
    assert_eq!(unsafe { libc::clock_gettime(id, &mut t) }, 0);
    t.tv_sec as u64 * 1_000_000_000 + t.tv_nsec as u64
}

fn usage(who: libc::c_int) -> u64 {
    let mut u = std::mem::MaybeUninit::uninit();
    assert_eq!(unsafe { libc::getrusage(who, u.as_mut_ptr()) }, 0);
    let u = unsafe { u.assume_init() };
    ((u.ru_utime.tv_sec + u.ru_stime.tv_sec) as u64 * 1_000_000
        + (u.ru_utime.tv_usec + u.ru_stime.tv_usec) as u64)
        * 1000
}

struct Stamp {
    wall: u64,
    thread: u64,
    process: u64,
    children: u64,
}

impl Stamp {
    fn now() -> Self {
        Self {
            wall: clock(libc::CLOCK_MONOTONIC),
            thread: clock(libc::CLOCK_THREAD_CPUTIME_ID),
            process: usage(libc::RUSAGE_SELF),
            children: usage(libc::RUSAGE_CHILDREN),
        }
    }
}

pub(crate) struct Span {
    output: &'static File,
    phase: &'static str,
    start: Stamp,
}

impl Span {
    pub(crate) fn declined(&mut self) {
        self.phase = "decline";
    }
}

pub(crate) fn start(phase: &'static str) -> Option<Span> {
    Some(Span {
        output: file()?,
        phase,
        start: Stamp::now(),
    })
}

impl Drop for Span {
    fn drop(&mut self) {
        let end = Stamp::now();
        let s = &self.start;
        let line = format!(
            "{}\t{:?}\t{}\t{}\t{}\t{}\t{}\t{}\t{}\t{}\n",
            std::process::id(),
            std::thread::current().id(),
            self.phase,
            s.wall,
            end.wall,
            end.thread - s.thread,
            s.process,
            end.process,
            s.children,
            end.children,
        );
        self.output
            .write_all(line.as_bytes())
            .expect("writing SG_PHASES");
    }
}

// Track a few query providers without forcing any queries or changing their
// order. The rustc process used by Cargo compiles one crate per invocation.
static ORIGINAL: OnceLock<Providers> = OnceLock::new();
static ANALYZING: AtomicBool = AtomicBool::new(false);
static TYPES: AtomicU64 = AtomicU64::new(0);
static BORROWS: AtomicU64 = AtomicU64::new(0);
thread_local! {
    static IN_QUERY: Cell<bool> = const { Cell::new(false) };
}

// Only charge the outermost selected query on a thread. Aggregate in memory
// to avoid thousands of trace writes for a large crate.
fn query<R>(counter: &AtomicU64, f: impl FnOnce() -> R) -> R {
    if !ANALYZING.load(Ordering::Relaxed) || IN_QUERY.replace(true) {
        return f();
    }
    let before = clock(libc::CLOCK_THREAD_CPUTIME_ID);
    let value = f();
    counter.fetch_add(
        clock(libc::CLOCK_THREAD_CPUTIME_ID) - before,
        Ordering::Relaxed,
    );
    IN_QUERY.set(false);
    value
}

pub(crate) fn observe(providers: &mut Providers) {
    let Some(_) = file() else { return };
    ORIGINAL.get_or_init(|| *providers);
    let q = &mut providers.queries;
    q.resolver_for_lowering_raw = |tcx, key| {
        let _span = start("expand");
        (ORIGINAL.get().unwrap().queries.resolver_for_lowering_raw)(tcx, key)
    };
    q.required_analysis = |tcx, key| {
        let span = start("analysis");
        ANALYZING.store(true, Ordering::Relaxed);
        (ORIGINAL.get().unwrap().queries.required_analysis)(tcx, key);
        ANALYZING.store(false, Ordering::Relaxed);
        drop(span);
        let line = format!(
            "queries\t{}\t{}\t{}\n",
            std::process::id(),
            TYPES.load(Ordering::Relaxed),
            BORROWS.load(Ordering::Relaxed)
        );
        file()
            .unwrap()
            .write_all(line.as_bytes())
            .expect("writing SG_PHASES");
    };
    q.typeck_root = |tcx, key| {
        query(&TYPES, || {
            (ORIGINAL.get().unwrap().queries.typeck_root)(tcx, key)
        })
    };
    q.mir_borrowck = |tcx, key| {
        query(&BORROWS, || {
            (ORIGINAL.get().unwrap().queries.mir_borrowck)(tcx, key)
        })
    };
    q.collect_and_partition_mono_items = |tcx, key| {
        let _span = start("mono");
        (ORIGINAL
            .get()
            .unwrap()
            .queries
            .collect_and_partition_mono_items)(tcx, key)
    };
}
