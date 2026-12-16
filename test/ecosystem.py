"""Run published crates' own tests as stock rustc and as Stogir compile them.

A test that ends one way with one compiler and another way with the other is a
failure here; one that fails with both says nothing about either. Tests that
race, and those that others stop from running, are told apart by running each
alone several times: what counts is an end that stock rustc never gives it.
Sources come from Cargo's registry, as published, so some crates have only
their unit tests.
"""

import argparse
import json
import os
import re
import shutil
import subprocess
import tomllib
from pathlib import Path

root = Path(__file__).resolve().parents[1]
channel = "nightly-2026-08-20"
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("crates", nargs="*", help="only these")
parser.add_argument("--project", type=Path, default=root / "test/coverage/popular")
parser.add_argument("--profile", choices=("release", "dev"), action="append")
parser.add_argument("--work", type=Path, default=root.parent / "out/ecosystem")
parser.add_argument("--limit", type=int, default=900, help="seconds for one crate's tests")
parser.add_argument("--out", type=Path)
parser.add_argument("--strict", action="store_true", help="allow no unit to go to LLVM")
args = parser.parse_args()
base = {
    k: v
    for k, v in os.environ.items()
    if k == "SG_OUT" or not k.startswith(("SG_", "CARGO_PROFILE_", "DECLARATIVE_", "RUSTFLAGS"))
}


def sources():
    """Where the direct dependencies' published sources are."""
    wanted = tomllib.loads((args.project / "Cargo.toml").read_text())["dependencies"]
    meta = json.loads(
        subprocess.check_output(
            ["cargo", "+" + channel, "metadata", "--format-version=1", "--locked"],
            cwd=args.project, env=base,
        )
    )
    top = next(n for n in meta["resolve"]["nodes"] if n["id"] == meta["resolve"]["root"])
    direct = {d["pkg"] for d in top["deps"]}
    found = [(p["name"], p["version"], Path(p["manifest_path"]).parent)
             for p in meta["packages"] if p["id"] in direct]
    assert len(found) == len(wanted)
    return sorted(found)


def outcomes(text):
    """Every test's end, by the program it is in, and how the programs ended."""
    found, program = {}, "?"
    for line in text.splitlines():
        if m := re.match(r"\s+Running (.*) \(", line):
            program = m[1]
        elif m := re.match(r"test (.+?)(?: - should panic)? \.\.\. (ok|FAILED|ignored)", line):
            found[f"{program}: {m[1]}"] = m[2]
        elif m := re.search(r"process didn't exit successfully.*\((.*)\)", line):
            found[f"{program}: (program)"] = m[1]
    return found


def run(folder, profile, native, only=None):
    env = dict(base, CARGO_TARGET_DIR=str(args.work / ("stogir" if native else "stock")))
    env["CARGO_TERM_COLOR"] = "never"
    env["RUSTC_BOOTSTRAP"] = "1"
    log = folder / f"{profile}.units"
    log.unlink(missing_ok=True)
    cmd = ["cargo", "+" + channel]
    if native:
        cmd = [root / "cargo-stogir"]
        env["SG_LOG"] = str(log)
        if args.strict:
            env["SG_ONLY"] = "1"
    cmd += ["test", "--tests", "--no-fail-fast", "--profile=" + {"dev": "test"}.get(profile, profile)]
    if only:
        cmd += ["--", "--exact", only]
    try:
        p = subprocess.run(cmd, cwd=folder, env=env, text=True, timeout=args.limit, check=False,
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                           errors="replace")
        text, ended = p.stdout, p.returncode
    except subprocess.TimeoutExpired as e:
        text, ended = (e.stdout or b"").decode(errors="replace"), "timeout"
    if not only:
        (folder / f"{profile}-{'stogir' if native else 'stock'}.txt").write_text(text)
    units = [line.split("\t")[0] for line in log.read_text().splitlines()] if log.exists() else []
    return outcomes(text), ended, units


def alone(folder, profile, key, seen):
    """How a test ended in the whole run, and every way it ends by itself."""
    test = key.split(": ", 1)[1]
    ends = [{end} - {None} for end in seen]
    for native in (False, True) * 5:
        ends[native].add(run(folder, profile, native, test)[0].get(key))
    return ends


results, wrong = [], 0
for name, version, source in sources():
    if args.crates and name not in args.crates:
        continue
    folder = args.work / "src" / f"{name}-{version}"
    if not folder.exists():
        shutil.copytree(source, folder, ignore=shutil.ignore_patterns("target", ".cargo-ok"))
        with open(folder / "Cargo.toml", "a") as f:
            f.write("\n[workspace]\n" if "[workspace]" not in (folder / "Cargo.toml").read_text() else "")
    for profile in args.profile or ("release", "dev"):
        stock, ended, _ = run(folder, profile, False)
        if not stock:
            print(f"{name} {profile}: no tests with stock rustc ({ended})", flush=True)
            results.append({"crate": name, "profile": profile, "skipped": str(ended)})
            continue
        ours, code, units = run(folder, profile, True)
        differ = {}
        for t in sorted(stock.keys() | ours.keys()):
            if t.endswith(": (program)"):
                if t not in stock:
                    differ[t] = ("no crash", ours[t])
            elif stock.get(t) != ours.get(t):
                theirs, own = alone(folder, profile, t, (stock.get(t), ours.get(t)))
                if own - theirs:
                    differ[t] = (sorted(map(str, theirs)), sorted(map(str, own)))
        wrong += bool(differ)
        passed = sum(v == "ok" for v in ours.values())
        print(f"{name} {profile}: {passed} pass of {len(stock)}, {units.count('stogir')} of {len(units)} units native"
              + (f"; {len(differ)} DIFFER ({ended} {code})" if differ else ""), flush=True)
        for test, ends in sorted(differ.items())[:8]:
            print(f"    {test}: {ends[0]} with LLVM, {ends[1]} with Stogir")
        results.append({"crate": name, "profile": profile, "tests": len(stock), "passed": passed, "differ": differ,
                        "units": len(units), "native": units.count("stogir")})
if args.out:
    args.out.write_text(json.dumps(results, indent=2) + "\n")
print(f"{sum(r.get('passed', 0) for r in results)} tests pass; {wrong} of {len(results)} runs differ")
raise SystemExit(wrong != 0)
