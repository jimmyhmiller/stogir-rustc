"""Compare programs built by stock rustc and Stogir on a shared, noisy machine.

Each program is built once per profile and compiler under out/lab. Programs are
compared on retired instructions, cycles and CPU time, interleaved and reduced
to the minimum, so other work on the machine moves the numbers very little.
Stock builds are kept between runs. Stogir builds are redone when the backend
changes (Cargo sees a new backend path).
"""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

from scale import BUILD, CHANNEL, NEXT, ROOT, TARGET, environment, fixture, prepare_app

LAB = ROOT.parent / "out" / "lab"
# name: package, extra cargo arguments, binary, program arguments
APPS = {
    "tokio": ("check-tokio", [], "check-tokio", []),
    "brotli": (None, ["--example", "decode"], "examples/decode", []),
    "corpus": ("roundtrip", [], "roundtrip", []),
    "regex": ("check-regex", [], "check-regex", []),
}


def measure(cmd, cwd=None, env=None):
    p = subprocess.run(["/usr/bin/time", "-l", *map(str, cmd)], cwd=cwd, env=env, capture_output=True, text=True)
    if p.returncode:
        raise SystemExit(f"{cmd} exited {p.returncode}\n{p.stderr[-2000:]}")
    err = p.stderr
    real, user, system = map(float, re.search(r"([\d.]+) real\s+([\d.]+) user\s+([\d.]+) sys", err).groups())
    num = lambda what: int(re.search(rf"(\d+)\s+{what}", err).group(1))
    return {
        "insts": num("instructions retired"),
        "cycles": num("cycles elapsed"),
        "cpu": user + system,
        "wall": real,
        "out": p.stdout,
    }


def build(app, profile, arm, extra_env, jobs):
    env, cargo, backend = environment()
    env.update(extra_env)
    source = ROOT / "examples" / app
    package, args, binary, _ = APPS.get(app, ("turbopack-cli", [], "turbopack-cli", []))
    if app == "turbopack":
        source = LAB / "next"
        if not source.exists():
            LAB.mkdir(parents=True, exist_ok=True)
            prepare_app(source, os.environ["NEXT"])
        env["CARGO_PROFILE_RELEASE_LTO"] = "off"
        args = ["--bin", "turbopack-cli"]
    elif profile == "release":
        env["CARGO_PROFILE_RELEASE_LTO"] = "off"
    target = LAB / f"{app}-{arm}"
    env["CARGO_TARGET_DIR"] = str(target)
    if arm == "stock":
        cmd = [*cargo]
    else:
        env["SG_ONLY"] = "1"
        cmd = [ROOT / "cargo-stogir"]
    cmd += ["build", "--locked", "--offline", "--target", TARGET, "-j", str(jobs), *args]
    if package:
        cmd += ["-p", package]
    if profile == "release":
        cmd.append("--release")
    p = subprocess.run(list(map(str, cmd)), cwd=source, env=env, capture_output=True, text=True)
    if p.returncode:
        raise SystemExit(f"{app} {profile} {arm}: build failed\n{p.stderr[-4000:]}")
    return target / TARGET / profile / binary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("apps", nargs="*", default=list(APPS))
    parser.add_argument("--profiles", nargs="+", default=["release", "debug"])
    parser.add_argument("--runs", type=int, default=7)
    parser.add_argument("-j", "--jobs", type=int, default=8)
    parser.add_argument("--env", action="append", default=[], help="NAME=VALUE for the Stogir build")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    extra = dict(e.split("=", 1) for e in args.env)
    rows = []
    backend = environment()[2]
    print(f"Backend {BUILD}: {backend[:12]}")
    print(f"{'program':20} {'insts':>7} {'cycles':>7} {'cpu':>7} {'size':>6}   stock → stogir (ms cpu)")
    for app in args.apps:
        for profile in args.profiles:
            arms = {arm: build(app, profile, arm, extra if arm == "stogir" else {}, args.jobs) for arm in ("stock", "stogir")}
            cwd, argv, expected = None, APPS.get(app, (0, 0, 0, []))[3], None
            if app == "turbopack":
                cwd = LAB / "input"
                if not cwd.exists():
                    (LAB / "expected").write_text(fixture(cwd))
                argv = ["build", "--target", "node", "--worker-threads", "4", "index.ts"]
            runs = {arm: [] for arm in arms}
            outs = set()
            for i in range(args.runs + 1):
                for arm in (list(arms) if i % 2 else list(arms)[::-1]):
                    if app == "turbopack" and (cwd / "dist").exists():
                        shutil.rmtree(cwd / "dist")
                    r = measure([arms[arm], *argv], cwd)
                    text = r.pop("out")
                    if app == "turbopack":
                        got = subprocess.check_output(["node", "dist/index.entry.js"], cwd=cwd, text=True).strip()
                        assert got == (LAB / "expected").read_text(), got
                    elif app != "brotli":
                        outs.add(text)
                    if i:
                        runs[arm].append(r)
            if len(outs) > 1:
                raise SystemExit(f"{app} {profile}: outputs differ")
            best = {arm: {k: min(r[k] for r in rs) for k in rs[0]} for arm, rs in runs.items()}
            size = {arm: path.stat().st_size for arm, path in arms.items()}
            ratio = {k: best["stogir"][k] / max(best["stock"][k], 1e-9) for k in ("insts", "cycles", "cpu")}
            ratio["size"] = size["stogir"] / size["stock"]
            rows.append({"app": app, "profile": profile, "backend": backend, **{f"{a}_{k}": v for a, b in best.items() for k, v in b.items()}, **ratio})
            print(
                f"{app + ' ' + profile:20} {ratio['insts']:7.3f} {ratio['cycles']:7.3f} {ratio['cpu']:7.3f} {ratio['size']:6.2f}"
                f"   {best['stock']['cpu'] * 1000:.0f} → {best['stogir']['cpu'] * 1000:.0f}",
                flush=True,
            )
    if args.out:
        args.out.write_text(json.dumps(rows, indent=1) + "\n")


if __name__ == "__main__":
    main()
