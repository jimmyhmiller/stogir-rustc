//! Assembly within functions: operands of every kind, in registers of every
//! kind, named and free, shared, early and late; symbols, constants, blocks and
//! what is written besides. Prints what each makes.
#![feature(asm_goto_with_outputs, asm_unwind)]
#![allow(unused_unsafe)]
use std::arch::{aarch64::*, asm};
use std::hint::black_box as hide;

// How an address is said, and a section, for each system's assembler.
#[cfg(target_os = "macos")]
#[macro_use]
mod said {
    macro_rules! page { ($r:literal, $s:literal) => { concat!("adrp ", $r, ", ", $s, "@PAGE") } }
    macro_rules! low { ($s:literal) => { concat!($s, "@PAGEOFF") } }
    macro_rules! table_page { ($r:literal, $s:literal) => { concat!("adrp ", $r, ", ", $s, "@GOTPAGE") } }
    macro_rules! table_low { ($s:literal) => { concat!($s, "@GOTPAGEOFF") } }
    macro_rules! section { ($mac:literal, $elf:literal) => { concat!(".pushsection ", $mac) } }
}
#[cfg(target_os = "linux")]
#[macro_use]
mod said {
    macro_rules! page { ($r:literal, $s:literal) => { concat!("adrp ", $r, ", ", $s) } }
    macro_rules! low { ($s:literal) => { concat!(":lo12:", $s) } }
    macro_rules! table_page { ($r:literal, $s:literal) => { concat!("adrp ", $r, ", :got:", $s) } }
    macro_rules! table_low { ($s:literal) => { concat!(":got_lo12:", $s) } }
    macro_rules! section { ($mac:literal, $elf:literal) => { concat!(".pushsection ", $elf) } }
}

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
    unsafe {
        asm!("ldr {1}, [{0}, #8]", "str {1}, [{0}, #24]", "stp {1}, xzr, [{0}]", in(reg) p.as_mut_ptr(), out(reg) r)
    };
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
        asm!(page!("{0}", "{2}"), concat!("add {0}, {0}, ", low!("{2}")), "ldr {0:w}, [{0}, {1}, lsl #2]", out(reg) x, in(reg) k, sym TABLE);
        asm!(table_page!("{t}", "{1}"), concat!("ldr {t}, [{t}, ", table_low!("{1}"), "]"), "ldr {0}, [{t}]", "add {0}, {0}, #1", "str {0}, [{t}]",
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
    unsafe {
        asm!("mov {1}, #0", "2:", "add {1}, {1}, {0}", "subs {0}, {0}, #1", "b.ne 2b", inout(reg) n => _, out(reg) r)
    };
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
             out("x22") _, out("x23") _, out("x24") _, out("x25") _, out("x26") _, out("x27") _, out("x28") _)
    };
    r + kept[3] + kept[7]
}
#[inline(always)]
fn inlined(a: u64, b: u64) -> u64 {
    let r;
    unsafe {
        asm!("eor {0}, {1}, {2}, ror #7", out(reg) r, in(reg) a, in(reg) b, options(pure, nomem, nostack, preserves_flags))
    };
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

// What assembly calls may throw: through it, to a handler here or further out.
extern "C-unwind" fn throws(a: u64, b: u64) -> u64 {
    if a > 5 {
        std::panic::resume_unwind(Box::new(a + b));
    }
    a * 10 + b
}
struct Noted<'a>(&'a std::cell::Cell<u64>, u64);
impl Drop for Noted<'_> {
    fn drop(&mut self) {
        self.0.set(self.0.get() * 10 + self.1);
    }
}
#[inline(never)]
fn may_throw<const N: u64>(a: u64, seen: &std::cell::Cell<u64>) -> (u64, u64) {
    let _first = Noted(seen, 1);
    let (r, s): (u64, u64);
    {
        let _second = Noted(seen, 2);
        unsafe {
            asm!("mov x1, #{n}", "bl {f}", "mov x9, #77", n = const N, f = sym throws, out("x9") s,
                 inout("x0") a => r, clobber_abi("C"), options(may_unwind))
        };
    }
    unsafe { asm!("bl {f}", f = sym throws, inout("x0") 1u64 => _, in("x1") r, clobber_abi("C"), options(may_unwind)) };
    (r, s)
}
fn thrown(a: u64) -> (Result<(u64, u64), u64>, u64) {
    let seen = std::cell::Cell::new(0);
    let r = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| may_throw::<9>(a, &seen)));
    (r.map_err(|e| *e.downcast::<u64>().unwrap()), seen.get())
}

// Every register an output, all of them read.
#[inline(never)]
fn all_general(a: u64) -> [u64; 18] {
    let (r0, r1, r2, r3, r4, r5, r6, r7, r8): (u64, u64, u64, u64, u64, u64, u64, u64, u64);
    let (r9, r10, r11, r12, r13, r14, r15, r16, r17): (u64, u64, u64, u64, u64, u64, u64, u64, u64);
    unsafe {
        asm!("mov x1, #1","mov x2, #2","mov x3, #3","mov x4, #4","mov x5, #5","mov x6, #6","mov x7, #7","mov x8, #8","mov x9, #9","mov x10, #10","mov x11, #11","mov x12, #12","mov x13, #13","mov x14, #14","mov x15, #15","mov x16, #16","mov x17, #17",
      inout("x0") a => r0, out("x1") r1, out("x2") r2, out("x3") r3, out("x4") r4, out("x5") r5, out("x6") r6, out("x7") r7, out("x8") r8, out("x9") r9, out("x10") r10, out("x11") r11, out("x12") r12, out("x13") r13, out("x14") r14, out("x15") r15, out("x16") r16, out("x17") r17)
    };
    [
        r0, r1, r2, r3, r4, r5, r6, r7, r8, r9, r10, r11, r12, r13, r14, r15, r16, r17,
    ]
}
#[inline(never)]
fn all_vector() -> [f64; 32] {
    let (v0, v1, v2, v3, v4, v5, v6, v7, v8, v9, v10, v11, v12, v13, v14, v15): (
        f64,
        f64,
        f64,
        f64,
        f64,
        f64,
        f64,
        f64,
        f64,
        f64,
        f64,
        f64,
        f64,
        f64,
        f64,
        f64,
    );
    let (v16, v17, v18, v19, v20, v21, v22, v23, v24, v25, v26, v27, v28, v29, v30, v31): (
        f64,
        f64,
        f64,
        f64,
        f64,
        f64,
        f64,
        f64,
        f64,
        f64,
        f64,
        f64,
        f64,
        f64,
        f64,
        f64,
    );
    unsafe {
        asm!("fmov d0, #1.0","fmov d1, #2.0","fmov d2, #3.0","fmov d3, #4.0","fmov d4, #5.0","fmov d5, #6.0","fmov d6, #7.0","fmov d7, #8.0","fmov d8, #9.0","fmov d9, #10.0","fmov d10, #11.0","fmov d11, #12.0","fmov d12, #13.0","fmov d13, #14.0","fmov d14, #15.0","fmov d15, #16.0",
      "fmov d16, #17.0","fmov d17, #18.0","fmov d18, #19.0","fmov d19, #20.0","fmov d20, #21.0","fmov d21, #22.0","fmov d22, #23.0","fmov d23, #24.0","fmov d24, #25.0","fmov d25, #26.0","fmov d26, #27.0","fmov d27, #28.0","fmov d28, #29.0","fmov d29, #30.0","fmov d30, #31.0","fmov d31, #0.5",
      out("v0") v0,out("v1") v1,out("v2") v2,out("v3") v3,out("v4") v4,out("v5") v5,out("v6") v6,out("v7") v7,out("v8") v8,out("v9") v9,out("v10") v10,out("v11") v11,out("v12") v12,out("v13") v13,out("v14") v14,out("v15") v15,
      out("v16") v16,out("v17") v17,out("v18") v18,out("v19") v19,out("v20") v20,out("v21") v21,out("v22") v22,out("v23") v23,out("v24") v24,out("v25") v25,out("v26") v26,out("v27") v27,out("v28") v28,out("v29") v29,out("v30") v30,out("v31") v31)
    };
    [
        v0, v1, v2, v3, v4, v5, v6, v7, v8, v9, v10, v11, v12, v13, v14, v15, v16, v17, v18, v19, v20, v21, v22, v23,
        v24, v25, v26, v27, v28, v29, v30, v31,
    ]
}
#[inline(never)]
fn eight(a: u64, f: f64) -> ([u64; 8], f64) {
    let (r9, r10, r11, r12, r13, r14, r15, r16): (u64, u64, u64, u64, u64, u64, u64, u64);
    unsafe {
        asm!("add x9, {a}, #9", "add x10, {a}, #10", "add x11, {a}, #11", "add x12, {a}, #12", "add x13, {a}, #13",
             "add x14, {a}, #14", "add x15, {a}, #15", "add x16, {a}, #16", a = in(reg) a, out("x9") r9, out("x10") r10,
             out("x11") r11, out("x12") r12, out("x13") r13, out("x14") r14, out("x15") r15, out("x16") r16)
    };
    ([r9, r10, r11, r12, r13, r14, r15, r16], f + r9 as f64)
}

// What is in other sections: a word that the code reads, a note of where the code is and of a
// function, and code seldom gone to; and all of it once for each place the code is in.
fn noted_function() -> u64 { 5 }
unsafe extern "C" {
    #[cfg_attr(target_os = "macos", link_name = "\u{1}section$start$__DATA$__notes")]
    #[cfg_attr(target_os = "linux", link_name = "__start_stogir_notes")]
    static FIRST: [usize; 2];
    #[cfg_attr(target_os = "macos", link_name = "\u{1}section$end$__DATA$__notes")]
    #[cfg_attr(target_os = "linux", link_name = "__stop_stogir_notes")]
    static LAST: [usize; 2];
}
#[inline(always)]
fn noted(a: u64) -> u64 {
    let r: u64;
    unsafe {
        asm!(
            "2: hint #42", page!("{r}", "3f"), concat!("ldr {r}, [{r}, ", low!("3f"), "]"), "add {r}, {r}, {a}", "tbz {a}, #0, 5f", "b 4f", "5:",
            section!("__DATA,__word", ".data.word,\"aw\""), ".p2align 3", "3: .quad 1000", ".popsection",
            section!("__DATA,__notes,regular,no_dead_strip", "stogir_notes,\"awR\""), ".p2align 3", ".quad 2b, {f}", ".popsection",
            section!("__TEXT,__seldom,regular,pure_instructions", ".text.seldom,\"ax\""), ".p2align 2", "4: add {r}, {r}, #7", "b 5b", ".popsection",
            a = in(reg) a, r = out(reg) r, f = sym noted_function,
        )
    };
    r
}
fn notes() -> &'static [[usize; 2]] {
    let (from, to) = (&raw const FIRST, &raw const LAST);
    unsafe { std::slice::from_raw_parts(from, to.offset_from(from) as usize) }
}
fn elsewhere(a: u64) {
    let mut sum = noted(a);
    for k in 0..a { sum = sum.wrapping_mul(3) + noted(k) }
    let there = |x: usize, n: u32| unsafe { (x as *const u32).read_unaligned() & u32::MAX } == n;
    let good = notes().iter().filter(|n| there(n[0], 0xd503_255f) && n[1] == noted_function as *const () as usize).count();
    println!("elsewhere {sum} {} {} {}", !notes().is_empty(), good == notes().len(), noted_function());
}
fn main() {
    let h = hide::<u64>;
    println!("plain {}", plain(h(3), h(4)));
    println!(
        "narrow {:?}",
        narrow(hide(u32::MAX), hide(u16::MAX), hide(255), hide(-7))
    );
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
    println!("thrown {:?} {:?}", thrown(h(4)), thrown(h(6)));
    println!("all general {:?}", all_general(h(100)));
    println!("all vector {:?}", all_vector());
    println!("eight {:?}", eight(h(1000), hide(0.5)));
    elsewhere(h(6));
    println!("same thread {}", counter() == counter());
}
