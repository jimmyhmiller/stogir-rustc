//! Assembly within functions on x86-64: operands of every kind, in registers of
//! every kind and by every part of them that has a name, in both ways of writing
//! it; symbols, constants, blocks and what is written besides. Prints what each makes.
#![feature(asm_goto_with_outputs, asm_unwind)]
#![allow(unused_unsafe)]
use std::arch::{asm, x86_64::*};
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
    unsafe { asm!("lea {}, [{} + {}]", out(reg) r, in(reg) a, in(reg) b) };
    r
}
#[inline(never)]
fn signed(a: u64, b: u64) -> u64 {
    let r: u64;
    unsafe { asm!("leaq 3({1}, {2}, 4), {0}", "addq $5, {0}", out(reg) r, in(reg) a, in(reg) b, options(att_syntax)) };
    r
}
#[inline(never)]
fn narrow(a: u32, b: u16, c: u8, d: i8) -> (u32, u16, u8, i8) {
    let (mut r, mut s, mut t, mut u) = (a, b, c, d);
    unsafe { asm!("add {0:e}, 1", "add {1:x}, 2", "add {2}, 3", "neg {3}", inout(reg) r, inout(reg) s, inout(reg_byte) t, inout(reg_byte) u) };
    (r, s, t, u)
}
#[inline(never)]
fn halves(a: u64) -> (u64, u8) {
    let (r, s): (u64, u8);
    unsafe { asm!("mov {0:r}, {2:r}", "xchg {0:l}, {0:h}", "mov {1}, {0:l}", out(reg_abcd) r, out(reg_byte) s, in(reg) a) };
    (r, s)
}
#[inline(never)]
fn shared(mut a: u64, b: u64) -> (u64, u64) {
    let c: u64;
    unsafe { asm!("add {0}, {1}", "lea {2}, [{0} * 8]", inout(reg) a, in(reg) b, lateout(reg) c) };
    (a, c)
}
#[inline(never)]
fn turned(a: u64) -> u64 {
    let r: *const u8;
    unsafe { asm!("bsr {0}, {0}", inlateout(reg) a => r) };
    r as u64
}
#[inline(never)]
fn named(a: u64, b: u64) -> (u64, u64) {
    let (q, r);
    unsafe { asm!("xor edx, edx", "div r9", "mov r12, rax", "mov rsi, rdx", inout("rax") a => _, in("r9") b, out("rdx") _, out("r12") q, out("rsi") r) };
    (q, r)
}
#[inline(never)]
fn saved(a: u64) -> u64 {
    let mut sum = a;
    for k in 0..4u64 {
        unsafe {
            asm!("mov r12, {1}", "imul r12, r12, 7", "add {0}, r12", inout(reg) sum, in(reg) k,
                 out("r12") _, out("r13") _, out("r14") _, out("r15") _)
        };
    }
    sum
}
#[inline(never)]
fn reals(a: f64, b: f32, c: f64) -> (f64, f32, f64) {
    let (x, y, z): (f64, f32, f64);
    unsafe {
        asm!("movaps {0}, {3}", "addsd {0}, {5}", "movaps {1}, {4}", "mulss {1}, {4}", "sqrtsd {2}, {5}",
             out(xmm_reg) x, out(xmm_reg) y, lateout(xmm_reg) z, in(xmm_reg) a, in(xmm_reg) b, in(xmm_reg) c)
    };
    (x, y, z)
}
#[inline(never)]
fn real_bits(a: f64, b: f32) -> (u64, u32, f64) {
    let (x, y, z): (u64, u32, f64);
    unsafe { asm!("mov {0}, {3}", "mov {1:e}, {4:e}", "movq {2}, {3}", out(reg) x, out(reg) y, out(xmm_reg) z, in(reg) a, in(reg) b) };
    (x, y, z)
}
#[inline(never)]
fn vectors(a: __m128i, b: __m128i) -> (__m128i, u64) {
    let (r, s);
    unsafe {
        asm!("movdqa {0}, {2}", "paddd {0}, {3}", "movdqa {t}, {3}", "psadbw {t}, {2}", "movq {1}, {t}",
             out(xmm_reg) r, out(reg) s, in(xmm_reg) a, in(xmm_reg) b, t = out(xmm_reg) _)
    };
    (r, s)
}
#[target_feature(enable = "avx2")]
#[inline(never)]
unsafe fn wide(a: __m256i, b: __m256i, p: &mut __m256i) -> (__m256i, u64) {
    let (mut r, s) = (a, hide(b));
    let n: u64;
    unsafe {
        asm!("vpaddd {0:y}, {0:y}, {1:y}", "vpmovmskb {2:e}, {0:y}", "vmovdqu ymmword ptr [{3}], {1:y}", "vextracti128 {t:x}, {0:y}, 1", "vpaddq {0:x}, {0:x}, {t:x}",
             inout(ymm_reg) r, in(ymm_reg) s, out(reg) n, in(reg) p, t = out(ymm_reg) _)
    };
    (r, n)
}
#[target_feature(enable = "avx512f,avx512bw,avx512vl")]
#[inline(never)]
unsafe fn widest(a: __m512i, b: __m512i, k: __mmask16) -> (__m512i, __mmask16, u64) {
    let (r, m, n): (__m512i, __mmask16, u64);
    unsafe {
        asm!("vpaddd {0:z}{{{4}}}{{z}}, {2}, {3}", "vpcmpd {1}, {0}, {2}, 6", "kmovw {5:e}, {4}", "vpxord zmm17, zmm17, zmm17", "vpord {0}, {0}, zmm17",
             out(zmm_reg) r, out(kreg) m, in(zmm_reg) a, in(zmm_reg) b, in(kreg) k, out(reg) n, out("zmm17") _)
    };
    (r, m, n)
}
#[inline(never)]
fn named_vector(a: f64) -> f64 {
    let r;
    unsafe { asm!("movaps xmm8, xmm0", "addsd xmm8, xmm8", "movaps xmm1, xmm8", in("xmm0") a, out("xmm1") r, out("xmm8") _, out("xmm15") _) };
    r
}
#[inline(never)]
fn memory(p: &mut [u64; 4]) -> u64 {
    p[1] = 9;
    let r;
    unsafe { asm!("mov {1}, [{0} + 8]", "mov [{0} + 24], {1}", "mov [{0}], {1}", "mov qword ptr [{0} + 8], 0", in(reg) p.as_mut_ptr(), out(reg) r) };
    let _: u64 = r;
    r + p[3] + p[0]
}
#[inline(never)]
fn pushed(a: u64) -> u64 {
    let r;
    unsafe { asm!("push {0}", "pop {1}", in(reg) a, out(reg) r) };
    r
}
#[inline(never)]
fn calls(a: u64, b: u64) -> u64 {
    let r;
    unsafe { asm!("call {}", sym helper, inout("rdi") a => _, in("rsi") b, out("rax") r, clobber_abi("C")) };
    r
}
#[inline(never)]
fn calls_rust(a: u64) -> u64 {
    let r;
    unsafe { asm!("call {f}", f = sym local, inout("rdi") a => _, out("rax") r, clobber_abi("sysv64")) };
    r
}
#[inline(never)]
fn addresses(k: usize) -> (u32, u64) {
    let (x, y);
    unsafe {
        asm!("lea {0}, [rip + {2}]", "mov {0:e}, [{0} + {1} * 4]", out(reg) x, in(reg) k, sym TABLE);
        asm!("mov {t}, [rip + {1}@GOTPCREL]", "add qword ptr [{t}], 1", "mov {0}, [rip + {1}]", out(reg) y, sym COUNT, t = out(reg) _);
    }
    (x, y)
}
#[inline(never)]
fn addresses_signed(k: usize) -> u32 {
    let x;
    unsafe { asm!("leaq {2}+4(%rip), {0}", "movl ({0}, {1}, 4), {0:e}", out(reg) x, in(reg) k, sym TABLE, options(att_syntax)) };
    x
}
#[inline(never)]
fn constants<const N: u64>(a: u64) -> u64 {
    let r;
    unsafe { asm!("lea {}, [{} + {}]", "add {0}, {n}", out(reg) r, in(reg) a, const N, n = const 3 * 7) };
    r
}
#[inline(never)]
fn looped(n: u64) -> u64 {
    let r;
    unsafe { asm!("xor {1:e}, {1:e}", "2:", "add {1}, {0}", "dec {0}", "jnz 2b", inout(reg) n => _, out(reg) r) };
    r
}
#[inline(never)]
fn strings(text: &[u8], out: &mut [u8; 16]) -> usize {
    let left: usize;
    unsafe { asm!("rep movsb", inout("rcx") text.len().min(16) => left, inout("rsi") text.as_ptr() => _, inout("rdi") out.as_mut_ptr() => _, options(nostack, preserves_flags)) };
    left
}
#[inline(never)]
fn flags(a: u64, b: u64) -> (bool, u64) {
    let lower = a < b;
    let r: u64;
    unsafe { asm!("xor {0:e}, {0:e}", "cmp {1}, {2}", "seta {0:l}", out(reg) r, in(reg) a, in(reg) b, options(pure, nomem, nostack)) };
    (lower, r)
}
#[inline(never)]
fn ways(a: u64) -> &'static str {
    unsafe { asm!("test {0}, {0}", "jz {1}", "test {0}, 1", "jnz {2}", in(reg) a, label { return "zero" }, label { return "odd" }) };
    "even"
}
#[inline(never)]
fn ways_with(a: u64) -> u64 {
    let mut r: u64;
    unsafe { asm!("lea {1}, [{0} + 5]", "cmp {0}, 10", "ja {2}", in(reg) a, out(reg) r, label { return 7777 }) };
    r += 1;
    r
}
#[inline(never)]
fn many(a: [u64; 9]) -> u64 {
    let r;
    unsafe {
        asm!("lea {0}, [{1} + {2}]", "lea {0}, [{0} + {3} * 2]", "lea {0}, [{0} + {4} * 4]", "lea {0}, [{0} + {5} * 8]", "add {0}, {6}", "add {0}, {7}", "add {0}, {8}", "add {0}, {9}",
             out(reg) r, in(reg) a[0], in(reg) a[1], in(reg) a[2], in(reg) a[3], in(reg) a[4], in(reg) a[5], in(reg) a[6], in(reg) a[7], in(reg) a[8])
    };
    r
}
#[inline(never)]
fn every_register(a: u64) -> u64 {
    let mut kept = [a; 8];
    kept[3] = a * 3;
    let mut r = a;
    unsafe {
        asm!("inc r10", "xor eax, eax", "xor ecx, ecx", "xor edx, edx", "xor esi, esi", "xor edi, edi", "xor r8d, r8d", "xor r9d, r9d", "xor r11d, r11d",
             "xor r12d, r12d", "xor r13d, r13d", "xor r14d, r14d", "xor r15d, r15d", "xorps xmm15, xmm15",
             inout("r10") r, clobber_abi("C"), out("r12") _, out("r13") _, out("r14") _, out("r15") _)
    };
    r + kept[3] + kept[7]
}
#[inline(always)]
fn inlined(a: u64, b: u64) -> u64 {
    let r;
    unsafe { asm!("rol {0}, 7", "xor {0}, {1}", inout(reg) a => r, in(reg) b, options(pure, nomem, nostack)) };
    r
}
// What finds the processor's name, as everyone writes it: rbx is not to be named.
fn processor() -> [u32; 3] {
    let (b, c, d): (u32, u32, u32);
    unsafe { asm!("mov {0:r}, rbx", "cpuid", "xchg {0:r}, rbx", out(reg) b, inout("eax") 0 => _, out("ecx") c, out("edx") d) };
    [b, d, c]
}
fn counter() -> u64 {
    let r: u64;
    unsafe { asm!("mov {}, fs:[0]", out(reg) r, options(nomem, nostack)) };
    r
}
fn stacked(a: f64, b: f64) -> f64 {
    let mut r = 0f64;
    unsafe {
        asm!("fld qword ptr [{0}]", "fmul qword ptr [{1}]", "fstp qword ptr [{2}]", in(reg) &a, in(reg) &b, in(reg) &mut r,
             out("st(0)") _, out("st(1)") _, out("st(2)") _, out("st(3)") _, out("st(4)") _, out("st(5)") _, out("st(6)") _, out("st(7)") _, options(nostack))
    };
    r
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
            asm!("mov esi, {n}", "call {f}", "mov r9d, 77", n = const N, f = sym throws, out("r9") s,
                 in("rdi") a, out("rax") r, clobber_abi("C"), options(may_unwind))
        };
    }
    unsafe { asm!("call {f}", f = sym throws, in("rdi") 1u64, in("rsi") r, clobber_abi("C"), options(may_unwind)) };
    (r, s)
}
fn thrown(a: u64) -> (Result<(u64, u64), u64>, u64) {
    let seen = std::cell::Cell::new(0);
    let r = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| may_throw::<9>(a, &seen)));
    (r.map_err(|e| *e.downcast::<u64>().unwrap()), seen.get())
}

// Every register an output, all of them read.
#[inline(never)]
fn all_general(a: u64) -> [u64; 13] {
    let (r0, r1, r2, r3, r4, r5, r6, r7, r8, r9, r10, r11, r12);
    unsafe {
        asm!("mov ecx, 1", "mov edx, 2", "mov esi, 3", "mov edi, 4", "mov r8d, 5", "mov r9d, 6", "mov r10d, 7", "mov r11d, 8", "mov r12d, 9", "mov r13d, 10", "mov r14d, 11", "mov r15d, 12",
             inout("rax") a => r0, out("rcx") r1, out("rdx") r2, out("rsi") r3, out("rdi") r4, out("r8") r5, out("r9") r6, out("r10") r7, out("r11") r8, out("r12") r9, out("r13") r10, out("r14") r11, out("r15") r12)
    };
    [r0, r1, r2, r3, r4, r5, r6, r7, r8, r9, r10, r11, r12]
}
#[inline(never)]
fn all_vector(a: f64) -> [f64; 16] {
    let (v0, v1, v2, v3, v4, v5, v6, v7, v8, v9, v10, v11, v12, v13, v14, v15);
    unsafe {
        asm!("movapd xmm1, xmm0", "addsd xmm1, xmm0", "movapd xmm2, xmm1", "addsd xmm2, xmm0", "movapd xmm3, xmm2", "addsd xmm3, xmm0",
             "movapd xmm4, xmm3", "addsd xmm4, xmm0", "movapd xmm5, xmm4", "addsd xmm5, xmm0", "movapd xmm6, xmm5", "addsd xmm6, xmm0",
             "movapd xmm7, xmm6", "addsd xmm7, xmm0", "movapd xmm8, xmm7", "addsd xmm8, xmm0", "movapd xmm9, xmm8", "addsd xmm9, xmm0",
             "movapd xmm10, xmm9", "addsd xmm10, xmm0", "movapd xmm11, xmm10", "addsd xmm11, xmm0", "movapd xmm12, xmm11", "addsd xmm12, xmm0",
             "movapd xmm13, xmm12", "addsd xmm13, xmm0", "movapd xmm14, xmm13", "addsd xmm14, xmm0", "movapd xmm15, xmm14", "addsd xmm15, xmm0",
             inout("xmm0") a => v0, out("xmm1") v1, out("xmm2") v2, out("xmm3") v3, out("xmm4") v4, out("xmm5") v5, out("xmm6") v6, out("xmm7") v7,
             out("xmm8") v8, out("xmm9") v9, out("xmm10") v10, out("xmm11") v11, out("xmm12") v12, out("xmm13") v13, out("xmm14") v14, out("xmm15") v15)
    };
    [v0, v1, v2, v3, v4, v5, v6, v7, v8, v9, v10, v11, v12, v13, v14, v15]
}
#[inline(never)]
fn eight(a: u64, f: f64) -> ([u64; 8], f64) {
    let (r8, r9, r10, r11, r12, r13, r14, r15): (u64, u64, u64, u64, u64, u64, u64, u64);
    unsafe {
        asm!("lea r8, [{a} + 8]", "lea r9, [{a} + 9]", "lea r10, [{a} + 10]", "lea r11, [{a} + 11]", "lea r12, [{a} + 12]", "lea r13, [{a} + 13]", "lea r14, [{a} + 14]", "lea r15, [{a} + 15]",
             a = in(reg) a, out("r8") r8, out("r9") r9, out("r10") r10, out("r11") r11, out("r12") r12, out("r13") r13, out("r14") r14, out("r15") r15)
    };
    ([r8, r9, r10, r11, r12, r13, r14, r15], f + r9 as f64)
}
// A frame whose size is not known before it runs, or that is aligned to more.
#[repr(align(64))]
struct Far([u64; 8]);
#[inline(never)]
fn aligned(a: u64) -> u64 {
    let mut x = Far([a; 8]);
    unsafe { asm!("push {1}", "pop qword ptr [{0} + 16]", "movaps xmm3, [{0}]", "movaps [{0} + 48], xmm3", in(reg) &mut x, in(reg) a + 1, out("xmm3") _) };
    x.0[2] + x.0[6] + (&raw const x as u64 % 64)
}

// What is in other sections: a word that the code reads, a note of where the code is and of a
// function, and code seldom gone to; and all of it once for each place the code is in.
fn noted_function() -> u64 { 5 }
unsafe extern "C" {
    #[link_name = "__start_stogir_notes"]
    static FIRST: [usize; 2];
    #[link_name = "__stop_stogir_notes"]
    static LAST: [usize; 2];
}
#[inline(always)]
fn noted(a: u64) -> u64 {
    let r: u64;
    unsafe {
        asm!(
            "2: nop dword ptr [rax + 0x55]", "mov {r}, [rip + 3f]", "add {r}, {a}", "test {a}, 1", "jnz 4f", "5:",
            ".pushsection .rodata.word, \"a\", @progbits", ".balign 8", "3: .quad 1000", ".popsection",
            ".pushsection stogir_notes, \"awR\", @progbits", ".balign 8", ".quad 2b, {f}", ".popsection",
            ".pushsection .text.seldom, \"ax\", @progbits", "4: add {r}, 7", "jmp 5b", ".popsection",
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
    let good = notes().iter().filter(|n| there(n[0], 0x5540_1f0f) && n[1] == noted_function as *const () as usize).count();
    println!("elsewhere {sum} {} {} {}", !notes().is_empty(), good == notes().len(), noted_function());
}
fn main() {
    let h = hide::<u64>;
    println!("plain {} {}", plain(h(3), h(4)), signed(h(3), h(4)));
    println!("narrow {:?}", narrow(hide(u32::MAX), hide(u16::MAX), hide(255), hide(-7)));
    println!("halves {:x?}", halves(h(0x1122334455667788)));
    println!("shared {:?}", shared(h(10), h(32)));
    println!("turned {}", turned(h(0xffff)));
    println!("named {:?}", named(h(1234567), h(89)));
    println!("saved {}", saved(h(100)));
    println!("reals {:?}", reals(hide(1.5), hide(2.5), hide(6.25)));
    println!("real bits {:?}", real_bits(hide(1.5), hide(-2.5)));
    unsafe {
        let a = _mm_set_epi32(-1, 3, 2, 1);
        println!("vectors {:?}", vectors(a, _mm_set1_epi32(hide(5))));
        if is_x86_feature_detected!("avx2") {
            let mut p = _mm256_setzero_si256();
            println!("wide {:?} {p:?}", wide(_mm256_set_epi32(hide(8), -7, 6, 5, 4, 3, 2, -1), _mm256_set1_epi32(hide(-3)), &mut p));
        }
        if is_x86_feature_detected!("avx512bw") && is_x86_feature_detected!("avx512vl") {
            println!("widest {:?}", widest(_mm512_set1_epi32(hide(4)), _mm512_set1_epi64(hide(0x0000_0001_ffff_fff0)), hide(0xa5c3)));
        }
    }
    println!("named vector {}", named_vector(hide(2.75)));
    let mut p = [1, 2, 3, 4];
    println!("memory {} {:?}", memory(&mut p), p);
    println!("pushed {}", pushed(h(77)));
    println!("calls {} {}", calls(h(5), h(6)), calls_rust(h(1)));
    println!("addresses {:?} {:?} {}", addresses(hide(2)), addresses(hide(3)), addresses_signed(hide(1)));
    println!("constants {} {}", constants::<40>(h(1)), constants::<4095>(h(2)));
    println!("looped {}", looped(h(100)));
    let mut text = [b'.'; 16];
    println!("strings {} {}", strings(hide(b"said by a string"), &mut text), String::from_utf8_lossy(&text));
    println!("flags {:?} {:?}", flags(h(1), h(2)), flags(h(2), h(1)));
    println!("ways {} {} {}", ways(h(0)), ways(h(3)), ways(h(8)));
    println!("ways with {} {}", ways_with(h(4)), ways_with(h(40)));
    println!("many {}", many(hide([1, 2, 3, 4, 5, 6, 7, 8, 9])));
    println!("every register {}", every_register(h(6)));
    let mut x = h(1);
    for k in 0..50 {
        x = inlined(x, x.wrapping_mul(3).wrapping_add(k));
    }
    println!("inlined {x}");
    println!("processor {:x?}", processor());
    println!("stacked {}", stacked(hide(1.25), hide(8.0)));
    println!("thrown {:?} {:?}", thrown(h(4)), thrown(h(6)));
    println!("all general {:?}", all_general(h(100)));
    println!("all vector {:?}", all_vector(hide(1.5)));
    println!("eight {:?}", eight(h(1000), hide(0.5)));
    println!("aligned {}", aligned(h(20)));
    elsewhere(h(6));
    println!("same thread {}", counter() == counter());
}
