"""Paired clean and edit builds with stock rustc and the in-process backend.

Each sample gets its own target directory. Check outputs before retaining a
sample. Run a separate instrumented build for coverage so disk logging and
saved bitcode never distort only one arm's compile time.
"""

import argparse
import hashlib
import json
import os
import resource
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from statistics import median
from time import perf_counter

root = Path(__file__).resolve().parents[1]
build = root.parent / "out" / "rustc"
target = "aarch64-apple-darwin"
channel = (root / "nightly").read_text().strip()
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("crate", choices=["cargo-demo", "corpus", "brotli", "regex"])
parser.add_argument("--profile", choices=("debug", "release", "both"), default="both")
parser.add_argument("--pairs", type=int, default=9)
parser.add_argument("--runs", type=int, default=5, help="runtime samples per clean build")
parser.add_argument("-j", "--jobs", type=int, default=2)
parser.add_argument(
    "--codegen-units", type=int, help="set codegen units per crate on both compilers and profiles"
)
parser.add_argument("--out", type=Path)
parser.add_argument("--level", type=int, choices=(2, 3), help="override Cargo's release opt level")
parser.add_argument(
    "--edit-decoder",
    action="store_true",
    help="measure a source edit to a local copy of brotli-decompressor instead of the caller",
)
parser.add_argument(
    "--phase-pairs",
    type=int,
    default=3,
    help="separate instrumented pairs measuring per-worker object emission",
)
parser.add_argument("--strict", action="store_true")
parser.add_argument(
    "--force-comparison",
    action="store_true",
    help="also measure the adapter delegating all native work to LLVM",
)
args = parser.parse_args()
if args.edit_decoder and args.crate != "brotli":
    parser.error("--edit-decoder requires the brotli application")
if args.phase_pairs < 0:
    parser.error("phase pairs cannot be negative")
if min(args.pairs, args.runs, args.jobs) < 1:
    parser.error("pairs, runs and jobs must be positive")
if args.codegen_units is not None and args.codegen_units < 1:
    parser.error("codegen units must be positive")
aliases = {
    "cargo-demo": "check-cargo",
    "corpus": "roundtrip",
    "brotli": "check-brotli",
    "regex": "check-regex",
}
arms = ["stock", "stogir"]
if args.force_comparison:
    arms.append("forced")
base = {
    k: v
    for k, v in os.environ.items()
    if not k.startswith(("SG_", "CARGO_PROFILE_", "DECLARATIVE_"))
}
for key in (
    "RUSTFLAGS",
    "RUSTC",
    "RUSTC_WRAPPER",
    "RUSTC_WORKSPACE_WRAPPER",
    "CARGO_ENCODED_RUSTFLAGS",
    "CARGO_INCREMENTAL",
):
    base.pop(key, None)
base["SDKROOT"] = subprocess.check_output([root / "tools/sdk.sh"], text=True).strip()
sysroot = Path(
    subprocess.check_output(["rustc", "+" + channel, "--print", "sysroot"], text=True).strip()
)
base["PATH"] = str(sysroot / "bin") + os.pathsep + base["PATH"]
base["RUSTC"] = str(sysroot / "bin/rustc")
if args.level is not None:
    base["CARGO_PROFILE_RELEASE_OPT_LEVEL"] = str(args.level)
if args.codegen_units is not None:
    for profile_name in ("DEV", "RELEASE"):
        base[f"CARGO_PROFILE_{profile_name}_CODEGEN_UNITS"] = str(args.codegen_units)
expected = {}
out = args.out or build / (args.crate + "-times.json")
metadata = {
    "crate": args.crate,
    "edit": "decoder" if args.edit_decoder else "caller",
    "jobs": args.jobs,
    "codegen_units": args.codegen_units,
    "channel": channel,
    "compiler": subprocess.check_output([base["RUSTC"], "-Vv"], text=True).splitlines(),
}


def cpu_time():
    ru = resource.getrusage(resource.RUSAGE_CHILDREN)
    return (ru.ru_utime + ru.ru_stime) * 1000


def command(cmd, cwd, env, times, key):
    cpu = cpu_time()
    t = perf_counter()
    p = subprocess.run(cmd, cwd=cwd, env=env, check=False, capture_output=True)
    times[key + "_wall_ms"] = (perf_counter() - t) * 1000
    times[key + "_cpu_ms"] = cpu_time() - cpu
    if p.returncode or b"warning:" in p.stderr:
        raise SystemExit(p.stderr.decode(errors="replace"))
    return p.stdout


def replace_once(source, old, new):
    text = source.read_text()
    if text.count(old) != 1:
        raise SystemExit(f"Expected exactly one occurrence of {old!r} in {source.name}")
    source.write_text(text.replace(old, new))


def local_decoder(app, env):
    # Only edit the copy. Have Cargo resolve the path override before
    # starting the clock and ensure it did not change dependency versions.
    cmd = [str(sysroot / "bin/cargo"), "metadata", "--quiet", "--offline", "--format-version=1"]

    def packages(extra):
        info = json.loads(subprocess.check_output(cmd + extra, cwd=app, env=env))
        return {(p["name"], p["version"]): Path(p["manifest_path"]) for p in info["packages"]}

    before = packages(["--locked"])
    dep = ("brotli-decompressor", "5.0.0")
    decoder = app.parent / "decoder"
    shutil.copytree(before[dep].parent, decoder, ignore=shutil.ignore_patterns("target"))
    # The published 5.0.0 source tests this cfg, but its manifest omits
    # it. Cargo checks local paths more strictly than registry sources.
    # Declare the expected value without activating it or silencing lints.
    with (decoder / "Cargo.toml").open("a") as manifest:
        manifest.write(
            "\n[lints.rust]\n"
            'unexpected_cfgs = { level = "warn", '
            "check-cfg = ['cfg(feature, values(\"no-stdlib-ffi-binding\"))'] }\n"
        )
    with (app / "Cargo.toml").open("a") as manifest:
        manifest.write('\n[patch.crates-io]\nbrotli-decompressor = { path = "../decoder" }\n')
    after = packages([])
    if before.keys() != after.keys() or not after[dep].samefile(decoder / "Cargo.toml"):
        raise SystemExit("Expected only a local path override for the pinned decoder")
    # Exercise the public result as an extra check that the edited code
    # was recompiled, linked and run. This caller stays fixed across the edit.
    source = app / "src/main.rs"
    replace_once(source, "for _ in 0..16 {", "for iteration in 0..16 {")
    anchor = "assert_eq!(info.decoded_size, output.len());"
    replace_once(
        source,
        anchor,
        anchor
        + '\n        if iteration == 0 { println!("{}", std::str::from_utf8(&info.error_string[..7]).unwrap()); }',
    )
    return decoder / "src/state.rs"


def measure(profile, name, n, trace=False, num_objects=None):
    phases = num_objects is not None
    with tempfile.TemporaryDirectory(prefix="timing-", dir=build) as folder:
        d = Path(folder)
        app = d / "app"
        shutil.copytree(
            root / "examples" / args.crate, app, ignore=shutil.ignore_patterns("target")
        )
        tmp = d / "target"
        env = dict(base, CARGO_TARGET_DIR=str(tmp))
        if args.edit_decoder:
            decoder_source = local_decoder(app, env)
        # Include the real launcher in the timed command. Both arms use
        # rustup to set the library path for tools such as rust-objcopy.
        if name == "stock":
            cmd = ["rustup", "run", channel, str(sysroot / "bin/cargo")]
        else:
            cmd = [str(root / "cargo-stogir")]
        if name == "forced":
            env["SG_FORCE_LLVM"] = "1"
        elif name == "stogir" and args.strict:
            env["SG_ONLY"] = "1"
        if phases:
            env["SG_TIMINGS"] = str(d / "phases.tsv")
        if trace:
            env["SG_LOG"] = str(d / "trace.tsv")
            cmd += ["--config", f'target.{target}.rustflags=["-Csave-temps"]']
        cmd += [
            "build",
            "--quiet",
            *(["--release"] if profile == "release" else []),
            "--locked",
            "--offline",
            "-j",
            str(args.jobs),
            "--target",
            target,
        ]
        binary = tmp / target / profile / aliases[args.crate]
        row = {"arm": name, "pair": n, "load": os.getloadavg()}
        command(cmd, app, env, row, "clean")
        row["bytes"] = binary.stat().st_size
        trials = []
        for _ in range(1 if trace or phases else args.runs):
            sample = {}
            result = command([binary], app, env, sample, "run")
            if not result or expected.setdefault("clean", result) != result:
                raise SystemExit(f"wrong result in {name}, {n}")
            trials.append(sample)
        if trace:
            manifest = subprocess.check_output(
                [sys.executable, root / "tools/audit.py", binary.parent / "build", d / "trace.tsv"]
            )
            report = json.loads(manifest)
            if report["bypassed"] or (args.strict and report["fallback"]):
                raise SystemExit(f"missing object coverage: {report}")
            return report
        if phases:
            # Both arms load the exact same plugin. No saved bitcode or
            # per-object logging beyond two clocks around the writer.
            records = {}
            for line in (d / "phases.tsv").read_text().splitlines():
                filename, cpu, wall = line.split("\t")
                file = Path(filename)
                if file.name in records:
                    raise SystemExit("duplicate phase record: " + filename)
                records[file.name] = {
                    "unit": file.name,
                    "cpu_ms": int(cpu) / 1e6,
                    "wall_ms": int(wall) / 1e6,
                }
            if len(records) != num_objects:
                raise SystemExit("object count changed between trace and phase run")
            row["objects"] = list(records.values())
            row["emit_cpu_ms"] = sum(r["cpu_ms"] for r in records.values())
            row["emit_cpu_pct"] = 100 * row["emit_cpu_ms"] / row["clean_cpu_ms"]
            return row
        row["runtime"] = trials
        row.update({k: median(r[k] for r in trials) for k in trials[0]})
        if args.edit_decoder:
            if not expected["clean"].startswith(b"SUCCESS\n"):
                raise SystemExit(f"Unexpected decoder status: {expected['clean']!r}")
            replace_once(decoder_source, r'"SUCCESS\0"', r'"DECODED\0"')
            edited = expected["clean"].replace(b"SUCCESS\n", b"DECODED\n", 1)
        else:
            replace_once(app / "src/main.rs", "fn main() {", 'fn main() {\n    println!("edited");')
            edited = b"edited\n" + expected["clean"]
        command(cmd, app, env, row, "edit")
        if subprocess.check_output([binary], cwd=app, env=env) != edited:
            raise SystemExit(f"wrong edit output for {name}")
        return row


def summarize(data):
    if data["phases"]:
        for key in ("emit_cpu_ms", "emit_cpu_pct"):
            print(
                key,
                {
                    a: round(median(r[key] for r in data["phases"] if r["arm"] == a), 3)
                    for a in ("forced", "stogir")
                },
            )
    for key in (
        "clean_wall_ms",
        "clean_cpu_ms",
        "edit_wall_ms",
        "edit_cpu_ms",
        "run_wall_ms",
        "run_cpu_ms",
        "bytes",
    ):
        vals = {a: [r[key] for r in data["samples"] if r["arm"] == a] for a in arms}
        wins = sum(s < l for s, l in zip(vals["stogir"], vals["stock"]))
        print(key, {a: round(median(v), 3) for a, v in vals.items()}, f"{wins}/{args.pairs} lower")


profiles = ["debug", "release"] if args.profile == "both" else [args.profile]
results = {}


def save():
    out.write_text(json.dumps(dict(metadata, profiles=results), indent=2) + "\n")


for profile in profiles:
    report = measure(profile, "stogir", -1, trace=True)
    print(profile, "target objects", report["stogir"], "/", report["objects"], "native", flush=True)
    results[profile] = {
        "coverage": report,
        "opt_level": (args.level or 3) if profile == "release" else 0,
        "samples": [],
        "phases": [],
    }
metadata["result_sha256"] = hashlib.sha256(expected["clean"]).hexdigest()
for n in range(args.pairs + 1):
    for profile in profiles if n % 2 else reversed(profiles):
        for name in arms if n % 2 else arms[::-1]:
            row = measure(profile, name, n)
            print(
                profile,
                n,
                name,
                *(
                    round(row[key], 2)
                    for key in (
                        "clean_wall_ms",
                        "clean_cpu_ms",
                        "edit_wall_ms",
                        "edit_cpu_ms",
                        "run_cpu_ms",
                    )
                ),
                flush=True,
            )
            if n:
                results[profile]["samples"].append(row)
    if n:
        save()
for n in range(1, args.phase_pairs + 1):
    for profile in profiles:
        data = results[profile]
        for name in ("forced", "stogir") if n % 2 else ("stogir", "forced"):
            data["phases"].append(
                measure(profile, name, n, num_objects=data["coverage"]["objects"])
            )
    save()
for profile, data in results.items():
    print(
        f"{args.crate} {profile} -O{data['opt_level']}, edit {metadata['edit']}, "
        f"jobs={args.jobs}, codegen-units={args.codegen_units or 'default'}"
    )
    summarize(data)
