#![feature(f128)]
#![allow(improper_ctypes_definitions, clippy::too_many_arguments)]
use std::hint::black_box as bb;
#[repr(C, align(16))] #[derive(Clone, Copy, Debug, PartialEq)] pub struct A8(pub u64);
#[repr(C, align(16))] #[derive(Clone, Copy, Debug, PartialEq)] pub struct A1(pub u8);
#[repr(C, align(16))] #[derive(Clone, Copy, Debug, PartialEq)] pub struct AF(pub f64);
#[repr(C, align(32))] #[derive(Clone, Copy, Debug, PartialEq)] pub struct A32(pub u64);
#[repr(C, align(16))] #[derive(Clone, Copy, Debug, PartialEq)] pub struct Two(pub u64, pub u32);
#[repr(C, packed)] #[derive(Clone, Copy, Debug, PartialEq)] pub struct Packed(pub u8, pub u32);
#[repr(C, packed)] #[derive(Clone, Copy, Debug, PartialEq)] pub struct PackedWide(pub u8, pub u64, pub u16);
#[repr(C)] #[derive(Clone, Copy, Debug, PartialEq)] pub struct Quad(pub f128);
#[repr(C)] #[derive(Clone, Copy)] pub struct Vector(#[cfg(target_arch = "x86_64")] pub std::arch::x86_64::__m128i, #[cfg(target_arch = "aarch64")] pub std::arch::aarch64::uint8x16_t);
#[repr(C)] #[derive(Clone, Copy, Debug, PartialEq)] pub struct Wide(pub u128);
pub fn vector(x: u128) -> Vector { unsafe { std::mem::transmute(x) } }
pub fn of(x: Vector) -> u128 { unsafe { std::mem::transmute(x) } }
macro_rules! each { ($($name:ident $t:ty, $v:expr, $s:expr;)*) => { $(pub mod $name { use super::*;
    #[inline(never)] pub extern "C" fn few(a: u64, r: $t, b: u64) -> String { format!("{a} {} {b}", $s(r)) }
    #[inline(never)] pub extern "C" fn full(a: u64, b: u64, c: u64, d: u64, e: u64, f: u64, r: $t, g: u64, s: $t, h: u8, x: f64) -> String { format!("{a} {b} {c} {d} {e} {f} {} {g} {} {h} {x}", $s(r), $s(s)) }
    #[inline(never)] pub extern "C" fn eight(a: u64, b: u64, c: u64, d: u64, e: u64, f: u64, g: u64, h: u64, i: u64, r: $t, j: u64, s: $t, k: u64) -> String { format!("{a} {b} {c} {d} {e} {f} {g} {h} {i} {} {j} {} {k}", $s(r), $s(s)) }
    #[inline(never)] pub extern "C" fn reals(a: f64, b: f64, c: f64, d: f64, e: f64, f: f64, g: f64, h: f64, r: $t, i: f64, s: $t, j: u64) -> String { format!("{a} {b} {c} {d} {e} {f} {g} {h} {} {i} {} {j}", $s(r), $s(s)) }
    #[inline(never)] pub extern "C" fn five(a: u64, b: u64, c: u64, d: u64, e: u64, r: $t, f: u64, g: u64) -> $t { bb((a, b, c, d, e, f, g)); r }
})*
    pub struct All { $(pub $name: (extern "C" fn(u64, $t, u64) -> String, extern "C" fn(u64, u64, u64, u64, u64, u64, $t, u64, $t, u8, f64) -> String, extern "C" fn(u64, u64, u64, u64, u64, u64, u64, u64, u64, $t, u64, $t, u64) -> String,
        extern "C" fn(f64, f64, f64, f64, f64, f64, f64, f64, $t, f64, $t, u64) -> String, extern "C" fn(u64, u64, u64, u64, u64, $t, u64, u64) -> $t)),* }
    pub fn all() -> All { All { $($name: ($name::few, $name::full, $name::eight, $name::reals, $name::five)),* } }
    /// `f` is `all()` of the other library, as raw words.
    #[inline(never)] pub fn call(f: *const ()) -> Vec<String> { let f: &All = unsafe { &*(f as *const All) }; let mut out = vec![]; $({ let (f, v) = (bb(&f.$name), bb($v)); let n = stringify!($name);
        out.push(format!("{n} few {}", (f.0)(1, v, 2))); out.push(format!("{n} full {}", (f.1)(1, 2, 3, 4, 5, 6, v, 7, v, 8, 9.5))); out.push(format!("{n} eight {}", (f.2)(1, 2, 3, 4, 5, 6, 7, 8, 9, v, 10, v, 11)));
        out.push(format!("{n} reals {}", (f.3)(1., 2., 3., 4., 5., 6., 7., 8., v, 9., v, 10))); out.push(format!("{n} five {}", $s((f.4)(1, 2, 3, 4, 5, v, 6, 7)))); })* out }
} }
each! {
    a8 A8, A8(77), |r| format!("{r:?}"); a1 A1, A1(7), |r| format!("{r:?}"); af AF, AF(7.5), |r| format!("{r:?}"); a32 A32, A32(5), |r| format!("{r:?}"); two Two, Two(5, 6), |r| format!("{r:?}");
    packed Packed, Packed(5, 6), |r| format!("{r:?}"); packed_wide PackedWide, PackedWide(5, 6, 7), |r| format!("{r:?}"); quad Quad, Quad(2.5), |r: Quad| format!("{:x}", r.0.to_bits());
    vector_in Vector, vector(1 << 90 | 3), |r| format!("{:x}", of(r)); wide Wide, Wide(1 << 80 | 9), |r| format!("{r:?}");
}
