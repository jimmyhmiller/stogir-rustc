"""Compare stock rustc and Stogir on published crates: building each one's own tests, and running them.

For each crate of a project's dependencies and each profile: a clean build of its
tests and everything they need by each compiler (elapsed and CPU time), one more
traced (CPU spent optimizing and generating code; LLVM through the plugin, so that
both are measured alike), and the programs built, run in turn on one thread. Only
programs that take some time and end alike say anything about how fast the code is.
A crate whose tests stock rustc cannot build as published is built without them.
Each is built several times, the compilers in turn, and the quickest build counts.
With --compile the programs are not run.
One JSON row for each crate and profile; --report sums up such a file.
"""

import argparse
import json
import math
import re
import shutil
import statistics
import subprocess
import time
import tomllib
from pathlib import Path

from compare import backend_cpu
from scale import ROOT, TARGET, environment, run

parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
parser.add_argument("crates", nargs="*", help="only these")
parser.add_argument("--project", type=Path, default=ROOT / "test/coverage/top")
parser.add_argument("--profiles", nargs="+", default=["release", "dev"], choices=("release", "dev"))
parser.add_argument("--work", type=Path, default=ROOT.parent / "out/top-bench")
parser.add_argument("--runs", type=int, default=5)
parser.add_argument("--builds", type=int, default=3)
parser.add_argument("--compile", action="store_true", help="only how long compiling takes")
parser.add_argument("-j", "--jobs", type=int, default=8)
parser.add_argument("--least", type=float, default=0.02, help="seconds of CPU a program takes to count")
parser.add_argument("--report", action="store_true", help="only sum up what is in --work")
args = parser.parse_args()
args.work = args.work.resolve()
rows = args.work / "rows.jsonl"
ARMS = ("stock", "stogir")


def sources(env):
    """The direct dependencies' published sources, in the project's order."""
    wanted = list(tomllib.loads((args.project / "Cargo.toml").read_text())["dependencies"])
    meta = json.loads(subprocess.check_output(
        ["cargo", "metadata", "--format-version=1", "--locked"], cwd=args.project, env=env))
    top = next(n for n in meta["resolve"]["nodes"] if n["id"] == meta["resolve"]["root"])
    direct = {d["pkg"] for d in top["deps"]}
    found = {p["name"]: (p["version"], Path(p["manifest_path"]).parent) for p in meta["packages"] if p["id"] in direct}
    return [(name, *found[name]) for name in wanted if name in found and (not args.crates or name in args.crates)]


def build(folder, profile, arm, tests, traced=False):
    """The time of a clean build, and the test programs it made, by name."""
    env, cargo, _ = environment()
    target, trace = args.work / "target", args.work / "phases.tsv"
    shutil.rmtree(target, ignore_errors=True)
    env.update(CARGO_TARGET_DIR=str(target), RUSTC_BOOTSTRAP="1", CARGO_TERM_COLOR="never")
    if arm == "stock" and not traced:
        cmd = [*cargo, "-Zhost-config", "-Ztarget-applies-to-host", "--config", "target-applies-to-host=false"]
    else:
        env["SG_HOST"] = "1"
        env["SG_FORCE_LLVM" if arm == "stock" else "SG_ONLY"] = "1"
        cmd = [ROOT / "cargo-stogir"]
    if traced:
        trace.unlink(missing_ok=True)
        # All of a unit's work is then on the thread whose time is taken.
        env.update(SG_PHASES=str(trace), DECLARATIVE_THREADS="1")
    cmd += [*(["test", "--tests", "--no-run"] if tests else ["build", "--lib"]), "--offline", "--target", TARGET, "-j", str(args.jobs), "--message-format=json",
            "--profile=" + {"dev": "test" if tests else "dev"}.get(profile, profile)]
    timing, out, _ = run(list(map(str, cmd)), folder, env, 3600)
    if traced:
        return backend_cpu(trace, arm), {}
    programs = {}
    for line in out.splitlines():
        told = json.loads(line) if line.startswith("{") else {}
        if told.get("executable") and told["profile"]["test"]:
            programs[f"{told['target']['kind'][0]} {told['target']['name']}"] = Path(told["executable"])
    return timing, programs


def once(program, folder):
    """One run's cycles, instructions and CPU time, and how it ended."""
    env, _, _ = environment()
    env.update(RUST_TEST_THREADS="1", CARGO_MANIFEST_DIR=str(folder), RUST_BACKTRACE="0")
    try:
        p = subprocess.run(["/usr/bin/time", "-l", program], cwd=folder, env=env, capture_output=True, text=True, errors="replace",
                           stdin=subprocess.DEVNULL, timeout=300, check=False)
    except subprocess.TimeoutExpired:
        return None, "timeout"
    said = re.search(r"([\d.]+) real\s+([\d.]+) user\s+([\d.]+) sys", p.stderr)
    number = lambda what: int(m[1]) if (m := re.search(rf"(\d+)\s+{what}", p.stderr)) else 0
    if not said:
        return None, p.returncode
    return {"cpu": float(said[2]) + float(said[3]), "cycles": number("cycles elapsed"), "insts": number("instructions retired")}, p.returncode


def race(kept, folder):
    """The least that each program took in each arm, of those that end alike."""
    found = {}
    for name in sorted(kept["stock"].keys() & kept["stogir"].keys()):
        first = {arm: once(kept[arm][name], folder) for arm in ARMS}
        if first["stock"][1] != first["stogir"][1]:
            found[name] = {"ends": [str(first[arm][1]) for arm in ARMS]}
        elif first["stock"][0] and first["stock"][0]["cpu"] >= args.least:
            taken = {arm: [first[arm][0]] for arm in ARMS}
            for i in range(args.runs - 1):
                for arm in ARMS if i % 2 else ARMS[::-1]:
                    if got := once(kept[arm][name], folder)[0]:
                        taken[arm].append(got)
            found[name] = {arm: {k: min(t[k] for t in taken[arm]) for k in ("cpu", "cycles", "insts")} for arm in ARMS}
    return found


def mean(ratios):
    return math.exp(statistics.fmean(map(math.log, ratios))) if ratios else math.nan


def report():
    read = [json.loads(line) for line in rows.read_text().splitlines()]
    for profile in args.profiles:
        those = [r for r in read if r["profile"] == profile and "failed" not in r]
        if not those:
            continue
        total = lambda what, arm: sum(r[what][arm] if what == "codegen" else r["build"][arm][what] for r in those)
        ratios = sorted((r["codegen"]["stock"] / r["codegen"]["stogir"], r["crate"]) for r in those)
        print(f"{profile}: {len(those)} crates, {sum(not r['tests'] for r in those)} of them without their tests")
        print(f"  codegen CPU {total('codegen', 'stock'):.1f} → {total('codegen', 'stogir'):.1f} s: {total('codegen', 'stock') / total('codegen', 'stogir'):.1f}x; "
              f"by crate {mean([x for x, _ in ratios]):.1f}x, least {', '.join(f'{c} {x:.1f}x' for x, c in ratios[:5])}")
        for what, said in (("cpu_s", "build CPU"), ("wall_s", "build elapsed")):
            print(f"  {said} {total(what, 'stock'):.1f} → {total(what, 'stogir'):.1f} s: {total(what, 'stock') / total(what, 'stogir'):.2f}x")
        ran = [(p["stogir"]["cycles"] / p["stock"]["cycles"], p["stogir"]["insts"] / p["stock"]["insts"], r["crate"], name, p["stock"]["cpu"])
               for r in those for name, p in r["runs"].items() if "ends" not in p and p["stock"]["cycles"]]
        if ran:
            print(f"  {len(ran)} test programs: cycles x{mean([x[0] for x in ran]):.3f}, instructions x{mean([x[1] for x in ran]):.3f} of LLVM's")
            for cycles, insts, crate, name, cpu in sorted(ran, reverse=True)[:12]:
                print(f"    {crate} {name}: cycles x{cycles:.2f}, instructions x{insts:.2f}, {cpu:.2f} s with LLVM")
        for r in those:
            for name, p in r["runs"].items():
                if "ends" in p:
                    print(f"  ENDS OTHERWISE: {r['crate']} {name}: {p['ends']}")
    for r in read:
        if "failed" in r:
            print(f"{r['crate']} {r['profile']}: {r['failed'][-300:]}")


def main():
    env, _, backend = environment()
    args.work.mkdir(parents=True, exist_ok=True)
    done = {(r["crate"], r["profile"]) for r in map(json.loads, rows.read_text().splitlines())} if rows.exists() else set()
    for name, version, source in sources(env):
        folder = args.work / "src" / f"{name}-{version}"
        if not folder.exists():
            shutil.copytree(source, folder, ignore=lambda at, _: ("target", ".cargo-ok") if Path(at) == source else ())
            if "[workspace]" not in (folder / "Cargo.toml").read_text():
                with (folder / "Cargo.toml").open("a") as f:
                    f.write("\n[workspace]\n")
        for profile in args.profiles:
            if (name, profile) in done:
                continue
            row = {"crate": name, "version": version, "profile": profile, "backend": backend, "build": {}, "codegen": {}}
            keep = args.work / "bin"
            shutil.rmtree(keep, ignore_errors=True)
            try:
                subprocess.run(["cargo", "fetch"], cwd=folder, env=env, check=True, capture_output=True)
                kept = {}
                try:
                    build(folder, profile, "stock", True)
                    row["tests"] = True
                except RuntimeError:
                    row["tests"] = False
                taken = {arm: [] for arm in ARMS}
                for i in range(args.builds - 1):
                    for arm in ARMS if i % 2 else ARMS[::-1]:
                        taken[arm].append(build(folder, profile, arm, row["tests"])[0])
                for arm in ARMS:
                    timing, made = build(folder, profile, arm, row["tests"])
                    taken[arm].append(timing)
                    row["build"][arm] = {what: min(t[what] for t in taken[arm]) for what in timing}
                    (keep / arm).mkdir(parents=True)
                    kept[arm] = {}
                    for i, (what, program) in enumerate(made.items()):
                        kept[arm][what] = shutil.copy2(program, keep / arm / str(i))
                row["runs"] = {} if args.compile else race(kept, folder)
                for arm in ARMS:
                    row["codegen"][arm] = build(folder, profile, arm, row["tests"], traced=True)[0]
            except (RuntimeError, SystemExit, subprocess.SubprocessError) as e:
                row = {"crate": name, "profile": profile, "failed": str(e)}
            with rows.open("a") as f:
                print(json.dumps(row), file=f)
            if "failed" in row:
                print(time.strftime("%H:%M:%S"), f"{name} {profile}: failed: {row['failed'][-200:]}", flush=True)
                continue
            b, g = row["build"], row["codegen"]
            ran = [p["stogir"]["cycles"] / p["stock"]["cycles"] for p in row["runs"].values() if "ends" not in p and p["stock"]["cycles"]]
            print(time.strftime("%H:%M:%S"), f"{name:20}{profile:8} build {b['stock']['wall_s']:6.2f} → {b['stogir']['wall_s']:6.2f} s"
                  f"  codegen {g['stock']:6.2f} → {g['stogir']:5.2f} ({g['stock'] / g['stogir']:.1f}x)"
                  + (f"  run cycles x{mean(ran):.3f} of {len(ran)}" if ran else ""), flush=True)
    report()


report() if args.report else main()
