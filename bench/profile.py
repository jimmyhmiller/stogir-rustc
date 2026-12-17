#!/usr/bin/env python3
"""Rank target crates by CPU time spent in rustc's LLVM object writer.

Uses an isolated fresh target directory, the installed nightly, the actual
Cargo manifest and a wrapper for per-rustc CPU accounting. For clean-build
wall times use cargo.py, which does not load this profiling wrapper.
"""

import argparse
import json
import os
import resource
import subprocess
import sys
import tempfile
from pathlib import Path
from time import perf_counter

ROOT = Path(__file__).resolve().parents[1]
TARGET = "aarch64-apple-darwin"


def wrap():
    # The /usr/bin/env shebang can strip DYLD_* on macOS.
    args = sys.argv[1:]
    os.environ["DYLD_FALLBACK_LIBRARY_PATH"] = os.environ["SG_PROFILE_LIBS"]
    if "--crate-name" not in args or "--target" not in args:
        os.execv(args[0], args)
    directory = Path(os.environ["SG_PROFILE_DIR"])
    crate = args[args.index("--crate-name") + 1]
    with tempfile.TemporaryDirectory(dir=directory) as tmp:
        trace = Path(tmp) / "emit.tsv"
        os.environ["SG_TIMINGS"] = str(trace)
        # rustc inherits the Cargo jobserver file descriptors. Closing them
        # would change CGU scheduling and the wall time of each crate.
        start = perf_counter()
        proc = subprocess.run(args, check=False, close_fds=False)
        elapsed = (perf_counter() - start) * 1000
        ru = resource.getrusage(resource.RUSAGE_CHILDREN)
        if proc.returncode:
            raise SystemExit(proc.returncode)
        if not trace.exists():
            return  # rustc probes and metadata-only compilations
        rows = [line.split("\t") for line in trace.read_text().splitlines()]
        emitted = sum(int(row[1]) for row in rows) / 1e6
        total = 1000 * (ru.ru_utime + ru.ru_stime)
        if not rows or total <= 0 or len({r[0] for r in rows}) != len(rows):
            raise SystemExit("Invalid emission trace for " + crate)
        record = {
            "crate": crate,
            "version": os.environ.get("CARGO_PKG_VERSION"),
            "objects": len(rows),
            "wall_ms": elapsed,
            "cpu_ms": total,
            "emit_ms": emitted,
            "share_pct": emitted * 100 / total,
        }
        with tempfile.NamedTemporaryFile("w", dir=directory, suffix=".json", delete=False) as out:
            json.dump(record, out)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--profile", choices=("debug", "release", "both"), default="both")
    parser.add_argument("--level", choices=["2", "3"])
    parser.add_argument("-j", "--jobs", type=int, default=2)
    parser.add_argument(
        "--sort",
        choices=["cpu", "share"],
        default="cpu",
        help="rank by object emission CPU time or its share of the crate's compiler CPU",
    )
    parser.add_argument("--out", type=Path)
    options = parser.parse_args()
    manifest = options.manifest.resolve(strict=True)
    if options.jobs < 1:
        parser.error("jobs must be positive")
    env = {k: v for k, v in os.environ.items() if not k.startswith(("SG_", "CARGO_PROFILE_"))}
    for key in (
        "RUSTFLAGS",
        "CARGO_ENCODED_RUSTFLAGS",
        "RUSTC_WORKSPACE_WRAPPER",
        "CARGO_INCREMENTAL",
    ):
        env.pop(key, None)
    if options.level:
        env["CARGO_PROFILE_RELEASE_OPT_LEVEL"] = options.level
    sysroot = subprocess.check_output(
        ["rustc", "+" + (ROOT / "nightly").read_text().strip(), "--print", "sysroot"], text=True
    ).strip()
    profiles = ["debug", "release"] if options.profile == "both" else [options.profile]
    all_records = []
    for profile in profiles:
        level = options.level if profile == "release" else None
        print(f"{profile} -O{level}" if level else profile, flush=True)
        with tempfile.TemporaryDirectory(prefix="stogir-profile-") as tmp:
            d = Path(tmp)
            libs = env.get(
                "DYLD_FALLBACK_LIBRARY_PATH", f"{Path.home()}/lib:/usr/local/lib:/usr/lib"
            )
            env.update(
                CARGO_TARGET_DIR=str(d / "target"),
                SG_PROFILE_DIR=tmp,
                SG_PROFILE_LIBS=sysroot + "/lib:" + libs,
                RUSTC_WRAPPER=str(Path(__file__).resolve()),
                SG_FORCE_LLVM="1",
            )
            command = [
                ROOT / "cargo-stogir",
                "build",
                *(["--release"] if profile == "release" else []),
                "--offline",
                "--locked",
                "--manifest-path",
                manifest,
                "--target",
                TARGET,
                "-j",
                str(options.jobs),
            ]
            subprocess.run(command, cwd=manifest.parent, env=env, check=True)
            records = [json.loads(p.read_text()) for p in d.glob("*.json")]
        if not records:
            raise SystemExit("No target objects passed through the rustc emission hook")
        column = "emit_ms" if options.sort == "cpu" else "share_pct"
        records.sort(key=lambda r: r[column], reverse=True)
        print(
            f"{'crate and version':36} {'objects':>7} {'rustc CPU ms':>13} {'emit CPU ms':>12} {'share':>7}"
        )
        for r in records:
            label = f"{r['crate']} {r['version'] or ''}".rstrip()
            print(
                f"{label:36} {r['objects']:7} {r['cpu_ms']:13.1f} "
                f"{r['emit_ms']:12.1f} {r['share_pct']:6.1f}%"
            )
        all_records.extend(dict(r, profile=profile, level_override=level) for r in records)
    if options.out:
        options.out.write_text(json.dumps(all_records, indent=2) + "\n")


if __name__ == "__main__":
    if "SG_PROFILE_DIR" in os.environ:
        wrap()
    else:
        main()
