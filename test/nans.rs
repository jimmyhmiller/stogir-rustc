// What a NaN that a calculation gives may be, as Rust has it: one it was given, quiet or as
// it was, or the one that says nothing, of either sign. Stock rustc on x86-64 breaks that,
// so nothing is asked of it.
#![feature(float_minimum_maximum, portable_simd)]
use std::hint::black_box as bb;
use std::simd::prelude::*;
use std::simd::StdFloat;

macro_rules! checked {
    ($module:ident $float:ident $bits:ident $lanes:ident $quiet:expr, $plain:expr, $of_32:expr) => { mod $module {
        use super::*;
        fn all() -> Vec<$float> {
            let top: $bits = 1 << ($bits::BITS - 1);
            let mut all = vec![0.0, 1.0, 2.5, $float::INFINITY, $float::from_bits(1), $float::MAX];
            all.extend([$plain, $plain | 0x345, ($plain ^ $quiet) | 1, ($plain ^ $quiet) | 0x2345].map($float::from_bits));
            all.extend(all.clone().into_iter().map(|x| $float::from_bits(x.to_bits() | top)));
            all
        }
        fn allowed(what: &str, r: $float, given: &[$float]) {
            let r = r.to_bits();
            assert!(!$float::from_bits(r).is_nan() || r << 1 == $plain << 1
                || given.iter().any(|x| x.is_nan() && (r == x.to_bits() || r == x.to_bits() | $quiet)),
                "{what} of {given:x?}: {r:x}", given = given.iter().map(|x| x.to_bits()).collect::<Vec<_>>());
        }
        pub fn check() {
            let all = all();
            for &a in &all {
                let x = bb(a);
                allowed("sqrt", x.sqrt(), &[a]);
                allowed("floor", x.floor(), &[a]);
                allowed("and 0", x + 0.0, &[a]);
                allowed("by 1", x * 1.0, &[a]);
                allowed("and back", $of_32(x), &[a]);
                assert_eq!((-x).to_bits(), a.to_bits() ^ 1 << ($bits::BITS - 1));
                assert_eq!(x.abs().to_bits(), a.to_bits() << 1 >> 1);
                for &b in &all {
                    let y = bb(b);
                    let given = [a, b];
                    for (what, r) in [
                        ("+", x + y), ("-", x - y), ("*", x * y), ("/", x / y), ("%", x % y),
                        ("min", x.min(y)), ("max", x.max(y)), ("minimum", x.minimum(y)), ("maximum", x.maximum(y)),
                    ] { allowed(what, r, &given); }
                    if a.is_nan() != b.is_nan() {
                        let number = if a.is_nan() { b } else { a };
                        assert_eq!((x.min(y).to_bits(), x.max(y).to_bits()), (number.to_bits(), number.to_bits()));
                        assert!(x.minimum(y).is_nan() && x.maximum(y).is_nan());
                    }
                    for &c in &all { allowed("mul_add", x.mul_add(y, bb(c)), &[a, b, c]); }
                    let n = $lanes::LEN;
                    let (v, w) = (bb($lanes::from_array(std::array::from_fn(|k| if k % 2 == 0 { a } else { b }))),
                                  bb($lanes::from_array(std::array::from_fn(|k| if k % 3 == 0 { b } else { a }))));
                    for (what, r) in [
                        ("+", v + w), ("-", v - w), ("*", v * w), ("/", v / w), ("sqrt", v.sqrt()),
                        ("min", v.simd_min(w)), ("max", v.simd_max(w)), ("mul_add", v.mul_add(w, v)),
                    ] {
                        for k in 0..n { allowed(what, r[k], &[v[k], w[k]]); }
                    }
                }
            }
        }
    } };
}
checked!(single f32 u32 f32x4 1 << 22, 0x7fc0_0000, |x| bb(x as f64) as f32);
checked!(double f64 u64 f64x2 1 << 51, 0x7ff8_0000_0000_0000, |x: f64| x);
checked!(wide f32 u32 f32x8 1 << 22, 0x7fc0_0000, |x: f32| x);

fn main() {
    single::check();
    double::check();
    wide::check();
    println!("no NaN from nowhere");
}
