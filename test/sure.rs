// What is known without asking stock rustc, which has some of it wrong: LLVM calls
// the C library's `fmal` and others for an f128, and those take a double on macOS.
#![feature(f128, uint_carryless_mul)]
use std::hint::black_box as bb;

macro_rules! products {
    ($($t:ident)*) => { $({
        let mut x = 0x9E37_79B9_7F4A_7C15_F39C_C060_5CED_C834u128;
        for k in 0..200 {
            x = x.wrapping_mul(0xDA94_2042_E4DD_58B5).rotate_left(41) ^ k;
            let (a, b) = (x as $t, (x >> 61) as $t);
            let mut sum = 0 as $t;
            for i in 0..$t::BITS {
                if b >> i & 1 == 1 { sum ^= a << i }
            }
            assert_eq!(bb(a).carryless_mul(bb(b)), sum, "{a:x} by {b:x}");
            assert_eq!(bb(a).carryless_mul(3), a ^ a << 1);
        }
    })* };
}

fn quads() {
    // Where a product does not fit, what is left of it once its top is taken away.
    let e = f128::EPSILON;
    assert_eq!(bb(1.0 + e).mul_add(bb(1.0 - e), bb(-1.0)), -e * e);
    assert_eq!(bb(12.5f128).mul_add(bb(4.0), bb(-0.5)), 49.5);
    assert_eq!(bb(1e300f128 * 1e300).sqrt() / 1e300, 1.0);
    assert_eq!(bb(2.0f128).sqrt().to_bits(), 0x3fff6a09e667f3bcc908b2fb1366ea95);
    for (x, down, up, to_zero, away, even) in [
        (2.5f128, 2.0f128, 3.0f128, 2.0f128, 3.0f128, 2.0f128),
        (-2.5, -3.0, -2.0, -2.0, -3.0, -2.0),
        (0.25, 0.0, 1.0, 0.0, 0.0, 0.0),
        (1e30, 1e30, 1e30, 1e30, 1e30, 1e30),
    ] {
        let x = bb(x);
        assert_eq!((x.floor(), x.ceil(), x.trunc(), x.round(), x.round_ties_even()), (down, up, to_zero, away, even), "{x:?}");
    }
    assert_eq!(bb(7.5f128) % bb(2.0), 1.5);
    assert_eq!(bb(-7.5f128) % bb(2.0), -1.5);
    assert_eq!(bb(1e40f128) % bb(7.0), {
        let mut r = 1u32;
        for _ in 0..40 { r = r * 10 % 7 }
        // 1e40 is not a multiple of 2^-n it is rounded to: it is exact in 113 bits.
        r as f128
    });
    assert_eq!((bb(1.5f128).max(bb(f128::NAN)), bb(-1.5f128).min(bb(2.0))), (1.5, -1.5));
}

fn main() {
    products!(u8 u16 u32 u64 u128);
    quads();
    println!("sure");
}
