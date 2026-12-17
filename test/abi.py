#!/usr/bin/env python3
"""Call C functions between code that stock rustc compiled and code that Stogir
did, each way, with random lists of arguments of every kind C passes
differently, and check that each side reads what the other wrote.
"""
import argparse
import os
import pathlib
import random
import subprocess
import sys
import tempfile

import host

HERE = pathlib.Path(__file__).resolve().parent
TOOLCHAIN = host.NIGHTLY
# Each type: the pieces it is made of, which leave no byte between them.
TYPES = {
    "u8": [1], "i8": [1], "u16": [2], "i16": [2], "u32": [4], "i32": [4], "u64": [8], "i128": [16],
    "f32": [4], "f64": [8], "bool": None,
    "F1": [4], "F2": [4] * 2, "F3": [4] * 3, "F4": [4] * 4, "D1": [8], "D2": [8] * 2, "D3": [8] * 3, "D4": [8] * 4,
    "B3": [1] * 3, "B5": [1] * 5, "W2": [8] * 2, "W3": [8] * 3, "Mix": [4, 4, 8], "Long": [16],
    "IF": [4, 4], "FI": [8, 8], "FFI": [4, 4, 4], "UD": [8, 8], "B16": [1] * 16, "B17": [1] * 17,
    "f16": [2], "f16b": [2], "f128": [16], "H1": [2], "H3": [2] * 3, "G2": [2] * 2, "G4": [2] * 4, "HG": [2, 2], "T1": [16], "T2": [16] * 2, "HI": [2, 2, 4],
}
ARM = not host.X64
TYPES |= {
    "V1": [8], "V2": [8] * 2, "V4": [8] * 4, "Q1": [16], "Q2": [16] * 2, "Q3": [16] * 3, "Q4": [16] * 4,
    "float32x2_t": [8], "uint8x8_t": [8], "float32x4_t": [16], "int16x8_t": [16], "float64x2_t": [16],
} if ARM else {
    "X1": [16], "X2": [16] * 2, "Y1": [32], "Y2": [32] * 2, "XF": [16] + [4] * 4,
    "__m128": [16], "__m128i": [16], "__m128d": [16], "__m256": [32], "__m256i": [32], "__m256d": [32],
}
# Vectors of 256 bits are passed in registers only by code that has them.
FLAGS = [] if ARM else ["-Ctarget-cpu=x86-64-v3"]
VECTORS = """use std::arch::aarch64::*;
record! { V1: float32x2_t; V2: int8x8_t, int8x8_t; V4: uint32x2_t, uint32x2_t, uint32x2_t, uint32x2_t;
  Q1: float32x4_t; Q2: int8x16_t, int8x16_t; Q3: uint32x4_t, uint32x4_t, uint32x4_t; Q4: float64x2_t, float64x2_t, float64x2_t, float64x2_t; }
""" if ARM else """use std::arch::x86_64::*;
record! { X1: __m128; X2: __m128i, __m128i; Y1: __m256; Y2: __m256d, __m256d; XF: __m128, f32, f32, f32, f32; }
"""
PRELUDE = """
#![feature(simd_ffi, f16, f16b, f128)]
#![allow(improper_ctypes, improper_ctypes_definitions, dead_code, unused)]
use std::num::f16b;
macro_rules! record { ($($n:ident: $($t:ty),*;)*) => { $(#[repr(C)] #[derive(Clone, Copy)] pub struct $n($(pub $t),*);)* } }
record! { F1: f32; F2: f32, f32; F3: f32, f32, f32; F4: f32, f32, f32, f32;
  D1: f64; D2: f64, f64; D3: f64, f64, f64; D4: f64, f64, f64, f64;
  B3: u8, u8, u8; B5: u8, u8, u8, u8, u8; W2: u64, u64; W3: u64, u64, u64; Mix: f32, i32, f64; Long: i128;
  IF: i32, f32; FI: f64, u64; FFI: f32, f32, i32; UD: u64, f64; B16: [u8; 16]; B17: [u8; 17];
  H1: f16; H3: f16, f16, f16; G2: f16b, f16b; G4: f16b, f16b, f16b, f16b; HG: f16, f16b; T1: f128; T2: f128, f128; HI: f16, i16, f32; }
pub fn mix(h: u64, x: u64) -> u64 { (h ^ x).wrapping_mul(0x9E3779B97F4A7C15).rotate_left(29) }
pub fn hash<T: Copy>(h: u64, x: T) -> u64 {
    let p = &x as *const T as *const u8;
    (0..size_of::<T>()).fold(h, |h, k| mix(h, unsafe { p.add(k).read() } as u64))
}
pub fn make<T: Copy>(seed: u64) -> T {
    let mut x = std::mem::MaybeUninit::<T>::zeroed();
    let p = x.as_mut_ptr() as *mut u8;
    let mut h = mix(seed, 77);
    for k in 0..size_of::<T>() { h = mix(h, k as u64); unsafe { p.add(k).write(h as u8) } }
    unsafe { x.assume_init() }
}
""" + VECTORS


def value(t, seed):
    return f"({seed} % 2 == 1)" if t == "bool" else f"make::<{t}>({seed})"


def sources(count, seed):
    """Functions, and calls of the other side's, for one side: `us` its prefix."""
    pick = random.Random(seed)
    names = list(TYPES)
    shapes = []
    for k in range(count):
        one = pick.choice(names)
        kinds = names if k % 3 else [one, pick.choice(names)]
        shapes.append(([pick.choice(kinds) for _ in range(pick.choice((1, 2, 3, 5, 9, 14)))], pick.choice(names)))
    for t in names:
        shapes.append(([t], t))

    def side(us, them):
        text = [PRELUDE]
        calls = []
        for k, (args, result) in enumerate(shapes):
            listed = ", ".join(f"a{i}: {t}" for i, t in enumerate(args))
            text.append(f'unsafe extern "C" {{ fn {them}_{k}({listed}) -> {result}; }}')
            text.append(f'#[unsafe(no_mangle)] #[inline(never)] pub extern "C" fn {us}_{k}({listed}) -> {result} {{')
            text.append("    let mut h = 1;")
            text += [f"    h = hash(h, a{i});" for i in range(len(args))]
            text.append(f"    {value(result, 'h')}\n}}")
            given = ", ".join(value(t, f"{1000 * k + i}u64") for i, t in enumerate(args))
            calls.append(f'    println!("{{:016x}} {k} {" ".join(args)} -> {result}", hash(0, unsafe {{ {them}_{k}({given}) }}));')
        text.append(f"#[inline(never)] pub fn {us}_calls() {{\n" + "\n".join(calls) + "\n}")
        return "\n".join(text)

    return side


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--count", type=int, default=400)
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument("--levels", default="0,1,2,3,s,z")
    parser.add_argument("--keep", type=pathlib.Path)
    opts = parser.parse_args()
    out = pathlib.Path(os.environ.get("SG_OUT", HERE.parents[1] / "out"))
    backend = [f"-Zcodegen-backend={host.plugin(out)}"]
    env = host.settings(dict(os.environ, SG_ONLY="1"))
    failed = False
    with tempfile.TemporaryDirectory(prefix="stogir-abi-") as temporary:
        folder = opts.keep or pathlib.Path(temporary)
        folder.mkdir(parents=True, exist_ok=True)
        side = sources(opts.count, opts.seed)
        (folder / "left.rs").write_text(side("left", "right"))
        (folder / "right.rs").write_text(side("right", "left"))
        (folder / "main.rs").write_text("extern crate left; extern crate right;\nfn main() { left::left_calls(); right::right_calls(); }\n")

        def build(name, level, ours):
            """The program, with the sides named in `ours` compiled by Stogir."""
            place = folder / name
            place.mkdir(exist_ok=True)
            for unit in ("left", "right", "main"):
                subprocess.run(
                    ["rustc", f"+{TOOLCHAIN}", "--edition=2024", "-Awarnings", f"-Copt-level={level}", *FLAGS, "-Cembed-bitcode=no",
                     *(backend if unit in ours else []), *([] if unit == "main" else ["--crate-type=rlib", f"--crate-name={unit}"]),
                     "-L", place, folder / f"{unit}.rs", "-o", place / (unit if unit == "main" else f"lib{unit}.rlib")],
                    env=env, check=True)
            ran = subprocess.run([place / "main"], capture_output=True, text=True)
            return ran.returncode, ran.stdout.splitlines()

        expected = build("stock", 1, ())
        if expected[0] or not expected[1]:
            sys.exit(f"the stock program does not run: {expected[0]}")
        for level in opts.levels.split(","):
            for ours in (("left",), ("left", "right")):
                got = build(f"stogir-{level}-{len(ours)}", level, ours)
                wrong = [a for a, b in zip(expected[1], got[1]) if a != b]
                print(f"-O{level}, {' and '.join(ours)} by Stogir: {len(expected[1]) - len(wrong) - max(0, len(expected[1]) - len(got[1]))}"
                      f" of {len(expected[1])} calls the same" + (f", exit {got[0]}" if got[0] else ""), flush=True)
                for line in wrong[:8]:
                    print("  ", line)
                failed |= got != expected
    sys.exit("C calls differ" if failed else 0)


if __name__ == "__main__":
    main()
