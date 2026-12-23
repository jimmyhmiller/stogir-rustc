"""Benchmarks that published crates carry, by rustc's LLVM and by Stogir, at opt-level 3.
    run.py build LIB | time [ROUNDS] | report"""
import json, os, re, shutil, subprocess, sys
from pathlib import Path
HERE = Path(__file__).resolve().parent
NIGHTLY, TARGET = "nightly-2026-12-16", "x86_64-unknown-linux-gnu"
KEEP = HERE / "bin"
def env(lib=None):
    e = {k: v for k, v in os.environ.items() if not k.startswith(("SG_", "CARGO_PROFILE_", "DECLARATIVE_", "RUSTFLAGS"))}
    if lib: e.update(RUSTFLAGS=f"-Zcodegen-backend={lib}", SG_ONLY="1")
    return e
def build(lib):
    KEEP.mkdir(exist_ok=True)
    for crate in [HERE / "apps", *sorted((HERE / "src").iterdir())]:
        if sys.argv[3:] and crate.name not in sys.argv[3:]: continue
        toml = crate / "Cargo.toml"
        if "[workspace]" not in toml.read_text(): toml.write_text(toml.read_text() + "\n[workspace]\n")
        for arm in ("stock", "stogir"):
            out = KEEP / f"{crate.name}.{arm}"
            if out.exists() and arm == "stock": continue
            shutil.rmtree(out, ignore_errors=True)
            p = subprocess.run(["cargo", "+" + NIGHTLY, "build", "--benches", "--profile=bench", "--target", TARGET, "-j", os.environ.get("WORK_CORES", "4"), "--message-format=json", "--keep-going",
                                "--config", "profile.bench.opt-level=3", "--config", "profile.bench.debug=1"],
                               cwd=crate, env=dict(env(lib if arm == "stogir" else None), CARGO_TARGET_DIR=str(HERE / "target" / arm)), capture_output=True, text=True)
            made = 0
            for l in p.stdout.splitlines():
                m = json.loads(l) if l.startswith("{") else {}
                if m.get("executable") and ("bench" in m["target"]["kind"]):
                    out.mkdir(exist_ok=True); shutil.copy2(m["executable"], out / m["target"]["name"]); made += 1
            print(crate.name, arm, made, "" if not p.returncode else "FAILED: " + " | ".join(re.findall(r"^error.*", p.stderr, re.M)[:3])[:300], flush=True)
def said(program, only=()):
    p = subprocess.run(["flock", str(Path.home() / "timing.lock"), "taskset", "-c", "14", str(program), "--bench", *(["--exact", *only] if only else [])], cwd=HERE, env=env(), capture_output=True, text=True, timeout=3600)
    return {m[1]: float(m[2].replace(",", "")) for m in re.finditer(r"^test (\S+)\s+\.\.\. bench:\s+([\d.,]+) ns/iter", p.stdout, re.M)}, p.returncode
def time(rounds):
    f = HERE / "times.json"; got = json.loads(f.read_text()) if f.exists() else {}
    for r in range(rounds):
        for crate in sorted({p.name.rsplit(".", 1)[0] for p in KEEP.iterdir()}):
            if not all((KEEP / f"{crate}.{arm}").exists() for arm in ("stock", "stogir")): continue
            for program in sorted((KEEP / f"{crate}.stock").iterdir()):
                for arm in ("stock", "stogir") if r % 2 else ("stogir", "stock"):
                    try: times, end = said(KEEP / f"{crate}.{arm}" / program.name)
                    except (subprocess.TimeoutExpired, OSError) as e: print(crate, program.name, arm, e, flush=True); continue
                    if end: print(crate, program.name, arm, "exit", end, flush=True)
                    for name, t in times.items(): got.setdefault(f"{crate} {program.name} {name}", {}).setdefault(arm, []).append(t)
            f.write_text(json.dumps(got))
        print("round", r + 1, "done", flush=True)
def again(over, rounds):
    """More rounds of those that took more than OVER times as long, or less than 1 / OVER."""
    f = HERE / "times.json"
    for r in range(rounds):
        got = json.loads(f.read_text()); wanted = {}
        for k, v in got.items():
            if len(v) == 2 and min(v["stock"]) >= 1 and not 1 / over < min(v["stogir"]) / min(v["stock"]) < over: wanted.setdefault(tuple(k.split()[:2]), []).append(k.split()[2])
        for (crate, program), names in wanted.items():
            for arm in ("stock", "stogir") if r % 2 else ("stogir", "stock"):
                for name, t in said(KEEP / f"{crate}.{arm}" / program, names)[0].items(): got[f"{crate} {program} {name}"][arm].append(t)
        f.write_text(json.dumps(got)); print("again", r + 1, sum(map(len, wanted.values())), flush=True)
def report():
    import math
    got = json.loads((HERE / "times.json").read_text()); rows = {}
    for k, v in got.items():
        if len(v) == 2 and min(v["stock"]) >= 1: rows.setdefault(k.split()[0], []).append((min(v["stogir"]) / min(v["stock"]), min(v["stock"]), k, 0))
    every = [x[0] for r in rows.values() for x in r]
    gm = lambda x: math.exp(sum(map(math.log, x)) / len(x))
    for c, r in sorted(rows.items(), key=lambda x: -gm([y[0] for y in x[1]])):
        r.sort(reverse=True); print(f"{c:28} {len(r):3} benchmarks  x{gm([x[0] for x in r]):.2f}  most x{r[0][0]:.2f} {r[0][2].split(' ', 1)[1]}")
    print(f"all {len(every)}: x{gm(every):.3f}; over 1.2: {sum(x > 1.2 for x in every)}, over 2: {sum(x >= 2 for x in every)}, under 1/1.2: {sum(x < 1/1.2 for x in every)}")
    for t, base, k, _ in sorted((x for r in rows.values() for x in r), reverse=True):
        if t > 1.2: print(f"  x{t:.2f} {base:12.1f} ns  {k}")
{"build": lambda: build(sys.argv[2]), "time": lambda: time(int((sys.argv[2:] or ["3"])[0])), "again": lambda: again(float(sys.argv[2]), int(sys.argv[3])), "report": report}[sys.argv[1]]()
