"""Separate driver startup, metadata, object output and link cost."""

import argparse
import json
import os
import resource
import statistics as stats
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

root = Path(__file__).resolve().parents[1]
build = root.parent / "out/rustc"
parser = argparse.ArgumentParser()
parser.add_argument("--profile", choices=("debug", "release", "both"), default="both")
parser.add_argument("--pairs", type=int, default=15)
parser.add_argument("--out", type=Path, default=build / "stages.json")
parser.add_argument("--backend", type=Path, default=build / "night/libstogir.dylib")
args = parser.parse_args()
if args.pairs < 1:
    parser.error("pairs must be positive")
sysroot = Path(
    subprocess.check_output(
        ["rustc", "+" + (root / "nightly").read_text().strip(), "--print", "sysroot"], text=True
    ).strip()
)
compiler = str(sysroot / "bin/rustc")
base = {k: v for k, v in os.environ.items() if not k.startswith(("SG_", "DECLARATIVE_"))}
base["DYLD_FALLBACK_LIBRARY_PATH"] = os.pathsep.join(
    (
        str(sysroot / "lib"),
        base.get("DYLD_FALLBACK_LIBRARY_PATH", f"{Path.home()}/lib:/usr/local/lib:/usr/lib"),
    )
)
base["SDKROOT"] = subprocess.check_output([root / "tools/sdk.sh"], text=True).strip()
arms = ["stock", "stogir", "forced"]
lib = ["--crate-type=lib", "--crate-name=score", str(root / "examples/cargo-demo/score/src/lib.rs")]
cases = {
    "cfg": ["--print=cfg"],
    "metadata": [*lib, "--emit=metadata"],
    "lib-object": [*lib, "--emit=obj"],
    "bin-object": [str(root / "examples/demo.rs"), "--emit=obj"],
    "bin-link": [str(root / "examples/demo.rs")],
}
records = []


def child():
    use = resource.getrusage(resource.RUSAGE_CHILDREN)
    return 1000 * (use.ru_utime + use.ru_stime)


def trial(profile, arm, name, options, n, folder):
    env = base.copy()
    cmd = [
        compiler,
        *(
            ["-Copt-level=3"]
            if profile == "release"
            else ["-Copt-level=0", "-g", "-Csplit-debuginfo=unpacked"]
        ),
        "-Cembed-bitcode=no",
        "--edition=2021",
        "-Ztime-passes",
        "-Ztime-passes-format=json",
        *options,
        "--out-dir",
        folder,
    ]
    if arm != "stock":
        cmd.append("-Zcodegen-backend=" + str(args.backend.resolve()))
        env["SG_ONLY" if arm == "stogir" else "SG_FORCE_LLVM"] = "1"
    cpu = child()
    start = perf_counter()
    p = subprocess.run(cmd, env=env, cwd=folder, check=False, capture_output=True, text=True)
    row = {
        "arm": arm,
        "case": name,
        "profile": profile,
        "pair": n,
        "wall": 1000 * (perf_counter() - start),
        "cpu": child() - cpu,
    }
    if p.returncode or "warning:" in p.stderr:
        raise SystemExit(p.stderr)
    for line in p.stderr.splitlines():
        if line.startswith("time: {"):
            event = json.loads(line[6:])
            if event["pass"] in {
                "total",
                "LLVM_passes",
                "link",
                "analysis",
                "codegen_crate",
                "finish_ongoing_codegen",
            }:
                # rustc_codegen_ssa starts this clock at the first work
                # dispatch for any backend. It includes waits and overlaps
                # the driver's codegen/join. See breakdown.py for actual
                # LLVM optimizer and writer CPU.
                phase = event["pass"]
                if phase == "LLVM_passes":
                    phase = "backend_worker_span"
                row[phase] = 1000 * event["time"]
    if (
        name == "bin-link"
        and subprocess.check_output([Path(folder) / "demo"]).strip() != b"3696561948022790267"
    ):
        raise SystemExit("bad result")
    return row


with TemporaryDirectory(dir=build) as folder:
    profiles = ["debug", "release"] if args.profile == "both" else [args.profile]
    for profile in profiles:
        print(profile, flush=True)
        for name, options in cases.items():
            for n in range(args.pairs + 1):
                order = arms[n % 3 :] + arms[: n % 3]
                for arm in order if n % 2 == 0 else order[::-1]:
                    row = trial(profile, arm, name, options, n, folder)
                    if n:
                        records.append(row)
            for arm in arms:
                rows = [
                    r
                    for r in records
                    if r["case"] == name and r["arm"] == arm and r["profile"] == profile
                ]
                print(
                    name,
                    arm,
                    {
                        k: round(stats.median(r[k] for r in rows), 3)
                        for k in rows[0]
                        if k not in {"profile", "case", "arm", "pair"} and all(k in r for r in rows)
                    },
                    flush=True,
                )
            args.out.write_text(json.dumps(records, indent=2) + "\n")
