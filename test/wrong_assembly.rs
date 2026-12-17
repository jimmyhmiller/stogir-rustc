//! Assembly that no assembler takes, for whose values there is then nothing: told as it is.
//! A module's, or else that in its functions: of both, which is told first is up to chance.
use std::arch::{asm, global_asm};

#[cfg(of_module)]
global_asm!(".quad 1 +* 2");

#[cfg(not(of_module))]
#[inline(never)]
pub fn alone(mut x: u64) -> u64 {
    unsafe { asm!("bogus {0}, {0}, #1", inout(reg) x) };
    x
}
#[cfg(not(of_module))]
#[inline(never)]
pub fn several(x: u64) -> (u64, u64) {
    let (y, z): (u64, u64);
    unsafe { asm!("bogus {0}, {1}, {2}", out(reg) y, in(reg) x, out(reg) z) };
    (y, z)
}
