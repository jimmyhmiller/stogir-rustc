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
parser.add_argument("--pairs", type=int, default=41)
parser.add_argument("--out", type=Path, default=build / "decode.csv")
args = parser.parse_args()
if args.pairs < 1:
    parser.error("pairs must be positive")
base = {
    k: v
    for k, v in os.environ.items()
    if not k.startswith(("SG_", "CARGO_PROFILE_", "DECLARATIVE_"))
}
for key in ("RUSTC", "RUSTC_WRAPPER", "RUSTC_WORKSPACE_WRAPPER", "CARGO_ENCODED_RUSTFLAGS"):
    base.pop(key, None)
base["SDKROOT"] = subprocess.check_output([root / "tools/sdk.sh"], text=True).strip()
base["RUSTFLAGS"] = "-Csave-temps"


def compile_example(folder, arm):
    log = folder / "trace.tsv"
    env = dict(base, CARGO_TARGET_DIR=str(folder))
    if arm == "stock":
        cmd = ["cargo", "+nightly-2026-08-20"]
    else:
        env.update(SG_ONLY="1", SG_LOG=str(log))
        cmd = [root / "cargo-stogir"]
    cmd.extend(["build", "--example", "decode", "--locked", "--offline", "--release"])
    subprocess.run(cmd + ["--target", target], cwd=root / "examples/brotli", env=env, check=True)
    release = folder / target / "release"
    if arm == "stogir":
        audit = [sys.executable, root / "tools/audit.py", release / "build", log]
        report = json.loads(subprocess.check_output(audit))
        if report["stogir"] != report["objects"]:
            raise SystemExit(f"Expected all target units to use Stogir. {report}")
        print(f"{report['objects']} native target objects")
    return release / "examples/decode"


samples = []
with tempfile.TemporaryDirectory(dir=build) as tmp:
    arms = ["stock", "stogir"]
    binaries = {name: compile_example(Path(tmp) / name, name) for name in arms}
    # Discard the first two full pairs and alternate execution order after each pair.
    for i in range(-2, args.pairs):
        pair = {}
        for name in arms if i % 2 == 0 else reversed(arms):
            pair[name] = int(subprocess.check_output([binaries[name]]))
            if pair[name] <= 0:
                raise SystemExit("Invalid thread CPU time")
        if i >= 0:
            samples.append((i + 1, pair["stock"], pair["stogir"]))

with args.out.open("w", newline="") as f:
    writer = csv.writer(f, lineterminator="\n")
    writer.writerow(("pair", "stock_ns", "stogir_ns"))
    writer.writerows(samples)
stock = median(row[1] for row in samples)
stogir = median(row[2] for row in samples)
print(f"stock {stock / 1e6:.3f} ms, Stogir {stogir / 1e6:.3f} ms ({stogir / stock - 1:+.1%})")
print(f"{sum(b < a for _, a, b in samples)}/{len(samples)} pairs faster with Stogir")
