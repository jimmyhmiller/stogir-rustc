#!/usr/bin/env python3
"""Run rustc's own tests of `-C instrument-coverage` (tests/coverage): each program
is built by stock rustc and by Stogir, run, and what LLVM's tools say it went
through has to be the same, line by line and region by region. Nothing may go to
LLVM's code generator.
"""

import argparse
import os
import re
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

root = Path(__file__).resolve().parents[1]
build = Path(os.environ.get("SG_OUT", root.parent / "out/rustc")).resolve()
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("sources", type=Path, help="rustc's tests/coverage")
parser.add_argument("only", nargs="*", help="only tests whose name has one of these in it")
parser.add_argument("--levels", default="0,3", help="which levels of optimization")
parser.add_argument("--flags", default="", help="more flags for both compilers, as -Clto=fat")
parser.add_argument("--jobs", type=int, default=4)
args = parser.parse_args()
tests = args.sources.resolve()
base = {k: v for k, v in os.environ.items() if not k.startswith(("SG_", "DECLARATIVE_", "RUST", "CARGO", "LLVM_"))}
base["SDKROOT"] = subprocess.check_output([root / "tools/sdk.sh"], text=True).strip()
rustc = ["rustc", "+nightly-2026-08-20", "-Awarnings", *args.flags.split()]
backend = "-Zcodegen-backend=" + str(build / "night/libstogir.dylib")


def read(path, revision):
    said = {}
    for line in path.read_text().splitlines():
        if m := re.match(r"\s*//@\s*(?:\[([\w,-]+)\])?\s*([\w-]+)(?::\s*(.*))?", line):
            if m[1] is None or revision in m[1].split(","):
                said.setdefault(m[2], []).append((m[3] or "").strip())
    return said


def words(said, name):
    return [w for line in said.get(name, []) for w in line.split()]


def compile(path, said, how, env, folder, *more):
    edition = ["--edition=" + e for e in said.get("edition", ["2015"])[:1]]
    p = subprocess.run([*how, "-Cinstrument-coverage", *words(said, "compile-flags"), *edition, path, *more],
                       env=env, capture_output=True, text=True, timeout=300, cwd=folder)
    return p.stderr if p.returncode else None


def report(path, said, revision, level, native, folder):
    env = dict(base, **({"SG_ONLY": "1"} if native else {}))
    how = [*rustc, "-Copt-level=" + level, *([backend] if native else []), "-L", str(folder)]
    if revision:
        how += ["--cfg", revision]
    named, others = [], []
    for kind in ("aux-build", "aux-crate", "proc-macro"):
        for aux in said.get(kind, []):
            name, _, file = aux.rpartition("=")
            source = tests / "auxiliary" / file
            macro = kind == "proc-macro" or "proc-macro" in source.read_text().split("\n\n")[0]
            if wrong := compile(source, read(source, None), how, env, folder,
                                "--crate-type=" + ("proc-macro" if macro else "rlib"), "--out-dir", folder):
                return None, wrong
            built = folder / (f"lib{source.stem}." + ("dylib" if macro else "rlib"))
            named += ["--extern", f"{name or source.stem}={built}"]
            others += ["--object", str(built)] if macro else []
    program = folder / path.stem
    if wrong := compile(path, said, how, env, folder, *named, "-o", program):
        return None, wrong
    ran = subprocess.run([program], env=dict(base, LLVM_PROFILE_FILE=str(folder / "run-%p-%m.profraw")),
                         capture_output=True, timeout=120, cwd=folder)
    data = folder / "all.profdata"
    raw = sorted(folder.glob("*.profraw"))
    if not raw:
        return None, f"no counts were written; exit {ran.returncode}"
    for command in (["llvm-profdata", "merge", "--sparse", *raw, "-o", data],
                    ["llvm-cov", "show", "--format=text", "--show-line-counts-or-regions", "--show-branches=count",
                     f"--instr-profile={data}", *words(said, "llvm-cov-flags"), program, *others]):
        p = subprocess.run(command, capture_output=True, text=True, errors="replace", timeout=120)
        if p.returncode:
            return None, p.stderr
    return (ran.returncode, p.stdout.replace(str(folder), "")), ""


def one(case):
    path, revision, level = case
    said = read(path, revision)
    if "ignore-coverage-run" in said:
        return case, "left out", ""
    with tempfile.TemporaryDirectory(prefix="covered-", dir=build) as tmp:
        sides = []
        for native in (False, True):
            (folder := Path(tmp) / ("native" if native else "stock")).mkdir()
            sides.append(report(path, said, revision, level, native, folder))
    (stock, why), (ours, text) = sides
    if stock is None:
        return case, "not stock's either", why
    if ours is None:
        return case, "fails", text
    if stock == ours:
        return case, "same", ""
    a, b = stock[1].splitlines(), ours[1].splitlines()
    k = next((k for k, (x, y) in enumerate(zip(a, b)) if x != y), min(len(a), len(b)))
    return case, "differs", f"exit {stock[0]} and {ours[0]}; stock:\n" + "\n".join(a[k:k + 3]) + "\nStogir:\n" + "\n".join(b[k:k + 3])


cases = [(p, r, level) for p in sorted([*tests.glob("*.rs"), *tests.glob("*/*.rs")]) if p.parent.name != "auxiliary"
         if not args.only or any(o in p.name for o in args.only)
         for r in (words(read(p, None), "revisions") or [None]) for level in args.levels.split(",")]
with ThreadPoolExecutor(args.jobs) as pool:
    results = list(pool.map(one, cases))
count = {}
for (path, revision, level), how, text in results:
    count[how] = count.get(how, 0) + 1
    if how in ("fails", "differs") or (args.only and text):
        print(f"{path.stem}{'#' + revision if revision else ''} -O{level}: {how}: {text.strip()[:700]}")
print(", ".join(f"{n} {how}" for how, n in sorted(count.items(), key=lambda x: -x[1])))
sys.exit(bool(count.get("fails") or count.get("differs")))
