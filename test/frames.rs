//! Compiled independently from the caller so a Rust panic has to cross
//! the object boundary, including a probed stack frame and a local cleanup.
use std::cell::Cell;

pub type Callback = fn(&mut [u8], u64) -> u64;

struct Guard<'a>(&'a Cell<u32>);

impl Drop for Guard<'_> {
    fn drop(&mut self) {
        self.0.set(self.0.get().wrapping_add(1));
    }
}

#[inline(never)]
pub fn deep(f: Callback, seed: u64) -> (u64, u64) {
    let mut scratch = [seed as u8; 40_960];
    let result = f(&mut scratch, seed);
    (result, seed ^ u64::from(scratch[40_959]))
}

#[inline(never)]
pub fn middle(f: Callback, seed: u64, drops: &Cell<u32>) -> u64 {
    let _guard = Guard(drops);
    let (a, b) = deep(f, seed);
    a.wrapping_mul(13).wrapping_add(b)
}

#[inline(never)]
pub fn outer(f: Callback, seed: u64, drops: &Cell<u32>, scale: f64) -> (u64, f64) {
    let result = middle(f, seed, drops);
    (result ^ seed, scale * 2.5)
}

// Both indirect calls can throw. After inlining this helper their different
// continuations must still go through guarded_pair's one cleanup on panic.
fn pair_helper(f: fn(u64) -> (u64, u64), seed: u64) -> (u64, u64) {
    let (lo, hi) = f(seed);
    if lo == 0 {
        return (hi, seed);
    }
    let (a, b) = f(hi);
    (lo ^ a, hi ^ b)
}

#[inline(never)]
pub fn guarded_pair(f: fn(u64) -> (u64, u64), seed: u64, drops: &Cell<u32>) -> (u64, u64) {
    let _guard = Guard(drops);
    pair_helper(f, seed)
}

// Cross the same stock / Stogir boundary with unaligned, packed values.
// Optimized rustc represents these by i24, i40, i48 and i56 respectively.
macro_rules! packed {
    ($read:ident, $write:ident, $n:expr) => {
        #[inline(never)]
        pub fn $read(src: &[u8; $n]) -> [u8; $n] {
            *src
        }
        #[inline(never)]
        pub fn $write(dst: &mut [u8; $n], value: [u8; $n]) {
            *dst = value;
        }
    };
}

packed!(read3, write3, 3);
packed!(read5, write5, 5);
packed!(read6, write6, 6);
packed!(read7, write7, 7);

#[inline(never)]
pub fn private_literal() -> &'static [u8] {
    b"linked private data"
}

// A const array in value position initially becomes a full copy into a
// stack slot. Its read-only copy can use the original storage. The mutable
// and escaping copies below must stay independent.
const TABLE: [u32; 257] = {
    let mut t = [0; 257];
    let mut i = 0;
    while i < t.len() {
        t[i] = i as u32 * 71;
        i += 1;
    }
    t
};

#[inline(never)]
pub fn lookup(index: usize) -> u32 {
    TABLE[index]
}

#[inline(never)]
pub fn change(index: usize, value: u32) -> u32 {
    let mut t = TABLE;
    t[index] = value;
    t[49]
}

#[inline(never)]
pub fn pass_to_caller(edit: fn(&mut [u32; 257])) -> u32 {
    let mut t = TABLE;
    edit(&mut t);
    t[49]
}

#[inline(never)]
pub fn observed(data: &[u8]) -> usize {
    std::hint::black_box(data).len()
}

#[inline(never)]
pub fn subtract_word(value: &mut u32) {
    *value = value.wrapping_sub(7);
}

#[inline(never)]
pub fn add_narrow(a: u8, b: u16, c: u32) -> u64 {
    u64::from(a.wrapping_sub(1))
        | (u64::from(b.wrapping_sub(32768)) << 8)
        | (u64::from(c.wrapping_sub(0x8000_0001)) << 24)
}

#[inline(never)]
pub fn copy_bytes(dst: &mut [u8], src: &[u8]) {
    dst.copy_from_slice(src);
}

#[inline(never)]
pub fn move_bytes(dst: &mut [u8], start: usize) {
    dst.copy_within(start.., 0);
}

#[inline(never)]
pub fn fill_bytes(dst: &mut [u8], byte: u8) {
    dst.fill(byte);
}

// This copy reads a local array. The frame must stay live through the call.
#[inline(never)]
pub fn copy_local(dst: &mut [u8], seed: u8) {
    let mut local = [seed; 257];
    std::hint::black_box(&mut local);
    dst.copy_from_slice(&local[..dst.len()]);
}
