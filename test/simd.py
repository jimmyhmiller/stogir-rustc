#!/usr/bin/env python3
"""Call every vector function of the machine in std::arch, by each constant it may be given at
the ends and in the middle of what it takes, and the operations of std::simd on
every type in several sizes, on random and special operands, compiled by stock
rustc and by Stogir, and compare what they make.
"""
import argparse
import itertools
import os
from pathlib import Path

import host
import re
import subprocess
import tempfile

root = Path(__file__).resolve().parent.parent
TOOLCHAIN = host.CHANNEL

# For this machine. Not for its scalable vectors, which nothing here is of: LLVM 23.1 stops
# on std::simd for a machine that has them ("Do not know how to scalarize this operator's operand").
NATIVE = ["-Ctarget-cpu=native", *([] if host.X64 else ["-Ctarget-feature=-sve"])]


def machine_features():
    """What this machine has, as rustc finds it."""
    cfg = subprocess.check_output(["rustc", TOOLCHAIN, *NATIVE, "--print", "cfg"], text=True)
    return set(re.findall(r'target_feature="([^"]+)"', cfg))


PRELUDE = """
use std::arch::ARCH::*;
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
            let of = |v: f64| match bits {
                HALF_INPUT
                32 => (v as f32).to_bits() as u64,
                _ => v.to_bits(),
            };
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
    #[inline(never)]
    pub fn place<T: Copy>(&mut self, bits: u32) -> T {
        let mut to = std::mem::MaybeUninit::<T>::zeroed();
        for k in 0..size_of::<T>() / (bits as usize / 8) {
            unsafe { *to.as_mut_ptr().cast::<u8>().add(k * bits as usize / 8) = (self.next() >> 40) as u8 % 8 }
        }
        unsafe { to.assume_init() }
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
            let nan = match bits {
                16 => (w & 0x7fff) > 0x7c00,
                32 => f32::from_bits(w as u32).is_nan(),
                _ => f64::from_bits(w).is_nan(),
            };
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
    t = t.lstrip("[&").removeprefix("mut ")
    if m := re.match(r"(__m\d+)(i|d|h|bh)?$", t):
        return {"i": (32, False), "d": (64, True), "h": (16, True), "bh": (16, False), None: (32, True)}[m[2]]
    if t in ("_MM_CMPINT_ENUM", "_MM_MANTISSA_NORM_ENUM", "_MM_MANTISSA_SIGN_ENUM", "_MM_PERM_ENUM"):
        return 32, False
    if t.endswith("f16b") or t == "bf16" or t.startswith("bfloat16"):
        return 16, False
    if m := re.match(r"__mmask(\d+)", t):
        return int(m[1]), False
    if t in ("bool", "c_void"):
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


def x86_constants(body, name):
    """The same for x86, whose functions say it in ways of their own."""
    if m := re.search(rf"static_assert_uimm_bits!\({name}, (\d+)\)", body):
        top = 2 ** int(m[1]) - 1
        return sorted({0, 1, top // 3, 2 * top // 3, top})
    # (Some take one and do not say that it has to be.)
    if re.search(rf"static_assert_(?:extended_)?rounding!\({name}\)", body) or name == "ROUNDING" and "static_assert" not in body:
        return [4, 8, 9, 10, 11]
    if re.search(rf"static_assert_sae!\({name}\)", body):
        return [4, 8]
    if re.search(rf"static_assert_mantissas_sae!\({name}\)", body):
        return [4, 8, 12]
    if re.search(rf"static_assert_round_mode!\({name}\)", body):
        return [0, 1, 2, 3, 4]
    if name == "SCALE":
        return [1, 2, 4, 8]
    return None


# What gives another answer each time, changes the machine's state, ends the program
# or leaves part of its result to chance.
X86_NOT = re.compile("|".join("""
_mm_pause eflags _mm_[sg]etcsr _MM_ _rdrand _rdseed rdtsc cpuid xgetbv xsetbv _f?x?save _xrstor _fxrstor _xbegin _xend _xabort _xtest flags_u undefined
_tile _bittest maskmoveu loadiwkey _aes.*kl encodekey cmpxchg16b ud2 _mm_malloc _mm_free
_cast\\w+(128|256)_\\w+(256|512)
""".split()))


# The features of the machine that are to be asked for by name.
UNSTABLE = {"clflushopt"}


def declarations(text, signature):
    # stdarch puts comments both after an attribute and between attributes.
    # Starting a new group there can lose the CPU requirements while still
    # finding the function. Keep the whole group and ignore commented tags.
    attribute = r"^#\[[^\n]*(?:\n(?: [^\n]*\n)*\))?\]"
    end = r"[ \t]*(?://[^\n]*)?\n"
    attributes = rf"((?:{attribute}{end}(?:^{end})*)+)"
    for m in re.finditer(attributes + signature, text, re.M | re.S):
        attrs = re.sub(r"(?m)(?:^|(?<=\]))[ \t]*//.*", "", m[1])
        yield attrs, *m.groups()[1:]


def x86_items(text):
    signature = r"^pub (?:const )?(?:unsafe )?fn (_\w+)(?:<([^>]*)>)?\(([^)]*)\)(?: -> ([^{]+?))? \{(.*?)^\}"
    for attrs, name, generics, args, result, body in declarations(text, signature):
        enabled = {f.strip() for group in re.findall(r'target_feature\(\s*enable\s*=\s*"([^"]+)"', attrs)
                   for f in group.split(",")}
        yield enabled, attrs, name, generics, args, result, body


def x86_immediates(items):
    """Follow const arguments passed unchanged to a checked stdarch intrinsic."""
    functions = {name: (re.findall(r"const (\w+):", generic or ""), body)
                 for _, _, name, generic, _, _, body in items}

    def values(function, parameter, seen=()):
        if function in seen:
            return None
        body = functions[function][1]
        direct = x86_constants(body, parameter)
        if direct is not None:
            return direct
        # Unmasked operations may delegate the checks to their masked forms.
        # Match each actual argument to its formal position, even after renaming.
        for callee, given in re.findall(r"\b(_\w+)::<([^<>]+)>\s*\(", body):
            if callee not in functions:
                continue
            for formal, actual in zip(functions[callee][0], given.split(",")):
                if actual.strip() == parameter:
                    inherited = values(callee, formal, (*seen, function))
                    if inherited is not None:
                        return inherited
        return None

    return values


def check_x86_features():
    # Catch lost requirements even on a runner with all these extensions.
    text = """#[target_feature(enable = "avx512bw,avx512vl")]
#[cfg_attr(test, assert_instr(vmovdqu16))] // instruction alias
#[inline]
pub const fn _first() {
}
#[target_feature(enable = "vpclmulqdq,avx512f")]
// #[target_feature(enable = "unused")]
#[inline]
pub fn _second() {
}
#[target_feature(enable = "avx512fp16")]
pub fn _compare<const MODE: i32, const PRED: i32>() {
    _masked::<PRED, MODE>()
}
#[target_feature(enable = "avx512fp16")]
pub fn _masked<const IMM5: i32, const SAE: i32>() {
    static_assert_uimm_bits!(IMM5, 5);
    static_assert_sae!(SAE);
}
"""
    items = list(x86_items(text))
    observed = {name: enabled for enabled, _, name, *_ in items}
    if observed != {"_first": {"avx512bw", "avx512vl"}, "_second": {"vpclmulqdq", "avx512f"},
                    "_compare": {"avx512fp16"}, "_masked": {"avx512fp16"}}:
        raise SystemExit(f"incorrect stdarch feature discovery: {observed}")
    values = x86_immediates(items)
    if values("_compare", "MODE") != [4, 8] or values("_compare", "PRED") != [0, 1, 10, 20, 31]:
        raise SystemExit("incorrect stdarch forwarded constant constraints")


def x86_files(wanted):
    lib = Path(subprocess.check_output(["rustc", TOOLCHAIN, "--print", "sysroot"], text=True).strip())
    arch = lib / "lib/rustlib/src/rust/library/stdarch/crates/core_arch/src"
    return [f"{p.parent.name}/{p.stem}" for p in sorted([*arch.glob("x86/*.rs"), *arch.glob("x86_64/*.rs")]) if p.stem not in ("test", "macros") and re.search(wanted, f"{p.parent.name}/{p.stem}")]


def x86_functions(wanted):
    """Every function of std::arch for x86-64 that the machine has."""
    lib = Path(subprocess.check_output(["rustc", TOOLCHAIN, "--print", "sysroot"], text=True).strip())
    arch = lib / "lib/rustlib/src/rust/library/stdarch/crates/core_arch/src"
    has = machine_features()
    features, out, skipped = set(), {}, {}
    for path in [arch / f"{wanted}.rs"]:
        items = list(x86_items(path.read_text()))
        immediates = x86_immediates(items)
        for enabled, attributes, name, generics, args, result, body in items:
            if X86_NOT.search(name):
                skipped[name] = "a feature of memory, time or state"
                continue
            if not enabled <= has:
                skipped[name] = f"a feature this machine has not: {' '.join(enabled - has)}"
                continue
            args = [a.split(":") for a in args.replace("\n", " ").split(",") if a.strip()]
            choices, generic = [], [g for g in (generics or "").split(",") if g.strip()]
            for g in generic:
                g = re.search(r"const (\w+):", g)[1]
                values = immediates(name, g)
                if values is None:
                    # (One that hands it on says nothing of it.)
                    values = [0, 1, 3] if "NORM" not in g else [0, 1, 2, 3]
                choices.append(values)
            types = [re.sub(r"\s+", " ", t.strip()) for t in [*(t for _, t in args), result or ""]]
            features |= set(re.findall(r'unstable\(\s*feature = "([^"]+)"', attributes)) | {f"{x}_target_feature" for x in enabled & UNSTABLE}
            choices = list(itertools.product(*choices))
            # What several of them have to be together.
            named = [re.search(r"const (\w+):", g)[1] for g in generic]
            for together in re.findall(r"static_assert!\((.+?)\);", body, re.S):
                if sum(n in re.findall(r"\w+", together) for n in named) > 1:
                    rule = together.replace("&&", " and ").replace("||", " or ")
                    choices = [c for c in choices if eval(rule, {}, dict(zip(named, c)))]
            # Enough of them, where there are several: each value somewhere.
            if len(choices) > 12:
                choices = choices[:: len(choices) // 12]
            out[name] = (enabled, types[:-1], types[-1], [list(c) for c in choices])
    return features, out, skipped


def functions(half):
    lib = Path(subprocess.check_output(["rustc", TOOLCHAIN, "--print", "sysroot"], text=True).strip())
    arch = lib / "lib/rustlib/src/rust/library/stdarch/crates/core_arch/src"
    has = machine_features()
    features, out, skipped = set(), {}, {}
    for path in sorted([*arch.glob("aarch64/neon/*.rs"), *arch.glob("arm_shared/neon/*.rs")]):
        text = path.read_text()
        signature = r"^pub (?:const )?(?:unsafe )?fn (v\w+)(?:<([^>]*)>)?\(([^)]*)\)(?: -> (\S+))? \{(.*?)^\}"
        for attributes, name, generics, args, result, body in declarations(text, signature):
            if re.search(r'#\[cfg\(target_arch = "arm"\)\]|#\[cfg\(target_endian = "big"\)\]|target_feature\(enable = "neon,v7"\)\]\n#\[cfg\(target_arch = "arm"\)', attributes) or name in out:
                continue
            enabled = set(",".join(re.findall(r'target_feature\(enable = "([^"]+)"\)', attributes)).split(",")) - {"v7", "v8", "vfp4", "fp-armv8", ""}
            if not enabled <= has:
                skipped[name] = f"a feature this machine has not: {' '.join(sorted(enabled - has))}"
                continue
            args = [a.split(":") for a in args.replace("\n", " ").split(",") if a.strip()]
            # (The names std::arch has for a polynomial's bits are its own.)
            # And the one for a brain float.
            types = [re.sub(r"\bp(\d+)\b", r"u\1", t.strip()).replace("bfloat16_t", "core::num::f16b") for t in [*(t for _, t in args), result or ""]]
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
                # Of zeros of either sign either may be it: LLVM's choice for these is by how it widens them.
                zero = " + Simd::splat(0.0)" if t == "f16" else ""
                add("simd_min", [V, V], V, f"(a.simd_min(b){zero}).to_array()", t, n)
                add("simd_max", [V, V], V, f"(a.simd_max(b){zero}).to_array()", t, n)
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


def index_of(name, args):
    """Which operand of a gather or a scatter says where."""
    if "scatter" in name:
        return 2 if "mask" in name else 1
    return next(k for k, t in enumerate(args) if k >= (2 if "mask" in name and "512" in name or "mmask" in name else 1 if "mask" in name else 0) and t.startswith("__m") and t.endswith("i"))


# LLVM marks VFMADDCPH and VFMULCPH as commutable. Each of the two
# FMAs rounds separately, so swapping the factors can change the imaginary
# half. Conjugating variants are ordered. See X86InstrAVX512.td and the
# VFMADDCPH and VFMULCPH operations in the Intel instruction reference.
COMPLEX_HALF = re.compile(r"_mm(?:256|512)?(?:_(mask3|maskz|mask))?_(fmadd|fmul|mul)(?:_round)?_([ps]ch)")


def complex_reference(name, choice, result, values, reverse):
    """One scalar instruction per active complex number, with the operand order fixed."""
    mode, op, shape = COMPLEX_HALF.fullmatch(name).groups()
    args = list(values)
    mask = "-1i32"
    if mode == "maskz":
        mask = args.pop(0)
    elif mode == "mask3":
        mask = args.pop()
    elif mode == "mask":
        mask = args.pop(1)
    add = op == "fmadd"
    merge = args.pop(0) if mode == "mask" and not add else args[0]
    a, b = args[:2]
    count = int(result[3:-1]) // 32
    width = 1 if shape == "sch" else count
    lanes = f"[f32; {count}]"
    # Rust's mask3 scalar form copies the upper pairs from the accumulator.
    upper = args[2] if mode == "mask3" else a
    fallback = "0.0" if mode == "maskz" else "upper[i]"
    setup = [f"let {var}: {lanes} = std::mem::transmute({v});"
             for var, v in (("left", a), ("right", b), ("upper", upper))]
    if mode == "mask" and not add:
        setup.append(f"let merge: {lanes} = std::mem::transmute({merge});")
        fallback = "merge[i]"
    if add:
        setup.append(f"let acc: {lanes} = std::mem::transmute({args[2]});")
    instruction = "vfmaddcsh" if add else "vfmulcsh"
    dst = "inout(xmm_reg) acc[i] => out[i]" if add else "out(xmm_reg) out[i]"
    rounding = {4: "", 8: ", {{rn-sae}}", 9: ", {{rd-sae}}", 10: ", {{ru-sae}}", 11: ", {{rz-sae}}"}
    suffix = rounding[choice[0] if choice else 4]
    left, right = ("right", "left") if reverse else ("left", "right")
    return f"""{{
        {' '.join(setup)}
        let mut out = upper;
        for i in 0..{width} {{
            if ({mask} >> i) & 1 == 0 {{
                out[i] = {fallback};
            }} else {{
                std::arch::asm!("{instruction} {{0}}, {{1}}, {{2}}{suffix}",
                    {dst}, in(xmm_reg) {left}[i], in(xmm_reg) {right}[i],
                    options(nostack, nomem));
            }}
        }}
        std::mem::transmute::<{lanes}, {result}>(out)
    }}"""


def program(features, found, portable_source, *, complex_reverse=None):
    # x86 stdarch may include half intrinsics even with portable f16 disabled.
    # Choose the input conversion from the actual signatures in this program.
    half = any(kind(t.split()[-1] if t.startswith("*") else t) == (16, True)
               for _, args, _, _ in found.values() for t in args)
    prelude = PRELUDE.replace("HALF_INPUT", "16 => (v as f16).to_bits() as u64," if half else "")
    lines = [f"#![feature(f16, f16b, portable_simd, {', '.join(sorted(features))})]", "#![allow(internal_features, unused)]",
             prelude.replace("ARCH", "x86_64" if host.X64 else "aarch64"), portable_source]
    cases = []
    for name, (enabled, args, result, choices) in sorted(found.items()):
        for choice in choices:
            given = f"::<{', '.join(map(str, choice))}>" if choice else ""
            lines.append(f'#[target_feature(enable = "{",".join(sorted(enabled | ({"sse2"} if host.X64 else {"neon"})))}")]\n#[inline(never)]\nunsafe fn c{len(cases)}(r: &mut Random, d: &mut Digest) {{')
            values, after = [], []
            for k, t in enumerate(args):
                if t.startswith("&"):
                    bits, real = kind(t)
                    lines.append(f"    let mut a{k}: {t.removeprefix('&').removeprefix('mut ')} = r.get({bits}, {str(real).lower()});")
                    values.append(f"{'&mut ' if 'mut' in t else '&'}a{k}")
                    after.append(f"    d.put(r, a{k}, {bits}, {str(real).lower()});")
                elif (m := re.search(r"i(32|64)(?:ext\w+)?(?:lo)?(?:gather|scatter)", name)) and t.startswith("__m") and t.endswith("i") and k == index_of(name, args):
                    # A place in the memory there is.
                    lines.append(f"    let a{k}: {t} = r.place({m[1]});")
                    values.append(f"a{k}")
                elif t.startswith("*"):
                    bits, real = kind(t.split()[-1])
                    lines.append(f"    let mut a{k}: Memory = r.get({bits}, {str(real).lower()});")
                    values.append(f"a{k}.0.as_mut_ptr().cast()")
                    after.append(f"    d.put(r, a{k}, {bits}, false);")
                else:
                    bits, real = kind(t)
                    lines.append(f"    let a{k}: {t} = r.get({bits}, {str(real).lower()});")
                    values.append(f"a{k}")
            call = f"{name}{given}({', '.join(values)})"
            if complex_reverse is not None:
                call = complex_reference(name, choice, result, values, complex_reverse)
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
    // Only floating-point NaNs may lose their sign and payload.
    let digest = |lane: u16, real| {
        let mut d = Digest(1);
        d.put(&Random(0, false), lane, 16, real);
        d.0
    };
    assert_eq!(digest(0x7e00, true), digest(0xfc01, true));
    assert_ne!(digest(0x7e00, false), digest(0xfc01, false));
    assert_ne!(digest(0x7c00, true), digest(0xfc00, true));
    assert_ne!(digest(0, true), digest(0x8000, true));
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
    parser.add_argument("--no-half", action="store_true",
                        help="omit half precision from portable SIMD and Arm tests, retaining supported x86 intrinsics")
    parser.add_argument("--files", default="", help="on x86-64, a regular expression for the files of std::arch wanted")
    parser.add_argument("--stock", default="3", help="the level stock is at")
    parser.add_argument("--much", type=int, default=3000, help="how much to say of what does not build")
    opts = parser.parse_args()
    check_x86_features()
    if not host.X64:
        features, found, skipped = functions(not opts.no_half)
        source, ours = portable(not opts.no_half)
        found = {} if opts.portable else found
        found.update(ours if not opts.arch else {})
        return run(opts, "", features, found, skipped, source)
    # A file of them at a time: there are thousands.
    bad = []
    for name in [] if opts.portable else x86_files(opts.files):
        features, found, skipped = x86_functions(name)
        if found and not run(opts, name, features, found, skipped, "", False):
            bad.append(name)
    if not opts.arch:
        source, found = portable(not opts.no_half)
        if not run(opts, "std::simd", set(), found, {}, source, False):
            bad.append("std::simd")
    if bad:
        # What went wrong again, at the end: much was printed since, of files that are right.
        raise SystemExit("\n".join([*TOLD, f"vectors differ: {' '.join(bad)}"]))


TOLD = []  # what was wrong, a line or a few for each program


def tell(title, said):
    TOLD.append(f"{title}: {said}"[:700])
    print(said, flush=True)


def run(opts, title, features, found, skipped, source, stop=True):
    if opts.only:
        found = {n: f for n, f in found.items() if re.search(opts.only, n)}
    if not found:
        return True
    text, cases = program(features, found, source)
    backend = host.plugin(host.build_folder())
    print(f"{title} {len(found)} functions, {len(cases)} cases; {len(skipped)} left out".lstrip(), flush=True)
    for name, why in skipped.items():
        if not why.startswith("a feature"):
            raise SystemExit(f"{name}: {why}")
    with tempfile.TemporaryDirectory(prefix="stogir-simd-") as tmp:
        folder = Path(opts.keep or tmp)
        folder.mkdir(exist_ok=True)
        source = folder / "simd.rs"
        source.write_text(text)

        def outcome(name, level, *flags, source=source, cases=cases, **env):
            path = folder / name
            # The code generation units are declined or not each by itself.
            p = subprocess.run(["rustc", TOOLCHAIN, "-Awarnings", *NATIVE, f"-Copt-level={level}", "-Ccodegen-units=16", *flags, source, "-o", path],
                               env=host.settings(dict(os.environ, **env)), capture_output=True, text=True, check=False)
            if p.returncode:
                if stop:
                    raise SystemExit(f"{name} does not build\n{p.stderr[:6000]}")
                tell(title, f"{name} does not build\n{p.stderr[:opts.much]}")
                return None
            p = subprocess.run([path], capture_output=True, text=True, check=False)
            lines = dict(line.rsplit(" ", 1) for line in p.stdout.splitlines())
            if p.returncode or len(lines) != len(cases):
                said = (f"{name} stops after {len(lines)} of {len(cases)}: {p.returncode} {cases[len(lines)] if len(lines) < len(cases) else ''}\n{p.stderr[:1000]}")
                if stop:
                    raise SystemExit(said)
                tell(title, said)
                return None
            return lines

        stock = outcome("stock", opts.stock)
        if stock is None:
            return False
        allowed = {c: {stock[c]} for c in cases}
        # Compare both implementations to independent scalar instructions.
        # An order must explain every lane of all 60 calls, including masks.
        complex_ops = {n: f for n, f in found.items() if COMPLEX_HALF.fullmatch(n)}
        if complex_ops:
            exact = {}
            for reverse in (False, True):
                text, names = program(features, complex_ops, "", complex_reverse=reverse)
                path = folder / f"order{int(reverse)}.rs"
                path.write_text(text)
                expected = outcome(path.stem, opts.stock, source=path, cases=names)
                if expected is None:
                    return False
                for c in names:
                    exact.setdefault(c, set()).add(expected[c])
            wrong = [c for c in names if stock[c] not in exact[c]]
            if wrong:
                tell(title, f"stock disagrees with both complex FP16 orders: {wrong[:12]}")
                return False
            allowed.update(exact)
            print(f"{len(exact)} complex FP16 cases checked in both operand orders", flush=True)
        bad = False
        for level in opts.levels.split(","):
            got = outcome(f"stogir-{level}", level, f"-Zcodegen-backend={backend}", SG_ONLY="1")
            if got is None:
                bad = True
                continue
            wrong = [c for c in cases if got[c] not in allowed[c]]
            bad |= bool(wrong)
            if wrong:
                TOLD.append(f"{title} -O{level}: {len(wrong)} of {len(cases)} differ: {' '.join(wrong[:12])}")
            print(f"-O{level}: {len(cases) - len(wrong)} of {len(cases)} the same", *[f"  {c}" for c in wrong[:60]], sep="\n" if wrong else "", flush=True)
        if bad and stop:
            raise SystemExit("vectors differ")
        return not bad


main()
