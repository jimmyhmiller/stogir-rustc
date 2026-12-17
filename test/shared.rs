//! A library that is loaded while a program runs: what it shows may be another's of the
//! same name, where the system has it so, and each thread's variables have no place that
//! is known before.
use std::cell::{Cell, RefCell};
use std::panic::catch_unwind;
use std::sync::atomic::{AtomicU64, Ordering::SeqCst};

#[unsafe(no_mangle)]
pub static SHOWN: AtomicU64 = AtomicU64::new(100);
#[unsafe(no_mangle)]
pub static NAMES: [&str; 3] = ["one", "two", "three"];
#[unsafe(no_mangle)]
pub static WHERE: &AtomicU64 = &SHOWN;
static OWN: AtomicU64 = AtomicU64::new(10);

thread_local! {
    static PLAIN: Cell<u64> = const { Cell::new(5) };
    static DROPPED: RefCell<Noted> = RefCell::new(Noted(vec![1]));
}
struct Noted(Vec<u64>);
impl Drop for Noted {
    fn drop(&mut self) { OWN.fetch_add(self.0.iter().sum::<u64>() * 1000, SeqCst); }
}

#[unsafe(no_mangle)]
#[inline(never)]
pub extern "C" fn shown_next(by: u64) -> u64 { SHOWN.fetch_add(by, SeqCst) + by }
#[unsafe(no_mangle)]
pub extern "C" fn own_next(by: u64) -> u64 { OWN.fetch_add(by, SeqCst) + by }
// One that is shown called from here, and its address taken.
#[unsafe(no_mangle)]
pub extern "C" fn twice(by: u64) -> u64 { shown_next(by); shown_next(by) }
#[unsafe(no_mangle)]
pub extern "C" fn how() -> extern "C" fn(u64) -> u64 { shown_next }
#[unsafe(no_mangle)]
pub extern "C" fn same_place() -> bool { std::ptr::eq(WHERE, &SHOWN) && how() as usize == shown_next as *const () as usize }
#[unsafe(no_mangle)]
pub extern "C" fn of_thread(by: u64) -> u64 {
    PLAIN.set(PLAIN.get() + by);
    DROPPED.with_borrow_mut(|x| { x.0.push(by); PLAIN.get() * 100 + x.0.iter().sum::<u64>() })
}
#[unsafe(no_mangle)]
pub extern "C" fn thrown(x: usize) -> u64 {
    match catch_unwind(|| NAMES[x].len() as u64) { Ok(n) => n, Err(_) => 99 }
}
