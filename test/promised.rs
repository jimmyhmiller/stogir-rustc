//! What is promised of a parameter (that it is the only way to its memory, that nothing
//! is written through it, that it is not kept) is of that one, whatever comes before it:
//! nothing, one or two registers of a kind, memory, or the address for the result. Around
//! each that has such a promise are some that all are the same cell, and are kept.
#![feature(f16, f128, c_variadic, stmt_expr_attributes)]
#![allow(improper_ctypes_definitions, clippy::too_many_arguments)]
use std::cell::Cell;
use std::hint::black_box;
use std::sync::atomic::{AtomicPtr, Ordering::Relaxed};

static KEPT: AtomicPtr<i32> = AtomicPtr::new(std::ptr::null_mut());

fn keep(p: &Cell<i32>) { KEPT.store(p.as_ptr(), Relaxed) }

/// Writes to what was kept, which who calls this cannot see.
#[inline(never)]
fn poke(by: i32) {
    let p = KEPT.load(Relaxed);
    if !p.is_null() { unsafe { *p += by } }
}

#[inline(never)]
fn kept() -> i32 { unsafe { *KEPT.load(Relaxed) } }

/// Has variables of its own.
#[inline(always)]
fn later(q: i32) -> i32 {
    let (one, two) = (Cell::new(q + 70), [q + 80; 12]);
    black_box((&one, &two));
    one.get() + two[3]
}

fn all(name: &str, what: &str, seen: &[i32]) { println!("{name} {what} {seen:?}") }

/// Every one of the cells is written and then read after the others were.
macro_rules! turns { ($by:expr, $a:ident $b:ident $c:ident $d:ident) => {
    turn!($by, 1, $a; $b $c $d) + 31 * turn!($by, 2, $b; $a $c $d) + 37 * turn!($by, 3, $c; $a $b $d) + 41 * turn!($by, 4, $d; $a $b $c)
} }
macro_rules! turn { ($by:expr, $n:expr, $p:ident; $($q:ident)*) => { {
    $p.set($n);
    $( $q.set($q.get() + $by + $n); )*
    let first = $p.get();
    $p.set($n * 10);
    $( $q.set($by - $n); )*
    first * 7 + $p.get()
} } }

/// What `poke` changes is seen.
macro_rules! looks { ($mine:ident, $out:ident) => { {
    $mine.set(4);
    poke(10);
    let first = $mine.get();
    $mine.set(6);
    poke(20);
    [first, $mine.get(), $out.get()]
} } }

macro_rules! cases { ($($name:ident $(@$also:ident)? [$($how:tt)*] ($($a:ident: $t:ty = $v:expr),*) -> $r:ty = $gives:expr;)*) => {
    $(mod $name {
        use super::*;
        /// Written through one before and read through one after, and the other way about.
        #[inline(never)]
        $(#[$also])?
        pub $($how)* fn pair($($a: $t,)* p: &Cell<i32>, q: &i32, r: &Cell<i32>, out: &Cell<i32>) -> $r {
            $(black_box(&$a);)*
            p.set(1);
            r.set(*q);
            let one = p.get();
            r.set(2);
            p.set(*q + 1);
            out.set(one * 100 + r.get());
            $gives
        }
        #[inline(never)]
        $(#[$also])?
        pub $($how)* fn read($($a: $t,)* a: &Cell<i32>, b: &Cell<i32>, q: &i32, c: &Cell<i32>, d: &Cell<i32>, out: &Cell<i32>) -> $r {
            $(black_box(&$a);)*
            out.set(turns!(*q, a b c d));
            $gives
        }
        #[inline(never)]
        $(#[$also])?
        pub $($how)* fn written($($a: $t,)* a: &Cell<i32>, b: &Cell<i32>, w: &mut i32, c: &Cell<i32>, d: &Cell<i32>, out: &Cell<i32>) -> $r {
            $(black_box(&$a);)*
            *w += 1;
            let x = turns!(*w, a b c d);
            *w += 5;
            out.set(x + *w);
            $gives
        }
        /// Nothing but `q` leads to what it does: both the others may be the same.
        #[inline(never)]
        $(#[$also])?
        pub $($how)* fn copies($($a: $t,)* p: *mut i32, q: &mut i32, r: *mut i32, out: *mut i32) -> $r {
            $(black_box(&$a);)*
            unsafe {
                *p = 1;
                *r = 2;
                *q = 7;
                *out = *p;
            }
            $gives
        }
        /// The first is kept, the second is not.
        #[inline(never)]
        $(#[$also])?
        pub $($how)* fn keeps($($a: $t,)* p: &Cell<i32>, q: &i32, out: &Cell<i32>) -> $r {
            $(black_box(&$a);)*
            keep(p);
            out.set(*q);
            $gives
        }
        #[inline(never)]
        $(#[$also])?
        pub $($how)* fn keeps_after($($a: $t,)* q: &i32, p: &Cell<i32>, out: &Cell<i32>) -> $r {
            $(black_box(&$a);)*
            keep(p);
            out.set(*q);
            $gives
        }
        /// The first is kept, and what is passed by its address is gone once this returns.
        #[inline(never)]
        $(#[$also])?
        pub $($how)* fn keeps_with($($a: $t,)* p: &Cell<i32>, record: Large, out: &Cell<i32>) -> $r {
            $(black_box(&$a);)*
            keep(p);
            out.set(black_box(&record).x[2] as i32);
            $gives
        }
        /// Who has the only way to what is kept, for as long as this runs.
        #[inline(never)]
        fn borrowed(mine: &mut Cell<i32>, q: i32) -> [i32; 3] {
            let (mine, out) = (&*mine, Cell::new(0));
            #[allow(unused_unsafe)]
            unsafe { black_box(keeps($($v,)* mine, &q, &out)) };
            looks!(mine, out)
        }
        #[inline(never)]
        fn borrowed_after(mine: &mut Cell<i32>, q: i32) -> [i32; 3] {
            let (mine, out) = (&*mine, Cell::new(0));
            #[allow(unused_unsafe)]
            unsafe { black_box(keeps_after($($v,)* &q, mine, &out)) };
            looks!(mine, out)
        }
        /// And who has it as a variable, which is still there when nothing here names it any more.
        #[inline(never)]
        fn own(q: i32) -> [i32; 3] {
            let (mine, out) = ([const { Cell::new(6) }; 12], Cell::new(0));
            mine[0].set(q);
            #[allow(unused_unsafe)]
            unsafe { black_box(keeps_with($($v,)* &mine[0], Large { x: [q as u64; 5] }, &out)) };
            let first = later(q);
            poke(10);
            [first, kept(), out.get()]
        }
        #[inline(never)]
        pub fn run() {
            let out = Cell::new(0);
            let (cell, q) = (Cell::new(0), black_box(5));
            let c = &cell;
            unsafe {
                black_box(pair($($v,)* c, &q, c, &out));
                all(stringify!($name), "pair", &[out.get(), c.get()]);
                let (mut same, mut other, mut given) = (0, 0, 0);
                let p = &raw mut same;
                black_box(copies($($v,)* p, &mut other, p, &mut given));
                all(stringify!($name), "copies", &[given, *p, other]);
                black_box(read($($v,)* c, c, &q, c, c, &out));
                all(stringify!($name), "read", &[out.get(), c.get()]);
                let mut w = 8;
                black_box(written($($v,)* c, c, &mut w, c, c, &out));
                all(stringify!($name), "written", &[out.get(), c.get(), w]);
                let mut mine = Cell::new(3);
                all(stringify!($name), "kept", &borrowed(&mut mine, q));
                all(stringify!($name), "kept after", &borrowed_after(&mut mine, q));
                all(stringify!($name), "kept, of its own", &own(q));
                KEPT.store(std::ptr::null_mut(), Relaxed);
            }
        }
    })*
    fn every() { $($name::run();)* }
} }

trait Named { fn name(&self) -> i32; }
impl Named for u8 { fn name(&self) -> i32 { *self as i32 } }
#[derive(Clone, Copy)]
pub struct Nothing;
#[derive(Clone, Copy)]
#[repr(C)]
pub struct Wide { x: u128 }
// AArch64's C has these two in a pair of registers that begins at an even one, as it has
// 128 bits, though the first has none.
#[derive(Clone, Copy)]
#[repr(C, align(16))]
pub struct Aligned { a: u64, b: u32 }
#[derive(Clone, Copy)]
#[repr(C)]
pub union Either { a: u64, b: u128 }
#[derive(Clone, Copy)]
#[repr(transparent)]
pub struct Only { x: u128 }
#[derive(Clone, Copy)]
#[repr(C)]
pub struct WideAnd { a: u8, x: u128 }
#[derive(Clone, Copy)]
#[repr(C)]
pub struct Reals { a: f32, b: f32, c: f32 }
#[derive(Clone, Copy)]
#[repr(C)]
pub struct Mixed { a: f64, b: i32 }
#[derive(Clone, Copy)]
#[repr(C)]
pub struct Large { x: [u64; 5] }
#[cfg(target_arch = "aarch64")]
mod lanes {
    pub use std::arch::aarch64::{float32x2_t as Half, uint32x4_t as Full, uint32x4x2_t as Two};
    pub fn half() -> Half { unsafe { std::mem::transmute([1f32, 2.]) } }
    pub fn full() -> Full { unsafe { std::mem::transmute([1u32, 2, 3, 4]) } }
    pub fn two() -> Two { unsafe { std::mem::transmute([7u32; 8]) } }
}
#[cfg(target_arch = "x86_64")]
mod lanes {
    pub use std::arch::x86_64::{__m128 as Half, __m128i as Full, __m256i as Two};
    pub fn half() -> Half { unsafe { std::mem::transmute([1f32, 2., 3., 4.]) } }
    pub fn full() -> Full { unsafe { std::mem::transmute([1u32, 2, 3, 4]) } }
    pub fn two() -> Two { unsafe { std::mem::transmute([7u32; 8]) } }
}
use lanes::{full, half, two, Full, Half, Two};

cases! {
    alone [] () -> () = ();
    nothing [] (a: () = (), b: Nothing = Nothing, c: [u64; 0] = []) -> () = ();
    word [] (a: u64 = 9) -> u64 = a;
    small [] (a: u8 = 3, b: bool = true, c: char = 'c') -> u32 = a as u32 + b as u32 + c as u32;
    wide [] (n: u128 = (1 << 70) | 5) -> () = ();
    signed [] (n: i128 = -6) -> i128 = n + 1;
    two_wide [] (n: i128 = -6, m: u128 = (1 << 70) | 5) -> u128 = m ^ n as u128;
    three_wide [] (n: u128 = (1 << 70) | 5, m: u128 = (1 << 70) | 5, k: u128 = (1 << 70) | 5) -> () = ();
    odd_wide [] (a: u8 = 3, n: u128 = (1 << 70) | 5, b: u8 = 3, m: u128 = (1 << 70) | 5) -> () = ();
    maybe_wide [] (n: Option<u128> = Some(4)) -> Option<u128> = n;
    in_record [] (n: Wide = Wide { x: 8 }, m: WideAnd = WideAnd { a: 1, x: 2 }) -> WideAnd = m;
    in_only [] (n: Only = Only { x: 7 }) -> Only = n;
    in_array [] (n: [u128; 1] = [1], m: [u128; 2] = [1, 2]) -> [u128; 2] = m;
    in_pair [] (n: (u128, u8) = (1, 2), m: (u8, u128) = (1, 2)) -> (u128, u8) = n;
    half_real [] (a: f16 = 1.5) -> f16 = a;
    real [] (a: f64 = 2.5, b: f32 = 3.5) -> f64 = a + b as f64;
    wide_real [] (a: f128 = 4.5) -> f128 = a;
    wide_reals [] (a: f128 = 4.5, n: u128 = (1 << 70) | 5, b: f128 = 4.5) -> () = ();
    text [] (a: &str = "text") -> usize = a.len();
    slice [] (a: &[i32] = &[1, 2, 3], b: &mut [u8] = &mut [1, 2]) -> usize = a.len() + b.len();
    object [] (a: &dyn Named = &4u8, b: Box<dyn Named> = Box::new(6u8)) -> i32 = a.name() + b.name();
    record [] (a: Large = Large { x: [1, 2, 3, 4, 5] }, b: Mixed = Mixed { a: 1.5, b: 2 }, c: Reals = Reals { a: 1., b: 2., c: 3. }) -> Large = a;
    result [] () -> Large = Large { x: [3; 5] };
    result_wide [] (n: u128 = (1 << 70) | 5) -> Large = Large { x: [n as u64; 5] };
    vector [] (a: Full = full()) -> Full = a;
    vectors [] (a: Half = half(), n: u128 = (1 << 70) | 5, b: Two = two(), c: Full = full()) -> Two = b;
    callback [] (f: fn(i32) -> i32 = |x| x + 1, n: u128 = (1 << 70) | 5) -> i32 = f(3);
    located @track_caller [] (n: u128 = (1 << 70) | 5) -> u32 = std::panic::Location::caller().line() / 100000;
    c_wide [extern "C"] (n: u128 = (1 << 70) | 5) -> u128 = n;
    c_odd_wide [extern "C"] (a: u8 = 3, n: u128 = (1 << 70) | 5, b: u8 = 3, m: i128 = -6) -> () = ();
    c_in_only [extern "C"] (n: Only = Only { x: 7 }) -> Large = Large { x: [n.x as u64; 5] };
    c_in_array [extern "C"] (n: [u128; 1] = [1]) -> () = ();
    aligned [] (n: Aligned = Aligned { a: 1, b: 2 }) -> Aligned = n;
    c_aligned [extern "C"] (n: Aligned = Aligned { a: 1, b: 2 }) -> Aligned = n;
    either [] (n: Either = Either { b: 3 }) -> () = ();
    c_either [extern "C"] (n: Either = Either { b: 3 }) -> Large = Large { x: [unsafe { n.a }; 5] };
    c_records [extern "C"] (a: Wide = Wide { x: 8 }, b: WideAnd = WideAnd { a: 1, x: 2 }, c: Reals = Reals { a: 1., b: 2., c: 3. }, d: Mixed = Mixed { a: 1.5, b: 2 }, e: Large = Large { x: [1, 2, 3, 4, 5] }) -> Large = e;
    c_more_wide [extern "C"] (n: u128 = (1 << 70) | 5, m: u128 = (1 << 70) | 5, k: u128 = (1 << 70) | 5, l: u128 = (1 << 70) | 5, j: u128 = (1 << 70) | 5) -> u128 = n + j;
    c_vectors [extern "C"] (a: Half = half(), b: Full = full(), n: u128 = (1 << 70) | 5) -> Full = b;
    c_wide_real [extern "C"] (a: f128 = 4.5, n: u128 = (1 << 70) | 5) -> f128 = a;
    c_unwinds [extern "C-unwind"] (n: u128 = (1 << 70) | 5, a: &str = "text") -> usize = a.len();
    c_nothing [extern "C"] (a: Nothing = Nothing, n: u128 = (1 << 70) | 5) -> () = ();
}

/// One with more arguments than it names.
unsafe extern "C" fn more(n: u128, p: &Cell<i32>, q: &i32, r: &Cell<i32>, mut rest: ...) -> i32 {
    black_box(&n);
    p.set(1);
    r.set(*q);
    let x = p.get();
    unsafe { x * 100 + rest.next_arg::<i32>() }
}

/// What a closure has comes first.
fn closures(c: &Cell<i32>) {
    let (n, q) = (black_box(3u128), 5);
    let one = #[inline(never)] |m: u128, p: &Cell<i32>, q: &i32, r: &Cell<i32>| {
        p.set((n + m) as i32);
        r.set(*q);
        p.get()
    };
    println!("closure {} {}", one(black_box(4), c, &q, c), black_box(&one)(5, c, &q, c));
    let mut sum = black_box(1u128);
    let mut two = #[inline(never)] |m: i128, p: &Cell<i32>, q: &mut i32, r: &Cell<i32>| {
        sum += m as u128;
        p.set(1);
        *q += 2;
        r.set(*q);
        p.get()
    };
    let mut w = 9;
    println!("closure that writes {} {}", two(black_box(4), c, &mut w, c), black_box(&mut two)(5, c, &mut w, c));
    println!("{sum}");
}

fn main() {
    every();
    let (c, q) = (Cell::new(0), black_box(5));
    println!("more {}", unsafe { black_box(more as unsafe extern "C" fn(u128, &Cell<i32>, &i32, &Cell<i32>, ...) -> i32)(7, &c, &q, &c, 9i32) });
    println!("more {}", unsafe { more(7, &c, &q, &c, 9i32) });
    closures(&c);
}
