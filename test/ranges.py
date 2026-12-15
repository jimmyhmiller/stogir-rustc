"""Random Rust functions about what values can be: nested comparisons, counted
loops, sums that may overflow and indices that may be out of bounds, with
constants at the ends of ranges. Stock rustc and Stogir must agree on all of it.

    ranges.py [--count PROGRAMS] [--seed FIRST]"""

import argparse
import os
import random
import subprocess
import tempfile
from pathlib import Path

root = Path(__file__).resolve().parents[1]
build = Path(os.environ.get("SG_OUT", root.parent / "out/rustc"))
env = {k: v for k, v in os.environ.items() if not k.startswith(("SG_", "DECLARATIVE_", "CARGO_PROFILE_"))}
env["SDKROOT"] = subprocess.check_output([root / "tools/sdk.sh"], text=True).strip()
channel = "+nightly-2026-08-20"
TYPES = {t: (t[0] == "i", int(t[1:])) for t in ("i8", "u8", "i16", "u16", "i32", "u32", "i64", "u64")}


class Program:
    def __init__(self, seed):
        self.r = random.Random(seed)
        self.names = 0

    def limits(self, t):
        signed, w = TYPES[t]
        return (-(1 << (w - 1)), (1 << (w - 1)) - 1) if signed else (0, (1 << w) - 1)

    def const(self, t):
        lo, hi = self.limits(t)
        c = self.r.choice([lo, hi, 0, 1, 2, 3, 7, 8, 16, 31, 100, 127, 128, 255, 256, 32767, 32768, 65535, 65536, hi // 2, hi // 2 + 1, -1, -2, -8])
        c += self.r.choice([0, 0, 0, 1, -1])
        return str(min(hi, max(lo, c))) + t if c >= 0 or lo == 0 else f"({max(lo, c)}{t})"

    def pick(self, scope, t=None):
        some = [v for v in scope if t is None or v[1] == t]
        return self.r.choice(some) if some else None

    def expr(self, scope, t, depth):
        r = self.r
        v = self.pick(scope, t)
        if depth == 0 or r.random() < 0.25:
            return v[0] if v and r.random() < 0.8 else self.const(t)
        a = self.expr(scope, t, depth - 1)
        w = TYPES[t][1]
        k = r.randrange(13)
        if k == 0:
            other = self.pick(scope)
            return f"({other[0]} as {t})"
        if k in (1, 2, 3):
            return f"{a}.{r.choice(['wrapping_add', 'wrapping_sub'])}({self.const(t) if r.random() < 0.7 else self.expr(scope, t, depth - 1)})"
        if k == 4:
            return f"({a} & {self.const(t)})"
        if k == 5:
            return f"({a} {r.choice('|^')} {self.expr(scope, t, depth - 1)})"
        if k == 6:
            return f"({a} >> {r.randrange(w)})"
        if k == 7:
            return f"{a}.wrapping_shl({r.randrange(w)})"
        if k == 8:
            return f"{a}.{r.choice(['min', 'max'])}({self.expr(scope, t, depth - 1)})"
        if k == 9:
            lo, hi = self.limits(t)
            return f"({a} {r.choice('/%')} {r.choice([2, 3, 7, 10, 16, hi])})"
        if k == 10:
            u = r.choice(list(TYPES))
            return f"({self.expr(scope, u, depth - 1)} as {t})"
        if k == 11:
            return f"{a}.wrapping_mul({self.const(t)})"
        return f"{a}.{r.choice(['saturating_add', 'saturating_sub'])}({self.expr(scope, t, depth - 1)})"

    def cond(self, scope, depth=1):
        r = self.r
        if depth and r.random() < 0.3:
            return f"({self.cond(scope, 0)} {r.choice(['&&', '||', '&', '|'])} {self.cond(scope, 0)})"
        v = self.pick(scope)
        a = v[0] if r.random() < 0.7 else self.expr(scope, v[1], 2)
        b = self.const(v[1]) if r.random() < 0.6 else self.expr(scope, v[1], 1)
        c = f"({a} {r.choice(['<', '<=', '>', '>=', '==', '!='])} {b})"
        return f"!{c}" if r.random() < 0.1 else c

    def name(self):
        self.names += 1
        return f"v{self.names}"

    def block(self, scope, depth, out, pad):
        r = self.r
        scope = list(scope)
        for _ in range(r.randrange(1, 4)):
            k = r.randrange(10)
            t = r.choice(list(TYPES))
            if k < 3:
                n = self.name()
                out.append(f"{pad}let {n}: {t} = {self.expr(scope, t, 3)};")
                scope.append((n, t))
            elif k < 6 and depth:
                out.append(f"{pad}if {self.cond(scope)} {{")
                self.block(scope, depth - 1, out, pad + "    ")
                if r.random() < 0.6:
                    out.append(f"{pad}}} else {{")
                    self.block(scope, depth - 1, out, pad + "    ")
                out.append(f"{pad}}}")
            elif k == 6 and depth:
                n = self.name()
                lo, hi = self.const(t), self.const(t)
                if r.random() < 0.4:
                    hi = self.expr(scope, t, 1)
                out.append(f"{pad}for {n} in {f'({lo}..{hi})'}{r.choice(['', '.rev()', '.step_by(3)'])}.take(9) {{")
                self.block(scope + [(n, t)], depth - 1, out, pad + "    ")
                out.append(f"{pad}}}")
            elif k == 7 and depth:
                n, f = self.name(), self.name()
                out.append(f"{pad}let (mut {n}, mut {f}): ({t}, u32) = ({self.expr(scope, t, 2)}, 0);")
                out.append(f"{pad}while {f} < {r.randrange(2, 12)} && {self.cond(scope + [(n, t)], 0)} {{")
                self.block(scope + [(n, t), (f, "u32")], depth - 1, out, pad + "    ")
                out.append(f"{pad}    {n} = {n}.{r.choice(['wrapping_add', 'wrapping_sub'])}({self.const(t)});")
                out.append(f"{pad}    {f} += 1;")
                out.append(f"{pad}}}")
                scope.append((n, t))
            elif k == 8:
                op = r.choice(["checked_add", "checked_sub", "checked_mul"])
                n = self.name()
                out.append(f"{pad}if let Some({n}) = ({self.expr(scope, t, 1)} as {t}).{op}({self.expr(scope, t, 1)}) {{ *h = mix(*h, {n} as u64); }} else {{ *h = mix(*h, {r.randrange(99)}); }}")
            else:
                i = self.expr(scope, "u64", 2)
                out.append(f"{pad}if let Some(x) = T.get(({i}) as usize) {{ *h = mix(*h, *x as u64); }}")
            v = self.pick(scope)
            out.append(f"{pad}*h = mix(*h, {v[0]} as u64 ^ {r.randrange(1 << 16)});")

    def text(self, functions):
        out = [
            "#![allow(warnings)]",
            "static T: [u16; 37] = { let mut t = [0u16; 37]; let mut i = 0; while i < 37 { t[i] = (i * 1777) as u16; i += 1; } t };",
            "#[inline(always)] fn mix(h: u64, x: u64) -> u64 { (h.rotate_left(5) ^ x).wrapping_mul(0x9e3779b97f4a7c15) }",
        ]
        calls = []
        for i in range(functions):
            a, b, c = (self.r.choice(list(TYPES)) for _ in range(3))
            out.append(f"#[inline(never)] fn f{i}(h: &mut u64, a: {a}, b: {b}, c: {c}) {{")
            self.block([("a", a), ("b", b), ("c", c)], 4, out, "    ")
            out.append("}")
            calls.append(f"f{i}(&mut h, x as {a}, y as {b}, z as {c}); println!(\"f{i} {{x}} {{y}} {{z}} {{h:x}}\");")
        points = "[0i64, 1, 2, 3, 7, 8, 100, 127, 128, 255, 256, 32767, 32768, 65535, 65536, i32::MAX as i64, i32::MAX as i64 + 1, u32::MAX as i64, u32::MAX as i64 + 1, i64::MAX, i64::MIN, -1, -2, -8, -128, -129, -32768, i32::MIN as i64]"
        out.append(f"fn main() {{\n    let p = {points};\n    let mut s = 7usize;\n    for &x in &p {{ for &y in &p {{\n        s = s.wrapping_mul(1103515245).wrapping_add(12345);\n        let z = p[(s >> 16) % p.len()];")
        for c in calls:
            out.append(f"        {{ let mut h = 1u64; {c} }}")
        out.append("    } }\n}")
        return "\n".join(out) + "\n"


def run(cmd, extra=None):
    p = subprocess.run(cmd, env={**env, **(extra or {})}, capture_output=True, text=True)
    if p.returncode:
        raise SystemExit(f"{cmd} gave {p.returncode}\n{p.stderr[-3000:]}")
    return p.stdout


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--count", type=int, default=12)
    parser.add_argument("--seed", type=int, default=1)
    args = parser.parse_args()
    for seed in range(args.seed, args.seed + args.count):
        with tempfile.TemporaryDirectory(prefix="ranges-") as tmp:
            source = Path(tmp) / "r.rs"
            source.write_text(Program(seed).text(24))
            # Unoptimized stock code is the reference: it assumes the least.
            run(["rustc", channel, source, "-Coverflow-checks=off", "-o", f"{tmp}/stock"])
            want = run([f"{tmp}/stock"])
            for level in ("0", "1", "3"):
                run(["rustc", channel, source, "-Coverflow-checks=off", f"-Copt-level={level}", "-Ccodegen-units=1",
                     f"-Zcodegen-backend={build}/night/libstogir.dylib", "-o", f"{tmp}/ours"], {"SG_ONLY": "1"})
                got = run([f"{tmp}/ours"])
                if got != want:
                    kept = build / f"ranges-{seed}.rs"
                    kept.write_text(source.read_text())
                    a, b = next((a, b) for a, b in zip(want.splitlines(), got.splitlines()) if a != b)
                    raise SystemExit(f"seed {seed} at level {level} differs:\n  stock  {a}\n  stogir {b}\n{kept}")
    print(f"ranges: {args.count} programs agree at levels 0, 1 and 3")


main()
