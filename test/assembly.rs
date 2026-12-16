//! Assembly within functions: operands of every kind, in registers of every
//! kind, named and free, shared, early and late; symbols, constants, blocks and
//! what is written besides. Prints what each makes.
#![feature(asm_goto_with_outputs)]
#![allow(unused_unsafe)]
use std::arch::{aarch64::*, asm};
use std::hint::black_box as hide;

static TABLE: [u32; 4] = [11, 22, 33, 44];
static mut COUNT: u64 = 5;
extern "C" fn helper(a: u64, b: u64) -> u64 {
    a * 1000 + b
}
fn local(x: u64) -> u64 {
    x ^ 0xff
}

#[inline(never)]
fn plain(a: u64, b: u64) -> u64 {
    let r: u64;
    unsafe { asm!("add {}, {}, {}", out(reg) r, in(reg) a, in(reg) b) };
    r
}
#[inline(never)]
fn narrow(a: u32, b: u16, c: u8, d: i8) -> (u32, u16, u8, i8) {
    let (r, s, t, u): (u32, u16, u8, i8);
    unsafe {
        asm!("add {0:w}, {4:w}, #1", "add {1:w}, {5:w}, #2", "add {2:w}, {6:w}, #3", "neg {3:w}, {7:w}",
             out(reg) r, out(reg) s, out(reg) t, out(reg) u, in(reg) a, in(reg) b, in(reg) c, in(reg) d)
    };
    (r, s, t, u)
}
#[inline(never)]
fn shared(mut a: u64, b: u64) -> (u64, u64) {
    let c: u64;
    unsafe { asm!("add {0}, {0}, {1}", "lsl {2}, {0}, #3", inout(reg) a, in(reg) b, lateout(reg) c) };
    (a, c)
}
#[inline(never)]
fn turned(a: u64) -> u64 {
    let r: *const u8;
    unsafe { asm!("clz {0}, {0}", inlateout(reg) a => r) };
    r as u64
}
#[inline(never)]
fn named(a: u64, b: u64) -> (u64, u64) {
    let (q, r);
    unsafe {
        asm!("udiv x9, x0, x1", "msub x3, x9, x1, x0", "mov x20, x9", in("x0") a, in("x1") b,
             out("x3") r, out("x20") q, out("x9") _)
    };
    (q, r)
}
#[inline(never)]
fn saved(a: u64) -> u64 {
    let mut sum = a;
    for k in 0..4u64 {
        unsafe {
            asm!("mov x21, {1}", "mov x22, #7", "madd {0}, x21, x22, {0}", inout(reg) sum, in(reg) k,
                 out("x21") _, out("x22") _, out("x23") _, out("x24") _, out("x25") _, out("x26") _, out("x27") _, out("x28") _)
        };
    }
    sum
}
#[inline(never)]
fn reals(a: f64, b: f32, c: f64) -> (f64, f32, f64) {
    let (x, y, z): (f64, f32, f64);
    unsafe {
        asm!("fadd {0:d}, {3:d}, {5:d}", "fmul {1:s}, {4:s}, {4:s}", "fsqrt {2:d}, {5:d}",
             out(vreg) x, out(vreg) y, lateout(vreg) z, in(vreg) a, in(vreg) b, in(vreg) c)
    };
    (x, y, z)
}
#[inline(never)]
fn real_bits(a: f64, b: f32) -> (u64, u32, f64) {
    let (x, y, z): (u64, u32, f64);
    unsafe {
        asm!("mov {0}, {3}", "mov {1:w}, {4:w}", "fmov {2:d}, {3}", out(reg) x, out(reg) y, out(vreg) z, in(reg) a, in(reg) b)
    };
    (x, y, z)
}
#[inline(never)]
fn vectors(a: uint32x4_t, b: uint32x4_t, c: uint8x8_t) -> (uint32x4_t, u64) {
    let (r, s): (uint32x4_t, u64);
    unsafe {
        asm!("add {0:v}.4s, {2:v}.4s, {3:v}.4s", "addv {t:b}, {4:v}.8b", "fmov {1}, {t:d}",
             out(vreg) r, out(reg) s, in(vreg) a, in(vreg) b, in(vreg) c, t = out(vreg) _)
    };
    (r, s)
}
#[inline(never)]
fn low_vectors(a: uint16x8_t, b: uint16x8_t) -> uint16x8_t {
    let mut r = a;
    unsafe { asm!("mla {0:v}.8h, {1:v}.8h, {2:v}.h[3]", inout(vreg) r, in(vreg) a, in(vreg_low16) b) };
    r
}
#[inline(never)]
fn named_vector(a: f64) -> f64 {
    let r;
    unsafe { asm!("fmov d8, d0", "fadd d1, d8, d8", in("d0") a, out("d1") r, out("v8") _, out("v9") _) };
    r
}
#[inline(never)]
fn memory(p: &mut [u64; 4]) -> u64 {
    p[1] = 9;
    let r;
    unsafe { asm!("ldr {1}, [{0}, #8]", "str {1}, [{0}, #24]", "stp {1}, xzr, [{0}]", in(reg) p.as_mut_ptr(), out(reg) r) };
    let _: u64 = r;
    r + p[3] + p[0]
}
#[inline(never)]
fn pushed(a: u64) -> u64 {
    let r;
    unsafe { asm!("str {0}, [sp, #-16]!", "ldr {1}, [sp], #16", in(reg) a, out(reg) r) };
    r
}
#[inline(never)]
fn calls(a: u64, b: u64) -> u64 {
    let r;
    unsafe { asm!("bl {}", sym helper, inout("x0") a => r, in("x1") b, clobber_abi("C")) };
    r
}
#[inline(never)]
fn calls_rust(a: u64) -> u64 {
    let r;
    unsafe { asm!("bl {f}", f = sym local, inout("x0") a => r, clobber_abi("C")) };
    r
}
#[inline(never)]
fn addresses(k: usize) -> (u32, u64) {
    let (x, y);
    unsafe {
        asm!("adrp {0}, {2}@PAGE", "add {0}, {0}, {2}@PAGEOFF", "ldr {0:w}, [{0}, {1}, lsl #2]", out(reg) x, in(reg) k, sym TABLE);
        asm!("adrp {t}, {1}@GOTPAGE", "ldr {t}, [{t}, {1}@GOTPAGEOFF]", "ldr {0}, [{t}]", "add {0}, {0}, #1", "str {0}, [{t}]",
             out(reg) y, sym COUNT, t = out(reg) _);
    }
    (x, y)
}
#[inline(never)]
fn constants<const N: u64>(a: u64) -> u64 {
    let r;
    unsafe { asm!("add {}, {}, #{}", "add {0}, {0}, #{n}", out(reg) r, in(reg) a, const N, n = const 3 * 7) };
    r
}
#[inline(never)]
fn looped(n: u64) -> u64 {
    let r;
    unsafe { asm!("mov {1}, #0", "2:", "add {1}, {1}, {0}", "subs {0}, {0}, #1", "b.ne 2b", inout(reg) n => _, out(reg) r) };
    r
}
#[inline(never)]
fn flags(a: u64, b: u64) -> (bool, u64) {
    let lower = a < b;
    let r: u64;
    unsafe { asm!("cmp {1}, {2}", "cset {0}, hi", out(reg) r, in(reg) a, in(reg) b, options(pure, nomem, nostack)) };
    (lower, r)
}
#[inline(never)]
fn ways(a: u64) -> &'static str {
    unsafe {
        asm!("cbz {0}, {1}", "tbnz {0}, #0, {2}", in(reg) a, label { return "zero" }, label { return "odd" });
    }
    "even"
}
#[inline(never)]
fn ways_with(a: u64) -> u64 {
    let mut r: u64;
    unsafe {
        asm!("add {1}, {0}, #5", "cmp {0}, #10", "b.hi {2}", in(reg) a, out(reg) r, label { return 7777 });
    }
    r += 1;
    r
}
#[inline(never)]
fn many(a: [u64; 10]) -> u64 {
    let r;
    unsafe {
        asm!("add {0}, {1}, {2}", "add {0}, {0}, {3}, lsl #1", "add {0}, {0}, {4}, lsl #2", "add {0}, {0}, {5}, lsl #3", "add {0}, {0}, {6}",
             "add {0}, {0}, {7}", "add {0}, {0}, {8}", "add {0}, {0}, {9}", "add {0}, {0}, {10}",
             out(reg) r, in(reg) a[0], in(reg) a[1], in(reg) a[2], in(reg) a[3], in(reg) a[4], in(reg) a[5], in(reg) a[6], in(reg) a[7],
             in(reg) a[8], in(reg) a[9])
    };
    r
}
#[inline(never)]
fn every_register(a: u64) -> u64 {
    let mut kept = [a; 8];
    kept[3] = a * 3;
    let mut r = a;
    unsafe {
        asm!("add x10, x10, #1", "mov x8, #0", "mov x17, #0", "mov x28, #0", "mov x16, #0", "mov x15, #0", inout("x10") r, clobber_abi("C"), out("x20") _, out("x21") _,
             out("x22") _, out("x23") _, out("x24") _, out("x25") _, out("x26") _, out("x27") _)
    };
    r + kept[3] + kept[7]
}
#[inline(always)]
fn inlined(a: u64, b: u64) -> u64 {
    let r;
    unsafe { asm!("eor {0}, {1}, {2}, ror #7", out(reg) r, in(reg) a, in(reg) b, options(pure, nomem, nostack, preserves_flags)) };
    r
}
fn counter() -> u64 {
    let r: u64;
    unsafe { asm!("mrs {}, tpidrro_el0", out(reg) r, options(nomem, nostack)) };
    r
}
fn wide<const N: usize>(a: uint32x4_t) -> [u32; N] {
    let mut out = [0u32; N];
    let mut all = [0u32; 4];
    unsafe { vst1q_u32(all.as_mut_ptr(), a) };
    out.copy_from_slice(&all[..N]);
    out
}

fn main() {
    let h = hide::<u64>;
    println!("plain {}", plain(h(3), h(4)));
    println!("narrow {:?}", narrow(hide(u32::MAX), hide(u16::MAX), hide(255), hide(-7)));
    println!("shared {:?}", shared(h(10), h(32)));
    println!("turned {}", turned(h(0xffff)));
    println!("named {:?}", named(h(1234567), h(89)));
    println!("saved {}", saved(h(100)));
    println!("reals {:?}", reals(hide(1.5), hide(2.5), hide(6.25)));
    println!("real bits {:?}", real_bits(hide(1.5), hide(-2.5)));
    unsafe {
        let a = vld1q_u32([1, 2, 3, u32::MAX].as_ptr());
        let b = vdupq_n_u32(hide(5));
        let (r, s) = vectors(a, b, vdup_n_u8(hide(7)));
        println!("vectors {:?} {}", wide::<4>(r), s & 255);
        let c = vld1q_u16([1, 2, 3, 4, 5, 6, 7, 8].as_ptr());
        println!("low vectors {:?}", wide::<4>(vreinterpretq_u32_u16(low_vectors(c, c))));
    }
    println!("named vector {}", named_vector(hide(2.75)));
    let mut p = [1, 2, 3, 4];
    println!("memory {} {:?}", memory(&mut p), p);
    println!("pushed {}", pushed(h(77)));
    println!("calls {} {}", calls(h(5), h(6)), calls_rust(h(1)));
    println!("addresses {:?} {:?}", addresses(hide(2)), addresses(hide(3)));
    println!("constants {} {}", constants::<40>(h(1)), constants::<4095>(h(2)));
    println!("looped {}", looped(h(100)));
    println!("flags {:?} {:?}", flags(h(1), h(2)), flags(h(2), h(1)));
    println!("ways {} {} {}", ways(h(0)), ways(h(3)), ways(h(8)));
    println!("ways with {} {}", ways_with(h(4)), ways_with(h(40)));
    println!("many {}", many(hide([1, 2, 3, 4, 5, 6, 7, 8, 9, 10])));
    println!("every register {}", every_register(h(6)));
    let mut x = h(1);
    for k in 0..50 {
        x = inlined(x, x.wrapping_mul(3).wrapping_add(k));
    }
    println!("inlined {x}");
    println!("same thread {}", counter() == counter());
}
