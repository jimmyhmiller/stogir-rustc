"""Verify DWARF sections, also linked, and live variables in native Rust frames, in LLDB on a Mac and elsewhere in GDB."""

import json
import os
import re
import subprocess
import tempfile
from pathlib import Path

import host

root = Path(__file__).resolve().parents[1]
build = host.build_folder()
env = {k: v for k, v in os.environ.items() if not k.startswith(("SG_", "DECLARATIVE_"))}
env["PATH"] = str(host.LLVM / "bin") + ":" + env["PATH"]
env = host.settings(env)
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
        host.CHANNEL,
        "-Zcodegen-backend=" + str(host.plugin(build)),
        f"-Copt-level={level}",
        "-Ccodegen-units=1",
        *(how or ["-Cembed-bitcode=no"]),
        "-Csave-temps",
        "-g",
        *(["-Csplit-debuginfo=unpacked"] if host.MAC else []),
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
    run("llvm-dwarfdump", "--verify", *objects, *folder.glob("*.rcgu.dwo"))
    if host.MAC:
        dsym = folder / "check.dSYM"
        run("dsymutil", binary, "-o", dsym)
        run("llvm-dwarfdump", "--verify", dsym)
    session = run(
        "gdb", "-batch", "-nx", "-iex", "set auto-load python-scripts off", "-ex", f"break locals.rs:{line}", "-ex", "run", "-ex", "info locals", "-ex", "info args", "-ex", "bt 3", "-ex", "continue", binary,
    ) if not host.MAC else run(
        "lldb",
        "-b",
        "-o",
        f"breakpoint set --file locals.rs --line {line}",
        "-o",
        "run",
        "-o",
        "frame variable input position total" if level < 1 else "frame info",
        "-o",
        "bt 3",
        "-o",
        "continue",
        "--",
        binary,
    )
    # What of them is left above O0 is compared below.
    inside = int(level > 0)
    values = [r"input = 29\b", r"x = 11\b", r"y = 31\b", r"total = 42\b"]
    expected = [
        *(values if level < 1 else []),
        # Optimized, the line is a call that is in place of itself: a frame inside.
        rf"frame #{inside}:.*measure.*locals.rs:{line}:",
        rf"frame #{inside + 1}:.*main.*locals.rs:",
        r"exited with status = 0",
    ] if host.MAC else [
        *([r"input = 29\b", r"Position \{x: 11, y: 31\}", r"total = 42\b"] if level < 1 else []),
        # GDB stops at no line that is only a call put in place of itself, but at the next.
        rf"(?m)^#0 .*measure.*locals.rs:({line if level < 1 else f'{line}|{line + 1}'})$",
        r"(?m)^#1 .*main.*locals.rs:",
        r"exited normally",
    ]
    if any(not re.search(pattern, session) for pattern in expected):
        raise SystemExit("Invalid Rust frame or values\n" + session)
    print(" ".join([f"-O{level}", "-g", *how]) + ": verified object and linked DWARF, source line, "
          + ("values and caller" if level < 1 else "and caller"))


for opt, *lto in ((0,), (1,), (2,), (3,), (3, "-Clto=fat"), (3, "-Clto=thin")):
    with tempfile.TemporaryDirectory(prefix="rustc-debug-", dir=build) as tmp:
        check(Path(tmp), opt, *lto)


# Every version of the format, and, where a unit may be in two parts, in both ways of
# keeping the other.
for version in (2, 3, 4, 5):
    for parts in ([] if host.MAC else ["unpacked", "packed"]) + ([] if version == 4 else ["off" if not host.MAC else "unpacked"]):
        if version == 5 and parts == "packed":
            continue  # GDB 15 ends by a signal, of what LLVM makes too
        for opt in (0, 2):
            with tempfile.TemporaryDirectory(prefix="rustc-debug-", dir=build) as tmp:
                check(Path(tmp), opt, f"-Cdwarf-version={version}", f"-Csplit-debuginfo={parts}")


# The registers that a call may write, as llvm-dwarfdump names them.
CALLED_WRITES = (
    {"RAX", "RCX", "RDX", "RSI", "RDI", "R8", "R9", "R10", "R11", *(f"XMM{i}" for i in range(16))} if host.X64
    else {f"{kind}{i}" for kind in "WX" for i in range(18)}
)


def none_in_what_a_call_writes(objects):
    """What a function has that is in a call is looked for one byte before where the call returns to:
    no variable is there in a register that the call may have written. LLDB shows none of those, right or wrong."""
    found = 0
    for path in objects:
        returns, section, after_call = {}, None, False
        for text in run("llvm-objdump", "-d", "--no-show-raw-insn", path).splitlines():
            if m := re.match(r"Disassembly of section (?:\w+,)?(\S+):", text):
                section, after_call = m[1], False
            elif m := re.match(r"\s*([0-9a-f]+):\s+(\S+)", text):
                if after_call:
                    returns.setdefault(section, []).append(int(m[1], 16))
                after_call = m[2] in ("call", "callq", "bl", "blr")
        for text in run("llvm-dwarfdump", "--debug-info", "-v", path).splitlines():
            m = re.search(r'\[(0x[0-9a-f]+), (0x[0-9a-f]+)\)(?: "([^"]+)")?: (.*DW_OP.*)', text)
            if not m:
                continue
            found += 1
            start, end = int(m[1], 16), int(m[2], 16)
            used = CALLED_WRITES & set(re.findall(r"DW_OP_b?reg(?:\d+|x) (\w+)", m[4]))
            calls = returns.get(m[3], []) if m[3] else [a for every in returns.values() for a in every]
            if used and any(start < at <= end for at in calls):
                raise SystemExit(f"{path}: a variable is said to be in {used}, which a call there may write: {text.strip()}")
    return found


def covered(path):
    """In how much of the code of its scope a variable is said to be somewhere, in percent over them all. (How many
    places are said tells nothing: one that goes on past a block may be said once or for each block.)"""
    told = json.loads(run("llvm-dwarfdump", "--statistics", path))
    return 100 * told["sum_all_variables(#bytes in parent scope covered by DW_AT_location)"] // told["sum_all_variables(#bytes in parent scope)"]


def shown(folder, name, *how):
    """What the debugger shows of each variable of variables.rs, at every line it stops on."""
    binary, out = folder / name, folder / f"{name}.tsv"
    program = root / "test/variables.rs"
    run("rustc", host.CHANNEL, "-g", *(["-Csplit-debuginfo=packed"] if host.MAC else []), "--edition=2021", *how, program, "-o", binary)
    env.update(VARIABLES_OF=str(binary), VARIABLES_IN=str(program), VARIABLES_TO=str(out))
    subprocess.run(
        ["lldb", "-b", "-o", f"command script import {root / 'test/variables.py'}"] if host.MAC
        else ["gdb", "-batch", "-nx", "-iex", "set auto-load python-scripts off", "-x", root / "test/variables_gdb.py", binary],
        env=env, check=True, capture_output=True, text=True,
    )
    (stops, asked, absent, status), *rows = (line.split("\t") for line in out.read_text().splitlines())
    if status != "0" or int(stops) < (100 if host.MAC else 80):  # GDB stops at fewer lines
        raise SystemExit(f"The debugger did not go through {name}: {stops} stops, exit {status}")
    values = {}
    for _, line, path, raw, _ in rows:
        # No variable is ever 0 (below), so a 0 is wrong. But LLDB shows a part that is nowhere as
        # 0 and does not say so: there a 0 is wrong of whole variables only, and that of parts is
        # for GDB to find, which says so of both. All of an enum's variants are shown.
        nowhere = host.MAC and "." in path and not int(raw, 16)
        if not nowhere and "$variant" not in path and ".ty." not in path:
            values.setdefault((line, path), set()).add(raw)
    return values


def partly(raw, true):
    """Whether `raw` is the value `true`; or, as LLDB shows one that is only in part somewhere, some words of it and 0."""
    if raw == true or not host.MAC or len(raw) != len(true):
        return raw == true
    words = [(raw[i:i + 16], true[i:i + 16]) for i in range(0, len(raw), 16)]
    return any(is_ == was and int(was, 16) for is_, was in words) and all(is_ == was or not int(is_, 16) for is_, was in words)


# No variable has a value, optimized, that it never has where nothing is; and about
# as many have one as when LLVM optimizes.
with tempfile.TemporaryDirectory(prefix="rustc-variables-", dir=build) as tmp:
    folder = Path(tmp)
    del env["SG_LOG"], env["SG_PHASES"]
    truth = shown(folder, "truth")
    # (`iter` is the for loop's own, of what the library puts in it.)
    if zero := [k for k, v in truth.items() if k[1].split(".")[0] != "iter" and any(not int(x, 16) for x in v)]:
        raise SystemExit(f"variables.rs has to have no variable that is ever 0: {zero}")
    native = "-Zcodegen-backend=" + str(host.plugin(build))
    for level in range(4):
        out = folder / f"level-{level}.o"
        run("rustc", host.CHANNEL, native, "-g", "--edition=2021", f"-Copt-level={level}", "--emit=obj", root / "test/variables.rs", "-o", out)
        places = none_in_what_a_call_writes([out])
        told = covered(out)
        if places == 0 or (level > 0 and told < 60):
            raise SystemExit(f"-O{level}: variables are somewhere in {told}% of the code they are of, by {places} places")
        print(f"-O{level}: variables are somewhere in {told}% of the code they are of, none in a register that a call there may write")
    # As many as there were when this was written, but for a few; and about as many as LLVM has.
    # (On x86-64 there were 8 more while each element's address was asked whether it is null: the
    # debugger stopped at that, which is gone.)
    least = max(200 if host.MAC else 155, sum(map(len, shown(folder, "llvm", "-Copt-level=3").values())) * 9 // 10)
    for how in (["-Copt-level=1"], ["-Copt-level=2"], ["-Copt-level=3"], ["-Copt-level=3", "-Clto=fat"]):
        found = shown(folder, "native", native, *how)
        wrong = {k: bad for k, v in found.items() if k in truth and (bad := {x for x in v if not any(partly(x, t) for t in truth[k])})}
        count = sum(map(len, found.values()))
        if wrong or count < least:
            raise SystemExit(f"{how}: {count} values, at least {least} wanted; never so without optimization: {wrong}")
        print(" ".join(how) + f": {count} values of variables at every line, none wrong")
