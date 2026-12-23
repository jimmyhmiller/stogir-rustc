//! Vectors of integers of every size that is kept whole, and some that are
//! not: each operation on lanes at and beside every edge, masks of all the
//! kinds that are asked about, and the shapes a hash table looks up with.
#![feature(portable_simd)]
use std::hint::black_box;
use std::simd::prelude::*;

fn mix(h: &mut u64, v: u64) { *h = (*h ^ v).wrapping_mul(0x9e37_79b9_7f4a_7c15).rotate_left(23) }

macro_rules! every { ($($run:ident $lane:ident $signed:ident $mask:ident $n:literal;)*) => {
    $(#[inline(never)] fn $run(seed: u64) -> u64 {
        type V = Simd<$lane, $n>;
        type S = Simd<$signed, $n>;
        const TOP: $lane = 1 << ($lane::BITS - 1);
        const EDGES: [$lane; 8] = [0, 1, TOP - 1, TOP, TOP + 1, $lane::MAX - 1, $lane::MAX, 0x55];
        #[inline(never)] fn lanes(h: &mut u64, v: V) { for x in v.to_array() { mix(h, x as u64) } }
        #[inline(never)] fn arithmetic(a: V, b: V, c: $lane) -> [V; 8] {
            [a + b, a - b, a & b, a | b, a ^ b, !a, a + V::splat(c), V::splat(1) - b]
        }
        #[inline(never)] fn moved(a: V) -> [V; 6] {
            [a >> V::splat(1), a << V::splat(1), a >> V::splat($lane::BITS as $lane - 1), a << V::splat($lane::BITS as $lane - 1), a >> V::splat(3), a << V::splat(4)]
        }
        #[inline(never)] fn compared(a: V, b: V) -> [Mask<$signed, $n>; 10] {
            let (x, y): (S, S) = (a.cast(), b.cast());
            [a.simd_eq(b), a.simd_ne(b), a.simd_lt(b), a.simd_le(b), a.simd_gt(b), a.simd_ge(b), x.simd_lt(y), x.simd_le(y), x.simd_gt(y), x.simd_ge(y)]
        }
        #[inline(never)] fn signs(a: V, c: $lane) -> [Mask<$signed, $n>; 5] {
            let x: S = a.cast();
            [x.simd_lt(S::splat(0)), x.simd_ge(S::splat(0)), a.simd_eq(V::splat(c)), x.is_negative(), a.simd_ne(V::splat($lane::MAX))]
        }
        #[inline(never)] fn asked(h: &mut u64, m: Mask<$signed, $n>, a: V, b: V) {
            mix(h, m.all() as u64 + 2 * m.any() as u64 + 4 * (!m).all() as u64 + 8 * m.test(1) as u64);
            mix(h, m.to_bitmask());
            lanes(h, m.select(a, b));
            lanes(h, m.to_simd().cast());
        }
        #[inline(never)] fn masks(h: &mut u64, p: Mask<$signed, $n>, q: Mask<$signed, $n>, a: V, b: V) {
            for m in [p & q, p | q, p ^ q, !p] { asked(h, m, a, b) }
        }
        #[inline(never)] fn chosen(which: bool, a: V, b: V) -> V { if which { a } else { b + V::splat(3) } }
        // The same without a branch, for which LLVM's `select` is given two whole vectors.
        #[inline(never)] fn picked(which: bool, a: V, b: V) -> V { std::hint::select_unpredictable(which, a, b) }
        // Round a loop, so that what is carried is a vector.
        #[inline(never)] fn carried(list: &[[$lane; $n]]) -> V {
            let mut sum = V::splat(0);
            for x in list { sum = (sum ^ V::from_array(*x)) + V::splat(5) }
            sum
        }
        let mut h = seed;
        let mut list = vec![];
        for k in 0..24usize {
            let a = V::from_array(std::array::from_fn(|i| EDGES[(i + k) % 8]));
            let b = V::from_array(std::array::from_fn(|i| EDGES[(i * 3 + k / 8) % 8]));
            let (a, b) = black_box((a, if k == 23 { a } else { b }));
            list.push(a.to_array());
            for v in arithmetic(a, b, k as $lane) { lanes(&mut h, v) }
            for v in moved(a) { lanes(&mut h, v) }
            let all = compared(a, b);
            for m in all { asked(&mut h, m, a, b) }
            for m in signs(a, EDGES[k % 8]) { asked(&mut h, m, b, a) }
            masks(&mut h, all[0], all[2], a, b);
            masks(&mut h, all[7], all[8], b, a);
            lanes(&mut h, chosen(k % 3 == 0, a, b));
            for which in [true, false] { lanes(&mut h, picked(black_box(which), a, b)) }
        }
        lanes(&mut h, carried(&list));
        h
    })*
    fn all() { $(println!("{} {:016x}", stringify!($run), $run(7));)* }
} }

every! {
    u8x2 u8 i8 mask8x2 2; u8x3 u8 i8 mask8x3 3; u8x4 u8 i8 mask8x4 4; u8x8 u8 i8 mask8x8 8; u8x16 u8 i8 mask8x16 16; u8x32 u8 i8 mask8x32 32; u8x64 u8 i8 mask8x64 64;
    u16x2 u16 i16 mask16x2 2; u16x4 u16 i16 mask16x4 4; u16x8 u16 i16 mask16x8 8; u16x16 u16 i16 mask16x16 16;
    u32x2 u32 i32 mask32x2 2; u32x4 u32 i32 mask32x4 4; u32x8 u32 i32 mask32x8 8;
    u64x2 u64 i64 mask64x2 2; u64x4 u64 i64 mask64x4 4;
}

#[inline(never)] fn recast(a: u8x16) -> [u64; 4] {
    let (b, c): (u16x8, u64x2) = unsafe { (std::mem::transmute(a), std::mem::transmute(a)) };
    let d: u128 = unsafe { std::mem::transmute(a) };
    [b[3] as u64 + b[7] as u64, c[0] ^ c[1], d as u64, (d >> 64) as u64]
}
#[inline(never)] fn constants(a: u8x16, b: u8x8) -> (u8x16, u8x8, bool) {
    let ramp = u8x16::from_array([0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 250]);
    ((a + ramp) ^ u8x16::splat(0x80), b | u8x8::from_array([1, 0, 0, 4, 0, 255, 0, 8]), a.simd_eq(ramp).any())
}
#[inline(never)] fn spread_out(a: u8x8, b: u16x8) -> (u16x8, u8x8) { (a.cast(), (b >> u16x8::splat(4)).cast()) }

#[cfg(target_arch = "aarch64")]
mod table {
    use std::arch::aarch64::*;
    /// What a hash table asks of eight control bytes.
    #[inline(never)] pub fn asked(ctrl: &[u8; 8], tag: u8) -> [u64; 5] {
        unsafe {
            let group = vld1_u8(ctrl.as_ptr());
            let word = |m| vget_lane_u64::<0>(vreinterpret_u64_u8(m));
            let found = word(vceq_u8(group, vdup_n_u8(tag))) & 0x8080_8080_8080_8080;
            let special = word(vcltz_s8(vreinterpret_s8_u8(group))) & 0x8080_8080_8080_8080;
            let full = word(vcgez_s8(vreinterpret_s8_u8(group))) & 0x8080_8080_8080_8080;
            let turned = word(vorr_u8(vcltz_s8(vreinterpret_s8_u8(group)), vdup_n_u8(0x80)));
            [found, special, full, turned, (found.trailing_zeros() / 8 + special.leading_zeros()) as u64]
        }
    }
}

/// Eight rows of vectors turned into columns: more whole registers alive across
/// calls than a callee keeps all of.
#[cfg(target_arch = "aarch64")]
mod turned {
    use std::arch::aarch64::*;
    #[derive(Clone, Copy)]
    #[repr(C, align(16))]
    pub struct V { neon: int16x8_t }
    #[inline]
    fn vtrq32(a: int16x8_t, b: int16x8_t) -> (int16x8_t, int16x8_t) {
        unsafe {
            let r = vtrnq_s32(vreinterpretq_s32_s16(a), vreinterpretq_s32_s16(b));
            (vreinterpretq_s16_s32(r.0), vreinterpretq_s16_s32(r.1))
        }
    }
    #[inline(never)]
    pub fn transpose(data: [V; 8]) -> [V; 8] {
        unsafe {
            let (q0, q2) = vtrq32(data[0].neon, data[2].neon);
            let (q1, q3) = vtrq32(data[1].neon, data[3].neon);
            let (q4, q6) = vtrq32(data[4].neon, data[6].neon);
            let (q5, q7) = vtrq32(data[5].neon, data[7].neon);
            let b1 = vtrnq_s16(q0, q1);
            let b2 = vtrnq_s16(q2, q3);
            let b3 = vtrnq_s16(q4, q5);
            let b4 = vtrnq_s16(q6, q7);
            [
                V { neon: vcombine_s16(vget_low_s16(b1.0), vget_low_s16(b3.0)) },
                V { neon: vcombine_s16(vget_low_s16(b1.1), vget_low_s16(b3.1)) },
                V { neon: vcombine_s16(vget_low_s16(b2.0), vget_low_s16(b4.0)) },
                V { neon: vcombine_s16(vget_low_s16(b2.1), vget_low_s16(b4.1)) },
                V { neon: vcombine_s16(vget_high_s16(b1.0), vget_high_s16(b3.0)) },
                V { neon: vcombine_s16(vget_high_s16(b1.1), vget_high_s16(b3.1)) },
                V { neon: vcombine_s16(vget_high_s16(b2.0), vget_high_s16(b4.0)) },
                V { neon: vcombine_s16(vget_high_s16(b2.1), vget_high_s16(b4.1)) },
            ]
        }
    }
    pub fn show() {
        let a: [[i16; 8]; 8] = std::array::from_fn(|i| std::array::from_fn(|j| (i * 8 + j) as i16 + 1));
        let r: [[i16; 8]; 8] = unsafe { std::mem::transmute(transpose(std::mem::transmute(a))) };
        for row in r { println!("{row:?}") }
    }
}

fn main() {
    all();
    let mut h = 1;
    for k in 0..40u8 {
        let a = u8x16::from_array(std::array::from_fn(|i| (i as u8).wrapping_mul(k).wrapping_add(k % 5 * 51)));
        let b = u8x8::from_array(std::array::from_fn(|i| (i as u8).wrapping_mul(37) ^ k));
        for x in recast(black_box(a)) { mix(&mut h, x) }
        let (x, y, z) = constants(black_box(a), black_box(b));
        for v in x.to_array() { mix(&mut h, v as u64) }
        for v in y.to_array() { mix(&mut h, v as u64) }
        mix(&mut h, z as u64);
        let (x, y) = spread_out(black_box(b), black_box(u16x8::splat(0x1ff0) + b.cast()));
        for v in x.to_array() { mix(&mut h, v as u64) }
        for v in y.to_array() { mix(&mut h, v as u64) }
    }
    println!("others {h:016x}");
    #[cfg(target_arch = "aarch64")]
    for tag in [0, 1, 0x7f, 0x80, 0xff] {
        for ctrl in [[0, 1, 0x7f, 0x80, 0xff, 0xfe, 0x81, 0], [tag; 8], [0x7e, 0xff, tag, 3, tag, 0x80, 0x80, tag]] {
            println!("table {:x?}", table::asked(black_box(&ctrl), tag));
        }
    }
    #[cfg(target_arch = "aarch64")]
    turned::show();
}
