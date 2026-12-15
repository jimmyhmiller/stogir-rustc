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


def check(folder, level):
    log = folder / "units.log"
    phases = folder / "phases.tsv"
    env.update(SG_LOG=str(log), SG_PHASES=str(phases))
    run(
        "rustc",
        "+nightly-2026-08-20",
        "-Zcodegen-backend=" + str(build / "night/libstogir.dylib"),
        f"-Copt-level={level}",
        "-Ccodegen-units=1",
        "-Cembed-bitcode=no",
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
    if names.count("stogir") != len(objects) or set(names) & {
        "pre",
        "post",
        "serialize",
        "index",
        "import",
        "llvm_emit",
        "decline",
    }:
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
        "frame variable input position total",
        "-o",
        "bt 2",
        "-o",
        "continue",
        "--",
        binary,
    )
    expected = [
        r"input = 29\b",
        r"x = 11\b",
        r"y = 31\b",
        r"total = 42\b",
        rf"frame #0:.*measure.*locals.rs:{line}:",
        r"frame #1:.*main.*locals.rs:",
        r"exited with status = 0",
    ]
    if any(not re.search(pattern, session) for pattern in expected):
        raise SystemExit("Invalid Rust frame or values\n" + session)
    print(f"-O{level} -g, verified object and linked DWARF, LLDB source line, values and caller")


for opt in (0, 1):
    with tempfile.TemporaryDirectory(prefix="rustc-debug-", dir=build) as tmp:
        check(Path(tmp), opt)
