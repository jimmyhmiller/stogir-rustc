//! This side is always compiled by stock rustc.
use std::cell::Cell;
use std::ffi::c_void;
use std::panic::{catch_unwind, panic_any, AssertUnwindSafe};

type Trace = extern "C" fn(*mut c_void, *mut c_void) -> i32;

extern "C" {
    fn _Unwind_Backtrace(callback: Trace, data: *mut c_void) -> i32;
    fn _Unwind_GetRegionStart(context: *mut c_void) -> usize;
}

struct Walk {
    expected: [usize; 3],
    count: usize,
}

extern "C" fn record(context: *mut c_void, data: *mut c_void) -> i32 {
    // The callback runs synchronously during _Unwind_Backtrace.
    let walk = unsafe { &mut *data.cast::<Walk>() };
    let region = unsafe { _Unwind_GetRegionStart(context) };
    if walk.expected.get(walk.count) == Some(&region) {
        walk.count += 1;
    }
    0
}

const SEED: u64 = 0xaff3_0000_9876_ea32;

#[inline(never)]
fn return_after_walk(scratch: &mut [u8], seed: u64) -> u64 {
    let mut walk = Walk {
        expected: [
            frames::deep as *const () as usize,
            frames::middle as *const () as usize,
            frames::outer as *const () as usize,
        ],
        count: 0,
    };
    unsafe { _Unwind_Backtrace(record, (&mut walk as *mut Walk).cast()) };
    assert_eq!(walk.count, 3, "missing generated frames in backtrace");
    assert_eq!(seed, SEED);
    assert_eq!(scratch.len(), 40_960);
    assert!(scratch.iter().all(|&x| x == seed as u8));
    scratch[40_959] = 0x7f;
    0x321
}

#[inline(never)]
fn fail(_: &mut [u8], seed: u64) -> u64 {
    panic_any(seed)
}

fn packed<const N: usize>(read: fn(&[u8; N]) -> [u8; N], write: fn(&mut [u8; N], [u8; N])) {
    for at in 1..=16 {
        let input: [u8; 24] = std::array::from_fn(|i| ((i * 127 + at * 31) & 255) as u8);
        let src: &[u8; N] = input[at..at + N].try_into().unwrap();
        assert_eq!(&read(src), src);
        let mut dst = [0xa5; 24];
        write((&mut dst[at..at + N]).try_into().unwrap(), *src);
        assert_eq!(&dst[at..at + N], src);
        assert!(dst[..at].iter().chain(&dst[at + N..]).all(|&b| b == 0xa5));
    }
}

fn main() {
    assert_eq!(frames::private_literal(), b"linked private data");
    packed(frames::read3, frames::write3);
    packed(frames::read5, frames::write5);
    packed(frames::read6, frames::write6);
    packed(frames::read7, frames::write7);
    let drops = Cell::new(0);
    let returned = frames::outer(return_after_walk, SEED, &drops, 1.25);
    assert_eq!(returned, (((0x321 * 13) + (SEED ^ 0x7f)) ^ SEED, 3.125));
    assert_eq!(drops.get(), 1);
    let payload =
        catch_unwind(AssertUnwindSafe(|| frames::outer(fail, SEED, &drops, 0.0))).unwrap_err();
    assert_eq!(payload.downcast_ref::<u64>(), Some(&SEED));
    assert_eq!(drops.get(), 2);
    println!("walked 3 frames, 2 drops and 1 caught panic");
}
