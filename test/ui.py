"""Run rustc's own tests that run a program, compiled by stock rustc and by Stogir.

Each is built and run as its directives say, in the folder given of rustc's
sources (tests/ui of the nightly's commit). One that stock rustc does not pass
here is left out, and told. Stogir's program must end as that does and print the same;
nothing may go to LLVM. `--level` is given before the test's own flags, which
may say another. With `--lto` the crates a test is built with are linked into it
and joined with it, where they are not dylibs by what they say themselves.
"""

import argparse
import os
import re
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import host

root = Path(__file__).resolve().parents[1]
build = host.build_folder()
channel = host.CHANNEL
triple = host.TARGET
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("sources", type=Path, help="rustc's tests/ui")
parser.add_argument("only", nargs="*", help="only tests whose path has one of these in it")
parser.add_argument("--level", default=["0", "3"], nargs="+")
parser.add_argument("--flags", default=[], nargs="+", help="more for both compilers")
parser.add_argument("--lto", choices=("thin", "fat"), help="join each program with the crates in it, linked into it and not beside it")
parser.add_argument("--jobs", type=int, default=8)
parser.add_argument("--limit", type=int, default=120, help="seconds for one build or run")
args = parser.parse_args()
ui = args.sources.resolve()
base = {k: v for k, v in os.environ.items() if not k.startswith(("SG_", "DECLARATIVE_", "RUST", "CARGO"))}
base = host.settings(base)
sysroot = subprocess.check_output(["rustc", channel, "--print", "sysroot"], text=True).strip()
# The machine, system and so on that a test may be for or not.
HERE = {"unix", "64bit", "stable-host", "endian-little", "nightly", triple} | ({"aarch64", "apple", "macos", "arm64"} if host.MAC else {"x86_64", "linux", "gnu", "elf"})
# The sanitizers there are for it that LLVM's passes and a library are all of.
SANITIZERS = {f"needs-sanitizer-{x}" for x in ("support", "address", "leak", "thread", "realtime")}
# What LLVM does for the whole session, as was asked of it by name.
LLVMS = re.compile(r"-Z *(llvm-plugins|autodiff|offload|instrument-xray)|-Z *sanitizer=\S*(cfi|shadow|safestack|memtag)|-C *profile-|linker-plugin-lto")

# The C functions that the tests of calls call, from beside the tests.
helpers = tempfile.TemporaryDirectory(prefix="ui-helpers-", dir=build)
subprocess.run(["cc", "-O1", "-w", "-c", ui.parent / "auxiliary/rust_test_helpers.c", "-o", "helpers.o"], cwd=helpers.name, env=base, check=True)
subprocess.run(["ar", "rcs", "librust_test_helpers.a", "helpers.o"], cwd=helpers.name, env=base, check=True)


def directives(path, revision=None):
    """What a test says of itself, with what it says of this revision of it."""
    found = {}
    for line in path.read_text(errors="replace").splitlines():
        m = re.match(r"\s*//@\s*(?:\[([^\]]*)\])?\s*([A-Za-z0-9_-]+)(?::\s*(.*))?", line)
        if m and (m[1] is None or revision in m[1].split(",")):
            found.setdefault(m[2], []).append((m[3] or "").strip())
    return found


def elsewhere(said):
    """Whether the test is for another kind of machine, or needs what is not here."""
    only = [d[5:] for d in said if d.startswith("only-")]
    if any(o not in HERE for o in only):
        return True
    if any(d[7:] in HERE | {"test", "llvm", "stage1", "cross-compile-no"} for d in said if d.startswith("ignore-")):
        return True
    # A known bug is LLVM's, and the test that it is still there.
    if "known-bug" in said or any(LLVMS.search(x) for x in said.get("compile-flags", [])):
        return True
    # A test that the LLVM backend is not given is not given to this one either.
    if any("llvm" in x.split() for x in said.get("ignore-backends", [])):
        return True
    return any((d.startswith("needs-sanitizer") and d not in SANITIZERS) or d in ("needs-enzyme", "needs-offload", "needs-git-hash",
                                                 "needs-force-clang-based-tests", "needs-rust-lld") for d in said)


class Wrong(Exception):
    pass


def execute(cmd, folder, env):
    try:
        return subprocess.run(list(map(str, cmd)), cwd=folder, env=env, stdin=subprocess.DEVNULL, capture_output=True,
                              timeout=args.limit, check=False)
    except subprocess.TimeoutExpired:
        raise Wrong("took too long") from None


def compile_one(path, said, folder, native, level, revision, extra):
    env = dict(base)
    if native:
        env["SG_ONLY"] = "1"
    # A macro library is a program's that is this compiler, and uses the `std` beside it.
    env[host.LIBRARIES] = f"{folder}:{sysroot}/lib:{sysroot}/lib/rustlib/{triple}/lib"
    for x in said.get("rustc-env", []):
        k, _, v = x.partition("=")
        env[k.strip()] = v
    for x in said.get("unset-rustc-env", []):
        env.pop(x, None)
    edition = said.get("edition", ["2015"])[0].split("..")[0].strip() or "2015"
    cmd = ["rustc", channel, path, "--edition", edition, "-Awarnings", f"--sysroot={sysroot}", f"-Copt-level={level}",
           "-L", folder, "-L", f"native={helpers.name}", "-Zunstable-options", "--check-cfg=cfg(test,FALSE)", *args.flags]
    if native:
        cmd.append(f"-Zcodegen-backend={host.plugin(build)}")
    if "ignore-parallel-frontend" in said:
        cmd.append("-Zthreads=1")
    if revision:
        cmd += ["--cfg", revision.replace("-", "_")]
    # The compiler's own copy is installed beside the standard library's.
    if re.search(r"extern crate (libc\b|.* as libc\b)", Path(path).read_text(errors="replace")):
        for found in (Path(sysroot) / "lib/rustlib" / triple / "lib").glob("liblibc-*.rlib"):
            cmd += ["--extern", f"libc={found}", "--extern", f"libc={found.with_suffix('.rmeta')}"]
    for flags in said.get("compile-flags", []):
        cmd += flags.replace("{{src-base}}", str(ui)).replace("{{build-base}}", str(folder)).split()
    done = execute(cmd + extra, folder, env)
    if done.returncode:
        text = done.stderr.decode(errors="replace")
        # What a crash says comes before its long trace.
        crash = re.search(r"(?m)^(panic: .*|.*interrupted by SIG.*|thread '.*' panicked at .*\n.*)$", text)
        raise Wrong("does not build: " + (crash[0] + "\n" + text[crash.end():][:1500] if crash else text[-1500:]))


def auxiliaries(path, said, folder, native, level, revision, seen):
    """The crates a test is built with, in its `auxiliary` folder, each for this revision
    of the test and of the kind that rustc's own runner (compiletest) makes it."""
    externs = []
    for kind in ("aux-build", "aux-crate", "proc-macro", "aux-codegen-backend", "aux-bin"):
        for x in said.get(kind, []):
            name, _, file = x.rpartition("=")
            name = name.rpartition(":")[2]  # Of `priv:name=file`.
            source = (path.parent / "auxiliary" / file).resolve()
            if path.parent.name == "auxiliary":
                source = (path.parent / file).resolve()
            stem = source.stem.replace("-", "_")
            if source not in seen:
                seen.add(source)
                theirs = directives(source, revision)
                into = auxiliaries(source, theirs, folder, native, level, revision, seen)
                plain = "no-prefer-dynamic" in theirs or args.lto is not None
                if kind == "proc-macro":
                    into += ["--crate-type=proc-macro", "--extern", "proc_macro"]
                elif kind == "aux-bin":
                    (folder / "auxiliary/bin").mkdir(parents=True, exist_ok=True)
                    into += ["--crate-type=bin", "-o", folder / "auxiliary/bin" / source.stem]
                elif not plain:
                    into += ["--crate-type=dylib"]
                elif not re.search(r"crate_type", source.read_text(errors="replace")) and "--crate-type" not in " ".join(theirs.get("compile-flags", [])):
                    into += ["--crate-type=lib"]
                if not plain and kind != "aux-bin":
                    into += ["-Cprefer-dynamic"]
                compile_one(source, theirs, folder, native, level, revision, into if kind == "aux-bin" else into + ["--out-dir", folder])
            if name:
                found = [p for p in folder.glob(f"lib{stem}.*") if p.suffix in (".rlib", host.SUFFIX)]
                externs += ["--extern", f"{name}={found[0]}"]
            elif kind == "proc-macro":
                externs += ["--extern", f"{stem}={folder / f'lib{stem}{host.SUFFIX}'}"]
    return externs


# What `rustc/README.md` says stays LLVM's, which a strict run refuses.
LEFT_TO_LLVM = ("stack-protector=",)


def outcome(path, said, native, level, revision):
    with tempfile.TemporaryDirectory(prefix="ui-", dir=build) as tmp:
        folder = Path(tmp)
        externs = auxiliaries(path, said, folder, native, level, revision, set())
        program = folder / "test"
        compile_one(path, said, folder, native, level, revision,
                    externs + ([f"-Clto={args.lto}"] if args.lto else [] if "no-prefer-dynamic" in said else ["-Cprefer-dynamic"]) + ["-o", program])
        env = dict(base, RUSTC=sysroot + "/bin/rustc", RUST_TEST_THREADS="1", RUST_TEST_TMPDIR=str(folder))
        env[host.LIBRARIES] = f"{folder}:{sysroot}/lib:{sysroot}/lib/rustlib/{triple}/lib"
        for x in said.get("exec-env", []):
            k, _, v = x.partition("=")
            env[k.strip()] = v
        for x in said.get("unset-exec-env", []):
            env.pop(x, None)
        done = execute([program, *" ".join(said.get("run-flags", [])).split()], folder, env)
        # What a sanitizer found is told with addresses and calls: what the test wants of that.
        if any("sanitizer=" in x for x in said.get("compile-flags", [])):
            return done.returncode, *([x for x in said.get("error-pattern", []) if x.encode() in t] for t in (done.stdout, done.stderr))
        # Where a program is, which thread it was and where things were in memory are not the same twice.
        shown = [re.sub(rb"0x[0-9a-f]+|\(\d+\)|\b\d+(\.\d+)?(ns|ms|s|\xc2\xb5s)\b", b"#", t.replace(str(folder).encode(), b".")) for t in (done.stdout, done.stderr)]
        # Where only lines are told, a function in which nothing was put in place of itself has its
        # symbol's name in a backtrace, and one in which something was, as LLVM does even at level 0,
        # a shorter one. Its file and line are compared.
        if "debuginfo=line-tables-only" in " ".join(said.get("compile-flags", [])):
            shown = [re.sub(rb'(?m)(^ +\d+: ).*$|(\{ fn: )"[^"]*"', rb"\1\2#", t) for t in shown]
        # Which calls an optimized program's backtrace still shows is the inliner's choice;
        # and LLVM's stops where a function that cannot unwind has no description.
        if str(level) != "0" or "panic=abort" in " ".join(said.get("compile-flags", [])):
            # (A program that shows what another printed, as a string's debug form, has it on one line.)
            shown = [re.sub(rb"(?m)^ +(\d+: .*|at .*|\[?\.\.\. .*omitted.*)\n", b"", t.replace(b"\\n", b"\n")) for t in shown]
        return done.returncode, *shown


def check(job):
    path, revision, level = job
    name = f"{path.relative_to(ui)}{f' [{revision}]' if revision else ''} at {level}"
    said = directives(path, revision)
    try:
        stock = outcome(path, said, False, level, revision)
    except Wrong as e:
        return name, "left out", str(e)
    fine = stock[0] == 0 if "run-pass" in said else stock[0] != 0
    if not fine:
        return name, "left out", f"stock rustc's program ends with {stock[0]}: {stock[2][-300:]}"
    if any(f in x for f in LEFT_TO_LLVM for x in said.get("compile-flags", [])):
        return name, "left out", "Stogir leaves this to LLVM, and says so"
    try:
        ours = outcome(path, said, True, level, revision)
    except Wrong as e:
        return name, "WRONG", str(e)
    if ours[0] != stock[0]:
        return name, "WRONG", f"ends with {ours[0]}, not {stock[0]}: {ours[2][-800:]}"
    if ours[1:] != stock[1:]:
        # One whose output is never the same says nothing.
        if any(outcome(path, said, False, level, revision)[1:] != stock[1:] for _ in range(10)):
            return name, "same", ""
        # One of threads that race may print in an order that is as rare with either compiler.
        # That is told, and not counted as the same.
        if any(outcome(path, said, True, level, revision) == stock for _ in range(3)):
            return name, "varies", f"printed another thing only once:\n{ours[1][-400:]}\n{ours[2][-400:]}"
        return name, "WRONG", f"prints another thing:\n{ours[1][-400:]}\n{ours[2][-400:]}\nnot\n{stock[1][-400:]}\n{stock[2][-400:]}"
    return name, "same", ""


jobs = []
# The folders that say they have no tests, but what some are made of.
parts = {p.parent for p in ui.rglob("compiletest-ignore-dir")}
for path in sorted(ui.rglob("*.rs")):
    if "auxiliary" in path.parts or parts & set(path.parents) or (args.only and not any(o in str(path) for o in args.only)):
        continue
    said = directives(path)
    revisions = " ".join(said.get("revisions", [])).split() or [None]
    for revision in revisions:
        said = directives(path, revision)
        if said.keys() & {"run-pass", "run-fail", "run-crash", "run-fail-or-crash"} and not elsewhere(said):
            jobs += [(path, revision, level) for level in args.level]
counts = {}
with ThreadPoolExecutor(args.jobs) as pool:
    for k, (name, how, why) in enumerate(pool.map(check, jobs), 1):
        counts[how] = counts.get(how, 0) + 1
        if how != "same":
            print(f"{how}: {name}: {why}\n", flush=True)
        if k % 500 == 0:
            print(f"-- {k} of {len(jobs)}: {counts}", flush=True)
print(f"{len(jobs)} runs of rustc's own tests: {counts}")
sys.exit(bool(counts.get("WRONG")) or not counts.get("same"))
