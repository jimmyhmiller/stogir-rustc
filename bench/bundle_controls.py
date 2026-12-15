"""Check how the Turbopack runtime gap changes with the input graph size."""

import argparse
import csv
import json
import tempfile
from pathlib import Path
from statistics import median

from scale import environment, exercise, fixture

PROFILES = ("debug", "release-off")
ARMS = ("forced", "stogir")


def binaries(folder, backend):
    meta = json.loads((folder / "metadata.json").read_text())
    if (
        meta["package"] != "turbopack-cli"
        or not meta["phases"]
        or not meta["host_backend"]
        or meta["backend"] != backend
    ):
        raise ValueError("Expected a Turbopack trace from this backend with --keep-binaries")
    result = {}
    for line in (folder / "rows.jsonl").read_text().splitlines():
        row = json.loads(line)
        if row["pair"] != 1:
            continue
        profile, arm = row["profile"], row["arm"]
        binary = folder / f"turbopack-cli-{profile}-1-{arm}-traces" / "turbopack-cli"
        if binary.stat().st_size != row["bytes"]:
            raise ValueError(f"Wrong executable size in {binary}")
        result[profile, arm] = binary
    if set(result) != {(p, a) for p in PROFILES for a in ARMS}:
        raise ValueError("Expected a clean pair in each profile")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("traces", type=Path)
    parser.add_argument("--out", type=Path, required=True, help="new CSV file")
    parser.add_argument("--pairs", type=int, default=6)
    args = parser.parse_args()
    if args.pairs < 1:
        parser.error("Expected a positive pair count")
    env, _, backend = environment()
    programs = binaries(args.traces.resolve(), backend)
    with tempfile.TemporaryDirectory(dir=args.traces) as tmp, args.out.open("x", newline="") as f:
        writer = csv.writer(f, lineterminator="\n")
        writer.writerow(["modules", "digest", "profile", "pair", "arm", "wall_s", "cpu_s"])
        for modules in (512, 8192):
            folder = Path(tmp).resolve() / str(modules)
            expected = fixture(folder, modules // 2)
            timings = {key: [] for key in programs}
            # Warm up each process image once. Reverse the profile and
            # compiler order between pairs to distribute machine drift.
            for pair in range(args.pairs + 1):
                for profile in PROFILES if pair % 2 else reversed(PROFILES):
                    for arm in ARMS if (pair + PROFILES.index(profile)) % 2 else reversed(ARMS):
                        key = profile, arm
                        t = exercise(programs[key], env, folder, expected)
                        if pair:
                            timings[key].append(t)
                            writer.writerow(
                                [modules, expected, profile, pair, arm, t["wall_s"], t["cpu_s"]]
                            )
                            f.flush()
            for profile in PROFILES:
                for arm in ARMS:
                    times = timings[profile, arm]
                    elapsed, cpu = (median(t[k] for t in times) for k in ("wall_s", "cpu_s"))
                    print(modules, expected, profile, arm, round(elapsed, 4), round(cpu, 4))


if __name__ == "__main__":
    main()
