"""Build many crates and say all that still needs LLVM, and how often.

Units that Stogir declines go to LLVM, so that everything gets built. Each is
then read to its end and every construct without a translation is counted, not
only the one that stopped it. With --strict, any such unit is a failure.
"""

import argparse
import collections
import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

root = Path(__file__).resolve().parents[1]
projects = {p.name: p for p in sorted((root / "test/coverage").iterdir()) if p.is_dir()}
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("project", nargs="*", default=sorted(projects), help="a name or a directory")
parser.add_argument("--profile", choices=("release", "dev"), action="append")
parser.add_argument("--strict", action="store_true")
parser.add_argument("--top", type=int, default=40, help="reasons to print for each build")
parser.add_argument("--out", type=Path, help="write everything found as JSON")
parser.add_argument("-j", type=int, default=os.cpu_count())
args = parser.parse_args()


def kind(reason):
    """What a reason is about, without the names and numbers of one place."""
    reason = re.sub(r"(, )?!(dbg|srcloc|noundef|range|noalias|alias\.scope|tbaa)( !\d+|\b)", "", reason)
    reason = re.sub(r"(, )?![\w.]+ !\d+", "", reason)
    if wide := re.match(r"type (half|fp128|i\d+|\{.*?\})", reason):
        return wide[0]
    asm = re.search(r'asm (?:sideeffect |alignstack |unwind )*"(.*?)", "(.*?)"', reason)
    if asm:
        return f'assembly: "{asm[1][:70]}", "{asm[2][:60]}"'
    called = re.search(r"@(llvm\.[\w.]+)", reason)
    if called and " call " in reason:
        return f"{reason.split(':')[0]}: {called[1]}"
    reason = re.sub(r"#\d+", "", reason)
    reason = re.sub(r'@("[^"]*"|[\w.$]+)', "@", reason)
    reason = re.sub(r'%("[^"]*"|[\w.$-]+)', "%", reason)
    reason = re.sub(r"\b_(R|ZN)\w+", "_", reason)
    reason = re.sub(r"\b(i\d+|half|float|double|ptr|fp128) -?[\d.x][\w.+-]*", r"\1 _", reason)
    return re.sub(r"\s+", " ", reason).strip()[:150]


def crate(path):
    return re.sub(r"-[0-9a-f]{16}.*", "", Path(path).name)


def build(project, profile, folder):
    log, faults, target = folder / "log", folder / "faults", folder / "target"
    env = {
        k: v
        for k, v in os.environ.items()
        if k == "SG_OUT" or not k.startswith(("SG_", "CARGO_PROFILE_", "DECLARATIVE_", "RUSTFLAGS"))
    }
    env.update(CARGO_TARGET_DIR=str(target), SG_LOG=str(log), SG_SURVEY=str(faults))
    cmd = [root / "cargo-stogir", "build", "--locked", "--quiet", f"-j{args.j}", f"--profile={profile}"]
    if project.name == "std":
        cmd.append("-Zbuild-std")
    p = subprocess.run(cmd, cwd=project, env=env, capture_output=True, text=True, check=False)
    if p.returncode:
        raise SystemExit(f"{project.name} {profile} does not build\n{p.stderr[-4000:]}")
    units = [line.split("\t", 6) for line in log.read_text().splitlines()]
    if not units:
        raise SystemExit(f"{project.name} {profile}: nothing was compiled")
    reasons = collections.defaultdict(lambda: {"units": set(), "places": 0})
    for path, reason in (
        line.split("\t", 1) for line in (faults.read_text().splitlines() if faults.exists() else [])
    ):
        entry = reasons[kind(reason)]
        entry["units"].add(path)
        entry["places"] += 1
    for emitter, path, *_, reason in units:
        if emitter != "stogir" and not reasons[kind(reason)]["places"]:
            reasons[kind(reason)]["places"] += 1
        if emitter != "stogir":
            reasons[kind(reason)]["units"].add(path)
    native = [u for u in units if u[0] == "stogir"]
    count = lambda us: sum(int(u[4]) for u in us)
    declined = {crate(u[1]) for u in units if u[0] != "stogir"}
    print(
        f"\n{project.name} {profile}: {len(native)} of {len(units)} units native, "
        f"{100 * count(native) / count(units):.2f}% of instructions; "
        f"{len(declined)} of {len({crate(u[1]) for u in units})} crates need LLVM"
    )
    rows = sorted(reasons.items(), key=lambda r: (-len(r[1]["units"]), -r[1]["places"]))
    for what, entry in rows[: args.top]:
        names = sorted({crate(p) for p in entry["units"]})
        print(f"{len(entry['units']):4} units {entry['places']:6} places  {what}  <- {', '.join(names[:4])}")
    if len(rows) > args.top:
        print(f"     and {len(rows) - args.top} more kinds")
    return {
        "project": project.name,
        "profile": profile,
        "units": len(units),
        "native": len(native),
        "reasons": [
            {"what": w, "units": len(e["units"]), "places": e["places"],
             "crates": sorted({crate(p) for p in e["units"]})}
            for w, e in rows
        ],
    }


results = []
for name in args.project:
    project = projects.get(name) or Path(name).resolve(strict=True)
    for profile in args.profile or ("release", "dev"):
        folder = Path(tempfile.mkdtemp(prefix="stogir-coverage-"))
        try:
            results.append(build(project, profile, folder))
        finally:
            shutil.rmtree(folder)
if args.out:
    args.out.write_text(json.dumps(results, indent=2) + "\n")
missing = sum(r["units"] - r["native"] for r in results)
if args.strict and missing:
    raise SystemExit(f"{missing} units need LLVM")
