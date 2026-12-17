"""Run rustc's own tests of what a debugger shows (tests/debuginfo): in LLDB on a Mac, and elsewhere in GDB.

Each program is built by stock rustc and by Stogir with the flags its directives
give, and the commands they have are given to the debugger with rustc's own scripts,
from src/etc beside the tests. Whatever line a test wants and stock rustc's program
gets here, Stogir's must get too; and nothing may go to LLVM. With `--level`
optimized programs are compared: there a line of stock's may be missing from
Stogir's, and is counted, for what is left of a variable is each compiler's own.
"""

import argparse
import os
import re
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import host

root = Path(__file__).resolve().parents[1]
build = Path(os.environ.get("SG_OUT", root.parent / "out/rustc")).resolve()
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("sources", type=Path, help="rustc's tests/debuginfo")
parser.add_argument("only", nargs="*", help="only tests whose name has one of these in it")
parser.add_argument("--level", help="optimize both")
parser.add_argument("--jobs", type=int, default=4)
parser.add_argument("--show", action="store_true", help="print what the debugger said where they differ")
args = parser.parse_args()
tests = args.sources.resolve()
scripts = tests.parents[1] / "src/etc"
base = {k: v for k, v in os.environ.items() if not k.startswith(("SG_", "DECLARATIVE_", "RUST", "CARGO"))}
base = host.settings(base)
base["PYTHONPATH"] = str(scripts)
rustc = ["rustc", host.CHANNEL]
sysroot = subprocess.check_output([*rustc, "--print", "sysroot"], text=True).strip()
base[host.LIBRARIES] = f"{sysroot}/lib"
backend = "-Zcodegen-backend=" + str(host.plugin(build))
DEBUGGER = "lldb" if host.MAC else "gdb"


def read(path):
    """The directives of a test, the lines the debugger is to stop on, its commands, and what it is to say."""
    said, stops, commands, wanted = {}, [], [], []
    for number, line in enumerate(path.read_text().splitlines(), 1):
        if "#break" in line:
            stops.append(number)
        elif m := re.match(r"\s*//@\s*([A-Za-z0-9_-]+)(?::\s*(.*))?", line):
            said.setdefault(m[1], []).append((m[2] or "").strip())
            if m[1] == DEBUGGER + "-command":
                commands.append(m[2])
            elif m[1] == DEBUGGER + "-check":
                wanted.append(m[2].strip())
    return said, stops, commands, wanted


def as_wanted(pattern, line):
    """Whether a line has the parts of a pattern, which [...] divides, in order."""
    first, *rest = pattern.split("[...]")
    at = 0
    if first and not rest:
        return first in line
    for k, part in enumerate([first, *rest]):
        found = line.find(part, at)
        if found < 0:
            return False
        at = found + len(part)
    return True


def build_and_look(path, native, folder):
    said, stops, commands, wanted = read(path)
    flags = [f for line in said.get("compile-flags", []) for f in line.split()]
    env = dict(base, **({"SG_ONLY": "1"} if native else {}))
    how = [*rustc, "-Awarnings", *([backend] if native else []), *(["-Copt-level=" + args.level] if args.level else []), "-L", folder]
    for aux in said.get("aux-build", []):
        subprocess.run([*how, *flags, "--crate-type=rlib", tests / "auxiliary" / aux, "--out-dir", folder],
                       env=env, check=True, capture_output=True, text=True, timeout=300)
    edition = ["--edition=" + e for e in said.get("edition", [])[:1]]
    program = folder / path.stem
    p = subprocess.run([*how, *flags, *edition, path, "-o", program], env=env, capture_output=True, text=True, timeout=300)
    if p.returncode:
        return None, p.stderr
    script = folder / "script"
    if not host.MAC:
        script.write_text("\n".join([
            "set charset UTF-8", f"add-auto-load-safe-path {scripts}", f"add-auto-load-safe-path {folder}", "set print pretty off",
            f"directory {scripts}", f"file {program}", "set language rust",
            *(f"break '{path.name}':{n}" for n in stops), *commands, "quit", "",
        ]))
        looked = subprocess.run(["gdb", "-quiet", "-batch", "-nx", f"-command={script}"], env=base, capture_output=True, text=True, timeout=300)
        return as_found(wanted, looked.stdout)
    script.write_text("\n".join([
        "settings set auto-confirm true", f"command script import {scripts}/lldb_lookup.py",
        *(f"breakpoint set --file '{path.name}' --line {n}" for n in stops), *commands, "", "quit", "",
    ]))
    looked = subprocess.run(
        ["lldb", "--batch", "--one-line", "script --language python -- import lldb_batchmode; lldb_batchmode.main()"],
        env=dict(base, LLDB_BATCHMODE_TARGET_PATH=str(program), LLDB_BATCHMODE_SCRIPT_PATH=str(script),
                 LLDB_BATCHMODE_INPUT_DATA_PATH="", LLDB_BATCHMODE_BLESS_TEST_DATA="0", LLDB_BATCHMODE_TARGET_TRIPLE="aarch64-apple-darwin"),
        capture_output=True, text=True, timeout=300,
    )
    return as_found(wanted, looked.stdout)


def as_found(wanted, said):
    """Which of the lines wanted are there, in their order, and all that was said."""
    lines = said.splitlines()
    got, at = [], 0
    for pattern in wanted:
        hit = next((k for k in range(at, len(lines)) if as_wanted(pattern, lines[k])), None)
        got.append(hit is not None)
        at = at if hit is None else hit + 1
    return got, said


def one(path):
    said, _, _, wanted = read(path)
    if not wanted or "ignore-test" in said or "ignore-" + DEBUGGER in said:
        return path, "nothing", [], [], "", wanted
    with tempfile.TemporaryDirectory(prefix="debuginfo-", dir=build) as tmp:
        sides = []
        for native in (False, True):
            (folder := Path(tmp) / ("native" if native else "stock")).mkdir()
            sides.append(build_and_look(path, native, folder))
    (stock, _), (ours, text) = sides
    if stock is None:
        return path, "nothing", [], [], "", wanted
    if ours is None:
        return path, "fails to build", stock, [], text, wanted
    return path, "differs" if any(a and not b for a, b in zip(stock, ours)) else "same", stock, ours, text, wanted


paths = [p for p in sorted(tests.glob("*.rs")) if not args.only or any(o in p.name for o in args.only)]
with ThreadPoolExecutor(args.jobs) as pool:
    results = list(pool.map(one, paths))
count = {}
for path, how, stock, ours, text, wanted in results:
    count[how] = count.get(how, 0) + 1
    if how in ("same", "nothing"):
        continue
    print(f"{path.stem}: {how}: " + ("" if ours else text.strip()[:600]))
    for pattern, a, b in zip(wanted, stock, ours):
        if a and not b:
            print(f"    not here: {pattern}")
    if args.show:
        print(text)
lines = [(sum(stock), sum(ours)) for _, _, stock, ours, _, _ in results]
print(f"{count.get('same', 0)} tests the same, {count.get('differs', 0) + count.get('fails to build', 0)} not, "
      f"{count.get('nothing', 0)} with nothing for the debugger here; lines as wanted: stock {sum(a for a, _ in lines)}, Stogir {sum(b for _, b in lines)}")
sys.exit(count.get("fails to build", 0) > 0 or (count.get("differs", 0) > 0 and not args.level))
