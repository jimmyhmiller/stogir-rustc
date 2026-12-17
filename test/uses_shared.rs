//! Uses shared.rs twice: as the library it is linked with, and as one it opens.
#![allow(improper_ctypes)]
use std::ffi::{CString, c_char, c_int, c_void};
use std::mem::transmute;
use std::sync::atomic::{AtomicU64, Ordering::SeqCst};

#[link(name = "shared")]
unsafe extern "C" {
    safe static SHOWN: AtomicU64;
    safe static NAMES: [&'static str; 3];
    safe fn shown_next(by: u64) -> u64;
    safe fn own_next(by: u64) -> u64;
    safe fn twice(by: u64) -> u64;
    safe fn how() -> extern "C" fn(u64) -> u64;
    safe fn same_place() -> bool;
    safe fn of_thread(by: u64) -> u64;
    safe fn thrown(x: usize) -> u64;
}
unsafe extern "C" {
    fn dlopen(name: *const c_char, how: c_int) -> *mut c_void;
    fn dlsym(of: *mut c_void, name: *const c_char) -> *mut c_void;
}
const NOW: c_int = 2;

fn all(next: extern "C" fn(u64) -> u64, own: extern "C" fn(u64) -> u64, two: extern "C" fn(u64) -> u64, thread: extern "C" fn(u64) -> u64) {
    println!("{} {} {} {}", next(1), own(1), two(3), thread(2));
    let others: Vec<u64> = (0..4).map(|k| std::thread::spawn(move || { thread(k); thread(k * 2) }).join().unwrap()).collect();
    println!("{others:?} {} {}", own(0), thread(0));
}
fn main() {
    println!("{} {NAMES:?} {} {} {}", SHOWN.load(SeqCst), same_place(), thrown(2), thrown(3));
    all(shown_next, own_next, twice, of_thread);
    println!("{} {}", how()(5), std::ptr::fn_addr_eq(how(), shown_next as extern "C" fn(u64) -> u64));
    let path = CString::new(std::env::args().nth(1).unwrap()).unwrap();
    unsafe {
        let library = dlopen(path.as_ptr(), NOW);
        assert!(!library.is_null(), "no library {path:?}");
        let get = |name: &std::ffi::CStr| {
            let at = dlsym(library, name.as_ptr());
            assert!(!at.is_null(), "no {name:?}");
            transmute::<*mut c_void, extern "C" fn(u64) -> u64>(at)
        };
        all(get(c"shown_next"), get(c"own_next"), get(c"twice"), get(c"of_thread"));
        let shown = &*(dlsym(library, c"SHOWN".as_ptr()) as *const AtomicU64);
        println!("{} {}", shown.load(SeqCst), SHOWN.load(SeqCst));
    }
}
