// What Rust programs do now and then: assembly with no code in it, floats to
// narrow and wide integers, weak and kept symbols, and routines the library is
// made of.
#![feature(linkage, used_with_arg)]
use std::arch::asm;
use std::hint::black_box;

#[inline(never)]
fn seen<T: Copy>(mut x: T) -> T
where
    T: std::fmt::Debug,
{
    let p = &mut x as *mut T;
    unsafe { asm!("# {0}", in(reg) p, options(nostack, preserves_flags)) };
    x
}

#[inline(never)]
fn hidden(a: u64, b: i32, c: f64, d: f32, p: *const u8) -> (u64, i32, f64, f32, *const u8) {
    let (mut a, mut b, mut c, mut d, mut p) = (a, b, c, d, p);
    unsafe {
        asm!("/* {0} */", inout(reg) a, options(nomem, nostack, preserves_flags, pure));
        #[cfg(target_arch = "aarch64")]
        {
            asm!("/* {0} */ // and {1:w}", inout(reg) a, inout(reg) b, options(nostack));
            asm!("# {0:d}\n  // {1:s} and {2}", inout(vreg) c, inout(vreg) d, inout(reg) p);
            asm!("", inout("x3") a, inout("x4") b);
        }
        #[cfg(target_arch = "x86_64")]
        {
            asm!("/* {0} */ # and {1:e}", inout(reg) a, inout(reg) b, options(nostack));
            asm!("# {0}\n  # {1} and {2}", inout(xmm_reg) c, inout(xmm_reg) d, inout(reg) p);
            asm!("", inout("rdx") a, inout("rcx") b);
        }
    }
    (a, b, c, d, p)
}

#[cfg(target_arch = "aarch64")]
#[inline(never)]
fn vectors(a: [u8; 16], b: [f32; 4]) -> ([u8; 16], [f32; 4]) {
    use std::arch::aarch64::*;
    unsafe {
        let mut x = vld1q_u8(a.as_ptr());
        let mut y = vld1q_f32(b.as_ptr());
        asm!("/* {0:v} */", inout(vreg) x, options(nomem, nostack, pure));
        asm!("/* {0:v} {1:v} */", inout(vreg) x, inout(vreg) y);
        let (mut p, mut q) = ([0; 16], [0.0; 4]);
        vst1q_u8(p.as_mut_ptr(), x);
        vst1q_f32(q.as_mut_ptr(), y);
        (p, q)
    }
}
#[cfg(target_arch = "x86_64")]
#[inline(never)]
fn vectors(a: [u8; 16], b: [f32; 4]) -> ([u8; 16], [f32; 4]) {
    use std::arch::x86_64::*;
    unsafe {
        let mut x = _mm_loadu_si128(a.as_ptr().cast());
        let mut y = _mm_loadu_ps(b.as_ptr());
        asm!("/* {0} */", inout(xmm_reg) x, options(nomem, nostack, pure));
        asm!("/* {0} {1} */", inout(xmm_reg) x, inout(xmm_reg) y);
        let (mut p, mut q) = ([0; 16], [0.0; 4]);
        _mm_storeu_si128(p.as_mut_ptr().cast(), x);
        _mm_storeu_ps(q.as_mut_ptr(), y);
        (p, q)
    }
}

// Within range these are exact, whatever the width.
#[inline(never)]
fn narrow(x: f32, y: f64) -> [i128; 12] {
    unsafe {
        [
            x.to_int_unchecked::<i8>() as i128,
            x.to_int_unchecked::<u8>() as i128,
            x.to_int_unchecked::<i16>() as i128,
            x.to_int_unchecked::<u16>() as i128,
            x.to_int_unchecked::<i128>(),
            x.to_int_unchecked::<u128>() as i128,
            y.to_int_unchecked::<i8>() as i128,
            y.to_int_unchecked::<u8>() as i128,
            y.to_int_unchecked::<i16>() as i128,
            y.to_int_unchecked::<u16>() as i128,
            y.to_int_unchecked::<i128>(),
            y.to_int_unchecked::<u128>() as i128,
        ]
    }
}
#[inline(never)]
fn below(x: f64) -> [i128; 4] {
    unsafe {
        [
            x.to_int_unchecked::<i8>() as i128,
            x.to_int_unchecked::<i16>() as i128,
            (x as f32).to_int_unchecked::<i8>() as i128,
            (x * 1e30).to_int_unchecked::<i128>(),
        ]
    }
}

#[unsafe(no_mangle)]
#[linkage = "weak"]
extern "C" fn corners_weak(x: i32) -> i32 {
    x + 7
}
#[unsafe(no_mangle)]
#[linkage = "weak"]
static CORNERS_WEAK: u32 = 91;
unsafe extern "C" {
    #[linkage = "extern_weak"]
    static getpid: Option<unsafe extern "C" fn() -> i32>;
}

#[used(compiler)]
static KEPT: [u8; 17] = *b"kept-by-compiler!";
#[used(linker)]
static KEPT_TOO: [u8; 15] = *b"kept-by-linker!";

/// A record of two words among unnamed arguments.
#[repr(C)]
#[derive(Clone, Copy)]
struct Two(u64, u64);
unsafe extern "C" {
    fn snprintf(to: *mut u8, n: usize, format: *const u8, ...) -> i32;
}
fn unnamed(x: Two) -> String {
    let mut to = [0u8; 64];
    let n = unsafe { snprintf(to.as_mut_ptr(), 64, b"%d %llu %llu %.1f\0".as_ptr(), 5i32, x, 2.5f64) };
    String::from_utf8_lossy(&to[..n as usize]).into_owned()
}

/// More 128-bit parameters on the stack than there are registers for at once.
#[inline(never)]
#[allow(clippy::too_many_arguments)]
extern "C" fn wide(a: u32, b: i128, c: u32, d: i128, e: i128, f: i128, g: i128, h: i128, i: i128, j: i128, k: u32, l: i128, m: i128, n: i128, o: i128) -> String {
    format!("{a} {b} {c} {d} {e} {f} {g} {h} {i} {j} {k} {l} {m} {n} {o}")
}

fn main() {
    let w = |x: i128| std::hint::black_box(x << 64 | (x + 1));
    println!("{}", wide(1, w(2), 3, w(4), w(5), w(6), w(7), w(8), w(9), w(10), 11, w(12), w(13), w(14), w(15)));
    println!("{}", unnamed(std::hint::black_box(Two(u64::MAX, 7))));
    println!("{:?}", seen([1u8, 2, 3]));
    println!("{:?}", seen((1u64, -2i16)));
    let byte = 9u8;
    let (a, b, c, d, p) = hidden(u64::MAX - 3, -5, -0.0, f32::MIN_POSITIVE, &byte);
    println!("{a} {b} {c:?} {d:?} {}", unsafe { *p });
    println!("{:?}", vectors(std::array::from_fn(|i| i as u8 * 17), [1.5, -0.0, f32::INFINITY, 3e-40]));
    for x in [0.0, 1.0, 1.99, 100.4, 127.0] {
        println!("{:?}", narrow(black_box(x), black_box(x as f64)));
    }
    for x in [-1.0, -0.9, -127.5, -100.0] {
        println!("{:?}", below(black_box(x)));
    }
    println!("{} {}", corners_weak(black_box(1)), unsafe { std::ptr::read_volatile(&CORNERS_WEAK) });
    println!("{}", unsafe { getpid.is_some_and(|f| f() > 0) });
}
