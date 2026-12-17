// Calls that end a function, by "tail", where each function of a chain may want more
// or less of the stack for its arguments than the one before it, and by C's
// convention and Rust's, where they want the same.
#![feature(explicit_tail_calls, rust_tail_cc)]
#![allow(incomplete_features, improper_ctypes_definitions)]
use std::hint::black_box;

// From no argument on the stack to many, and back, for long enough that any stack
// left behind at each step would run out.
#[inline(never)]
extern "tail" fn few(n: u64, sum: u64) -> u64 {
    if n == 0 {
        return sum;
    }
    become many(n - 1, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, sum, n as u8, n as f32);
}
#[inline(never)]
extern "tail" fn many(n: u64, a: u64, b: u64, c: u64, d: u64, e: u64, f: u64, g: u64, h: u64, i: u64, j: u64, sum: u64, k: u8, l: f32) -> u64 {
    let sum = sum.wrapping_mul(31).wrapping_add(a ^ b << 1 ^ c << 2 ^ d << 3 ^ e << 4 ^ f << 5 ^ g << 6 ^ h << 7 ^ i << 8 ^ j << 9 ^ k as u64 ^ l as u64);
    if n % 3 == 0 {
        become some(n, sum, j, i, h, g, f, e, d);
    }
    become few(n, sum);
}
#[inline(never)]
extern "tail" fn some(n: u64, sum: u64, a: u64, b: u64, c: u64, d: u64, e: u64, f: u64, g: u64) -> u64 {
    if n == 0 {
        return sum;
    }
    // Arguments of its own on the stack, each where the other goes.
    become many(n - 1, g, f, e, d, c, b, a, g, f, e, sum ^ a, b as u8, c as f32);
}

#[inline(never)]
extern "tail" fn wide(a: u128, b: i128, c: f64, d: u128, e: u128, f: u16, n: u32) -> (u128, u64) {
    if n == 0 {
        return (a ^ b as u128 ^ d ^ e, c.to_bits() ^ f as u64);
    }
    become wide(b as u128, d as i128, c + 1.0, e, a.wrapping_add(1), f.wrapping_mul(3), n - 1);
}
#[inline(never)]
extern "tail" fn floats(a: f64, b: f64, c: f64, d: f64, e: f64, f: f64, g: f64, h: f64, i: f64, j: f32, n: u32) -> f64 {
    if n == 0 {
        return a + b * 2.0 + c * 3.0 + d * 4.0 + e * 5.0 + f * 6.0 + g * 7.0 + h * 8.0 + i * 9.0 + j as f64 * 10.0;
    }
    become floats(i, a, b, c, d, e, f, g, h, j + 0.5, n - 1);
}

// Through a pointer, from functions that go on after: what is in their frames, and
// the stack pointer, is as it was.
type Step = extern "tail" fn(u64, u64) -> u64;
#[inline(never)]
extern "tail" fn plain(n: u64, sum: u64) -> u64 {
    n ^ sum
}
#[inline(never)]
fn among(steps: &[Step], seed: u64) -> u64 {
    let mut kept = [seed; 24];
    for round in 0..40 {
        for (at, step) in steps.iter().enumerate() {
            let x = black_box(step)(round + at as u64, kept[at]);
            kept[(at + round as usize) % 24] ^= x;
            kept[(at * 7 + 5) % 24] = kept[(at * 7 + 5) % 24].rotate_left(9);
        }
    }
    kept.iter().fold(0, |a, b| a.wrapping_mul(0x100000001b3) ^ b)
}

// And by way of a call that ends the function, with that of the one called.
#[inline(never)]
extern "tail" fn through(step: Step, n: u64, a: [u64; 2], b: u64, c: u64, d: u64, e: u64, f: u64, g: u64) -> u64 {
    let more = black_box([a[0], a[1], b, c, d, e, f, g]);
    become step(n, more.iter().sum());
}

// What comes out of a chain by a panic, caught where the chain was begun.
struct Loud<'a>(&'a std::cell::Cell<u64>, u64);
impl Drop for Loud<'_> {
    fn drop(&mut self) {
        self.0.set(self.0.get() * 10 + self.1);
    }
}
#[inline(never)]
fn around(n: u64, seen: &std::cell::Cell<u64>) -> u64 {
    let _one = Loud(seen, 1);
    let x = few(black_box(n), 3);
    let _two = Loud(seen, 2);
    let y = several(black_box(n), x, &[x, 1, 2]);
    if y % 2 == black_box(2) {
        panic!("never");
    }
    if n > 5 {
        std::panic::resume_unwind(Box::new(y));
    }
    y
}
#[inline(never)]
fn several(n: u64, x: u64, all: &[u64]) -> u64 {
    all.iter().map(|y| few(n % 7, x ^ y)).fold(0, u64::wrapping_add)
}

// The same arguments, by Rust's own convention and by C's.
#[inline(never)]
fn rusts(n: u32, a: [u64; 5], b: (u8, u64, u16), c: u128, d: u64, e: u64, f: u64) -> u64 {
    if n == 0 {
        return a.iter().fold(b.0 as u64 ^ b.1 ^ b.2 as u64, |x, y| x.wrapping_mul(5) ^ y) ^ c as u64 ^ d ^ e << 1 ^ f << 2;
    }
    become rusts(n - 1, [a[4], a[0], a[1], a[2], a[3]], (b.0.wrapping_add(1), b.1 ^ 9, b.2.wrapping_mul(2)), c + 1, e, f, d);
}

#[cfg(target_arch = "x86_64")]
mod copied {
    use super::*;
    // Records that C has copied onto the stack, of sizes that are whole words and not.
    macro_rules! sized {
        ($($name:ident $bytes:literal)*) => { $(
            #[repr(C)] #[derive(Clone, Copy)] pub struct $name([u8; $bytes]);
            impl $name {
                fn new(seed: u8) -> $name { let mut x = $name([0; $bytes]); for (i, b) in x.0.iter_mut().enumerate() { *b = seed.wrapping_mul(37).wrapping_add(i as u8); } x }
                fn sum(&self) -> u64 { self.0.iter().fold(7, |x, b| x.wrapping_mul(0x100000001b3) ^ *b as u64) }
            }
        )* }
    }
    sized! { A 17 B 24 C 31 D 100 E 3000 }
    #[repr(C, align(16))] #[derive(Clone, Copy)] pub struct F(u64, u64, u64);
    #[repr(C)] #[derive(Clone, Copy)] pub struct G(f64, f64, u64);

    #[inline(never)]
    extern "tail" fn one(n: u32, a: A, sum: u64) -> u64 {
        if n == 0 { return sum ^ a.sum(); }
        become two(B::new(n as u8), n - 1, C::new(sum as u8), sum.wrapping_mul(3) ^ a.sum(), F(1, n as u64, sum));
    }
    #[inline(never)]
    extern "tail" fn two(b: B, n: u32, c: C, sum: u64, f: F) -> u64 {
        let sum = sum ^ b.sum() ^ c.sum() ^ f.0 ^ f.1 << 8 ^ f.2 << 16 ^ (&raw const f as u64 % 16);
        if n == 0 { return sum; }
        if n % 5 == 0 { become large(E::new(sum as u8), n, D::new(n as u8), sum); }
        become one(n - 1, A::new(n as u8), sum);
    }
    #[inline(never)]
    extern "tail" fn large(e: E, n: u32, d: D, sum: u64) -> u64 {
        become one(n - 1, A::new(d.0[99]), sum ^ e.sum() ^ d.sum());
    }
    // Each where the other was, and what is passed still wanted as it is written.
    #[inline(never)]
    extern "tail" fn swapped(x: B, y: B, g: G, n: u32) -> u64 {
        if n == 0 { return x.sum() ^ y.sum().rotate_left(3) ^ g.0.to_bits() ^ g.1.to_bits() << 1 ^ g.2; }
        become swapped(y, x, G(g.1, g.0 + 1.0, g.2 ^ x.0[23] as u64), n - 1);
    }
    #[inline(never)]
    extern "C" fn cs(x: C, y: C, n: u32, d: D) -> u64 {
        if n == 0 { return x.sum() ^ y.sum().rotate_left(3) ^ d.sum(); }
        become cs(y, x, n - 1, D::new(d.0[7]));
    }
    pub fn all() {
        for n in [0, 1, 2, 9, 300, 30_001] {
            let n = black_box(n);
            println!("copied {n} {:x} {:x} {:x}", one(n, A::new(5), 6), two(B::new(1), n, C::new(2), 3, F(4, 5, 6)), large(E::new(1), n + 1, D::new(2), 3));
            println!("swapped {n} {:x} {:x}", swapped(B::new(1), B::new(2), G(1.5, 2.5, 3), n), cs(C::new(1), C::new(2), n, D::new(3)));
        }
    }
}

fn main() {
    // rustc.py compares with the same program of functions and calls like any others,
    // which needs more room: LLVM does not compile every one of these calls.
    std::thread::Builder::new().stack_size(if cfg!(plainly) { 4 << 30 } else { 1 << 20 }).spawn(all).unwrap().join().unwrap();
}

fn all() {
    for n in [0, 1, 2, 3, 10, 300_003] {
        println!("chain {n} {:x}", few(black_box(n), 1));
        println!("some {n} {:x}", some(black_box(n), 1, 2, 3, 4, 5, 6, 7, 8));
    }
    for n in [0, 1, 4, 1001] {
        println!("wide {n} {:x?}", wide(1 << 100, -5, 1.25, 7 << 70, 9, 3, black_box(n)));
        println!("floats {n} {}", floats(1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0, 8.0, 9.0, 10.0, black_box(n)));
        println!("rust {n} {:x}", rusts(black_box(n), [1, 2, 3, 4, 5], (6, 7, 8), 9, 10, 11, 12));
    }
    println!("among {:x}", among(&[few, plain, few, plain, few], 11));
    println!("through {:x} {:x}", through(few, black_box(9), [1, 2], 3, 4, 5, 6, 7, 8), through(plain, black_box(9), [1, 2], 3, 4, 5, 6, 7, 8));
    for n in [3, 8] {
        let seen = std::cell::Cell::new(0);
        let out = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| around(n, &seen)));
        println!("around {n} {:?} {}", out.map_err(|x| *x.downcast::<u64>().unwrap()), seen.get());
    }
    #[cfg(target_arch = "x86_64")]
    copied::all();
}
