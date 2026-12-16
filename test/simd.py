#!/usr/bin/env python3
"""Call every NEON function in std::arch, by each constant it may be given at
the ends and in the middle of what it takes, and the operations of std::simd on
every type in several sizes, on random and special operands, compiled by stock
rustc and by Stogir, and compare what they make.
"""
import argparse
import os
from pathlib import Path
import re
import subprocess
import tempfile

root = Path(__file__).resolve().parent.parent
TOOLCHAIN = "+nightly-2026-08-20"
MISSING = {"sm4", "faminmax", "lut", "fp8", "rcpc3"}  # what this machine has not

PRELUDE = """
use std::arch::aarch64::*;
pub struct Random(pub u64, pub bool);
impl Random {
    fn next(&mut self) -> u64 {
        self.0 ^= self.0 << 13;
        self.0 ^= self.0 >> 7;
        self.0 ^= self.0 << 17;
        self.0
    }
    fn lane(&mut self, bits: u32, real: bool) -> u64 {
        let x = self.next();
        let mask = u64::MAX >> (64 - bits);
        let how = self.next() >> 32;
        let top = 1u64 << (bits - 1);
        if real {
            let small = (x % 2001) as f64 / 8.0 - 125.0;
            let of = |v: f64| match bits { 16 => (v as f16).to_bits() as u64, 32 => (v as f32).to_bits() as u64, _ => v.to_bits() };
            return match how % 8 {
                0 => x & mask,
                1 => [of(0.0), of(-0.0), of(f64::INFINITY), of(f64::NEG_INFINITY), of(f64::NAN), of(0.5), of(-1.5), of(1e30)][x as usize % 8],
                2 => of(small * 4e9),
                _ => of(small),
            };
        }
        match how % 8 {
            0 => [0, mask, top, top - 1, 1, top + 1, 2, mask - 1][x as usize % 8],
            1 | 2 => x % 20,
            3 => (x % 20).wrapping_neg() & mask,
            _ => x & mask,
        }
    }
    #[inline(never)]
    pub fn get<T: Copy>(&mut self, bits: u32, real: bool) -> T {
        let mut to = std::mem::MaybeUninit::<T>::zeroed();
        let at = to.as_mut_ptr().cast::<u8>();
        for k in 0..size_of::<T>() / (bits as usize / 8) {
            let x = self.lane(bits, real).to_le_bytes();
            unsafe { std::ptr::copy_nonoverlapping(x.as_ptr(), at.add(k * bits as usize / 8), bits as usize / 8) };
        }
        let x = unsafe { to.assume_init() };
        self.say("in", &x, bits);
        x
    }
    fn say<T>(&self, what: &str, x: &T, bits: u32) {
        if self.1 {
            let p = (x as *const T).cast::<u8>();
            print!("  {what}");
            for k in (0..size_of::<T>()).step_by(bits as usize / 8) {
                print!(" ");
                for b in (0..bits as usize / 8).rev() { print!("{:02x}", unsafe { *p.add(k + b) }) }
            }
            println!();
        }
    }
}
pub struct Digest(pub u64);
impl Digest {
    // Which of several NaNs an operation gives is not promised.
    #[inline(never)]
    pub fn put<T>(&mut self, r: &Random, x: T, bits: u32, real: bool) {
        let p = (&x as *const T).cast::<u8>();
        let b = bits as usize / 8;
        for k in 0..size_of::<T>() / b {
            let mut w = [0u8; 8];
            unsafe { std::ptr::copy_nonoverlapping(p.add(k * b), w.as_mut_ptr(), b) };
            let mut w = u64::from_le_bytes(w);
            let nan = match bits { 16 => f16::from_bits(w as u16).is_nan(), 32 => f32::from_bits(w as u32).is_nan(), _ => f64::from_bits(w).is_nan() };
            if real && nan { w = 0x7ff8 }
            self.0 = (self.0 ^ w).wrapping_mul(0x9e3779b97f4a7c15).rotate_left(23);
        }
        r.say("out", &x, bits);
    }
}
#[repr(C, align(64))]
#[derive(Clone, Copy)]
pub struct Memory(pub [u8; 64]);
"""


def kind(t):
    """How wide the lanes of a type are, and whether they are real."""
    t = t.lstrip("[")
    if t == "bool":
        return 8, False
    m = re.match(r"(?:int|uint|float|poly|[iufp])(\d+)", t)
    if not m:
        raise SystemExit(f"a type of what lanes? {t}")
    return min(int(m[1]), 64), t[0] == "f"


def constants(body, name):
    """What each constant of a function may be: ends and middle."""
    if m := re.search(rf"static_assert_uimm_bits!\({name}, (\d+)\)", body):
        low, high = 0, 2 ** int(m[1]) - 1
    elif m := re.search(rf"static_assert!\({name} >= (\d+) && {name} <= (\d+)\)", body):
        low, high = int(m[1]), int(m[2])
    elif m := re.search(rf"static_assert!\((\d+) <= {name} && {name} <= (\d+)\)", body):
        low, high = int(m[1]), int(m[2])
    elif m := re.search(rf"static_assert!\({name} == (\d+)\)", body):
        low = high = int(m[1])
    elif m := re.search(rf"static_assert!\({name} == (\d+) \|\| {name} == (\d+)\)", body):
        return [int(m[1]), int(m[2])]
    else:
        return None
    return sorted({low, low + (high - low + 1) // 3, high})


def functions(half):
    lib = Path(subprocess.check_output(["rustc", TOOLCHAIN, "--print", "sysroot"], text=True).strip())
    arch = lib / "lib/rustlib/src/rust/library/stdarch/crates/core_arch/src"
    features, out, skipped = set(), {}, {}
    for path in sorted([*arch.glob("aarch64/neon/*.rs"), *arch.glob("arm_shared/neon/*.rs")]):
        text = path.read_text()
        for m in re.finditer(r"((?:^#\[(?:[^\n]*\]\n|[^\n]*\n(?: [^\n]*\n)*\)\]\n))+)^pub (?:const )?(?:unsafe )?fn (v\w+)(?:<([^>]*)>)?\(([^)]*)\)(?: -> (\S+))? \{(.*?)^\}", text, re.M | re.S):
            attributes, name, generics, args, result, body = m.groups()
            if re.search(r'#\[cfg\(target_arch = "arm"\)\]|#\[cfg\(target_endian = "big"\)\]|target_feature\(enable = "neon,v7"\)\]\n#\[cfg\(target_arch = "arm"\)', attributes) or name in out:
                continue
            enabled = set(",".join(re.findall(r'target_feature\(enable = "([^"]+)"\)', attributes)).split(",")) - {"v7", "v8", "vfp4", "fp-armv8", ""}
            if enabled & MISSING:
                skipped[name] = "a feature this machine has not"
                continue
            args = [a.split(":") for a in args.replace("\n", " ").split(",") if a.strip()]
            # (The names std::arch has for a polynomial's bits are its own.)
            types = [re.sub(r"\bp(\d+)\b", r"u\1", t.strip()) for t in [*(t for _, t in args), result or ""]]
            # LLVM cannot select what these are in LLVM's IR, so stock does not build.
            if re.match(r"vcvth_n_f16_[su]\d", name):
                skipped[name] = "a feature LLVM has no instruction for"
                continue
            if not half and ("f16" in name or any("float16" in t or t == "f16" or t.endswith(" f16") for t in types)):
                continue
            choices = [[]]
            for g in (generics or "").split(","):
                if g.strip():
                    values = constants(body, re.search(r"const (\w+):", g)[1])
                    if values is None and (n := re.search(r"x(\d+)_t$", types[-2])):
                        # It hands the lane it was given to another, of its last operand's.
                        values = sorted({0, int(n[1]) - 1})
                    if name.startswith("vcvts_n"):
                        values = [v for v in values if v <= 32]
                    # (std::arch lets some lanes past the end through.)
                    vectors = [int(n[1]) for t in types[:-1] if (n := re.match(r"[a-z]+\d+x(\d+)(?:x\d)?_t$", t))]
                    if "lane" in name and values and vectors:
                        last = vectors[0] if "LANE1" in g else vectors[-1]
                        values = sorted({min(v, last - 1) for v in values})
                    if values is None:
                        skipped[name] = f"what constants? {g}"
                        choices = []
                        break
                    choices = [[*c, v] for c in choices for v in values]
            features |= set(re.findall(r'unstable\(\s*feature = "([^"]+)"', attributes)) - {"stdarch_arm_neon_intrinsics"}
            out[name] = (enabled, types[:-1], types[-1], choices)
    return features, out, skipped


def portable(half):
    """A function for each operation of std::simd on each type and size."""
    source, out = ["use std::simd::{prelude::*, *, num::*, cmp::*};"], {}
    reals = ["f32", "f64"] + (["f16"] if half else [])
    integers = [f"{s}{w}" for w in (8, 16, 32, 64) for s in "iu"]
    shuffle = 12345

    def add(name, args, result, body, t, n):
        full = f"{name}_{t}x{n}"
        taken = [f"p{k}: {a}" for k, a in enumerate(args)]
        given = "".join(f"let {v} = Simd::<{t}, {n}>::from_array(p{k}); " for k, v in enumerate("abc"[: len(args)]) if args[k] == f"[{t}; {n}]")
        source.append(f"#[inline(always)] fn {full}({', '.join(taken)}) -> {result} {{ {given}{body} }}")
        out[full] = (set(), args, result, [[]])

    for t in [*integers, *reals]:
        w = int(t[1:])
        real = t in reals
        i = f"i{w}"
        for n in (1, 2, 3, 4, 7, 8, 16, 32, 64):
            if w * n > 1024:
                continue
            V, I = f"[{t}; {n}]", f"[{i}; {n}]"
            for op, sign in (("add", "+"), ("sub", "-"), ("mul", "*")):
                add(op, [V, V], V, f"(a {sign} b).to_array()", t, n)
            for op in ("simd_eq", "simd_ne", "simd_lt", "simd_le", "simd_gt", "simd_ge"):
                add(op, [V, V], I, f"a.{op}(b).to_simd().to_array()", t, n)
            add("select", [V, V, V], V, "a.simd_lt(b).select(c, a).to_array()", t, n)
            add("masks", [V, V, V], V, "((a.simd_lt(b) & b.simd_lt(c)) | !(a.simd_eq(c) ^ b.simd_ne(c))).select(c, a).to_array()", t, n)
            add("either", ["bool", V, V], V, "if p0 { p1 } else { p2 }", t, n)
            add("any", [V, V], "bool", "a.simd_lt(b).any()", t, n)
            add("all", [V, V], "bool", "a.simd_le(b).all()", t, n)
            add("bitmask", [V, V], "u64", "a.simd_lt(b).to_bitmask()", t, n)
            add("splat", [V], V, f"Simd::<{t}, {n}>::splat(p0[0]).to_array()", t, n)
            add("index", [V, "u8"], t, f"a[p1 as usize % {n}]", t, n)
            add("insert", [V, "u8"], V, f"let mut a = a; a[p1 as usize % {n}] = p0[0]; a.to_array()", t, n)
            add("reverse", [V], V, "a.reverse().to_array()", t, n)
            add("rotate", [V], V, f"a.rotate_elements_left::<{n // 2 + 1}>().to_array()", t, n)
            add("interleave", [V, V], f"[{t}; {2 * n}]", f"let (x, y) = a.interleave(b); let mut r = [p0[0]; {2 * n}]; r[..{n}].copy_from_slice(x.as_array()); r[{n}..].copy_from_slice(y.as_array()); r", t, n)
            add("deinterleave", [V, V], f"[{t}; {2 * n}]", f"let (x, y) = a.deinterleave(b); let mut r = [p0[0]; {2 * n}]; r[..{n}].copy_from_slice(x.as_array()); r[{n}..].copy_from_slice(y.as_array()); r", t, n)
            for k in range(3):
                order = []
                for _ in range(n):
                    shuffle = shuffle * 1103515245 + 12345 & 0x7FFFFFFF
                    order.append((shuffle >> 8) % (2 * n if k else n))
                given = "a, b" if k else "a"
                add(f"swizzle{k}", [V, V], V, f"let r: Simd<{t}, {n}> = simd_swizzle!({given}, {order}); r.to_array()", t, n)
            add("wide_to_narrow", [V], f"[{t}; {max(1, n // 2)}]", f"a.resize::<{max(1, n // 2)}>(p0[0]).to_array()", t, n)
            add("narrow_to_wide", [V], f"[{t}; {min(64, n + 3)}]", f"a.resize::<{min(64, n + 3)}>(p0[0]).to_array()", t, n)
            add("gather", [V, f"[u8; {n}]"], V, f"let at = Simd::<u8, {n}>::from_array(p1).cast::<usize>() % Simd::splat({n + 2}); Simd::gather_or(&p0, at, Simd::splat(p0[0])).to_array()", t, n)
            add("scatter", [V, V, f"[u8; {n}]"], V, f"let mut p0 = p0; let at = Simd::<u8, {n}>::from_array(p2).cast::<usize>() % Simd::splat({n + 2}); b.scatter(&mut p0, at); p0", t, n)
            add("load_select", [V, V], V, f"Simd::<{t}, {n}>::load_or(&p0[..{n // 2 + 1}], b).to_array()", t, n)
            add("store_select", [V, V], V, "let mut p1 = p1; a.store_select(&mut p1, a.simd_lt(b)); p1", t, n)
            for u in [*integers, *reals]:
                if int(u[1:]) * n <= 1024:
                    add(f"to_{u}", [V], f"[{u}; {n}]", f"a.cast::<{u}>().to_array()", t, n)
            if real:
                add("div", [V, V], V, "(a / b).to_array()", t, n)
                add("rem", [V, V], V, "(a % b).to_array()", t, n)
                add("neg", [V], V, "(-a).to_array()", t, n)
                for op in ("abs", "recip", "signum", "to_degrees"):
                    add(op, [V], V, f"a.{op}().to_array()", t, n)
                add("to_bits", [V], f"[u{w}; {n}]", "a.to_bits().to_array()", t, n)
                for op in ("is_nan", "is_sign_negative", "is_normal", "is_subnormal", "is_finite"):
                    add(op, [V], I, f"a.{op}().to_simd().to_array()", t, n)
                add("simd_min", [V, V], V, "a.simd_min(b).to_array()", t, n)
                add("simd_max", [V, V], V, "a.simd_max(b).to_array()", t, n)
                add("copysign", [V, V], V, "a.copysign(b).to_array()", t, n)
                for op in ("reduce_sum", "reduce_product", "reduce_min", "reduce_max"):
                    add(op, [V], t, f"a.{op}()", t, n)
                if t != "f16":
                    for op in ("sqrt", "floor", "ceil", "trunc", "round"):
                        add(op, [V], V, f"std::simd::StdFloat::{op}(a).to_array()", t, n)
                    add("mul_add", [V, V, V], V, "std::simd::StdFloat::mul_add(a, b, c).to_array()", t, n)
                continue
            for op, sign in (("and", "&"), ("or", "|"), ("xor", "^"), ("shl", "<<"), ("shr", ">>")):
                by = f"(b & Simd::splat({w - 1}))" if sign in ("<<", ">>") else "b"
                add(op, [V, V], V, f"(a {sign} {by}).to_array()", t, n)
            for by in sorted({1, w // 2, w - 1}):
                add(f"shl{by}", [V], V, f"(a << Simd::splat({by})).to_array()", t, n)
                add(f"shr{by}", [V], V, f"(a >> Simd::splat({by})).to_array()", t, n)
                add(f"rol{by}", [V], V, f"((a.cast::<u{w}>() << Simd::splat({by})) | (a.cast::<u{w}>() >> Simd::splat({w - by}))).cast::<{t}>().to_array()", t, n)
            add("div", [V, V], V, "(a / ((b & Simd::splat(7)) + Simd::splat(1))).to_array()", t, n)
            add("rem", [V, V], V, "(a % ((b & Simd::splat(7)) + Simd::splat(1))).to_array()", t, n)
            add("not", [V], V, "(!a).to_array()", t, n)
            for op in ("simd_min", "simd_max", "saturating_add", "saturating_sub"):
                add(op, [V, V], V, f"a.{op}(b).to_array()", t, n)
            for op in ("reduce_sum", "reduce_product", "reduce_min", "reduce_max", "reduce_and", "reduce_or", "reduce_xor"):
                add(op, [V], t, f"a.{op}()", t, n)
            for op in ("swap_bytes", "reverse_bits"):
                add(op, [V], V, f"a.{op}().to_array()", t, n)
            for op in ("leading_zeros", "trailing_zeros", "count_ones"):
                add(op, [V], f"[u{w}; {n}]", f"a.{op}().cast::<u{w}>().to_array()", t, n)
            if t[0] == "i":
                add("neg", [V], V, "(-a).to_array()", t, n)
                for op in ("abs", "saturating_abs", "saturating_neg", "signum"):
                    add(op, [V], V, f"a.{op}().to_array()", t, n)
                add("is_negative", [V], I, "a.is_negative().to_simd().to_array()", t, n)
    return "\n".join(source), out


def program(features, found, portable_source):
    lines = [f"#![feature(f16, portable_simd, {', '.join(sorted(features))})]", "#![allow(internal_features, unused)]", PRELUDE, portable_source]
    cases = []
    for name, (enabled, args, result, choices) in sorted(found.items()):
        for choice in choices:
            given = f"::<{', '.join(map(str, choice))}>" if choice else ""
            lines.append(f'#[target_feature(enable = "{",".join(sorted(enabled | {"neon"}))}")]\n#[inline(never)]\nunsafe fn c{len(cases)}(r: &mut Random, d: &mut Digest) {{')
            values, after = [], []
            for k, t in enumerate(args):
                if t.startswith("*"):
                    bits, real = kind(t.split()[-1])
                    lines.append(f"    let mut a{k}: Memory = r.get({bits}, {str(real).lower()});")
                    values.append(f"a{k}.0.as_mut_ptr().cast()")
                    after.append(f"    d.put(r, a{k}, {bits}, false);")
                else:
                    bits, real = kind(t)
                    lines.append(f"    let a{k}: {t} = r.get({bits}, {str(real).lower()});")
                    values.append(f"a{k}")
            call = f"{name}{given}({', '.join(values)})"
            if result:
                bits, real = kind(result)
                lines += [f"    let x = {call};", f"    d.put(r, x, {bits}, {str(real).lower()});"]
            else:
                lines.append(f"    {call};")
            lines += [*after, "}"]
            cases.append(name + given)
    lines.append(f"static CASES: [(&str, unsafe fn(&mut Random, &mut Digest)); {len(cases)}] = [")
    lines += [f'    ("{c}", c{k}),' for k, c in enumerate(cases)]
    lines.append("""];
fn main() {
    let only = std::env::args().nth(1);
    for (name, f) in CASES {
        if only.as_ref().is_some_and(|o| o != name) { continue }
        let mut r = Random(0x2545f4914f6cdd1d, only.is_some());
        let mut d = Digest(1);
        for _ in 0..60 { unsafe { f(&mut r, &mut d) } }
        println!("{name} {:016x}", d.0);
    }
}""")
    return "\n".join(lines), cases


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--levels", default="0,1,2,3,s,z")
    parser.add_argument("--only", help="a regular expression for the functions wanted")
    parser.add_argument("--keep", help="a folder to leave the programs in")
    parser.add_argument("--arch", action="store_true", help="only std::arch")
    parser.add_argument("--portable", action="store_true", help="only std::simd")
    parser.add_argument("--no-half", action="store_true", help="leave out those of 16-bit floats")
    opts = parser.parse_args()
    features, found, skipped = functions(not opts.no_half)
    source, ours = portable(not opts.no_half)
    found = {} if opts.portable else found
    found.update(ours if not opts.arch else {})
    if opts.only:
        found = {n: f for n, f in found.items() if re.search(opts.only, n)}
    text, cases = program(features, found, source)
    backend = Path(os.environ.get("SG_OUT", root.parent / "out/rustc")).resolve() / "night/libstogir.dylib"
    sdk = subprocess.check_output([root / "tools/sdk.sh"], text=True).strip()
    print(f"{len(found)} functions, {len(cases)} cases; {len(skipped)} left out", flush=True)
    for name, why in skipped.items():
        if not why.startswith("a feature"):
            raise SystemExit(f"{name}: {why}")
    with tempfile.TemporaryDirectory(prefix="stogir-simd-") as tmp:
        folder = Path(opts.keep or tmp)
        folder.mkdir(exist_ok=True)
        source = folder / "simd.rs"
        if opts.no_half:
            text = text.replace("16 => (v as f16).to_bits() as u64, ", "").replace("16 => f16::from_bits(w as u16).is_nan(), ", "")
        source.write_text(text)

        def outcome(name, level, *flags, **env):
            path = folder / name
            # The code generation units are declined or not each by itself.
            p = subprocess.run(["rustc", TOOLCHAIN, "-Awarnings", "-Ctarget-cpu=native", f"-Copt-level={level}", "-Ccodegen-units=16", *flags, source, "-o", path],
                               env=dict(os.environ, SDKROOT=sdk, **env), capture_output=True, text=True, check=False)
            if p.returncode:
                raise SystemExit(f"{name} does not build\n{p.stderr[:6000]}")
            p = subprocess.run([path], capture_output=True, text=True, check=False)
            lines = dict(line.rsplit(" ", 1) for line in p.stdout.splitlines())
            if p.returncode or len(lines) != len(cases):
                raise SystemExit(f"{name} stops after {len(lines)} of {len(cases)}: {p.returncode} {cases[len(lines)] if len(lines) < len(cases) else ''}\n{p.stderr[:1000]}")
            return lines

        stock = outcome("stock", 3)
        bad = False
        for level in opts.levels.split(","):
            got = outcome(f"stogir-{level}", level, f"-Zcodegen-backend={backend}", SG_ONLY="1")
            wrong = [c for c in cases if got[c] != stock[c]]
            bad |= bool(wrong)
            print(f"-O{level}: {len(cases) - len(wrong)} of {len(cases)} the same", *[f"  {c}" for c in wrong[:60]], sep="\n" if wrong else "", flush=True)
        if bad:
            raise SystemExit("vectors differ")


main()
