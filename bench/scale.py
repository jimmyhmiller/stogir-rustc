"""Compare stock rustc and Stogir on isolated Tokio and Turbopack checkouts."""

import argparse
import json
import os
import re
import resource
import shutil
import statistics
import subprocess
import tempfile
import time
import tomllib
from collections import Counter
from pathlib import Path

from scale_phases import binary_sizes, summarize

ROOT = Path(__file__).resolve().parents[1]
BENCH = ROOT / "bench"
BUILD = Path(os.environ.get("SG_OUT", ROOT.parent / "out/rustc")).resolve()
CHANNEL = "nightly-2026-08-20"
TARGET = "aarch64-apple-darwin"
NEXT = "2b87c1306e8b275e20b2325361c85e266a23c5a4"
PROFILES = ["debug", "release", "release-off", "release-off-z"]


def environment():
    env = {
        k: v
        for k, v in os.environ.items()
        if (k == "SG_OUT" or not k.startswith(("SG_", "CARGO_PROFILE_", "DECLARATIVE_", "CARGO_BUILD_")))
        and k
        not in {
            "RUSTFLAGS",
            "CARGO_ENCODED_RUSTFLAGS",
            "CARGO_INCREMENTAL",
            "RUSTC_WRAPPER",
            "RUSTC_WORKSPACE_WRAPPER",
            "CARGO_TARGET_DIR",
            "CARGO_TARGET_AARCH64_APPLE_DARWIN_RUSTFLAGS",
        }
    }
    sysroot, backend, sdk = (BUILD / "paths").read_text().splitlines()
    env.update(
        RUSTC=f"{sysroot}/bin/rustc",
        RUSTDOC=f"{sysroot}/bin/rustdoc",
        PATH=f"{sysroot}/bin:" + env["PATH"],
        SDKROOT=sdk,
        CARGO_TERM_COLOR="never",
    )
    cargo = ["rustup", "run", CHANNEL, f"{sysroot}/bin/cargo"]
    return env, cargo, Path(backend).name


def prepare_app(app, next_repo):
    if not next_repo:
        shutil.copytree(ROOT / "examples/tokio", app, ignore=shutil.ignore_patterns("target"))
        return app / "src/main.rs", None
    # Always use a disposable clone. Never apply a benchmark edit to the user's checkout.
    subprocess.run(
        ["git", "clone", "--local", "--no-checkout", "--quiet", next_repo, app], check=True
    )
    subprocess.run(
        [
            "git",
            "sparse-checkout",
            "set",
            "--cone",
            ".cargo",
            "crates",
            "turbopack",
            "scripts/send-trace-to-jaeger",
        ],
        cwd=app,
        check=True,
    )
    subprocess.run(["git", "checkout", "--quiet", "--detach", NEXT], cwd=app, check=True)
    crates = app / "turbopack/crates"
    return crates / "turbopack-cli/src/main.rs", crates / "turbopack-core/src/lib.rs"


def tree(cargo, app, env, package):
    output = subprocess.check_output(
        [
            *cargo,
            "tree",
            "--offline",
            "--locked",
            "--target",
            TARGET,
            "-e",
            "normal,build",
            "--prefix",
            "none",
            "--format",
            "{p}",
            "-p",
            package,
        ],
        text=True,
        cwd=app,
        env=env,
    )
    return sorted({s.removesuffix(" (*)") for s in output.splitlines()})


def cpu():
    usage = resource.getrusage(resource.RUSAGE_CHILDREN)
    return usage.ru_utime + usage.ru_stime


def run(cmd, cwd, env, timeout, log=None):
    before = cpu()
    start = time.perf_counter()
    proc = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, timeout=timeout, check=False)
    timing = {"wall_s": time.perf_counter() - start, "cpu_s": cpu() - before}
    if log is not None:
        log.write_bytes(proc.stdout + proc.stderr)
    if proc.returncode:
        raise RuntimeError(
            f"{cmd} exited {proc.returncode}\n{proc.stderr[-3000:].decode(errors='replace')}"
        )
    return timing, proc.stdout.decode(), proc.stderr.decode()


def fixture(directory, leaves=256):
    directory.mkdir()
    (directory / "package.json").write_text('{"name": "scale-test", "private": true}\n')
    values = {}
    for i in range(2 * leaves - 1, 0, -1):
        if i >= leaves:
            source = f"""interface RecordData {{ id: number; label: string; }}
const item: RecordData = {{id: {i}, label: 'module-{i}'}};
export function digest(): number {{
  return (Math.imul(item.id, 65599) + item.label.length) >>> 0;
}}
"""
            value = i * 65599 + len(f"module-{i}")
        else:
            source = f"""import {{ digest as left }} from './part{2 * i}';
import {{ digest as right }} from './part{2 * i + 1}';
export function digest(): number {{
  return (Math.imul(left(), 37) + right() + {i}) >>> 0;
}}
"""
            value = values[2 * i] * 37 + values[2 * i + 1] + i
        values[i] = value & 0xFFFFFFFF
        (directory / f"part{i}.ts").write_text(source)
    (directory / "index.ts").write_text("import {digest} from './part1';\nconsole.log(digest());\n")
    return str(values[1])


def exercise(binary, env, folder, expected, marker=""):
    if binary.name == "turbopack-cli":
        dist = folder / "dist"
        if dist.exists():
            shutil.rmtree(dist)
        timing, _, err = run(
            [binary, "build", "--target", "node", "--worker-threads", "4", "index.ts"],
            folder,
            env,
            120,
        )
        # Execute each freshly emitted bundle. Keep validation out of the measured interval.
        result = subprocess.check_output(
            ["node", "dist/index.entry.js"], cwd=folder, env=env, text=True, timeout=30
        )
    else:
        timing, result, err = run([binary], folder, env, 120)
    if result.strip() != expected or err.strip() != marker:
        raise RuntimeError(f"Bad result for {binary}: {result[:200]!r} {err[:500]!r}")
    return timing


def edit(source, old, new):
    text = source.read_text()
    if text.count(old) != 1:
        raise ValueError(f"Edit site changed in {source}")
    source.write_text(text.replace(old, new))


def sample(options, work, files, env, cargo, backend, profile, arm, pair, audit):
    app = work / "app"
    main, core = files
    package = "turbopack-cli" if core else "check-tokio"
    release = profile != "debug"
    settings = dict(env)
    config = []
    if profile in ("release-off", "release-off-z"):
        settings["CARGO_PROFILE_RELEASE_LTO"] = "off"
    if profile == "release-off-z":
        # This is a separate coverage check. Leave the measured profiles intact.
        manifest = tomllib.loads((app / "Cargo.toml").read_text())
        for crate, override in manifest["profile"]["release"]["package"].items():
            if override.get("opt-level") == "s":
                config += ["--config", f'profile.release.package."{crate}".opt-level="z"']
    if arm == "stock":
        config += [
            "-Zhost-config",
            "-Ztarget-applies-to-host",
            "--config",
            "target-applies-to-host=false",
        ]
    else:
        settings["SG_HOST"] = "1"
        settings["SG_FORCE_LLVM" if arm == "forced" else "SG_ONLY"] = "1"
        if arm == "tuned":
            settings["DECLARATIVE_SMALL"] = str(options.inline_control)
    if arm != "stock" and backend != (BUILD / "paths").read_text().splitlines()[1].split("/")[-1]:
        raise RuntimeError("Backend changed while benchmarking")
    name = f"{package}-{profile}-{pair}-{arm}"
    out = options.out
    if audit:
        log = out / (name + "-units.tsv")
        settings.update(SG_LOG=str(log), SG_PHASES=str(out / (name + "-phases.tsv")))
        config += ["--config", f'target.{TARGET}.rustflags=["-Csave-temps"]']
        config += ["--config", 'host.rustflags=["-Csave-temps"]']
    if options.phases:
        traces = out / (name + "-traces")
        traces.mkdir()
        settings["RUSTC_WRAPPER"] = str(work / "trace")
        settings["SG_TRACE_HOST"] = "1"
    cmd = [
        *(cargo if arm == "stock" else [ROOT / "cargo-stogir"]),
        *config,
        "build",
        "--locked",
        "--offline",
        "--target",
        TARGET,
        "-j",
        str(options.jobs),
        "-p",
        package,
        "--bin",
        package,
    ]
    if release:
        cmd.append("--release")
    print(time.strftime("%H:%M:%S"), "starting", name, flush=True)
    with tempfile.TemporaryDirectory(dir=work) as directory:
        target = Path(directory) / "target"
        settings["CARGO_TARGET_DIR"] = str(target)
        bin_dir = target / TARGET / ("release" if release else "debug")
        binary = bin_dir / package
        folder = Path(directory) / "input"
        if core:
            expected = fixture(folder)
        else:
            folder.mkdir()
            expected = "262144 frames, 67108864 bytes, sum 34359607296"
        row = {"profile": profile, "pair": pair, "arm": arm, "load": os.getloadavg()[0]}

        def build(stage):
            if options.phases:
                folder = traces / stage
                folder.mkdir()
                settings.update(SG_PHASE_DIR=str(folder), SG_LOG=str(folder / "units.log"))
                origin = time.clock_gettime_ns(time.CLOCK_MONOTONIC)
            duration, _, stderr = run(cmd, app, settings, 3600, out / (name + "-" + stage + ".log"))
            crates = re.findall(r"^\s*Compiling (\S+)", stderr, re.MULTILINE)
            if package not in crates or (stage == "core" and "turbopack-core" not in crates):
                raise RuntimeError(f"Expected a real {stage} rebuild of {package} in {name}")
            row[stage] = {**duration, "compiled": len(crates)}
            print(
                time.strftime("%H:%M:%S"),
                name,
                stage,
                len(crates),
                "builds",
                round(duration["wall_s"], 3),
                "s wall",
                round(duration["cpu_s"], 3),
                "s CPU",
                flush=True,
            )
            if options.phases:
                row.setdefault("phases", {})[stage] = {
                    **summarize(folder, origin, duration, package, arm, stage),
                    **binary_sizes(binary, env),
                }

        build("clean")
        row["bytes"] = binary.stat().st_size
        exercise(binary, env, folder, expected)
        if audit:
            result = coverage(out, name, bin_dir, log, env, work)
            if {"s", "z"}.intersection(result["levels"]):
                result["linked"] = binary_sizes(binary, env)
            if profile == "release-off-z":
                levels = result["levels"]
                if "s" in levels or not levels.get("z"):
                    raise ValueError("The size override did not reach the whole graph")
            return result
        if options.phases:
            if options.keep_binaries and pair == 1:
                shutil.copy2(binary, traces / package)
            if not core:
                return row
        else:
            row["runs"] = [exercise(binary, env, folder, expected) for _ in range(options.runs)]
            row["run"] = {
                k: statistics.median(r[k] for r in row["runs"]) for k in ("wall_s", "cpu_s")
            }
        source = main.read_bytes()
        lib = core.read_bytes() if core else None
        try:
            if core:
                edit(
                    main,
                    "fn main() {",
                    'fn main() {\n    eprintln!("edit {}", turbopack_core::PROJECT_FILESYSTEM_NAME_STR);',
                )
            else:
                edit(main, "async fn main() {", 'async fn main() {\n    eprintln!("edit project");')
            build("edit")
            exercise(binary, env, folder, expected, "edit project")
            if core:
                edit(
                    core,
                    'PROJECT_FILESYSTEM_NAME_STR: &str = "project";',
                    'PROJECT_FILESYSTEM_NAME_STR: &str = "scale-project";',
                )
                build("core")
                exercise(binary, env, folder, expected, "edit scale-project")
        finally:
            main.write_bytes(source)
            if core:
                core.write_bytes(lib)
        return row


def coverage(out, name, bin_dir, log, env, work):
    units = {}
    host_dir = bin_dir.parents[1] / bin_dir.name
    for line in log.read_text().splitlines():
        emitter, filename, _, size, ir, level, reason = line.split("\t", 6)
        obj = Path(filename)
        if obj in units or emitter != "stogir" or reason:
            raise ValueError(f"Bad or duplicate emission record for {obj}")
        units[obj] = {
            "kind": "host" if obj.is_relative_to(host_dir) else "target",
            "crate": obj.parents[2].name,
            "unit": obj.name,
            "emitter": emitter,
            "ir": int(ir),
            "level": level,
            "reason": reason.split(":")[0],
        }
        if level in ("s", "z"):
            sizes = binary_sizes(obj, env, relocatable=True)
            if sizes["binary_bytes"] != int(size):
                raise ValueError(f"Object size differs from the Stogir trace for {obj}")
            units[obj]["sizes"] = sizes
    if not units:
        raise RuntimeError("No emission records")
    objects = set()
    for root in (host_dir, bin_dir):
        found = set((root / "build").glob("*/*/out/*.rcgu.o"))
        if not found:
            raise ValueError(f"No saved objects under {root}")
        objects.update(found)
    if objects != set(units) or any(not p.with_suffix(".bc").is_file() for p in objects):
        raise ValueError("Saved host and target objects, final bitcode and trace do not agree")
    # Independently compare the importer against rustc's unoptimized input.
    earlier = [p for p in units if p.with_suffix(".no-opt.bc").is_file()]
    # rustc synthesizes the allocator shim separately, without a
    # .no-opt.bc file. Identify it by its actual exported symbol.
    for p in set(units) - set(earlier):
        symbols = subprocess.check_output(
            ["llvm-nm", "--defined-only", p.with_suffix(".bc")], env=env, text=True
        )
        if units[p]["level"] != "0" or "___rust_no_alloc_shim_is_unstable" not in symbols:
            raise RuntimeError(f"No pre-optimization bitcode for {p}")
    helper = work / "count-ir"
    include = subprocess.check_output(["llvm-config", "--includedir"], env=env, text=True).strip()
    lib = Path(env["RUSTC"]).parents[1] / "lib"
    subprocess.run(
        [
            "clang++",
            "-O2",
            "-std=c++20",
            f"-I{include}",
            BENCH / "count-ir.cpp",
            f"-L{lib}",
            "-lLLVM",
            f"-Wl,-rpath,{lib}",
            "-o",
            helper,
        ],
        env=env,
        check=True,
    )
    raw = subprocess.check_output(
        [helper],
        env=env,
        text=True,
        input="".join(str(p.with_suffix(".no-opt.bc")) + "\n" for p in earlier),
    )
    for obj, count in zip(earlier, map(int, raw.splitlines()), strict=True):
        data = units[obj]
        if count != data["ir"]:
            raise RuntimeError(f"Different instruction count for {obj}")

    (out / (name + "-coverage.json")).write_text(json.dumps(list(units.values()), indent=2) + "\n")
    native = [r for r in units.values() if r["emitter"] == "stogir"]
    levels = Counter(r["level"] for r in native)
    phase_log = out / (name + "-phases.tsv")
    phases = Counter(line.split("\t")[2] for line in phase_log.read_text().splitlines())
    if phases["stogir"] != len(native) or any(
        phases[k] for k in ("pre", "post", "index", "serialize", "import", "llvm_emit", "decline")
    ):
        raise RuntimeError(f"Unexpected pipeline in {name}: {phases}")
    return {
        "objects": len(units),
        "native": len(native),
        "ir": sum(r["ir"] for r in units.values()),
        "native_ir": sum(r["ir"] for r in native),
        "host_objects": sum(r["kind"] == "host" for r in native),
        "host_ir": sum(r["ir"] for r in native if r["kind"] == "host"),
        "levels": dict(levels),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", choices=["tokio", "turbopack"])
    parser.add_argument("--next", type=Path, help="local Next.js git repository containing " + NEXT)
    parser.add_argument("--out", type=Path, required=True, help="new output directory")
    parser.add_argument(
        "--profiles",
        choices=PROFILES,
        nargs="+",
        help="Turbopack release-off is paired. Its ThinLTO release is stock-only. "
        "Use release-off-z with --audit to check z on the size-optimized packages.",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--audit", action="store_true", help="separate untimed emitter audit")
    mode.add_argument(
        "--phases", action="store_true", help="trace clean builds and Turbopack edits"
    )
    mode.add_argument(
        "--inline-control",
        type=int,
        metavar="LIMIT",
        help="compare strict Stogir with and without a DECLARATIVE_SMALL override",
    )
    parser.add_argument(
        "--keep-binaries",
        action="store_true",
        help="retain the first traced pair's clean binaries for runtime controls",
    )
    parser.add_argument("--pairs", type=int, default=4)
    parser.add_argument("--runs", type=int, default=5)
    parser.add_argument("-j", "--jobs", type=int, default=10)
    args = parser.parse_args()
    if (args.project == "turbopack") != bool(args.next):
        parser.error("Supply --next only for turbopack")
    if args.keep_binaries and not args.phases:
        parser.error("Use --keep-binaries with --phases")
    if args.inline_control is not None and args.inline_control < 0:
        parser.error("The inline limit must be nonnegative")
    if min(args.pairs, args.runs, args.jobs) < 1:
        parser.error("Pairs, program runs and Cargo jobs must be positive")
    profiles = args.profiles or (["debug", "release-off"] if args.next else ["debug", "release"])
    if "release-off-z" in profiles and not (args.next and args.audit):
        parser.error("Use release-off-z only for a Turbopack coverage audit")
    if (
        args.next
        and "release" in profiles
        and (args.audit or args.phases or args.inline_control is not None)
    ):
        parser.error("The ThinLTO reference is only available for uninstrumented stock runs")
    if len(set(profiles)) != len(profiles):
        parser.error("Duplicate profiles")
    args.out = args.out.resolve()
    args.out.mkdir(parents=True)
    env, cargo, backend = environment()
    with tempfile.TemporaryDirectory(dir=args.out) as tmp:
        work = Path(tmp)
        files = prepare_app(work / "app", args.next)
        if args.phases:
            subprocess.run(
                ["clang", "-O2", BENCH / "compiler.c", "-o", work / "trace"],
                check=True,
                env=env,
            )
        package = "turbopack-cli" if args.next else "check-tokio"
        packages = tree(cargo, work / "app", env, package)
        (args.out / "tree.txt").write_text("\n".join(packages) + "\n")
        info = {
            "package": package,
            "profiles": profiles,
            "revision": NEXT if args.next else None,
            "channel": CHANNEL,
            "target": TARGET,
            "backend": backend,
            "host_backend": True,
            "packages": len(packages),
            "jobs": args.jobs,
            "audit": args.audit,
            "phases": args.phases,
            "inline_control": args.inline_control,
            "runs": 0 if args.audit or args.phases else args.runs,
            "pairs": args.pairs if not args.audit else 0,
            "compiler": subprocess.check_output(
                [env["RUSTC"], "-Vv"], text=True, env=env
            ).splitlines(),
        }
        (args.out / "metadata.json").write_text(json.dumps(info, indent=2) + "\n")
        print(package, len(packages), "packages", backend, flush=True)
        with (args.out / "rows.jsonl").open("x") as rows:
            for index in range(1 if args.audit else args.pairs):
                for offset, profile in enumerate(profiles):
                    arms = ["forced" if args.phases else "stock", "stogir"]
                    if args.inline_control is not None:
                        arms = ["stogir", "tuned"]
                    if args.next and profile == "release":
                        # The project explicitly requests ThinLTO. Only stock
                        # rustc runs this reference. No fallback measurements.
                        arms = ["stock"]
                    if (index + offset) % 2:
                        arms.reverse()
                    for arm in ["stogir"] if args.audit else arms:
                        row = sample(
                            args,
                            work,
                            files,
                            env,
                            cargo,
                            backend,
                            profile,
                            arm,
                            index + 1,
                            args.audit,
                        )
                        if args.audit:
                            row["profile"] = profile
                            print(row, flush=True)
                        print(json.dumps(row), file=rows, flush=True)


if __name__ == "__main__":
    main()
