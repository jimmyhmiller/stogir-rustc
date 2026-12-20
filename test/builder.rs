//! Cross the boundary between module declarations and native instructions.
//! In particular, a static's initializer can have a different LLVM type from
//! the original forward declaration. All direct uses must see its final address.
#![feature(core_intrinsics)]
#![cfg_attr(extended_floats, feature(f16, f128))]
#![allow(internal_features)]

use std::cell::Cell;
use std::hint::black_box;

static NAMES: [&str; 4] = ["zero", "one", "two", "three"];
static OPS: [fn(u64, u64) -> u64; 3] = [u64::wrapping_add, u64::wrapping_mul, u64::abs_diff];
thread_local! { static CALLS: Cell<u32> = const { Cell::new(0) }; }

#[inline(never)]
fn step(x: u64, y: u64) -> u64 {
    CALLS.with(|v| v.set(v.get() + 1));
    match y % 7 {
        k @ 0..=2 => OPS[k as usize](x, y),
        3 => x.rotate_left(y as u32),
        4 => x.reverse_bits(),
        5 => x.count_ones() as u64,
        _ => x.saturating_add(y),
    }
}

#[inline(never)]
fn score(values: &[u64], mut x: u64) -> (u64, &'static str) {
    for &v in values {
        x = step(x, v);
    }
    (x, NAMES[(x & 3) as usize])
}

// Two different invariant sums must survive loop optimization. This
// checks the pinned backend as well as the operands sent to it.
#[inline(never)]
fn add_both(n: u64, v: u64) -> u64 {
    let mut x = v;
    let mut i = 0;
    loop {
        let left = x * 3 + (v + 1_000_003);
        let right = (i ^ v) + 0xffff_f010;
        x = left + right + v;
        i += 1;
        if i >= n {
            return x;
        }
    }
}

// These operations are used by compiler_builtins when building the sysroot.
// Keep the operands dynamic even when MIR optimizations are enabled.
fn arithmetic() {
    use core::intrinsics::{carrying_mul_add, scalbn};

    macro_rules! products {
        ($($t:ty),*) => {$(
            for (a, b, c, d) in [
                (<$t>::MAX, <$t>::MAX, <$t>::MAX, <$t>::MAX),
                (<$t>::MIN, <$t>::MIN, 1, 3),
                (<$t>::MIN, <$t>::MAX, <$t>::MIN, 1),
                (71, 93, 37, 23),
            ] {
                let (a, b, c, d) = black_box((a, b, c, d));
                println!("{:?}", carrying_mul_add(a, b, c, d));
            }
        )*};
    }
    products!(u8, i8, u16, i16, u32, i32, u64, i64, u128, i128);
    for exp in [-1500, -1074, -149, -1, 0, 7, 127, 1023, 1500] {
        let k = black_box(exp);
        println!(
            "{:x} {:x}",
            scalbn(-1.75f32, k).to_bits(),
            scalbn(1.25f64, k).to_bits()
        );
    }

    // The pinned stock compiler lowers f128 ldexp to an 8-byte long
    // double on Darwin. Check exact binary results for these widths.
    #[cfg(extended_floats)]
    {
        // AArch64 without native half arithmetic must not quiet a
        // signalling NaN by promoting it through f32 to copy a sign.
        let x = f16::from_bits(black_box(0x7d55));
        assert_eq!(x.copysign(black_box(-0.0f16)).to_bits(), 0xfd55);
        assert_eq!((-x).copysign(black_box(0.0f16)).to_bits(), 0x7d55);
        assert_eq!(scalbn(black_box(1.0f16), black_box(-24)).to_bits(), 1);
        assert_eq!(
            scalbn(black_box(-1.25f16), black_box(1)).to_bits(),
            (-2.5f16).to_bits()
        );
        assert_eq!(scalbn(black_box(1.0f128), black_box(-16494)).to_bits(), 1);
        assert_eq!(
            scalbn(black_box(-1.25f128), black_box(0)).to_bits(),
            (-1.25f128).to_bits()
        );
        assert_eq!(
            scalbn(black_box(-1.25f128), black_box(1)).to_bits(),
            (-2.5f128).to_bits()
        );
    }
}

fn main() {
    arithmetic();
    assert_eq!(
        add_both(black_box(5), black_box(0x89ab_cdef)),
        1_919_512_757_443
    );
    let input: Vec<_> = (0..1000u64).map(|i| i.wrapping_mul(37)).collect();
    let result = score(black_box(&input), 17);
    let count = CALLS.with(Cell::get);
    let fresh = std::thread::spawn(|| CALLS.with(Cell::get)).join().unwrap();
    assert_eq!((count, fresh), (1000, 0));
    let caught = std::panic::catch_unwind(|| step(result.0, 1)).unwrap();
    println!("{result:?} {count} {caught}");
}
