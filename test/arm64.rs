//! Target-specific operations used by the Turbopack dependency graph.
use std::arch::{aarch64::*, asm};
use std::hint::black_box;
use std::sync::atomic::{AtomicUsize, Ordering};

static STARTED: AtomicUsize = AtomicUsize::new(0);

#[inline(never)]
#[cfg_attr(target_os = "macos", link_section = "__TEXT,__text_startup,regular,pure_instructions")]
#[cfg_attr(target_os = "linux", link_section = ".text.startup")]
extern "C" fn start() {
    STARTED.fetch_add(1, Ordering::Relaxed);
}

#[used(linker)]
#[cfg_attr(target_os = "macos", link_section = "__DATA,__mod_init_func,mod_init_funcs")]
#[cfg_attr(target_os = "linux", link_section = ".init_array")]
static START: extern "C" fn() = start;

fn crc(mut state: u32, mut data: u64, bits: u32, polynomial: u32) -> u32 {
    for _ in 0..bits {
        let low = (state ^ data as u32) & 1;
        state = (state >> 1) ^ if low == 0 { 0 } else { polynomial };
        data >>= 1;
    }
    state
}

// Exercise the exact comment-only template used by constant_time_eq.
// The placeholder is never interpreted as an instruction operand.
#[allow(asm_sub_register)]
fn tied_byte(mut x: u8) -> u8 {
    unsafe {
        asm!("/* {0} */", inout(reg) x, options(nomem, nostack, preserves_flags, pure));
    }
    x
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
        asm!("fsqrt {0:d}, {0:d}", inout(vreg) a, options(nomem, nostack, pure));
        assert_eq!(a, 1.5);
        asm!("frintn {0:d}, {0:d}", inout(vreg) a, options(nomem, nostack, pure));
        assert_eq!(a, 2.0);
        asm!("fmadd {0:d}, {0:d}, {1:d}, {2:d}", inout(vreg) a, in(vreg) 2.75f64,
             in(vreg) -1.25f64, options(nomem, nostack, pure));
        assert_eq!(a, 4.25);
        let mut pc = black_box(check as *const () as usize);
        asm!("mov lr, {0}", "xpaclri", "mov {0}, lr", inout(reg) pc,
             out("lr") _, options(nomem, nostack, pure, preserves_flags));
        assert_eq!(pc, check as *const () as usize);

        let state = black_box(0x12345678);
        let word = black_box(0xfedcba9876543210u64);
        let c = 0xedb88320;
        let k = 0x82f63b78;
        assert_eq!(__crc32b(state, word as u8), crc(state, word, 8, c));
        assert_eq!(__crc32h(state, word as u16), crc(state, word, 16, c));
        assert_eq!(__crc32w(state, word as u32), crc(state, word, 32, c));
        assert_eq!(__crc32d(state, word), crc(state, word, 64, c));
        assert_eq!(__crc32cb(state, word as u8), crc(state, word, 8, k));
        assert_eq!(__crc32ch(state, word as u16), crc(state, word, 16, k));
        assert_eq!(__crc32cw(state, word as u32), crc(state, word, 32, k));
        assert_eq!(__crc32cd(state, word), crc(state, word, 64, k));

        let left = black_box([
            0u8, 1, 2, 127, 128, 129, 251, 255, 1, 0, 44, 93, 107, 166, 213, 254,
        ]);
        let right = black_box([
            1u8, 255, 5, 127, 128, 3, 128, 255, 254, 0, 85, 93, 81, 205, 219, 13,
        ]);
        let a = vld1q_u8(left.as_ptr());
        let b = vld1q_u8(right.as_ptr());
        let mut out = [0u8; 48];
        vst1q_u8_x2(
            out.as_mut_ptr(),
            uint8x16x2_t(vrhaddq_u8(a, b), vqsubq_u8(a, b)),
        );
        vst1q_s8(
            out.as_mut_ptr().add(32).cast(),
            vqaddq_s8(vreinterpretq_s8_u8(a), vreinterpretq_s8_u8(b)),
        );
        for i in 0..16 {
            assert_eq!(out[i], ((left[i] as u16 + right[i] as u16 + 1) / 2) as u8);
            assert_eq!(out[i + 16], left[i].saturating_sub(right[i]));
            assert_eq!(
                out[i + 32] as i8,
                (left[i] as i8).saturating_add(right[i] as i8)
            );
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
        asm!("mov {}, sp", out(reg) sp, options(nostack, nomem));
        assert_eq!(sp & 15, 0);
        asm!("mov sp, x2", "mov fp, x3", "br x4",
             in("x0") 37usize, in("x1") 101usize, in("x2") sp,
             in("x3") 0usize, in("x4") finish as *const () as usize,
             options(noreturn, nostack, nomem));
    }
}
