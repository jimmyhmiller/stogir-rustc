//! What arm64.rs does, on x86-64 Linux: operations of the machine, startup functions
//! in a section of their own, and a transfer that does not come back.
use std::arch::{asm, x86_64::*};
use std::hint::black_box;
use std::sync::atomic::{AtomicUsize, Ordering};

static STARTED: AtomicUsize = AtomicUsize::new(0);

#[inline(never)]
#[link_section = ".text.startup"]
extern "C" fn start() {
    STARTED.fetch_add(1, Ordering::Relaxed);
}

#[used(linker)]
#[link_section = ".init_array"]
static START: extern "C" fn() = start;

fn crc(mut state: u32, mut data: u64, bits: u32, polynomial: u32) -> u32 {
    for _ in 0..bits {
        let low = (state ^ data as u32) & 1;
        state = (state >> 1) ^ if low == 0 { 0 } else { polynomial };
        data >>= 1;
    }
    state
}

#[allow(asm_sub_register)]
fn tied_byte(mut x: u16) -> u16 {
    unsafe {
        asm!("/* {0} */", inout(reg) x, options(nomem, nostack, preserves_flags, pure));
    }
    x
}

#[inline(never)]
#[target_feature(enable = "sse4.2")]
fn checksums() {
    let state = black_box(0x12345678);
    let word = black_box(0xfedcba9876543210u64);
    let k = 0x82f63b78;
    assert_eq!(_mm_crc32_u8(state, word as u8), crc(state, word, 8, k));
    assert_eq!(_mm_crc32_u16(state, word as u16), crc(state, word, 16, k));
    assert_eq!(_mm_crc32_u32(state, word as u32), crc(state, word, 32, k));
    assert_eq!(_mm_crc32_u64(state as u64, word) as u32, crc(state, word, 64, k));
}

pub fn check() {
    assert_eq!(STARTED.load(Ordering::Relaxed), 1);
    let mut data = black_box(0xa500u128);
    let mut p = &raw mut data;
    let mut q = p.wrapping_add(1);
    assert_eq!(tied_byte(black_box(0xd3)), 0xd3);
    unsafe {
        asm!("/*{0}{1}*/", inout(reg) p, inout(reg) q);
        assert_eq!(q.addr() - p.addr(), 16);
        let value = black_box(0x8123456789abcdef_fedcba9876543210u128);
        p.write_volatile(value);
        assert_eq!(p.read_volatile(), value);

        let mut a = black_box(2.25f64);
        asm!("sqrtsd {0}, {0}", inout(xmm_reg) a, options(nomem, nostack, pure));
        assert_eq!(a, 1.5);
        asm!("cvtsd2si {1}, {0}", "cvtsi2sd {0}, {1}", inout(xmm_reg) a, out(reg) _, options(nomem, nostack, pure));
        assert_eq!(a, 2.0);
        if is_x86_feature_detected!("sse4.2") {
            checksums();
        }

        let left = black_box([0u8, 1, 2, 127, 128, 129, 251, 255, 1, 0, 44, 93, 107, 166, 213, 254]);
        let right = black_box([1u8, 255, 5, 127, 128, 3, 128, 255, 254, 0, 85, 93, 81, 205, 219, 13]);
        let a = _mm_loadu_si128(left.as_ptr().cast());
        let b = _mm_loadu_si128(right.as_ptr().cast());
        let mut out = [[0u8; 16]; 3];
        _mm_storeu_si128(out[0].as_mut_ptr().cast(), _mm_avg_epu8(a, b));
        _mm_storeu_si128(out[1].as_mut_ptr().cast(), _mm_subs_epu8(a, b));
        _mm_storeu_si128(out[2].as_mut_ptr().cast(), _mm_adds_epi8(a, b));
        for i in 0..16 {
            assert_eq!(out[0][i], ((left[i] as u16 + right[i] as u16 + 1) / 2) as u8);
            assert_eq!(out[1][i], left[i].saturating_sub(right[i]));
            assert_eq!(out[2][i] as i8, (left[i] as i8).saturating_add(right[i] as i8));
        }
    }
}

extern "C" fn finish(first: usize, second: usize) -> ! {
    std::process::exit(if first == 37 && second == 101 { 0 } else { 1 });
}

// Reuse the current aligned stack for the non-returning continuation.
// No references or live destructors cross this transfer.
#[inline(never)]
pub fn transfer() -> ! {
    unsafe {
        let sp: usize;
        asm!("mov {}, rsp", out(reg) sp, options(nostack, nomem));
        asm!("mov rsp, {sp}", "and rsp, -16", "push 0", "xor ebp, ebp", "jmp {to}",
             in("rdi") 37usize, in("rsi") 101usize, sp = in(reg) sp,
             to = in(reg) finish as *const () as usize, options(noreturn, nomem));
    }
}
