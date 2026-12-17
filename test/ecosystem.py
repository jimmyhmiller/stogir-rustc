"""Run published crates' own tests as stock rustc and as Stogir compile them.

A test that ends one way with one compiler and another way with the other is a
failure here; one that fails with both says nothing about either. Tests that
race, and those that others stop from running, are told apart by running each
alone several times: what counts is an end that stock rustc never gives it.
Sources come from Cargo's registry, as published, so some crates have only
their unit tests, and some none: with --repository they come from where the
package says it was published from, at that commit.
"""

import argparse
import json
import os
import re
import shutil
import signal
import subprocess
import tomllib
from pathlib import Path

import host

root = Path(__file__).resolve().parents[1]
channel = host.NIGHTLY
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("crates", nargs="*", help="only these")
parser.add_argument("--project", type=Path, default=root / "test/coverage/popular")
parser.add_argument("--profile", choices=("release", "dev"), action="append")
parser.add_argument("--work", type=Path, default=root / "out/ecosystem")
parser.add_argument("--limit", type=int, default=900, help="seconds for one crate's tests")
parser.add_argument("--out", type=Path)
parser.add_argument("--lto", choices=("fat", "thin"), help="join the crates, on both sides")
parser.add_argument("--flags", help="more for both compilers, as -Zsanitizer=address, but not for what runs in them")
parser.add_argument("--strict", action="store_true", help="allow no unit to go to LLVM")
parser.add_argument("--repository", action="store_true", help="sources from the crates' repositories")
args = parser.parse_args()
args.work = args.work.resolve()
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


# In a repository: where the tests are, if not where the package is, and what
# they have to be asked for with.
ELSEWHERE = {"serde": "test_suite", "ring": "", "zstd": "", "rkyv": "rkyv"}
ASKED = {"tokio": ["--features=full"], "time": ["--all-features"], "image": ["--features=benchmarks"],
         "nalgebra": ["--features=debug,compare,rand,macros"], "bstr": ["--all-features"], "ndarray": ["--features=approx,rayon"],
         "tracing-subscriber": ["--all-features"], "syn": ["--all-features"]}


def fetched(name, source, folder):
    """The repository `source` was published from, in `folder` at that commit; where the tests are."""
    told = json.loads((source / ".cargo_vcs_info.json").read_text())
    url = tomllib.loads((source / "Cargo.toml").read_text())["package"]["repository"]
    url = "/".join(url.split("/")[:5]).removesuffix(".git")
    if not folder.exists():
        half = folder.with_suffix(".part")
        shutil.rmtree(half, ignore_errors=True)
        half.mkdir(parents=True)
        for step in (["init", "-q"], ["fetch", "-q", "--depth=1", url, told["git"]["sha1"]], ["checkout", "-q", "FETCH_HEAD"],
                     ["submodule", "update", "-q", "--init", "--recursive", "--depth=1"]):
            subprocess.run(["git", *step], cwd=half, env=base, check=True)
        # The toolchain is this one, whatever the repository asks for.
        for asks in ("rust-toolchain", "rust-toolchain.toml"):
            (half / asks).unlink(missing_ok=True)
        half.rename(folder)
    return folder / ELSEWHERE.get(name, told.get("path_in_vcs", ""))


def outcomes(text):
    """Every test's end, by the program it is in, and how the programs ended."""
    found, program = {}, "?"
    for line in text.splitlines():
        if m := re.match(r"\s+Running (.*) \(", line):
            program = m[1]
        # What a test prints without a line's end comes before the next one's.
        elif m := re.search(r"(?:^|(?<=[^\w:]))test (\S+?)(?: - should panic)? \.\.\. (ok|FAILED|ignored)\b", line):
            found[f"{program}: {m[1]}"] = m[2]
        # Before any program runs, it is the compiler that failed.
        elif program != "?" and (m := re.search(r"process didn't exit successfully.*\((.*)\)", line)):
            found[f"{program}: (program)"] = m[1]
    return found


def run(folder, profile, native, only=None):
    asked = ASKED.get(re.sub(r"-[0-9].*", "", folder.relative_to(args.work / "src").parts[0]), []) if args.repository else []
    env = dict(base, CARGO_TARGET_DIR=str(args.work / ("stogir" if native else "stock")))
    env["CARGO_TERM_COLOR"] = "never"
    env["RUSTC_BOOTSTRAP"] = "1"
    if args.lto:
        env["CARGO_PROFILE_RELEASE_LTO"] = env["CARGO_PROFILE_DEV_LTO"] = args.lto
    if args.flags:
        env["RUSTFLAGS"] = args.flags
        asked = [*asked, "--target=" + host.TARGET]
    log = folder / f"{profile}.units"
    log.unlink(missing_ok=True)
    cmd = ["cargo", "+" + channel]
    if native:
        cmd = [root / "cargo-stogir"]
        env["SG_LOG"] = str(log)
        if args.strict:
            env["SG_ONLY"] = "1"
    cmd += ["test", "--tests", "--no-fail-fast", "--profile=" + {"dev": "test"}.get(profile, profile), *asked]
    if only:
        cmd += ["--", "--exact", only]
    # In a session of its own, so that what Cargo started can be stopped with it.
    p = subprocess.Popen(cmd, cwd=folder, env=env, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                         stdin=subprocess.DEVNULL, errors="replace", start_new_session=True)
    try:
        text, ended = p.communicate(timeout=args.limit)[0], p.returncode
    except BaseException as e:
        os.killpg(p.pid, signal.SIGKILL)
        if not isinstance(e, subprocess.TimeoutExpired):
            raise
        text, ended = p.communicate()[0], "timeout"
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
    if args.repository:
        folder = fetched(name, source, folder)
    elif not folder.exists():
        shutil.copytree(source, folder, ignore=lambda at, _: ("target", ".cargo-ok") if Path(at) == source else ())
        with open(folder / "Cargo.toml", "a") as f:
            f.write("\n[workspace]\n" if "[workspace]" not in (folder / "Cargo.toml").read_text() else "")
    for profile in args.profile or ("release", "dev"):
        stock, ended, _ = run(folder, profile, False)
        if not stock:
            print(f"{name} {profile}: no tests with stock rustc ({ended})", flush=True)
            results.append({"crate": name, "profile": profile, "skipped": str(ended)})
            continue
        ours, code, units = run(folder, profile, True)
        if not ours:
            wrong += 1
            print(f"{name} {profile}: DIFFERS: does not build ({code})", flush=True)
            results.append({"crate": name, "profile": profile, "tests": len(stock), "broken": str(code)})
            continue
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
              + "".join(f"; {who} ran out of time, so what it did not come to ran alone"
                        for who, end in (("stock", ended), ("Stogir's", code)) if end == "timeout")
              + (f"; {len(differ)} DIFFER ({ended} {code})" if differ else ""), flush=True)
        for test, ends in sorted(differ.items())[:8]:
            print(f"    {test}: {ends[0]} with LLVM, {ends[1]} with Stogir")
        results.append({"crate": name, "profile": profile, "tests": len(stock), "passed": passed, "differ": differ,
                        "units": len(units), "native": units.count("stogir")})
if args.out:
    args.out.write_text(json.dumps(results, indent=2) + "\n")
ran = [r for r in results if "skipped" not in r]
print(f"{sum(r.get('passed', 0) for r in ran)} tests pass; {wrong} of {len(ran)} runs differ, of {len({r['crate'] for r in ran})} crates; "
      f"{len({r['crate'] for r in results} - {r['crate'] for r in ran})} crates have no tests that stock rustc runs")
raise SystemExit(wrong != 0)
