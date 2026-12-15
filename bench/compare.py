"""Build whole programs from nothing with stock rustc and with Stogir, then run them.

For each program and profile: clean builds in alternating order (elapsed and CPU
time), one traced build by each compiler (CPU spent optimizing and generating
code; LLVM through the plugin, so that both are measured alike), and runs of
those very binaries in turn. LTO is off for both, as Stogir has none. Every
program's output is compared. One JSON row for each program and profile.
"""

import argparse
import json
import os
import shutil
import statistics
import subprocess
import tempfile
import time
from pathlib import Path

from lab import APPS, LAB, measure
from scale import BENCH, BUILD, ROOT, TARGET, environment, fixture, prepare_app, run
from scale_phases import BACKEND

PROGRAMS = {
    **APPS,
    "rhai": (None, [], "check-rhai", []),
    "syn": (None, [], "check-syn", []),
    "turbopack": ("turbopack-cli", ["--bin", "turbopack-cli"], "turbopack-cli", ["build", "--target", "node", "--worker-threads", "4", "index.ts"]),
}


def clean(app, profile, arm, work, jobs, traced=False):
    env, cargo, _ = environment()
    package, args, binary, _ = PROGRAMS[app]
    source = LAB / "next" if app == "turbopack" else ROOT / "examples" / app
    target = work / "target"
    shutil.rmtree(target, ignore_errors=True)
    env["CARGO_TARGET_DIR"] = str(target)
    env["CARGO_PROFILE_RELEASE_LTO"] = "off"
    if arm == "stock" and not traced:
        cmd = [*cargo, "-Zhost-config", "-Ztarget-applies-to-host", "--config", "target-applies-to-host=false"]
    else:
        env["SG_HOST"] = "1"
        env["SG_FORCE_LLVM" if arm == "stock" else "SG_ONLY"] = "1"
        cmd = [ROOT / "cargo-stogir"]
    if traced:
        shutil.rmtree(work / "trace-out", ignore_errors=True)
        (work / "trace-out").mkdir()
        env.update(RUSTC_WRAPPER=str(work / "trace"), SG_TRACE_HOST="1", SG_PHASE_DIR=str(work / "trace-out"), SG_LOG=str(work / "units.log"))
    cmd += ["build", "--locked", "--offline", "--target", TARGET, "-j", str(jobs), *args, *(["-p", package] if package else [])]
    if profile == "release":
        cmd.append("--release")
    timing, _, _ = run(list(map(str, cmd)), source, env, 3600)
    timing["load"] = os.getloadavg()[0]
    return timing, target / TARGET / profile / binary


def backend_cpu(folder, arm):
    """CPU of the threads that optimized and generated code, in seconds."""
    total, kinds = 0, set()
    for path in folder.glob("*.tsv"):
        for line in path.read_text().splitlines():
            fields = line.split("\t")
            if fields[0] not in ("queries", "compiler", "failed") and fields[2] in BACKEND:
                total += int(fields[5])
                kinds.add(fields[2])
    if not kinds or (arm == "stogir") != (kinds == {"stogir"}):
        raise SystemExit(f"{arm}: traced the wrong backend: {kinds}")
    return total / 1e9


def programs(app, paths, runs, work):
    cwd, expected = None, None
    if app == "turbopack":
        cwd = work / "input"
        shutil.rmtree(cwd, ignore_errors=True)
        expected = fixture(cwd)
    taken, outs = {arm: [] for arm in paths}, set()
    for i in range(runs + 1):
        for arm in (list(paths) if i % 2 else list(paths)[::-1]):
            if cwd:
                shutil.rmtree(cwd / "dist", ignore_errors=True)
            r = measure([paths[arm], *PROGRAMS[app][3]], cwd)
            text = r.pop("out")
            if cwd:
                got = subprocess.check_output(["node", "dist/index.entry.js"], cwd=cwd, text=True).strip()
                if got != expected:
                    raise SystemExit(f"{app} {arm}: bundle printed {got}, not {expected}")
            elif app != "brotli":  # which checks what it decodes, and prints how long that took
                outs.add(text)
            if i:
                taken[arm].append(r)
    if len(outs) > 1:
        raise SystemExit(f"{app}: outputs differ")
    return {arm: {k: {"median": statistics.median(r[k] for r in rs), "min": min(r[k] for r in rs)} for k in rs[0]} for arm, rs in taken.items()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("apps", nargs="*", default=list(PROGRAMS))
    parser.add_argument("--profiles", nargs="+", default=["release", "debug"])
    parser.add_argument("--pairs", type=int, default=3)
    parser.add_argument("--runs", type=int, default=11)
    parser.add_argument("-j", "--jobs", type=int, default=8)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    args.out = args.out.resolve()
    (args.out / "bin").mkdir(parents=True, exist_ok=True)
    env, _, backend = environment()
    print("backend", BUILD, backend[:12], flush=True)
    if "turbopack" in args.apps and not (LAB / "next").exists():
        prepare_app(LAB / "next", os.environ["NEXT"])
    with tempfile.TemporaryDirectory(dir=args.out) as tmp:
        work = Path(tmp)
        subprocess.run(["clang", "-O2", BENCH / "compiler.c", "-o", work / "trace"], check=True, env=env)
        for app in args.apps:
            for profile in args.profiles:
                row = {"app": app, "profile": profile, "backend": backend, "builds": {"stock": [], "stogir": []}, "codegen": {}}
                kept = {}
                for pair in range(args.pairs):
                    for arm in ("stock", "stogir") if pair % 2 else ("stogir", "stock"):
                        timing, binary = clean(app, profile, arm, work, args.jobs)
                        row["builds"][arm].append(timing)
                        kept[arm] = args.out / "bin" / f"{app}-{profile}-{arm}"
                        shutil.copy2(binary, kept[arm])
                row["size"] = {arm: p.stat().st_size for arm, p in kept.items()}
                row["runs"] = programs(app, kept, args.runs, work)
                for arm in ("stock", "stogir"):
                    clean(app, profile, arm, work, args.jobs, traced=True)
                    row["codegen"][arm] = backend_cpu(work / "trace-out", arm)
                with (args.out / "rows.jsonl").open("a") as f:
                    print(json.dumps(row), file=f)
                b = {arm: [statistics.median(t[k] for t in ts) for k in ("wall_s", "cpu_s")] for arm, ts in row["builds"].items()}
                g, r = row["codegen"], row["runs"]
                ratio = lambda k, how="median": r["stogir"][k][how] / r["stock"][k][how]
                print(
                    time.strftime("%H:%M:%S"),
                    f"{app:10}{profile:8} build {b['stock'][0]:7.2f} → {b['stogir'][0]:6.2f} s  CPU {b['stock'][1]:8.2f} → {b['stogir'][1]:7.2f}"
                    f"  codegen {g['stock']:7.2f} → {g['stogir']:6.2f} ({g['stock'] / g['stogir']:.1f}x)"
                    f"  run {r['stock']['wall']['median'] * 1000:.0f} → {r['stogir']['wall']['median'] * 1000:.0f} ms"
                    f"  cpu x{ratio('cpu'):.3f} cycles x{ratio('cycles', 'min'):.3f} insts x{ratio('insts', 'min'):.3f}",
                    flush=True,
                )


if __name__ == "__main__":
    main()
