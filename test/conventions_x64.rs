//! Calls by every convention x86-64 has, each way: to a function, through a pointer
//! to one, from outside and within, with arguments and results of every size, and
//! with exceptions through them. Prints what each gives.
#![feature(abi_vectorcall, c_variadic, extern_system_varargs, abi_x86_interrupt)]
#![allow(improper_ctypes_definitions)]
use std::arch::x86_64::*;
use std::hint::black_box as hide;

#[derive(Clone, Copy, Debug, PartialEq)]
#[repr(C)]
struct One(u32);
#[derive(Clone, Copy, Debug, PartialEq)]
#[repr(C)]
struct Two(u64, f64);
#[derive(Clone, Copy, Debug, PartialEq)]
#[repr(C)]
struct Odd(u8, u16);
#[derive(Clone, Copy, Debug, PartialEq)]
#[repr(C)]
struct Large([u64; 7]);

macro_rules! each {
    ($($name:ident $abi:literal)*) => {
        $(mod $name {
            use super::*;
            #[inline(never)]
            pub extern $abi fn words(a: u64, b: u32, c: i8, d: u64, e: u16, f: i64, g: u8) -> i64 {
                a as i64 * 2 + b as i64 * 3 + c as i64 * 5 + d as i64 * 7 + e as i64 * 11 + f * 13 + g as i64 * 17
            }
            pub extern $abi fn mixed(a: f64, b: u64, c: f32, d: i32, e: f64, f: f32, g: u64, h: f64) -> f64 {
                a + b as f64 * 2.0 + c as f64 * 4.0 + d as f64 * 8.0 + e * 16.0 + f as f64 * 32.0 + g as f64 * 64.0 + h * 128.0
            }
            pub extern $abi fn records(a: One, b: Two, c: Large, d: Odd, e: Two) -> Large {
                let mut r = c;
                r.0[0] += a.0 as u64; r.0[1] += b.0; r.0[2] += b.1 as u64; r.0[3] += d.0 as u64; r.0[4] += d.1 as u64; r.0[5] += e.0; r.0[6] += e.1 as u64;
                r
            }
            pub extern $abi fn one(a: One, b: Odd) -> One { One(a.0 + b.1 as u32) }
            pub extern $abi fn two(a: Two) -> Two { Two(a.0 + 1, a.1 * 2.0) }
            pub extern $abi fn odd(a: Odd) -> Odd { Odd(a.0 ^ 1, a.1 + 1) }
            pub extern $abi fn quad(a: u128, b: u128) -> u128 { a.wrapping_mul(3) ^ b }
            pub extern $abi fn nothing(to: &mut u64) { *to += 1 }
            pub extern $abi fn again(n: u64) -> u64 { if n < 2 { n } else { again(n - 1) + again(n - 2) } }
            pub extern $abi fn calls(f: extern $abi fn(u64) -> u64, x: u64) -> u64 { f(x) + f(x + 1) }
            pub fn all(seed: u64) {
                let f: extern $abi fn(u64, u32, i8, u64, u16, i64, u8) -> i64 = hide(words);
                println!("{} words {} {}", $abi, words(seed, 2, -3, 4, 5, -6, 7), f(1, u32::MAX, i8::MIN, seed, u16::MAX, i64::from(i32::MIN), 255));
                println!("{} mixed {}", $abi, hide(mixed as extern $abi fn(f64, u64, f32, i32, f64, f32, u64, f64) -> f64)(0.5, seed, 1.5, -2, 2.25, -0.5, 3, 1.0));
                println!("{} records {:?}", $abi, records(One(seed as u32), Two(2, 3.0), Large([seed; 7]), Odd(4, 5), Two(6, 7.5)));
                println!("{} small {:?} {:?} {:?}", $abi, one(One(1), Odd(2, 3)), two(Two(seed, 1.5)), odd(Odd(9, 10)));
                println!("{} quad {}", $abi, hide(quad as extern $abi fn(u128, u128) -> u128)(u128::MAX / 7, seed as u128));
                let mut n = seed;
                nothing(&mut n); hide(nothing as extern $abi fn(&mut u64))(&mut n);
                println!("{} {n} {} {}", $abi, again(15), calls(again, 7));
            }
        })*
    };
}
each! { windows "win64" efi "efiapi" unix "sysv64" vectors "vectorcall" plain "C" system "system" }

#[inline(never)]
extern "vectorcall" fn lanes(a: __m128, b: f32, c: __m128i) -> __m128 { unsafe { _mm_add_ps(_mm_add_ps(a, _mm_set1_ps(b)), _mm_cvtepi32_ps(c)) } }
extern "win64" fn by_address(a: __m128, b: __m128i) -> __m128i { unsafe { _mm_add_epi32(_mm_castps_si128(a), b) } }

struct Says(&'static str);
impl Drop for Says { fn drop(&mut self) { println!("dropped {}", self.0) } }
extern "win64-unwind" fn throws(x: u64) -> u64 { let _s = Says("thrower"); if x > 5 { std::panic::resume_unwind(Box::new(x)) } x * 2 }
#[inline(never)]
extern "vectorcall-unwind" fn between(f: extern "win64-unwind" fn(u64) -> u64, x: u64) -> u64 { let _s = Says("between"); f(x) + 1 }
fn caught(x: u64) -> Result<u64, u64> { std::panic::catch_unwind(|| between(throws, hide(x))).map_err(|e| *e.downcast().unwrap()) }

// Only a naked function may take any number of arguments Windows' way.
#[unsafe(naked)]
unsafe extern "win64" fn unnamed(n: u32, _: ...) -> f64 {
    std::arch::naked_asm!("cvtsi2sd xmm0, rdx", "addsd xmm0, xmm2", "cvtsi2sd xmm1, r9", "addsd xmm0, xmm1", "cmp ecx, 4", "jb 2f", "addsd xmm0, [rsp + 40]", "2: ret")
}
unsafe extern "C" fn unnamed_here(n: u32, half: f64, mut all: ...) -> f64 {
    let mut sum = half;
    let mut again = all.clone();
    for k in 0..n { sum += if k % 2 == 0 { unsafe { all.next_arg::<u64>() as f64 } } else { unsafe { all.next_arg::<f64>() } }; }
    sum * 1000.0 + unsafe { again.next_arg::<i64>() as f64 }
}

// With a vector of 256 bits, which has a register of its own there.
#[target_feature(enable = "avx")]
unsafe extern "C" fn unnamed_wide(n: u32, v: __m256d, x: f64, mut all: ...) -> f64 {
    let mut again = all.clone();
    let [a, b, c, d]: [f64; 4] = unsafe { std::mem::transmute(v) };
    let mut sum = a + b * 2.0 + c * 4.0 + d * 8.0 + x;
    for k in 0..n { sum += (k + 1) as f64 * if k % 2 == 0 { unsafe { all.next_arg::<u64>() as f64 } } else { unsafe { all.next_arg::<f64>() } }; }
    sum * 1000.0 + unsafe { again.next_arg::<i64>() as f64 }
}
#[target_feature(enable = "avx")]
unsafe extern "C" fn wide_of_unnamed(mut all: ...) -> __m256i { unsafe { std::mem::transmute([all.next_arg::<u64>(), all.next_arg::<u64>(), all.next_arg::<u64>(), all.next_arg::<f64>() as u64]) } }
#[target_feature(enable = "avx")]
unsafe fn wide_unnamed() {
    unsafe {
        let v = _mm256_setr_pd(1.0, 2.0, 3.0, hide(4.0));
        println!("unnamed wide {} {}", unnamed_wide(2, v, 0.5, 1u64, 2.5f64),
                 unnamed_wide(20, v, 0.25, 1u64, 2.5, 3u64, 4.5, 5u64, 6.5, 7u64, 8.5, 9u64, 10.5, 11u64, 12.5, 13u64, 14.5, 15u64, 16.5, 17u64, 18.5, 19u64, 20.5));
        let f = hide(unnamed_wide as unsafe extern "C" fn(u32, __m256d, f64, ...) -> f64);
        println!("through a pointer {}", f(3, v, 0.5, 1u64, 2.5f64, hide(3u64)));
        println!("wide of unnamed {:?}", std::mem::transmute::<_, [u64; 4]>(wide_of_unnamed(11u64, 12u64, 13u64, 14.0f64)));
    }
}

/// What the processor leaves on the stack for who handles an interrupt.
#[repr(C)]
struct Frame { at: u64, code: u64, flags: u64, stack: u64, data: u64 }
static mut SEEN: [u64; 3] = [0; 3];
extern "x86-interrupt" fn looks(f: Frame) { unsafe { SEEN = [f.at, f.flags & 0x200, 0] } }
/// Changes where the program goes on: after the instruction there, which has 7 bytes.
extern "x86-interrupt" fn skips(mut f: Frame) { unsafe { let at = &raw mut f.at; SEEN[2] = f.stack; at.write_volatile(at.read_volatile() + 7) } }
extern "x86-interrupt" fn told(mut f: Frame, error: u64) {
    unsafe { SEEN[2] = error; let at = &raw mut f.at; at.write_volatile(at.read_volatile() + hide(7.0f64) as u64) }
}
/// Goes to `handler` as the processor does: 1 if the instruction it was to go back to
/// was done, and what is left of two registers that calls may change.
macro_rules! interrupted { ($handler:expr, $($error:literal)?) => { {
    let (done, whole, real): (u64, u64, f64);
    unsafe {
        std::arch::asm!(
            "mov {t}, rsp", "sub rsp, 256", "and rsp, -16", "mov {s:e}, ss", "push {s}", "push {t}", "pushfq", "mov {s:e}, cs", "push {s}",
            "lea {s}, [rip + 2f]", "push {s}", $($error,)? "xor eax, eax", "jmp {h}", "2: mov rax, 1", "3:",
            h = in(reg) $handler as *const () as usize, t = out(reg) _, s = out(reg) _, out("rax") done,
            inout("r9") 77u64 => whole, inout("xmm3") 1.5f64 => real);
    }
    (done, whole, real)
} } }

fn main() {
    println!("interrupts {:?} {:?} {:?}", interrupted!(looks,), interrupted!(skips,), interrupted!(told, "push 14"));
    println!("{:?}", unsafe { let s = &raw const SEEN; ((*s)[0] != 0, (*s)[1], (*s)[2]) });
    let seed = hide(21);
    windows::all(seed); efi::all(seed); unix::all(seed); vectors::all(seed); plain::all(seed); system::all(seed);
    unsafe {
        let v = _mm_setr_ps(1.0, 2.0, 3.0, hide(4.0));
        println!("lanes {:?} {:?}", lanes(v, 0.5, _mm_set1_epi32(10)), by_address(v, _mm_setr_epi32(1, 2, 3, 4)));
        println!("unnamed {} {}", unnamed(3, 1u64, 2.5f64, 3u64), unnamed(4, 1u64, 2.5f64, 3u64, 4.5f64));
        println!("unnamed here {} {}", unnamed_here(2, 0.5, 1u64, 2.5f64),
                 unnamed_here(20, 0.25, 1u64, 2.5, 3u64, 4.5, 5u64, 6.5, 7u64, 8.5, 9u64, 10.5, 11u64, 12.5, 13u64, 14.5, 15u64, 16.5, 17u64, 18.5, 19u64, 20.5));
    }
    println!("{:?} {:?}", caught(2), caught(9));
    if is_x86_feature_detected!("avx") { unsafe { wide_unnamed() } }
}
