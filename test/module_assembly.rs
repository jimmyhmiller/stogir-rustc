//! Assembly that is a module's and no function's: code and data with every way they
//! are named from here and name what is here, and functions of nothing else.
#![feature(naked_functions_target_feature)]
use std::arch::{asm, global_asm, naked_asm};

#[cfg(target_os = "macos")]
global_asm!(
    ".text", ".p2align 2",
    ".globl _asm_add", "_asm_add: add x0, x0, x1", "ret",
    // A name only this module has, and one that no other file sees.
    "_asm_local: mov x0, #17", "ret",
    ".globl _asm_calls", "_asm_calls: stp x29, x30, [sp, #-16]!", "bl _asm_local", "bl {helper}", "ldp x29, x30, [sp], #16", "ret",
    // Data of its own, read and written, with addresses in it and a distance.
    ".globl _asm_counts", "_asm_counts: adrp x1, _asm_word@PAGE", "ldr x0, [x1, _asm_word@PAGEOFF]", "add x0, x0, #1",
    "str x0, [x1, _asm_word@PAGEOFF]", "ret",
    ".globl _asm_static", "_asm_static: adrp x1, {shared}@PAGE", "ldr w0, [x1, {shared}@PAGEOFF]", "add w0, w0, {plus}", "ret",
    ".globl _asm_jumps", ".p2align 2", "_asm_jumps:", "adr x1, 5f", "ldrsw x2, [x1, x0, lsl #2]", "add x1, x1, x2", "br x1",
    "1: mov x0, #100", "ret", "2: mov x0, #200", "ret", "3: mov x0, #300", "ret",
    ".p2align 2", "5: .long 1b-5b, 2b-5b, 3b-5b",
    ".data", ".p2align 3", "_asm_word: .quad 41",
    ".globl _asm_table", "_asm_table: .quad _asm_add, _asm_local, {helper}, _asm_word + 8", ".quad 7",
    ".section __TEXT,__const", ".p2align 4", ".globl _asm_text", "_asm_text: .asciz \"said in assembly\"", ".space 3",
    ".globl _asm_length", "_asm_length: .long _asm_length - _asm_text",
    ".section __DATA,__more", ".p2align 3", ".globl _asm_apart", "_asm_apart: .quad 1234, _asm_apart",
    ".zerofill __DATA,__bss,_asm_room,64,4", ".globl _asm_space", ".data", ".p2align 3", "_asm_space: .quad _asm_room",
    ".weak_definition _asm_weak", ".globl _asm_weak", ".text", ".p2align 2", "_asm_weak: mov x0, #5", "ret",
    ".private_extern _asm_hidden", ".globl _asm_hidden", "_asm_hidden: mov x0, #6", "ret",
    ".globl _asm_grouped", "_asm_grouped: mov x0, #88", "ret",
    helper = sym helper, shared = sym SHARED, plus = const 2 + 3,
);
#[cfg(target_os = "linux")]
global_asm!(
    ".text", ".p2align 2",
    ".globl asm_add", "asm_add: add x0, x0, x1", "ret",
    // A name only this module has, and one that no other file sees.
    "asm_local: mov x0, #17", "ret",
    ".globl asm_calls", "asm_calls: stp x29, x30, [sp, #-16]!", "bl asm_local", "bl {helper}", "ldp x29, x30, [sp], #16", "ret",
    // Data of its own, read and written, with addresses in it and a distance.
    ".globl asm_counts", "asm_counts: adrp x1, asm_word", "ldr x0, [x1, :lo12:asm_word]", "add x0, x0, #1",
    "str x0, [x1, :lo12:asm_word]", "ret",
    ".globl asm_static", "asm_static: adrp x1, {shared}", "ldr w0, [x1, :lo12:{shared}]", "add w0, w0, {plus}", "ret",
    ".globl asm_jumps", ".p2align 2", "asm_jumps:", "adr x1, 5f", "ldrsw x2, [x1, x0, lsl #2]", "add x1, x1, x2", "br x1",
    "1: mov x0, #100", "ret", "2: mov x0, #200", "ret", "3: mov x0, #300", "ret",
    ".p2align 2", "5: .long 1b-5b, 2b-5b, 3b-5b",
    ".data", ".p2align 3", "asm_word: .quad 41",
    ".globl asm_table", "asm_table: .quad asm_add, asm_local, {helper}, asm_word + 8", ".quad 7",
    ".section .rodata", ".p2align 4", ".globl asm_text", "asm_text: .asciz \"said in assembly\"", ".space 3",
    ".globl asm_length", "asm_length: .long asm_length - asm_text",
    ".section .more,\"aw\"", ".p2align 3", ".globl asm_apart", "asm_apart: .quad 1234, asm_apart",
    ".bss", ".p2align 4", "asm_room: .zero 64", ".globl asm_space", ".data", ".p2align 3", "asm_space: .quad asm_room",
    ".weak asm_weak", ".text", ".p2align 2", "asm_weak: mov x0, #5", "ret",
    ".hidden asm_hidden", ".globl asm_hidden", "asm_hidden: mov x0, #6", "ret",
    // Kept or left out together, and once of all the files that have them.
    ".section .rodata.asm_grouped,\"aG\",@progbits,asm_grouped,comdat", ".p2align 3", "asm_grouped_word: .quad 88",
    ".section .text.asm_grouped,\"axG\",@progbits,asm_grouped,comdat", ".p2align 4", ".weak asm_grouped", "asm_grouped: adrp x0, asm_grouped_word", "ldr x0, [x0, :lo12:asm_grouped_word]", "ret",
    ".globl _asm_grouped", "_asm_grouped: mov x0, #88", "ret",
    helper = sym helper, shared = sym SHARED, plus = const 2 + 3,
);

static SHARED: u32 = 1000;
extern "C" fn helper(x: u64) -> u64 { x * 3 + SHARED as u64 }

unsafe extern "C" {
    safe fn asm_add(a: u64, b: u64) -> u64;
    safe fn asm_calls() -> u64;
    safe fn asm_counts() -> u64;
    safe fn asm_static() -> u32;
    safe fn asm_jumps(which: u64) -> u64;
    safe fn asm_weak() -> u64;
    safe fn asm_hidden() -> u64;
    safe fn asm_grouped() -> u64;
    static asm_table: [usize; 5];
    static asm_text: [u8; 17];
    static asm_length: u32;
    static asm_apart: [usize; 2];
    static asm_space: *mut u64;
}

/// Of instructions that only it may have, and that nothing here runs.
#[unsafe(naked)]
#[target_feature(enable = "sve")]
unsafe extern "C" fn bare_wide() -> u64 { naked_asm!("cntb x0", "ret") }
#[unsafe(naked)]
extern "C" fn bare(a: u64, b: u64) -> u64 { naked_asm!("mul x0, x0, x1", "add x0, x0, {n}", "ret", n = const 11) }
#[unsafe(naked)]
unsafe extern "C" fn bare_calls(x: u64) -> u64 {
    naked_asm!("stp x29, x30, [sp, #-16]!", "mov x29, sp", "bl {f}", "add x0, x0, #1", "ldp x29, x30, [sp], #16", "ret", f = sym helper)
}
#[unsafe(naked)]
extern "C" fn bare_generic<const N: usize>() -> usize { naked_asm!("mov x0, {n}", "ret", n = const N) }
/// Found by the one who unwinds through it.
#[unsafe(naked)]
unsafe extern "C-unwind" fn bare_unwinds(f: extern "C-unwind" fn(u64) -> u64, x: u64) -> u64 {
    naked_asm!(
        ".cfi_startproc", "stp x29, x30, [sp, #-16]!", ".cfi_def_cfa_offset 16", ".cfi_offset w29, -16", ".cfi_offset w30, -8",
        "mov x29, sp", "mov x2, x0", "mov x0, x1", "blr x2", "ldp x29, x30, [sp], #16", "ret", ".cfi_endproc")
}
struct Says(&'static str);
impl Drop for Says { fn drop(&mut self) { println!("dropped {}", self.0) } }
extern "C-unwind" fn may_panic(x: u64) -> u64 { if x > 5 { panic!("{x} is many") } x + 1 }
#[inline(never)]
fn through(x: u64) -> u64 { let _s = Says("above"); unsafe { bare_unwinds(may_panic, x) } }

#[inline(never)]
fn sums(n: u64) -> u64 { (0..n).fold(0, |s, k| asm_add(s, bare(k, 2)) ) }

fn main() {
    std::panic::set_hook(Box::new(|_| {}));
    println!("{} {}", asm_add(40, 2), asm_calls());
    println!("{} {} {}", asm_counts(), asm_counts(), asm_counts());
    println!("{} {} {} {}", asm_static(), asm_weak(), asm_hidden(), asm_grouped());
    println!("{} {} {}", asm_jumps(0), asm_jumps(1), asm_jumps(2));
    unsafe {
        let call = |k: usize, x: u64| std::mem::transmute::<usize, extern "C" fn(u64, u64) -> u64>(asm_table[k])(x, 9);
        println!("{} {} {} {}", call(0, 1), call(1, 1), call(2, 1), asm_table[4]);
        println!("{} {}", asm_table[3] - (&raw const asm_table as usize), asm_table[3] - 8 < asm_table[3]);
        println!("{} {}", std::str::from_utf8(&asm_text[..16]).unwrap(), asm_length);
        println!("{} {}", asm_apart[0], asm_apart[1] == &raw const asm_apart as usize);
        *asm_space.add(7) += 8;
        println!("{} {} {}", *asm_space, *asm_space.add(7), asm_space as usize % 16);
        println!("{} {} {}", bare(6, 7), bare_calls(5), bare_wide as unsafe extern "C" fn() -> u64 as usize != 0);
        let mut x = 4u64;
        asm!("bl {f}", f = sym bare_calls, inout("x0") x, clobber_abi("C"));
        println!("{x}");
    }
    println!("{} {} {}", bare_generic::<3>(), bare_generic::<77>(), sums(10));
    println!("{:?} {:?}", through(3), std::panic::catch_unwind(|| through(9)).is_err());
}
