//! A mask as bits and back, for every number of lanes there is and lanes of
//! several sizes: as a number, as bytes, and chosen by; the bits known and not.
//! It checks itself: LLVM 23 chooses lane 8 of 9 by another bit than the ninth.
#![feature(repr_simd, core_intrinsics)]
#![allow(internal_features)]
use std::hint::black_box;
use std::intrinsics::simd::{simd_bitmask, simd_lt, simd_select_bitmask};

#[repr(simd)]
#[derive(Clone, Copy)]
struct Lanes<T, const N: usize>([T; N]);

macro_rules! masks { ($name:ident $lane:ident: $(($n:literal, $bits:ty, $bytes:literal))*) => {
    fn $name() { $({
        let mut seed = 12345u32 + $n;
        let mut next = || { seed = seed.wrapping_mul(1664525).wrapping_add(1013904223); (seed >> 18) as $lane % 10 };
        let (x, y): ([$lane; $n], [$lane; $n]) = (std::array::from_fn(|_| next()), std::array::from_fn(|_| next()));
        let chosen = |by: u64| -> [$lane; $n] { std::array::from_fn(|k| if by >> k & 1 == 1 { x[k] } else { y[k] }) };
        let expected = (0..$n).fold(0u64, |all, k| all | ((x[k] < y[k]) as u64) << k);
        const KNOWN: $bits = (0x9d2c_5680_71e4_a35bu64 >> (64 - $n)) as $bits;
        unsafe {
            let (a, b) = (black_box(Lanes(x)), black_box(Lanes(y)));
            let less: Lanes<$lane, $n> = simd_lt(a, b);
            let bits: $bits = simd_bitmask(less);
            let bytes: [u8; $bytes] = simd_bitmask(less);
            assert_eq!(bits as u64, expected);
            assert_eq!(bytes, expected.to_le_bytes()[..$bytes]);
            let by: Lanes<$lane, $n> = simd_select_bitmask(black_box(bits), a, b);
            assert_eq!(std::mem::transmute_copy::<_, [$lane; $n]>(&by), chosen(expected));
            let by: Lanes<$lane, $n> = simd_select_bitmask(black_box(bytes), a, b);
            assert_eq!(std::mem::transmute_copy::<_, [$lane; $n]>(&by), chosen(expected));
            let by: Lanes<$lane, $n> = simd_select_bitmask(KNOWN, a, b);
            assert_eq!(std::mem::transmute_copy::<_, [$lane; $n]>(&by), chosen(KNOWN as u64));
        }
        println!("{} of {}: {expected:x}", $n, stringify!($lane));
    })* }
} }
masks!(of_i8 i8: (2, u8, 1) (3, u8, 1) (4, u8, 1) (5, u8, 1) (6, u8, 1) (7, u8, 1) (8, u8, 1) (9, u16, 2) (10, u16, 2) (11, u16, 2) (12, u16, 2) (13, u16, 2) (14, u16, 2) (15, u16, 2) (16, u16, 2) (17, u32, 3) (18, u32, 3) (19, u32, 3) (20, u32, 3) (21, u32, 3) (22, u32, 3) (23, u32, 3) (24, u32, 3) (25, u32, 4) (26, u32, 4) (27, u32, 4) (28, u32, 4) (29, u32, 4) (30, u32, 4) (31, u32, 4) (32, u32, 4) (33, u64, 5) (34, u64, 5) (35, u64, 5) (36, u64, 5) (37, u64, 5) (38, u64, 5) (39, u64, 5) (40, u64, 5) (41, u64, 6) (42, u64, 6) (43, u64, 6) (44, u64, 6) (45, u64, 6) (46, u64, 6) (47, u64, 6) (48, u64, 6) (49, u64, 7) (50, u64, 7) (51, u64, 7) (52, u64, 7) (53, u64, 7) (54, u64, 7) (55, u64, 7) (56, u64, 7) (57, u64, 8) (58, u64, 8) (59, u64, 8) (60, u64, 8) (61, u64, 8) (62, u64, 8) (63, u64, 8) (64, u64, 8));
masks!(of_i16 i16: (2, u8, 1) (3, u8, 1) (4, u8, 1) (5, u8, 1) (6, u8, 1) (7, u8, 1) (8, u8, 1) (9, u16, 2) (10, u16, 2) (11, u16, 2) (12, u16, 2) (13, u16, 2) (14, u16, 2) (15, u16, 2) (16, u16, 2) (17, u32, 3) (18, u32, 3) (19, u32, 3) (20, u32, 3) (21, u32, 3) (22, u32, 3) (23, u32, 3) (24, u32, 3) (25, u32, 4) (26, u32, 4) (27, u32, 4) (28, u32, 4) (29, u32, 4) (30, u32, 4) (31, u32, 4) (32, u32, 4) (33, u64, 5) (34, u64, 5) (35, u64, 5) (36, u64, 5) (37, u64, 5) (38, u64, 5) (39, u64, 5) (40, u64, 5) (41, u64, 6) (42, u64, 6) (43, u64, 6) (44, u64, 6) (45, u64, 6) (46, u64, 6) (47, u64, 6) (48, u64, 6) (49, u64, 7) (50, u64, 7) (51, u64, 7) (52, u64, 7) (53, u64, 7) (54, u64, 7) (55, u64, 7) (56, u64, 7) (57, u64, 8) (58, u64, 8) (59, u64, 8) (60, u64, 8) (61, u64, 8) (62, u64, 8) (63, u64, 8) (64, u64, 8));
masks!(of_i32 i32: (2, u8, 1) (3, u8, 1) (4, u8, 1) (5, u8, 1) (6, u8, 1) (7, u8, 1) (8, u8, 1) (9, u16, 2) (10, u16, 2) (11, u16, 2) (12, u16, 2) (13, u16, 2) (14, u16, 2) (15, u16, 2) (16, u16, 2) (17, u32, 3) (18, u32, 3) (19, u32, 3) (20, u32, 3) (21, u32, 3) (22, u32, 3) (23, u32, 3) (24, u32, 3) (25, u32, 4) (26, u32, 4) (27, u32, 4) (28, u32, 4) (29, u32, 4) (30, u32, 4) (31, u32, 4) (32, u32, 4) (33, u64, 5) (34, u64, 5) (35, u64, 5) (36, u64, 5) (37, u64, 5) (38, u64, 5) (39, u64, 5) (40, u64, 5) (41, u64, 6) (42, u64, 6) (43, u64, 6) (44, u64, 6) (45, u64, 6) (46, u64, 6) (47, u64, 6) (48, u64, 6) (49, u64, 7) (50, u64, 7) (51, u64, 7) (52, u64, 7) (53, u64, 7) (54, u64, 7) (55, u64, 7) (56, u64, 7) (57, u64, 8) (58, u64, 8) (59, u64, 8) (60, u64, 8) (61, u64, 8) (62, u64, 8) (63, u64, 8) (64, u64, 8));
masks!(of_i64 i64: (2, u8, 1) (3, u8, 1) (4, u8, 1) (5, u8, 1) (6, u8, 1) (7, u8, 1) (8, u8, 1) (9, u16, 2) (10, u16, 2) (11, u16, 2) (12, u16, 2) (13, u16, 2) (14, u16, 2) (15, u16, 2) (16, u16, 2) (17, u32, 3) (18, u32, 3) (19, u32, 3) (20, u32, 3) (21, u32, 3) (22, u32, 3) (23, u32, 3) (24, u32, 3) (25, u32, 4) (26, u32, 4) (27, u32, 4) (28, u32, 4) (29, u32, 4) (30, u32, 4) (31, u32, 4) (32, u32, 4) (33, u64, 5) (34, u64, 5) (35, u64, 5) (36, u64, 5) (37, u64, 5) (38, u64, 5) (39, u64, 5) (40, u64, 5) (41, u64, 6) (42, u64, 6) (43, u64, 6) (44, u64, 6) (45, u64, 6) (46, u64, 6) (47, u64, 6) (48, u64, 6) (49, u64, 7) (50, u64, 7) (51, u64, 7) (52, u64, 7) (53, u64, 7) (54, u64, 7) (55, u64, 7) (56, u64, 7) (57, u64, 8) (58, u64, 8) (59, u64, 8) (60, u64, 8) (61, u64, 8) (62, u64, 8) (63, u64, 8) (64, u64, 8));

fn main() {
    of_i8();
    of_i16();
    of_i32();
    of_i64();
}
