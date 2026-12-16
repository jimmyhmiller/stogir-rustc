"""Verify DWARF sections, linked dSYMs and live variables in native Rust frames."""

import os
import re
import subprocess
import tempfile
from pathlib import Path

root = Path(__file__).resolve().parents[1]
build = Path(os.environ.get("SG_OUT", root.parent / "out/rustc"))
env = {k: v for k, v in os.environ.items() if not k.startswith(("SG_", "DECLARATIVE_"))}
env["PATH"] = env.get("LLVM_PREFIX", "/opt/homebrew/opt/llvm") + "/bin:" + env["PATH"]
env["SDKROOT"] = subprocess.check_output([root / "tools/sdk.sh"], text=True).strip()
env["SG_ONLY"] = "1"
source = root / "test/locals.rs"
line = next(i for i, s in enumerate(source.read_text().splitlines(), 1) if "// Break here" in s)


def run(*cmd):
    p = subprocess.run(cmd, cwd=root, env=env, check=False, capture_output=True, text=True)
    # Apple's LLDB can show typed DWARF values without a Rust expression
    # parser. This test reads the frame directly and evaluates no expressions.
    warnings = [
        line
        for line in p.stderr.splitlines()
        if "warning:" in line
        and not (cmd[0] == "lldb" and 'no plugin for the language "rust"' in line)
    ]
    if p.returncode or warnings:
        raise SystemExit(f"{cmd} failed\n{p.stderr}\n{p.stdout}")
    return p.stdout


def check(folder, level, *how):
    log = folder / "units.log"
    phases = folder / "phases.tsv"
    env.update(SG_LOG=str(log), SG_PHASES=str(phases))
    run(
        "rustc",
        "+nightly-2026-08-20",
        "-Zcodegen-backend=" + str(build / "night/libstogir.dylib"),
        f"-Copt-level={level}",
        "-Ccodegen-units=1",
        *(how or ["-Cembed-bitcode=no"]),
        "-Csave-temps",
        "-g",
        "-Csplit-debuginfo=unpacked",
        "--edition=2021",
        source,
        "--out-dir",
        folder,
    )
    binary = folder / "locals"
    run(binary)
    objects = list(folder.glob("*.rcgu.o"))
    names = [r.split("\t")[2] for r in phases.read_text().splitlines()]
    llvm = {"pre", "post", "index", "llvm_emit", "decline"} | (set() if how else {"serialize", "import"})
    if "-Clto=thin" in how:  # It is indexed there, and then joined for Stogir.
        llvm.remove("index")
    if not names.count("stogir") or set(names) & llvm:
        raise SystemExit(f"Unexpected debug pipeline {names}")
    if not objects or any(not l.startswith("stogir\t") for l in log.read_text().splitlines()):
        raise SystemExit("Missing native objects")
    run("llvm-dwarfdump", "--verify", *objects)
    dsym = folder / "check.dSYM"
    run("dsymutil", binary, "-o", dsym)
    run("llvm-dwarfdump", "--verify", dsym)
    session = run(
        "lldb",
        "-b",
        "-o",
        f"breakpoint set --file locals.rs --line {line}",
        "-o",
        "run",
        "-o",
        "frame variable input position total" if level < 2 else "frame info",
        "-o",
        "bt 3",
        "-o",
        "continue",
        "--",
        binary,
    )
    # What of them is left above O1 is compared below.
    inside = int(level > 1)
    values = [r"input = 29\b", r"x = 11\b", r"y = 31\b", r"total = 42\b"]
    expected = [
        *(values if level < 2 else []),
        # Optimized, the line is a call that is in place of itself: a frame inside.
        rf"frame #{inside}:.*measure.*locals.rs:{line}:",
        rf"frame #{inside + 1}:.*main.*locals.rs:",
        r"exited with status = 0",
    ]
    if any(not re.search(pattern, session) for pattern in expected):
        raise SystemExit("Invalid Rust frame or values\n" + session)
    print(" ".join([f"-O{level}", "-g", *how]) + ": verified object and linked DWARF, LLDB source line, "
          + ("values and caller" if level < 2 else "and caller"))


for opt, *lto in ((0,), (1,), (2,), (3,), (3, "-Clto=fat"), (3, "-Clto=thin")):
    with tempfile.TemporaryDirectory(prefix="rustc-debug-", dir=build) as tmp:
        check(Path(tmp), opt, *lto)


def shown(folder, name, *how):
    """What LLDB shows of each variable of variables.rs, at every line it stops on."""
    binary, out = folder / name, folder / f"{name}.tsv"
    program = root / "test/variables.rs"
    run("rustc", "+nightly-2026-08-20", "-g", "-Csplit-debuginfo=packed", "--edition=2021", *how, program, "-o", binary)
    env.update(VARIABLES_OF=str(binary), VARIABLES_IN=str(program), VARIABLES_TO=str(out))
    subprocess.run(
        ["lldb", "-b", "-o", f"command script import {root / 'test/variables.py'}"],
        env=env, check=True, capture_output=True, text=True,
    )
    (stops, asked, absent, status), *rows = (line.split("\t") for line in out.read_text().splitlines())
    if status != "0" or int(stops) < 100:
        raise SystemExit(f"LLDB did not go through {name}: {stops} stops, exit {status}")
    values = {}
    for _, line, path, raw, _ in rows:
        # A part that is nowhere is shown as 0, and all of an enum's variants are shown.
        if int(raw, 16) and "$variant" not in path and ".ty." not in path:
            values.setdefault((line, path), set()).add(raw)
    return values


# No variable has a value, optimized, that it never has where nothing is; and about
# as many have one as when LLVM optimizes.
with tempfile.TemporaryDirectory(prefix="rustc-variables-", dir=build) as tmp:
    folder = Path(tmp)
    del env["SG_LOG"], env["SG_PHASES"]
    truth = shown(folder, "truth")
    native = "-Zcodegen-backend=" + str(build / "night/libstogir.dylib")
    least = sum(map(len, shown(folder, "llvm", "-Copt-level=3").values())) * 9 // 10
    for how in (["-Copt-level=1"], ["-Copt-level=2"], ["-Copt-level=3"], ["-Copt-level=3", "-Clto=fat"]):
        found = shown(folder, "native", native, *how)
        wrong = {k: v - truth[k] for k, v in found.items() if k in truth and v - truth[k]}
        count = sum(map(len, found.values()))
        if wrong or count < least:
            raise SystemExit(f"{how}: {count} values, at least {least} wanted; never so without optimization: {wrong}")
        print(" ".join(how) + f": {count} values of variables at every line, none wrong")
