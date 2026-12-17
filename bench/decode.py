"""Compare thread CPU for 256 Brotli decodes with verification outside the timer."""

import argparse
import csv
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from statistics import median

root = Path(__file__).resolve().parents[1]
build = root.parent / "out/rustc"
target = "aarch64-apple-darwin"
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--profile", choices=("debug", "release", "both"), default="both")
parser.add_argument("--level", type=int, choices=(2, 3), default=3)
parser.add_argument(
    "--codegen-units", type=int, help="set codegen units per crate on both compilers and profiles"
)
parser.add_argument("--pairs", type=int, default=41)
parser.add_argument("--out", type=Path, default=build / "decode.csv")
args = parser.parse_args()
if args.pairs < 1:
    parser.error("pairs must be positive")
if args.codegen_units is not None and args.codegen_units < 1:
    parser.error("codegen units must be positive")
base = {
    k: v
    for k, v in os.environ.items()
    if not k.startswith(("SG_", "CARGO_PROFILE_", "DECLARATIVE_"))
}
for key in (
    "CARGO_INCREMENTAL",
    "RUSTC",
    "RUSTC_WRAPPER",
    "RUSTC_WORKSPACE_WRAPPER",
    "CARGO_ENCODED_RUSTFLAGS",
):
    base.pop(key, None)
base["SDKROOT"] = subprocess.check_output([root / "tools/sdk.sh"], text=True).strip()
base["RUSTFLAGS"] = "-Csave-temps"
base["CARGO_PROFILE_RELEASE_OPT_LEVEL"] = str(args.level)
if args.codegen_units is not None:
    for profile_name in ("DEV", "RELEASE"):
        base[f"CARGO_PROFILE_{profile_name}_CODEGEN_UNITS"] = str(args.codegen_units)
units = args.codegen_units or "default"


def compile_example(folder, arm, profile):
    log = folder / "trace.tsv"
    env = dict(base, CARGO_TARGET_DIR=str(folder))
    if arm == "stock":
        cmd = ["cargo", "+" + (root / "nightly").read_text().strip()]
    else:
        env.update(SG_ONLY="1", SG_LOG=str(log))
        cmd = [root / "cargo-stogir"]
    cmd.extend(["build", "--example", "decode", "--locked", "--offline", "-j2"])
    if profile == "release":
        cmd.append("--release")
    subprocess.run(cmd + ["--target", target], cwd=root / "examples/brotli", env=env, check=True)
    artifact = folder / target / profile
    if arm == "stogir":
        audit = [sys.executable, root / "tools/audit.py", artifact / "build", log]
        report = json.loads(subprocess.check_output(audit))
        if report["stogir"] != report["objects"]:
            raise SystemExit(f"Expected all target units to use Stogir. {report}")
        print(f"{report['objects']} native target objects")
    return artifact / "examples/decode"


profiles = ["debug", "release"] if args.profile == "both" else [args.profile]
samples = []
with tempfile.TemporaryDirectory(dir=build) as tmp:
    arms = ["stock", "stogir"]
    for profile in profiles:
        level = args.level if profile == "release" else 0
        binaries = {
            name: compile_example(Path(tmp) / profile / name, name, profile) for name in arms
        }
        pairs = []
        # Discard two complete warm-up pairs and alternate the first binary.
        for i in range(-2, args.pairs):
            pair = {}
            for name in arms if i % 2 == 0 else reversed(arms):
                pair[name] = int(subprocess.check_output([binaries[name]]))
                if pair[name] <= 0:
                    raise SystemExit("Invalid thread CPU time")
            if i >= 0:
                pairs.append((pair["stock"], pair["stogir"]))
                samples.append((profile, level, units, i + 1, *pairs[-1]))
        stock = median(a for a, _ in pairs)
        stogir = median(b for _, b in pairs)
        print(
            f"{profile} -O{level}, codegen-units={units}, "
            f"decoder CPU, stock {stock / 1e6:.3f} ms, "
            f"Stogir {stogir / 1e6:.3f} ms ({stogir / stock - 1:+.1%})"
        )
        print(f"{sum(b < a for a, b in pairs)}/{len(pairs)} pairs faster with Stogir", flush=True)
with args.out.open("w", newline="") as f:
    writer = csv.writer(f, lineterminator="\n")
    writer.writerow(("profile", "opt_level", "codegen_units", "pair", "stock_ns", "stogir_ns"))
    writer.writerows(samples)
