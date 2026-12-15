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
    assert_eq!(frames::observed(b"observed"), 8);
    for x in [0u32, 1, 6, 7, 8, 255, 32768, 0x8000_0000, u32::MAX] {
        let mut y = x;
        frames::subtract_word(&mut y);
        assert_eq!(y, x.wrapping_sub(7));
        let value = frames::add_narrow(x as u8, x as u16, x);
        assert_eq!(value as u8, (x as u8).wrapping_sub(1));
        assert_eq!((value >> 8) as u16, (x as u16).wrapping_sub(32768));
        assert_eq!(value >> 24, u64::from(x.wrapping_sub(0x8000_0001)));
    }
    let src: [u8; 257] = std::array::from_fn(|i| (i * 29) as u8);
    for n in [0, 1, 7, 16, 37, 256, 257] {
        let mut dst = [0x55; 258];
        frames::copy_bytes(&mut dst[..n], &src[..n]);
        assert_eq!(&dst[..n], &src[..n]);
        let start = n / 3;
        frames::move_bytes(&mut dst[..n], start);
        assert_eq!(&dst[..n - start], &src[start..n]);
        assert_eq!(&dst[n - start..n], &src[n - start..n]);
        frames::fill_bytes(&mut dst[..n], 0x97);
        assert!(dst[..n].iter().all(|&b| b == 0x97));
        frames::copy_local(&mut dst[..n], 0xec);
        assert!(dst[..n].iter().all(|&b| b == 0xec));
        assert!(dst[n..].iter().all(|&b| b == 0x55));
    }
    packed(frames::read3, frames::write3);
    packed(frames::read5, frames::write5);
    packed(frames::read6, frames::write6);
    packed(frames::read7, frames::write7);
    for i in 0..257 {
        assert_eq!(frames::lookup(i), i as u32 * 71);
        assert_eq!(frames::change(i, 123), if i == 49 { 123 } else { 49 * 71 });
    }
    assert_eq!(frames::pass_to_caller(|t| t[49] = 456), 456);
    assert_eq!(frames::lookup(49), 49 * 71);
    let pair_drops = Cell::new(0);
    let pair = |i: u64| (i, i + 1);
    assert_eq!(frames::guarded_pair(pair, 0, &pair_drops), (1, 0));
    assert_eq!(frames::guarded_pair(pair, 6, &pair_drops), (6 ^ 7, 7 ^ 8));
    assert_eq!(pair_drops.get(), 2);
    for start in [8, 7] {
        let fail_at_eight = |i: u64| {
            if i == 8 {
                panic_any(i);
            }
            (i, i + 1)
        };
        let error = catch_unwind(AssertUnwindSafe(|| {
            frames::guarded_pair(fail_at_eight, start, &pair_drops)
        }))
        .unwrap_err();
        assert_eq!(error.downcast_ref::<u64>(), Some(&8));
    }
    assert_eq!(pair_drops.get(), 4);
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
