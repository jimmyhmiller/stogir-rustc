// What optimizing leaves out: copies of whole objects, and functions whose code is
// another's. rustc.py looks at the code, without the bodies of what is called.
#![crate_type = "lib"]
use std::hint::black_box;

pub struct Big {
    pub a: [u64; 64],
    pub b: String,
}
pub struct Wrap {
    n: u64,
    big: Big,
}
extern "Rust" {
    fn make() -> Big;
    fn take(b: Big);
    fn look(b: &Big);
    fn take_wrap(w: Wrap);
}

// Each is made where it is taken from.
#[no_mangle]
pub unsafe fn moved() {
    let x = make();
    let y = x;
    take(y)
}
#[no_mangle]
pub unsafe fn wrapped(n: u64) {
    let x = make();
    let w = Wrap { n, big: x };
    take_wrap(w)
}
#[inline(always)]
unsafe fn through<F: FnOnce() -> Big>(f: F) -> Big {
    let r = f();
    r
}
#[no_mangle]
pub unsafe fn handed() -> u8 {
    let x = through(|| through(|| make()));
    take(x);
    7
}
// Both are looked at, and may be told apart.
#[no_mangle]
pub unsafe fn looked() {
    let x = make();
    look(&x);
    let y = x;
    look(&y);
    take(y)
}

// The same code, then callers of the same, then those that call themselves.
#[inline(never)]
fn triple_u(x: u32) -> u32 {
    black_box(x).wrapping_mul(3)
}
#[inline(never)]
fn triple_i(x: i32) -> i32 {
    black_box(x).wrapping_mul(3)
}
#[inline(never)]
fn odd_u(x: u32) -> u32 {
    black_box(triple_u(x)) | 1
}
#[inline(never)]
fn odd_i(x: i32) -> i32 {
    black_box(triple_i(x)) | 1
}
#[inline(never)]
fn count_u(x: &[u16]) -> usize {
    if x.is_empty() { 0 } else { black_box(1) + count_u(&x[1..]) }
}
#[inline(never)]
fn count_i(x: &[i16]) -> usize {
    if x.is_empty() { 0 } else { black_box(1) + count_i(&x[1..]) }
}
// Alike but for what it adds.
#[inline(never)]
fn odd_more(x: u32) -> u32 {
    black_box(triple_u(x)) | 3
}
#[no_mangle]
pub fn all(x: u32, y: &[u16], z: &[i16]) -> usize {
    odd_u(x) as usize
        + odd_i(x as i32) as usize
        + odd_more(x) as usize
        + count_u(y)
        + count_i(z)
        + triple_i(x as i32) as usize
}

// What a reference leads to is somewhere, and so is what is inside something: neither is asked.
// So it is with an address read from something that has one, as each round of a loop over a
// vector would ask. What may be nothing is, and arithmetic that is not said to stay in anything.
#[unsafe(no_mangle)]
pub fn asked_reference(p: &u32) -> u32 {
    if std::ptr::from_ref(p).is_null() { 7 } else { *p }
}
#[unsafe(no_mangle)]
pub unsafe fn asked_inside(p: &[u32], i: usize) -> bool {
    unsafe { p.as_ptr().add(i) }.is_null()
}
#[unsafe(no_mangle)]
pub fn asked_anywhere(p: &u32, i: usize) -> bool {
    std::ptr::from_ref(p).wrapping_add(i).is_null()
}
#[unsafe(no_mangle)]
pub fn asked_read(p: &&u32) -> u32 {
    if std::ptr::from_ref::<u32>(*p).is_null() { 11 } else { 12 }
}
#[unsafe(no_mangle)]
pub fn asked_vector(v: &Vec<u32>) -> u32 {
    if v.as_ptr().is_null() { 13 } else { 14 }
}
#[unsafe(no_mangle)]
pub fn asked_read_maybe(p: &Option<&u32>) -> bool {
    p.is_none()
}
#[unsafe(no_mangle)]
pub fn asked_maybe(p: Option<&u32>) -> bool {
    p.is_none()
}
