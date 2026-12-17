//! Assembly that is a module's and no function's, on x86-64 and in ELF: code and data
//! with every way they are named from here and name what is here, sections of their
//! own, and functions of nothing else.
#![feature(naked_functions_target_feature)]
use std::arch::{asm, global_asm, naked_asm};

global_asm!(
    ".text", ".p2align 4",
    ".globl asm_add", ".type asm_add, @function", "asm_add: lea rax, [rdi + rsi]", "ret", ".size asm_add, . - asm_add",
    // A name only this module has.
    "asm_local: mov eax, 17", "ret",
    ".globl asm_calls", "asm_calls: push rbx", "call asm_local", "mov rdi, rax", "call {helper}", "pop rbx", "ret",
    // Through the tables, as another file's would be.
    ".globl asm_tables", "asm_tables: mov rax, [rip + asm_table@GOTPCREL]", "push rax", "mov edi, 2", "call asm_hidden@PLT", "pop rcx", "add rax, [rcx + 32]", "ret",
    // Data of its own, read and written, with addresses in it and a distance.
    ".globl asm_counts", "asm_counts: mov rax, [rip + asm_word]", "inc rax", "mov [rip + asm_word], rax", "ret",
    ".globl asm_static", "asm_static: mov eax, [rip + {shared}]", "add eax, {plus}", "ret",
    ".globl asm_jumps", "asm_jumps:", "lea rcx, [rip + 5f]", "movsxd rax, dword ptr [rcx + rdi * 4]", "add rax, rcx", "jmp rax",
    "1: mov eax, 100", "ret", "2: mov eax, 200", "ret", "3: mov eax, 300", "ret",
    ".section .rodata", ".p2align 2", "5: .long 1b-5b, 2b-5b, 3b-5b",
    ".data", ".p2align 3", "asm_word: .quad 41",
    ".globl asm_table", "asm_table: .quad asm_add, asm_local, {helper}, asm_word + 8", ".quad 7",
    ".section .rodata.said, \"a\", @progbits", ".globl asm_text", "asm_text: .asciz \"said in assembly\"",
    ".globl asm_length", ".p2align 2", "asm_length: .long 17",
    ".section more_data, \"aw\"", ".p2align 3", ".globl asm_apart", "asm_apart: .quad 1234, asm_apart",
    ".bss", ".p2align 4", "asm_room: .zero 64", ".data", ".p2align 3", ".globl asm_space", "asm_space: .quad asm_room",
    ".section .tdata, \"awT\", @progbits", ".p2align 3", "asm_own: .quad 33", ".text",
    ".globl asm_threads", "asm_threads: mov rax, qword ptr fs:[0]", "add rax, [rip + asm_own@GOTTPOFF]", "inc qword ptr [rax]", "mov rax, [rax]", "ret",
    ".weak asm_weak", "asm_weak: mov eax, 5", "ret",
    ".hidden asm_hidden", ".globl asm_hidden", "asm_hidden: lea eax, [rdi + 6]", "ret",
    // Kept or left out together, and once of all the files that have them.
    ".section .rodata.asm_grouped,\"aG\",@progbits,asm_grouped,comdat", ".p2align 3", "asm_grouped_word: .quad 88",
    ".section .text.asm_grouped,\"axG\",@progbits,asm_grouped,comdat", ".p2align 4", ".weak asm_grouped", "asm_grouped: mov rax, [rip + asm_grouped_word]", "ret",
    ".section .init_array, \"aw\"", ".p2align 3", ".quad {starts}", ".text",
    helper = sym helper, shared = sym SHARED, plus = const 2 + 3, starts = sym starts,
);
global_asm!(".text", ".globl asm_signed", "asm_signed: movq %rdi, %rax", "subq $3, %rax", "ret", options(att_syntax));

static SHARED: u32 = 1000;
static STARTED: std::sync::atomic::AtomicU32 = std::sync::atomic::AtomicU32::new(0);
extern "C" fn helper(x: u64) -> u64 { x * 3 + SHARED as u64 }
extern "C" fn starts() { STARTED.fetch_add(1, std::sync::atomic::Ordering::Relaxed); }

unsafe extern "C" {
    safe fn asm_add(a: u64, b: u64) -> u64;
    safe fn asm_calls() -> u64;
    safe fn asm_tables() -> u64;
    safe fn asm_counts() -> u64;
    safe fn asm_static() -> u32;
    safe fn asm_jumps(which: u64) -> u64;
    safe fn asm_threads() -> u64;
    safe fn asm_weak() -> u64;
    safe fn asm_hidden(x: u64) -> u32;
    safe fn asm_grouped() -> u64;
    safe fn asm_signed(x: u64) -> u64;
    static asm_table: [usize; 5];
    static asm_text: [u8; 17];
    static asm_length: u32;
    static asm_apart: [usize; 2];
    static asm_space: *mut u64;
}

/// Of instructions that only it may have, and that nothing here runs.
#[unsafe(naked)]
#[target_feature(enable = "avx512f")]
unsafe extern "C" fn bare_wide() -> u64 { naked_asm!("vpxord zmm0, zmm0, zmm0", "ret") }
#[unsafe(naked)]
extern "C" fn bare(a: u64, b: u64) -> u64 { naked_asm!("mov rax, rdi", "imul rax, rsi", "add rax, {n}", "ret", n = const 11) }
#[unsafe(naked)]
unsafe extern "C" fn bare_calls(x: u64) -> u64 { naked_asm!("push rbp", "mov rbp, rsp", "call {f}", "inc rax", "pop rbp", "ret", f = sym helper) }
#[unsafe(naked)]
extern "C" fn bare_generic<const N: usize>() -> usize { naked_asm!("mov eax, {n}", "ret", n = const N) }
/// Found by the one who unwinds through it.
#[unsafe(naked)]
unsafe extern "C-unwind" fn bare_unwinds(f: extern "C-unwind" fn(u64) -> u64, x: u64) -> u64 {
    naked_asm!(
        ".cfi_startproc", "push rbp", ".cfi_def_cfa_offset 16", ".cfi_offset rbp, -16", "mov rbp, rsp", ".cfi_def_cfa_register rbp",
        "mov rax, rdi", "mov rdi, rsi", "call rax", "pop rbp", ".cfi_def_cfa rsp, 8", "ret", ".cfi_endproc")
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
    println!("{} {} {}", asm_add(40, 2), asm_calls(), asm_tables());
    println!("{} {} {}", asm_counts(), asm_counts(), asm_counts());
    println!("{} {} {} {} {}", asm_static(), asm_weak(), asm_hidden(1), asm_signed(10), asm_grouped());
    println!("{} {} {}", asm_jumps(0), asm_jumps(1), asm_jumps(2));
    println!("{} {} {}", asm_threads(), asm_threads(), std::thread::spawn(|| asm_threads()).join().unwrap());
    println!("started {}", STARTED.load(std::sync::atomic::Ordering::Relaxed));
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
        asm!("call {f}", f = sym bare_calls, in("rdi") x, lateout("rax") x, clobber_abi("C"));
        println!("{x}");
    }
    println!("{} {} {}", bare_generic::<3>(), bare_generic::<77>(), sums(10));
    println!("{:?} {:?}", through(3), std::panic::catch_unwind(|| through(9)).is_err());
}
