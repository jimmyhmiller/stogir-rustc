"""Attribute the runtime difference between the two Tokio binaries to whole crates."""

import argparse
import csv
import random
import re
import shutil
import statistics
import subprocess
import tempfile
from collections import Counter
from pathlib import Path

from scale import BUILD, ROOT, TARGET, environment, exercise, prepare_app

EXPECTED = "262144 frames, 67108864 bytes, sum 34359607296"
CASES = [
    "stock",
    "stogir",
    "app",
    "deps",
    "one-stock",
    "one-stogir",
    "larger-stogir",
    "one-larger-stogir",
]
PROFILES = ["debug", "release"]

# Cargo calls the wrapper for host tools and compiler queries too. Only
# route the selected target crates through the strict plugin.
WRAPPER = """#!/usr/bin/env python3
import os
import sys
_, rustc, *args = sys.argv
if "--crate-name" in args and "--target" in args and not any(a.startswith("--print") for a in args):
    crate = args[args.index("--crate-name") + 1]
    if (os.environ["CASE"] == "app") == (crate == "check_tokio"):
        args.append(os.environ["NATIVE"])
os.execv(rustc, [rustc, *args])
"""


def compile_case(app, dest, env, cargo, plugin, wrapper, case, profile):
    dest.mkdir()
    trace = dest / "trace"
    with tempfile.TemporaryDirectory(dir=dest) as tmp:
        target = Path(tmp) / "target"
        settings = dict(env, CARGO_TARGET_DIR=str(target), SG_LOG=str(trace), SG_ONLY="1")
        if case in ("app", "deps"):
            settings.update(RUSTC_WRAPPER=str(wrapper), CASE=case, NATIVE=plugin)
        if case.startswith("one-"):
            settings.update(
                CARGO_PROFILE_DEV_CODEGEN_UNITS="1", CARGO_PROFILE_RELEASE_CODEGEN_UNITS="1"
            )
        if "larger" in case:
            # Four times the ordinary inline limit. Only the optimizing
            # pipeline uses it, so debug is a negative control.
            settings["DECLARATIVE_SMALL"] = "160"
        cmd = [ROOT / "cargo-stogir"] if case.endswith("stogir") else cargo
        cmd = [*cmd, "build", "--offline", "--locked", "--target", TARGET, "-j2"]
        if profile == "release":
            cmd.append("--release")
        with (dest / "build.log").open("w") as log:
            subprocess.run(
                cmd, cwd=app, env=settings, stdout=log, stderr=subprocess.STDOUT, check=True
            )
        exe = target / TARGET / profile / "check-tokio"
        exercise(exe, env, dest, EXPECTED)
        shutil.copy2(exe, dest / "check-tokio")
    units = Counter()
    if trace.exists():
        for line in trace.read_text().splitlines():
            emitter, path, *_ = line.split("\t")
            if emitter != "stogir":
                raise ValueError(f"Unexpected emitter in {trace}")
            units[Path(path).parents[2].name] += 1
    if bool(units) == case.endswith("stock"):
        raise ValueError(f"Unexpected routing in {dest}")
    return units


def inspect_binary(binary, env):
    """Count static calls to Rust's byte-sized compare-and-exchange helpers."""
    code = subprocess.check_output(
        ["llvm-objdump", "-d", "--demangle", "--no-show-raw-insn", binary], env=env, text=True
    )
    calls = Counter(
        re.findall(r"\bbl\s+[^\n]*?core::sync::atomic::atomic_compare_exchange(_weak)?::<u8>", code)
    )
    return binary.stat().st_size, calls["_weak"], calls[""]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True, help="new output directory")
    args = parser.parse_args()
    out = args.out.resolve()
    out.mkdir(parents=True)
    env, cargo, backend = environment()
    plugin = "-Zcodegen-backend=" + str(BUILD / "backends" / backend / "strict.dylib")
    app = out / "app"
    prepare_app(app, None)
    wrapper = out / "select.py"
    wrapper.write_text(WRAPPER)
    wrapper.chmod(0o700)
    traces = {}
    for case in CASES:
        for profile in PROFILES:
            dest = out / (profile + "-" + case)
            traces[profile, case] = compile_case(
                app, dest, env, cargo, plugin, wrapper, case, profile
            )
    for profile in PROFILES:
        only = traces[profile, "app"]
        deps = traces[profile, "deps"]
        both = traces[profile, "stogir"]
        if set(only) != {"check-tokio"} or "check-tokio" in deps or only + deps != both:
            raise ValueError(f"Inconsistent {profile} compiler assignments")
        for case in CASES:
            if case.endswith("stogir") and set(traces[profile, case]) != set(both):
                raise ValueError(f"Inconsistent {profile} compiler selection in {case}")
    with (out / "scale-tokio-calls.csv").open("w", newline="") as f:
        writer = csv.writer(f, lineterminator="\n")
        writer.writerow(["profile", "case", "bytes", "weak_u8_calls", "strong_u8_calls"])
        for profile in PROFILES:
            for case in CASES:
                binary = out / (profile + "-" + case) / "check-tokio"
                writer.writerow([profile, case, *inspect_binary(binary, env)])
    rng = random.Random(55251)
    rows = []
    with (out / "scale-tokio-controls.csv").open("w", newline="") as f:
        writer = csv.writer(f, lineterminator="\n")
        writer.writerow(["profile", "round", "case", "wall_ms", "cpu_ms"])
        for index in range(22):
            for profile in PROFILES if index % 2 == 0 else reversed(PROFILES):
                order = CASES.copy()
                rng.shuffle(order)
                for case in order:
                    binary = out / (profile + "-" + case) / "check-tokio"
                    t = exercise(binary, env, out, EXPECTED)
                    if index:
                        row = [
                            profile,
                            index,
                            case,
                            round(1000 * t["wall_s"], 4),
                            round(1000 * t["cpu_s"], 4),
                        ]
                        writer.writerow(row)
                        rows.append(row)
    for profile in PROFILES:
        for case in CASES:
            subset = [r for r in rows if r[0] == profile and r[2] == case]
            print(
                profile, case, *[round(statistics.median(r[i] for r in subset), 3) for i in (3, 4)]
            )


if __name__ == "__main__":
    main()
