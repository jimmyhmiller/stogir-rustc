#!/usr/bin/env python3
"""Write rustc/neon.inc: the AArch64 instructions that do each of std::arch's
vector intrinsics, and each of LLVM's own operations on vectors.

LLVM is asked for each by itself, with every operand in a register, and the
registers are taken out of what it answers. What it does with more than vector
registers (a constant from memory, an integer register) is left out, and the
importer does that another way. Run it again for a new LLVM or std::arch.
"""
import argparse
from pathlib import Path
import re
import subprocess
import sys

root = Path(__file__).resolve().parent.parent
TOOLCHAIN = "+nightly-2026-08-20"
EVERYTHING = "+neon,+aes,+sha2,+sha3,+sm4,+fullfp16,+fp16fml,+dotprod,+i8mm,+bf16,+rdm,+complxnum,+fptoint,+faminmax,+lut,+fp8"

INTS = ["v8i8", "v16i8", "v4i16", "v8i16", "v2i32", "v4i32", "v1i64", "v2i64"]
FLOATS = ["v4f16", "v8f16", "v2f32", "v4f32", "v1f64", "v2f64"]
SCALAR = {"i8": "v16i8", "i16": "v8i16", "i32": "v4i32", "i64": "v2i64"}
NAMES = {"f16": "half", "f32": "float", "f64": "double", "bf16": "bfloat"}


def lane(t):
    return int(re.search(r"[if](\d+)$", t)[1])


def count(t):
    m = re.match(r"v(\d+)", t)
    return int(m[1]) if m else 1


def ir(t):
    m = re.fullmatch(r"v(\d+)(\w+)", t)
    return f"<{m[1]} x {ir(m[2])}>" if m else NAMES.get(t, t)


def ints(t):
    return re.sub(r"b?f(\d+)$", r"i\1", t)


# Each wanted operation: its name, the types of its operands and result, its
# text with {0}, {1} for operands and {i} for a constant, and that one's range.
class Wanted:
    def __init__(self, name, args, result, text, declare="", imm=None, features="+neon"):
        self.name, self.args, self.result, self.text = name, args, result, text
        self.declare, self.imm, self.features = declare, imm, features


def call(name, args, result, imm=None, splat=None, extra=(), imm_type="i32", **more):
    """A call of `name`, whose constant is at the end: an integer, or `splat`, a vector of one."""
    types = [ir(t) for t in args]
    values = [f"{t} {{{k}}}" for k, t in enumerate(types)]
    if imm:
        if splat:
            types.append(ir(splat))
            values.append(f"{ir(splat)} splat (i{lane(splat)} {{i}})")
        else:
            types.append(imm_type)
            values.append(f"{imm_type} {{i}}")
    for e in extra:
        types.append(e.split()[0])
        values.append(e)
    return dict(args=args, result=result, imm=imm, declare=f"declare {ir(result)} @{name}({', '.join(types)})",
                text=f"{{r}} = call {ir(result)} @{name}({', '.join(values)})", **more)


def generic():
    """LLVM's own instructions and intrinsics, lane by lane and across."""
    out = []

    def add(name, args, result, text, **more):
        out.append(Wanted(name, args, result, text, **more))

    for t in INTS:
        w, T = lane(t), ir(t)
        for op in "add sub mul and or xor shl lshr ashr".split():
            add(f"{op}.{t}", [t, t], t, f"{{r}} = {op} {T} {{0}}, {{1}}")
        # LLVM has a shorter way to double and to spread the sign. The shift does those too.
        for op, low, high in (("shl", 2, w - 1), ("lshr", 1, w - 1), ("ashr", 1, w - 2)):
            add(f"{op}.n.{t}", [t], t, f"{{r}} = {op} {T} {{0}}, splat (i{w} {{i}})", imm=(low, high))
        for op in "smax smin umax umin sadd.sat ssub.sat uadd.sat usub.sat".split():
            out.append(Wanted(f"{op}.{t}", **call(f"llvm.{op}.{t}", [t, t], t)))
        for op in ("ctpop", "bitreverse") + (("bswap",) if w > 8 else ()):
            out.append(Wanted(f"{op}.{t}", **call(f"llvm.{op}.{t}", [t], t)))
        for op in ("ctlz", "cttz", "abs"):
            out.append(Wanted(f"{op}.{t}", **call(f"llvm.{op}.{t}", [t], t, extra=["i1 false"])))
        for p in "eq ne ugt uge ult ule sgt sge slt sle".split():
            add(f"icmp.{p}.{t}", [t, t], t, f"{{c}} = icmp {p} {T} {{0}}, {{1}}\n  {{r}} = sext <{count(t)} x i1> {{c}} to {T}")
            add(f"icmp.{p}.zero.{t}", [t], t, f"{{c}} = icmp {p} {T} {{0}}, zeroinitializer\n  {{r}} = sext <{count(t)} x i1> {{c}} to {T}")
        if count(t) > 1:
            for op in "add mul and or xor smax smin umax umin".split():
                out.append(Wanted(f"reduce.{op}.{t}", **call(f"llvm.vector.reduce.{op}.{t}", [t], f"i{w}")))
        # To lanes twice as wide, and back.
        if w < 64 and count(t) * w == 64:
            wide = f"v{count(t)}i{2 * w}"
            for op in ("sext", "zext"):
                add(f"{op}.{t}", [t], wide, f"{{r}} = {op} {T} {{0}} to {ir(wide)}")
                add(f"mul.{op}.{t}", [t, t], wide,
                    f"{{a}} = {op} {T} {{0}} to {ir(wide)}\n  {{b}} = {op} {T} {{1}} to {ir(wide)}\n  {{r}} = mul {ir(wide)} {{a}}, {{b}}")
            add(f"trunc.{wide}", [wide], t, f"{{r}} = trunc {ir(wide)} {{0}} to {T}")
    for t in FLOATS:
        w, T, n = lane(t), ir(t), count(t)
        i = ints(t)
        more = {"features": "+neon,+fullfp16"} if w == 16 else {}
        for op in "fadd fsub fmul fdiv".split():
            add(f"{op}.{t}", [t, t], t, f"{{r}} = {op} {T} {{0}}, {{1}}", **more)
        add(f"fneg.{t}", [t], t, f"{{r}} = fneg {T} {{0}}", **more)
        for op in "fabs sqrt floor ceil trunc rint nearbyint round roundeven".split():
            out.append(Wanted(f"{op}.{t}", **call(f"llvm.{op}.{t}", [t], t, **more)))
        for op in "minnum maxnum minimum maximum minimumnum maximumnum copysign".split():
            out.append(Wanted(f"{op}.{t}", **call(f"llvm.{op}.{t}", [t, t], t, **more)))
        for op in ("fma", "fmuladd"):
            out.append(Wanted(f"{op}.{t}", **call(f"llvm.{op}.{t}", [t, t, t], t, **more)))
        for p in "oeq ogt oge olt ole one ord ueq ugt uge ult ule une uno".split():
            add(f"fcmp.{p}.{t}", [t, t], i, f"{{c}} = fcmp {p} {T} {{0}}, {{1}}\n  {{r}} = sext <{n} x i1> {{c}} to {ir(i)}", **more)
        for op, a, b in (("sitofp", i, t), ("uitofp", i, t), ("fptosi", t, i), ("fptoui", t, i)):
            add(f"{op}.{t}", [a], b, f"{{r}} = {op} {ir(a)} {{0}} to {ir(b)}", **more)
        for op in ("fptosi", "fptoui"):
            out.append(Wanted(f"{op}.sat.{t}", **call(f"llvm.{op}.sat.{i}.{t}", [t], i, **more)))
        if n > 1:
            for op in "fmax fmin fmaximum fminimum".split():
                out.append(Wanted(f"reduce.{op}.{t}", **call(f"llvm.vector.reduce.{op}.{t}", [t], f"f{w}", **more)))
        if w < 64 and n * w == 64:
            wide = f"v{n}f{2 * w}"
            add(f"fpext.{t}", [t], wide, f"{{r}} = fpext {T} {{0}} to {ir(wide)}")
            add(f"fptrunc.{wide}", [wide], t, f"{{r}} = fptrunc {ir(wide)} {{0}} to {T}")
    # Lanes of two vectors in the orders there is an instruction for.
    for t in INTS:
        w, T, n = lane(t), ir(t), count(t)
        if n == 1:
            continue

        def shuffle(name, args, order, imm=None):
            second = "{1}" if len(args) > 1 else "poison"
            mask = ", ".join(f"i32 {k}" for k in order)
            add(f"{name}.{t}", args, t, f"{{r}} = shufflevector {T} {{0}}, {T} {second}, <{n} x i32> <{mask}>", imm=imm)

        half = range(n // 2)
        shuffle("zip1", [t, t], [x for k in half for x in (k, n + k)])
        shuffle("zip2", [t, t], [x for k in half for x in (n // 2 + k, n + n // 2 + k)])
        shuffle("uzp1", [t, t], range(0, 2 * n, 2))
        shuffle("uzp2", [t, t], range(1, 2 * n, 2))
        shuffle("trn1", [t, t], [x for k in half for x in (2 * k, n + 2 * k)])
        shuffle("trn2", [t, t], [x for k in half for x in (2 * k + 1, n + 2 * k + 1)])
        for size in (16, 32, 64):
            if w < size:
                m = size // w
                shuffle(f"rev{size}", [t], [k // m * m + m - 1 - k % m for k in range(n)])
        if n * w == 128:
            add(f"ins.{t}", [t, t], t, (T, "ins", n), imm=(1, n - 1))
        full = f"v{128 // w}i{w}"
        add(f"dup.{t}", [full], t, f"{{r}} = shufflevector {ir(full)} {{0}}, {ir(full)} poison, <{n} x i32> splat (i32 {{i}})", imm=(0, 128 // w - 1))
    for t in ("v8i8", "v16i8"):
        n = count(t)
        out.append(Wanted(f"ext.{t}", [t, t], t, (ir(t), n), imm=(1, n - 1)))
    return out


# Intrinsics that take a constant, and between what it may be for lanes of w bits.
def constant(name, w):
    op = [*name.split("."), ""][3]
    if op in ("sqshlu", "vsli"):
        return 0, w - 1
    if op == "rshrn":
        return 1, w - 1  # and w, though LLVM has another way for that
    if op.startswith("vluti"):
        # As many halves, or quarters, of the indexes as there are.
        return 0, (2 if op == "vluti2" else 1) * (w // 8) * (2 if "laneq" in name else 1) - 1
    if op in ("vsri", "sqshrn", "sqshrun", "sqrshrn", "sqrshrun", "uqshrn", "uqrshrn",
              "vcvtfp2fxs", "vcvtfp2fxu", "vcvtfxs2fp", "vcvtfxu2fp"):
        return 1, w
    if op == "xar":
        return 0, 63
    if op.startswith("sm3tt"):
        return 0, 3
    return None


def rust_type(t):
    t = t.strip()
    m = re.fullmatch(r"(int|uint|float|poly)(\d+)x(\d+)_t", t)
    if m:
        return f"v{m[3]}{'f' if m[1] == 'float' else 'i'}{m[2]}"
    m = re.fullmatch(r"([iuf]|p)(8|16|32|64)", t)
    return f"{'f' if m[1] == 'f' else 'i'}{m[2]}" if m else None


def intrinsics():
    """Those std::arch declares, with the types it gives them."""
    lib = Path(subprocess.check_output(["rustc", TOOLCHAIN, "--print", "sysroot"], text=True).strip())
    arch = lib / "lib/rustlib/src/rust/library/stdarch/crates/core_arch/src"
    out, other = {}, {}
    for path in [*arch.glob("aarch64/neon/*.rs"), *arch.glob("arm_shared/neon/*.rs")]:
        for m in re.finditer(r'link_name = "(llvm\.aarch64\.(?:neon\.|crypto\.|frint)[^"]+)"\s*\)?\](?:\s*#\[cfg_attr\([^\]]*\)\])*\s*fn \w+\s*\(([^)]*)\)\s*(?:->\s*([^;]+))?;', path.read_text()):
            name, result = m[1], rust_type(m[3] or "()")
            args = [(a.split(":")[0].strip(), a.split(":")[1].strip()) for a in m[2].split(",") if a.strip()]
            types = [rust_type(a[1]) for a in args]
            if name in out:
                continue
            if result is None or None in types:
                other[name] = f"({m[2]}) -> {m[3]}"
                continue
            narrow = min([lane(result)] + [lane(t) for t in types if t.startswith("v")] or [64])
            width = lane(types[0]) if re.search("vcvtfp2fx|vcvtfx", name) else narrow
            if "fxs2fp" in name or "fxu2fp" in name:
                width = lane(result)
            imm = constant(name, width)
            if not imm and args[-1][0].lower() in ("n", "lane", "index"):
                raise SystemExit(f"{name} takes a constant, of what range?")
            splat = None
            if imm:
                last = types.pop()
                splat = last if last.startswith("v") else None
                w = call(name, types, result, imm=imm, splat=splat, imm_type=ir(last), features=EVERYTHING)
            else:
                w = call(name, types, result, features=EVERYTHING)
            out[name] = Wanted(name, **w)
    return list(out.values()), other


def function(k, w, imm):
    """Function f<k>, with one operand before its own, so that a result made
    in its first register shows what had to be there already."""
    params, lines, values = [f"{ir('v2i64')} %z"], [], []
    for j, t in enumerate(w.args):
        if t in SCALAR:
            params.append(f"{ir(SCALAR[t])} %v{j}")
            lines.append(f"%a{j} = extractelement {ir(SCALAR[t])} %v{j}, i32 0")
        else:
            params.append(f"{ir(t)} %a{j}")
        values.append(f"%a{j}")
    text = w.text
    if isinstance(text, tuple):
        T, *how, n = text
        order = ", ".join(f"i32 {(n if j == imm else j) if how else imm + j}" for j in range(n))
        text = f"{{r}} = shufflevector {T} {{0}}, {T} {{1}}, <{n} x i32> <{order}>"
    lines.append(text.format(*values, r="%r", a="%x", b="%y", c="%c", i=imm))
    result, value = w.result, "%r"
    if result in SCALAR:
        lines.append(f"%s = insertelement {ir(SCALAR[result])} poison, {ir(result)} %r, i32 0")
        result, value = SCALAR[result], "%s"
    body = "\n  ".join(lines)
    return f"define {ir(result)} @f{k}({', '.join(params)}) {{\n  {body}\n  ret {ir(result)} {value}\n}}\n"


# Those that change their first register rather than only write it.
CHANGES = re.compile(
    r"(bsl|bit|bif|[fsu]?ml[as]l?[2bt]?|fml[as]l2?|sqdml[as]l2?|sqrdml[as]h|[su]aba?l2?|[su]aba|[su]abal2?|sli|sri|tbx|ins|"
    r"sha1[cmp]|sha1su[01]|sha256h2?|sha256su[01]|sha512h2?|sha512su[01]|sm3partw[12]|sm3tt\w+|sm4e|aes[ed]|"
    r"suqadd|usqadd|[su]sra|[su]rsra|[su]dot|usdot|sudot|[su]mmla|usmmla|fcmla|bfdot|bfmmla|bfmlal[bt]|[su]adalp|[su]?q?xtu?n2|[su]?q?r?shru?n2|r?(add|sub)hn2|fcvtx?n2)$")
REGISTER = re.compile(r"\b([vqdshb])(\d+)(\.\w+)?(\[\d+\])?$")


def steps(lines, w):
    """The instructions as [word, changed, n, m, a], operands before results."""
    at = {f"{k + 1}": k for k in range(len(w.args))}
    out = []
    for text, word in lines:
        mnemonic, _, rest = text.partition("\t")
        mnemonic = mnemonic.strip()
        op = mnemonic.split(".")[0]
        regs = []
        for o in [o.strip(" {}") for o in rest.split(",")]:
            r = REGISTER.fullmatch(o)
            if r:
                regs.append(r[2])
            elif re.fullmatch(r"[wx]\d+|[wx]zr|sp|\[.*", o):
                return f"{text.strip()}: not only vectors"
        if not regs or op in ("ldr", "ldp", "adrp", "ldur"):
            return f"{text.strip()}: not only vectors"
        if op == "mov" and "[" not in rest:
            at[regs[0]] = at.get(regs[1])
            if at[regs[0]] is None:
                return f"{text.strip()}: copies what was never made"
            continue
        if len(regs) > 4:
            return f"{text.strip()}: registers in a row"
        fields = [0, 5, 16, 10][: len(regs)]
        for r, f in zip(regs, fields):
            if (word >> f & 31) != int(r):
                return f"{text.strip()}: register fields"
            word &= ~(31 << f)
        # By a lane of 16 bits, the last register is one of the first sixteen.
        if word & 0x9F000400 == 0x0F000000 and word >> 22 & 3 < 2:
            return f"{text.strip()}: any register will not do"
        if len(regs) == 4 and word >> 15 & 1:
            return f"{text.strip()}: not the form of three operands"
        sources = [at.get(r) for r in regs[1:]]
        into = CHANGES.fullmatch(op) or op == "mov" and "[" in rest.split(",")[0]
        changed = at.get(regs[0]) if into else -1
        if None in sources or changed is None:
            return f"{text.strip()}: reads what was never made"
        at[regs[0]] = len(w.args) + len(out)
        out.append([word, changed] + sources + [-1] * (3 - len(sources)))
    if at.get("0") is None:
        return "no result"
    if len(out) > 6:
        return "a long way"
    if at["0"] != len(w.args) + len(out) - 1:
        return "no instruction" if not out else "not the last one's result"
    return out


def compile_all(wanted, llc):
    """What LLVM makes of each, a group of features at a time."""
    results = {}
    for features in sorted({w.features for w in wanted}):
        group = [(k, w) for k, w in enumerate(wanted) if w.features == features]
        text, declares, keys = [], set(), []
        for k, w in group:
            for i in range(w.imm[0], w.imm[1] + 1) if w.imm else [0]:
                text.append(function(len(keys), w, i))
                keys.append((k, i))
            if w.declare:
                declares.add(w.declare)
        # One that LLVM has no instruction for stops it, and is gone without.
        while True:
            p = subprocess.run([llc, "-O2", "-mtriple=arm64-apple-macosx", f"-mattr={features}", "--show-mc-encoding",
                                "-", "-o", "-"], input="\n".join([*sorted(declares), *text]), capture_output=True, text=True, check=False)
            if not p.returncode:
                break
            m = re.search(r"on function '@f(\d+)'", p.stderr)
            if not m or "Cannot select" not in p.stderr:
                raise SystemExit(p.stderr[:3000])
            text[int(m[1])] = ""
            results[keys[int(m[1])]] = [("LLVM cannot\tsp", 0)]
        current = None
        for line in p.stdout.splitlines():
            if m := re.match(r"_f(\d+):", line):
                current = results.setdefault(keys[int(m[1])], [])
            elif m := re.search(r"encoding: \[([^\]]+)\]", line):
                code = line.split(";")[0].strip()
                if code == "ret":
                    current = None
                elif current is None:
                    raise SystemExit(f"code after a return: {line}")
                else:
                    word = m[1].split(",")
                    current.append((code, int.from_bytes([int(b, 16) if "A" not in b else 0 for b in word], "little")))
    return results


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--llc", default="/opt/homebrew/opt/llvm/bin/llc")
    parser.add_argument("--check", action="store_true", help="fail if neon.inc is not what this makes")
    parser.add_argument("--left-out", action="store_true", help="say what has no entry, and why")
    opts = parser.parse_args()
    from_arch, other = intrinsics()
    wanted = generic() + from_arch
    results = compile_all(wanted, opts.llc)
    table, left = {}, dict(other)
    for k, w in enumerate(wanted):
        low, high = w.imm or (0, 0)
        first = steps(results[k, low], w)
        if isinstance(first, str):
            left[w.name] = first
            continue
        by = [0] * len(first)
        if high > low:
            # A constant goes up or down one field of one of the instructions.
            second = steps(results[k, low + 1], w)
            by = [b[0] - a[0] for a, b in zip(first, second)]
            for i in range(low, high + 1):
                want = [[s[0] + (i - low) * d, *s[1:]] for s, d in zip(first, by)]
                if steps(results[k, i], w) != want:
                    left[w.name] = f"another way for {i}"
                    break
            if w.name in left:
                continue
            first = [[s[0] - low * d, *s[1:]] for s, d in zip(first, by)]
        if ".rshrn." in w.name:
            high += 1
        table[w.name] = (len(w.args), low, high, [(*s, d) for s, d in zip(first, by)])
    lines = ["// Made by tools/neon.py. An operation's operands, what a constant may be, and",
             "// the instructions that do it: each one's code without its registers, and where those come from, as",
             "// {code, changed, n, m, a, what a constant adds}. Operands come before results.", ""]
    for name in sorted(table):
        args, low, high, code = table[name]
        body = ", ".join("{" + f"0x{s[0] & 0xffffffff:08x}, " + ", ".join(map(str, s[1:])) + "}" for s in code)
        lines.append(f'{{"{name}", {args}, {low}, {high}, {len(code)}, {{{body}}}}},')
    text = "\n".join(lines) + "\n"
    path = root / "neon.inc"
    if opts.left_out:
        for name in sorted(left):
            print(f"{name}: {left[name]}")
    if opts.check:
        if path.read_text() != text:
            raise SystemExit("neon.inc is not what tools/neon.py makes")
        return
    path.write_text(text)
    print(f"{len(table)} operations, at most {max(len(t[-1]) for t in table.values())} instructions; {len(left)} left out", file=sys.stderr)


main()
