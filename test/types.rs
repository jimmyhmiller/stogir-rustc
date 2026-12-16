//! Half and quadruple precision, and what is as wide as two 128-bit integers.
//! Every line is made from values the compiler cannot see through.
#![feature(f16, f128, float_minimum_maximum, signed_bigint_helpers)]
#![allow(unused, improper_ctypes_definitions)]
use std::hint::black_box as bb;

const HALVES: [u16; 24] = [
    0, 0x8000, 1, 0x8001, 0x03ff, 0x0400, 0x3800, 0x3bff, 0x3c00, 0x3c01, 0xbc00, 0x3e00, 0x4000, 0x4248, 0xc500, 0x63ff, 0x6400, 0x7bff,
    0xfbff, 0x7c00, 0xfc00, 0x7e00, 0x7d55, 0xfe12,
];
const QUADS: [u128; 22] = [
    0, 1 << 127, 1, 0x0000ffffffffffffffffffffffffffff, 0x00010000000000000000000000000000, 0x3ffe0000000000000000000000000000,
    0x3fff0000000000000000000000000000, 0x3fff0000000000000000000000000001, 0xbfff0000000000000000000000000000,
    0x4000921fb54442d18469898cc51701b8, 0xc0014000000000000000000000000000, 0x403dffffffffffffffffffffffffffff,
    0x403e0000000000000000000000000000, 0x407dffffffffffffffffffffffffffff, 0x407e0000000000000000000000000000,
    0x407effffffffffffffffffffffffffff, 0x7ffeffffffffffffffffffffffffffff, 0x7fff0000000000000000000000000000,
    0xffff0000000000000000000000000000, 0x7fff8000000000000000000000000000, 0xfffe1234567890abcdef1234567890ab, 0x3c000000000000000000123400000000,
];

macro_rules! conversions {
    ($x:ident, $w:ident: $($t:ident),*) => {{ $(let i = $x as $t; print!(" {i:x} {:x}", (bb(i) as $w).to_bits());)* println!(); }};
}

/// The bits of what was computed, any NaN as the one: which is not said.
fn n16(x: f16) -> u16 { if x.is_nan() { 0x7e00 } else { x.to_bits() } }
fn n128(x: f128) -> u128 { if x.is_nan() { 0x7fff8 << 108 } else { x.to_bits() } }

#[inline(never)]
fn halves(a: f16, b: f16) {
    println!("{:04x} {:04x}: {:04x} {:04x} {:04x} {:04x} {:04x} {:04x} {:04x} {:04x}", a.to_bits(), b.to_bits(), n16(a + b),
        n16(a - b), n16(a * b), n16(a / b), n16(a % b), (-a).to_bits(), a.abs().to_bits(), a.copysign(b).to_bits());
    println!("  {} {} {} {} {} {} {:?}", a < b, a <= b, a > b, a >= b, a == b, a != b, a.partial_cmp(&b));
    println!("  {:04x} {:04x} {:04x} {:04x}", n16(a.min(b)), n16(a.max(b)), n16(a.minimum(b)), n16(a.maximum(b)));
    println!("  {:08x} {:016x} {:032x} {:?}", (a as f32).to_bits(), (a as f64).to_bits(), n128(a as f128), a);
    conversions!(a, f16: i8, u8, i16, u16, i32, u32, i64, u64);
    // Back, stock rustc calls a routine no library has.
    println!("  {:x} {:x}", a as i128, a as u128);
}

#[inline(never)]
fn quads(a: f128, b: f128) {
    println!("{:032x} {:032x}: {:032x} {:032x} {:032x} {:032x} {:032x} {:032x} {:032x}", a.to_bits(), b.to_bits(), n128(a + b),
        n128(a - b), n128(a * b), n128(a / b), (-a).to_bits(), a.abs().to_bits(), a.copysign(b).to_bits());
    println!("  {} {} {} {} {} {} {:?}", a < b, a <= b, a > b, a >= b, a == b, a != b, a.partial_cmp(&b));
    println!("  {:032x} {:032x} {:032x} {:032x}", n128(a.min(b) + 0.0), n128(a.max(b) + 0.0), n128(a.minimum(b)), n128(a.maximum(b)));
    println!("  {:04x} {:08x} {:016x}", (a as f16).to_bits(), (a as f32).to_bits(), (a as f64).to_bits());
    conversions!(a, f128: i8, u8, i16, u16, i32, u32, i64, u64, i128, u128);
}

#[inline(never)]
fn halves_from(x: f32, y: f64) -> (f16, f16) {
    (x as f16, y as f16)
}
/// One more than there are registers for, so that some are on the stack.
#[inline(never)]
extern "C" fn many(a: f16, b: f128, c: f16, d: f16, e: f128, f: f16, g: f16, h: f16, i: f16, j: f128, k: f16, l: u8, m: f16) -> f128 {
    a as f128 + b * 2.0 + c as f128 * 3.0 + d as f128 * 4.0 + e * 5.0 + f as f128 * 6.0 + g as f128 * 7.0 + h as f128 * 8.0
        + i as f128 * 9.0 + j * 10.0 + k as f128 * 11.0 + l as f128 * 12.0 + m as f128 * 13.0
}
#[inline(never)]
fn pair(a: f16, n: u8) -> (f16, u8) {
    (a + a, n + 1)
}
#[repr(C)]
#[derive(Clone, Copy, Debug)]
struct Halves(f16, f16, f16);
#[inline(never)]
extern "C" fn record(x: Halves) -> Halves {
    Halves(x.2, x.0 + x.1, x.1)
}

#[inline(never)]
fn wide(a: u128, b: u128, c: u128, d: u128) {
    let (l, h) = a.carrying_mul(b, c);
    println!("{l:x} {h:x}");
    let (l, h) = a.carrying_mul_add(b, c, d);
    println!("{l:x} {h:x}");
    let (l, h) = (a as i128).carrying_mul_add(b as i128, c as i128, d as i128);
    println!("{l:x} {h:x}");
    println!("{a} {b} {}", c % (d | 1));
}

fn main() {
    for a in HALVES {
        for b in HALVES {
            halves(bb(f16::from_bits(a)), bb(f16::from_bits(b)));
        }
    }
    for a in QUADS {
        for b in QUADS {
            quads(bb(f128::from_bits(a)), bb(f128::from_bits(b)));
        }
    }
    let mut h = 7u64;
    for _ in 0..20000 {
        h = h.wrapping_mul(0x9E3779B97F4A7C15).rotate_left(23) ^ 0x1234567;
        // Mostly near the halves' range, and near the middle between two of them.
        let y = f64::from_bits((h & 0x800f_ffff_ffff_ffff) | ((h >> 52 & 63) + 990) << 52);
        let z = f64::from_bits(y.to_bits() & !0x3ff_ffff_ffff | (h >> 60 & 3) << 41 | h >> 63);
        for y in [y, z] {
            let (a, b) = halves_from(y as f32, y);
            if a.to_bits() != b.to_bits() || h % 64 == 0 {
                println!("{:016x} {:04x} {:04x}", y.to_bits(), a.to_bits(), b.to_bits());
            }
        }
        let (a, b, c) = (f16::from_bits(h as u16), f16::from_bits((h >> 16) as u16), f16::from_bits((h >> 32) as u16));
        if h % 16 == 0 {
            let x = a.mul_add(b, c);
            println!("{:04x} {:04x}", if x.is_nan() { 0 } else { x.to_bits() }, (bb(h) as f16).to_bits());
        }
        if h % 64 == 1 {
            wide(h as u128 * h as u128, !(h as u128) << 3, (h as u128) << 64 | 5, (h as u128) << 90);
        }
    }
    println!("{:032x}", many(bb(1.5), bb(2.25), 3.0, 4.0, bb(5.5), 6.0, 7.0, 8.0, bb(9.0), bb(10.0), 11.0, bb(12), bb(13.0)).to_bits());
    println!("{:?} {:?}", pair(bb(2.5), bb(7)), record(bb(Halves(1.0, 2.0, 3.0))));
    wide(u128::MAX, u128::MAX, u128::MAX, u128::MAX);
}
