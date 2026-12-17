// Places that stop the program are reached, and the program stops: none of these
// is one that the compiler may take not to be.
#![feature(core_intrinsics)]
#![allow(internal_features)]
use std::intrinsics::abort_immediate as abort;

#[inline(never)]
fn few(x: u32) -> u32 {
    match x {
        0 => 10,
        1 => 77,
        2 => 5,
        _ => abort(),
    }
}
#[inline(never)]
fn many(x: u32) -> u32 {
    match x {
        0 => 10,
        1 => 77,
        2 => 5,
        3 => 9,
        4 => 1,
        5 => 1000,
        6 => 3,
        _ => abort(),
    }
}
#[inline(never)]
fn tested(x: u32) -> u32 {
    if x == 7 {
        abort()
    }
    x
}
fn main() {
    let mut said = std::env::args().skip(1).map(|a| a.parse::<u32>().unwrap());
    let x = said.next().unwrap();
    let y = match said.next().unwrap() {
        0 => few(x),
        1 => many(x),
        _ => tested(x),
    };
    println!("{y}");
}
