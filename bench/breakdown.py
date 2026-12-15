"""Profile complete, fresh Brotli builds with both routes through the same rustc backend.

Use cargo.py for uninstrumented comparisons with stock rustc. This benchmark
uses a native Cargo wrapper to account for each compiler and its children.
All raw clocks are in nanoseconds. No compiler scheduling or join interval
is added to the time of the workers it overlaps.
"""

import argparse
import collections
import itertools
import json
import os
import resource
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from statistics import mean, median
from time import CLOCK_MONOTONIC, clock_gettime_ns

root = Path(__file__).resolve().parents[1]
build = root.parent / "out/rustc"
target = "aarch64-apple-darwin"
crates = {"alloc_no_stdlib", "alloc_stdlib", "brotli_decompressor", "check_brotli"}
units = {
    "debug": {
        "alloc_no_stdlib": 1,
        "alloc_stdlib": 1,
        "brotli_decompressor": 4,
        "check_brotli": 19,
    },
    "release": {
        "alloc_no_stdlib": 1,
        "alloc_stdlib": 1,
        "brotli_decompressor": 3,
        "check_brotli": 2,
    },
}
workers = {"mono", "lower", "pre", "serialize", "index", "import", "post", "llvm_emit", "stogir"}
markers = {"init", "expand", "analysis", "codegen", "join", "link"}


@dataclass(frozen=True)
class Span:
    thread: str
    name: str
    start: int
    end: int
    cpu: int
    before: int
    after: int
    children_before: int
    children_after: int

    def process(self):
        return self.after - self.before + self.children_after - self.children_before


def check(ok, msg):
    if not ok:
        raise ValueError(msg)


def compiler(file, arm, profile, origin):
    rows = [s.split("\t") for s in file.read_text().splitlines()]
    kind, pid, crate, begin, end, cpu = rows.pop()
    check(kind == "compiler" and crate in crates, f"unexpected compiler trace in {file}")
    begin, end, cpu = int(begin), int(end), int(cpu)
    [(category, qpid, types, borrows)] = [x for x in rows if x[0] == "queries"]
    check(category == "queries" and qpid == pid, f"missing queries in {crate}")
    spans = []
    for proc, thread, name, *clocks in rows:
        if proc == "queries":
            continue
        s = Span(thread, name, *map(int, clocks))
        check(proc == pid and begin <= s.start <= s.end <= end, f"invalid {name} in {crate}")
        spans.append(s)
    n = units[profile][crate]
    regular = n - (crate == "check_brotli")
    expected = dict.fromkeys(markers | {"mono"}, 1)
    expected.update(lower=n)
    if arm == "llvm":
        expected.update(pre=regular, llvm_emit=n)
        if profile == "release":
            expected.update(serialize=regular, index=1, post=regular)
            expected["import"] = regular
    else:
        expected.update(stogir=n)
    counts = collections.Counter(s.name for s in spans)
    check(
        counts == expected, f"unexpected {arm} pipeline in {crate}: {counts}, expected {expected}"
    )
    main = {s.name: s for s in spans if s.name in markers | {"mono"}}
    expand, analysis, mono = main["expand"], main["analysis"], main["mono"]
    codegen, join, link = main["codegen"], main["join"], main["link"]
    check(
        main["init"].end
        <= expand.start
        <= expand.end
        <= analysis.start
        <= analysis.end
        <= codegen.start
        <= codegen.end
        <= join.start
        <= join.end
        <= link.start,
        f"out of order {crate}",
    )
    check(
        analysis.end <= mono.start and (mono.end <= codegen.start or codegen.start <= mono.start),
        f"unexpected mono query in {crate}",
    )
    totals = collections.Counter(
        startup=expand.before,
        expansion=analysis.before - expand.before,
        typeck_root=int(types),
        mir_borrowck=int(borrows),
        other_analysis=analysis.process() - int(types) - int(borrows),
        metadata=codegen.before - analysis.after - (mono.cpu if mono.end <= codegen.start else 0),
        link=link.process(),
    )
    last = {}
    active = []
    for s in sorted(spans, key=lambda x: x.start):
        if s.name not in workers:
            continue
        check(
            (s.name == "mono" or codegen.start <= s.start) and s.end <= join.end,
            f"worker outside codegen in {crate}",
        )
        check(last.get(s.thread, 0) <= s.start, f"overlapping CPU intervals in {crate}")
        last[s.thread] = s.end
        totals[s.name] += s.cpu
        active.append([s.name, s.start - origin, s.end - origin, s.cpu, s.thread])
    totals["other_rustc"] = cpu - sum(totals.values())
    check(min(totals.values()) >= 0, f"negative CPU balance in {crate}: {totals}")
    return crate, {
        "cpu": cpu,
        "phases": totals,
        "workers": active,
        "boundaries": [
            t - origin
            for t in (
                begin,
                expand.start,
                analysis.start,
                analysis.end,
                codegen.start,
                join.end,
                link.start,
                link.end,
                end,
            )
        ],
    }


def wall_time(compilers, wall):
    # Sweep all four rustc processes. Count any simultaneous backend work
    # once, with a separate bucket for overlap between different phases.
    spans = []
    labels = (
        "startup",
        "expansion",
        "analysis",
        "metadata",
        "codegen",
        "other_rustc",
        "link",
        "other_rustc",
    )
    for crate, data in compilers.items():
        b = data["boundaries"]
        check(0 <= b[0] <= b[-1] <= wall, f"{crate} outside build")
        spans.extend((a, z, crate, k, False) for a, z, k in zip(b, b[1:], labels))
        spans.extend((a, z, crate, k, True) for k, a, z, *_ in data["workers"])
    times = sorted({0, wall, *(t for s in spans for t in s[:2])})
    totals = collections.Counter()
    for a, z in itertools.pairwise(times):
        active = {c: k for start, end, c, k, fine in spans if start <= a < end and not fine}
        fine = [(c, k) for start, end, c, k, f in spans if start <= a < end and f]
        for crate, _ in fine:
            active.pop(crate, None)
        labels = set(active.values()) | {k for _, k in fine}
        if not labels:
            key = "cargo"
        elif len(labels) > 1:
            key = "overlap"
        else:
            key = labels.pop()
        totals[key] += z - a
    check(sum(totals.values()) == wall, "wall balance")
    return totals


def cpu_ns():
    r = resource.getrusage(resource.RUSAGE_CHILDREN)
    return round((r.ru_utime + r.ru_stime) * 1e9)


def verify_writers(folder, arm, profile, level):
    objects = {}
    for line in (folder / "units.log").read_text().splitlines():
        emitter, path, _, _, _, opt, reason = line.split("\t")
        name = Path(path).name
        check(path not in objects and emitter == arm, f"unexpected object: {line}")
        check(reason == ("forced LLVM" if arm == "llvm" else ""), f"unexpected reason: {line}")
        objects[path] = (name.split(".")[0].split("-")[0], int(opt))
    check(
        collections.Counter(c for c, _ in objects.values()) == units[profile],
        f"object coverage: {objects}",
    )
    levels = collections.Counter(opt for _, opt in objects.values())
    expected = {level: len(objects) - 1, 0: 1} if profile == "release" else {0: len(objects)}
    check(levels == expected, f"unexpected optimization levels: {levels}")
    writers = {}
    for line in (folder / "writer.log").read_text().splitlines():
        path, cpu, wall = line.split("\t")
        check(path not in writers and int(cpu) > 0 and int(wall) > 0, f"invalid writer: {line}")
        writers[path] = {"name": Path(path).name, "cpu": int(cpu), "wall": int(wall)}
    check(writers.keys() == objects.keys(), "writer paths differ from trace")
    return list(writers.values())


def run(pair, profile, arm, wrapper, level):
    with tempfile.TemporaryDirectory(dir=build, prefix="trace-") as tmp:
        d = Path(tmp)
        env = {
            k: v
            for k, v in os.environ.items()
            if not k.startswith(("SG_", "DECLARATIVE_", "CARGO_PROFILE_", "RUSTC_"))
            and k not in ("RUSTFLAGS", "CARGO_ENCODED_RUSTFLAGS", "RUSTC", "CARGO_INCREMENTAL")
        }
        env.update(
            RUSTC_WRAPPER=str(wrapper),
            CARGO_TARGET_DIR=str(d / "target"),
            SG_LOG=str(d / "units.log"),
            SG_TIMINGS=str(d / "writer.log"),
            SG_PHASE_DIR=str(d),
        )
        env["SG_ONLY" if arm == "stogir" else "SG_FORCE_LLVM"] = "1"
        cmd = [
            root / "cargo-stogir",
            "build",
            "--quiet",
            "--offline",
            "--locked",
            "--target",
            target,
            "-j2",
        ]
        if profile == "release":
            cmd.append("--release")
            env["CARGO_PROFILE_RELEASE_OPT_LEVEL"] = str(level)
        load = os.getloadavg()
        cpu = cpu_ns()
        start = clock_gettime_ns(CLOCK_MONOTONIC)
        proc = subprocess.run(
            cmd, cwd=root / "examples/brotli", env=env, check=False, capture_output=True
        )
        wall = clock_gettime_ns(CLOCK_MONOTONIC) - start
        cpu = cpu_ns() - cpu
        check(not proc.returncode and not proc.stderr, proc.stderr.decode(errors="replace"))
        binary = d / "target" / target / profile / "check-brotli"
        check(
            subprocess.check_output([binary]).strip()
            == b"2048 records, 620544 bytes, 31fffffffffffffb",
            "bad Brotli result",
        )
        writers = verify_writers(d, arm, profile, level)
        files = list(d.glob("*.tsv"))
        compilers = dict(compiler(file, arm, profile, start) for file in files)
        check(
            len(files) == len(crates) and compilers.keys() == crates, "incomplete rustc accounting"
        )
        phases = collections.Counter()
        for item in compilers.values():
            phases.update(item["phases"])
        phases["cargo"] = cpu - sum(phases.values())
        check(phases["cargo"] >= 0, "negative Cargo CPU")
        check(
            sum(w["cpu"] for w in writers) <= phases["stogir" if arm == "stogir" else "llvm_emit"],
            "writer outside worker interval",
        )
        return {
            "profile": profile,
            "arm": arm,
            "pair": pair,
            "cpu": cpu,
            "wall": wall,
            "load": load,
            "cpu_ns": phases,
            "wall_ns": wall_time(compilers, wall),
            "compilers": compilers,
            "writers": writers,
        }


def summarize(rows):
    for key in ("cpu", "wall"):
        print(key, "ms")
        print("phase", "llvm", "stogir", sep="\t")
        name = key + "_ns"
        groups = [[r for r in rows if r["arm"] == arm] for arm in ("llvm", "stogir")]
        for phase in sorted({k for r in rows for k in r[name]}):
            print(
                phase,
                *(round(mean(r[name].get(phase, 0) for r in g) / 1e6, 2) for g in groups),
                sep="\t",
            )
        for agg in (mean, median):
            print(agg.__name__, *(round(agg(r[key] for r in g) / 1e6, 2) for g in groups), sep="\t")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pairs", type=int, default=7)
    parser.add_argument("--level", type=int, choices=(2, 3), default=3)
    parser.add_argument("--out", type=Path, default=build / "breakdown.json")
    args = parser.parse_args()
    if args.pairs < 1:
        parser.error("pairs must be positive")
    samples = []
    with tempfile.TemporaryDirectory(dir=build) as tmp:
        wrapper = Path(tmp) / "wrapper"
        sdk = subprocess.check_output([root / "tools/sdk.sh"], text=True).strip()
        subprocess.run(
            [
                "clang",
                "-O2",
                "-Wall",
                "-Werror",
                Path(__file__).with_name("compiler.c"),
                "-o",
                wrapper,
            ],
            env=dict(os.environ, SDKROOT=sdk),
            check=True,
        )
        profiles = ["debug", "release"]
        arms = ["llvm", "stogir"]
        for n in range(args.pairs + 1):
            for profile in profiles if n % 2 else reversed(profiles):
                for arm in arms if n % 2 else reversed(arms):
                    row = run(n, profile, arm, wrapper, args.level)
                    print(
                        n,
                        profile,
                        arm,
                        "wall",
                        round(row["wall"] / 1e6, 2),
                        "CPU",
                        round(row["cpu"] / 1e6, 2),
                        flush=True,
                    )
                    if n:
                        samples.append(row)
            if n:
                args.out.write_text(
                    json.dumps({"release_level": args.level, "samples": samples}, indent=2) + "\n"
                )
        for profile in profiles:
            print(f"{profile} -O{args.level if profile == 'release' else 0}")
            summarize([r for r in samples if r["profile"] == profile])


if __name__ == "__main__":
    main()
