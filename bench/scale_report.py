"""Check, summarize and export paired scale measurements and untimed audits."""

import argparse
import csv
import json
import re
from collections import Counter, defaultdict
from pathlib import Path
from statistics import median

ARMS = ("stock", "stogir")
STAGES = ("clean", "edit", "core", "run")


def save(path, rows):
    if not rows:
        return
    with path.open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=rows[0].keys(), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def size_layout(tag, kind, measurements):
    """Keep pre-link host and target totals distinct from the linked program."""
    totals = Counter()
    for m in measurements:
        totals.update(m)
    if not totals["binary_bytes"] or not totals["text_bytes"]:
        raise ValueError(f"Missing {kind} file or code sizes for {tag}")
    return {
        **tag,
        "kind": kind,
        "files": len(measurements),
        "bytes": totals["binary_bytes"],
        "text_bytes": totals["text_bytes"],
        "eh_frame_bytes": totals["eh_frame_bytes"],
        "compact_unwind_bytes": totals.get("compact_unwind_bytes", ""),
        "unwind_info_bytes": totals.get("unwind_info_bytes", ""),
        "linkedit_bytes": totals.get("linkedit_bytes", ""),
        "symbols": totals["nsyms"],
        "string_bytes": totals["strsize"],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("inputs", nargs="+", type=Path, help="directories from scale.py")
    parser.add_argument("--out", type=Path, help="also export compact CSV files")
    args = parser.parse_args()
    summaries, audits, runtime, phases, sizes, layouts = [], [], [], [], [], []
    inline_builds, inline_runs = [], []
    seen = set()
    projects = {}
    size_packages = {}
    pinned = None
    for folder in args.inputs:
        meta = json.loads((folder / "metadata.json").read_text())
        if not meta.get("host_backend"):
            raise ValueError(f"Missing host compiler data in {folder}")
        identity = tuple(meta[k] for k in ("channel", "compiler", "target", "backend", "jobs"))
        if pinned is None:
            pinned = identity
        if pinned != identity:
            raise ValueError("Toolchains, backends or job counts differ")
        package = meta["package"]
        # Local package paths differ across intentionally disposable clones.
        tree = (folder / "tree.txt").read_text().splitlines()
        if len(tree) != meta["packages"]:
            raise ValueError(f"Incorrect package count in {folder}")
        revision = (
            meta["revision"],
            [re.sub(r" \(/.*?/(?:tmp[^/]+)/app(?=/|\))", " (app", p) for p in tree],
        )
        if projects.setdefault(package, revision) != revision:
            raise ValueError(f"Different revisions or dependency graphs for {package}")
        tracing = meta.get("phases", False)
        limit = meta.get("inline_control")
        groups = defaultdict(dict)
        for line in (folder / "rows.jsonl").read_text().splitlines():
            row = json.loads(line)
            key = (row.get("pair"), row.get("arm"))
            group = groups[row["profile"]]
            if key in group:
                raise ValueError(f"Duplicate sample in {folder}")
            group[key] = row
        if set(groups) != set(meta["profiles"]):
            raise ValueError(f"Missing profile in {folder}")
        for profile, group in groups.items():
            reference = package == "turbopack-cli" and profile == "release"
            arms = ("stock",) if reference else ("forced", "stogir") if tracing else ARMS
            if limit is not None:
                if tracing or reference or meta["audit"]:
                    raise ValueError(f"Incompatible inline test in {folder}")
                arms = ("stogir", "tuned")
            key = package, profile, meta["audit"], tracing, limit
            if key in seen:
                raise ValueError(f"Repeated input for {key}")
            seen.add(key)
            tag = {"package": package, "profile": profile}
            print(package, profile, meta["packages"], "packages")
            if limit is not None:
                print("  Stogir default vs inline limit", limit)
                tag["inline_control"] = limit
            if meta["audit"]:
                if set(group) != {(None, None)} or tracing or reference:
                    raise ValueError(f"Invalid audit data in {folder}")
                row = group[None, None]
                name = f"{package}-{profile}-1-stogir"
                records = json.loads((folder / (name + "-coverage.json")).read_text())
                levels = Counter(r["level"] for r in records)
                host = [r for r in records if r["kind"] == "host"]
                target = [r for r in records if r["kind"] == "target"]
                if (
                    not target
                    or not host
                    or len(target) + len(host) != len(records)
                    or any(r["emitter"] != "stogir" or r["reason"] for r in records)
                    or levels != row["levels"]
                    or row["host_objects"] != len(host)
                    or row["host_ir"] != sum(r["ir"] for r in host)
                    or row["native"] != row["objects"]
                    or row["native"] != len(records)
                    or row["ir"] != row["native_ir"]
                    or row["ir"] != sum(r["ir"] for r in records)
                ):
                    raise ValueError(f"Incomplete Stogir coverage in {folder}")
                if package == "turbopack-cli" and profile in ("release-off", "release-off-z"):
                    level = "z" if profile == "release-off-z" else "s"
                    if set(levels).intersection({"s", "z"}) != {level}:
                        raise ValueError(f"Wrong size mode in {folder}")
                    size_packages[level] = Counter(
                        (r["kind"], r["crate"]) for r in records if r["level"] == level
                    )
                    if {kind for kind, _ in size_packages[level]} != {"target", "host"}:
                        raise ValueError(f"Missing size-optimized host or target code in {folder}")
                data = {
                    **tag,
                    "objects": row["objects"],
                    "native": row["native"],
                    "ir": row["ir"],
                    "native_ir": row["native_ir"],
                    "target_objects": len(target),
                    "host_objects": len(host),
                    "target_ir": row["ir"] - row["host_ir"],
                    "host_ir": row["host_ir"],
                    "target_levels": json.dumps(
                        Counter(r["level"] for r in target), sort_keys=True
                    ),
                    "host_levels": json.dumps(Counter(r["level"] for r in host), sort_keys=True),
                    "size_ir": sum(r["ir"] for r in records if r["level"] in ("s", "z")),
                }
                audits.append(data)
                print("  coverage", data)
                by_size = defaultdict(Counter)
                by_role = defaultdict(list)
                for record in records:
                    if record["level"] in ("s", "z"):
                        role = record["kind"]
                        c = by_size[record["crate"], record["level"]]
                        c[role + "_objects"] += 1
                        c[role + "_ir"] += record["ir"]
                        c[role + "_bytes"] += record["sizes"]["binary_bytes"]
                        by_role[role].append(record["sizes"])
                if by_size:
                    for role, objects in sorted(by_role.items()):
                        layouts.append(size_layout(tag, role, objects))
                    layouts.append(size_layout(tag, "executable", [row["linked"]]))
                for (crate, level), counts in sorted(by_size.items()):
                    sizes.append(
                        {
                            **tag,
                            "crate": crate,
                            "level": level,
                            "target_objects": counts["target_objects"],
                            "host_objects": counts["host_objects"],
                            "target_ir": counts["target_ir"],
                            "host_ir": counts["host_ir"],
                            "target_bytes": counts["target_bytes"],
                            "host_bytes": counts["host_bytes"],
                        }
                    )
                continue
            pairs = range(1, meta["pairs"] + 1)
            if set(group) != {(i, arm) for i in pairs for arm in arms}:
                raise ValueError(f"Incomplete sample pairs in {folder}")
            if tracing:
                stages = ("clean",) if package == "check-tokio" else ("clean", "edit", "core")
                for (pair, arm), row in sorted(group.items()):
                    for stage in stages:
                        values = row["phases"][stage]
                        phases.append(
                            {
                                **tag,
                                "pair": pair,
                                "arm": arm,
                                "stage": stage,
                                "cpu_s": round(row[stage]["cpu_s"], 6),
                                "wall_s": round(row[stage]["wall_s"], 6),
                                **{
                                    k: round(v, 6) if v is not None else ""
                                    for k, v in values.items()
                                },
                            }
                        )
                for stage in stages:
                    print(" ", stage)
                    for name in group[1, "forced"]["phases"][stage]:
                        if group[1, "forced"]["phases"][stage][name] is None:
                            continue
                        medians = [
                            median(group[i, arm]["phases"][stage][name] for i in pairs)
                            for arm in arms
                        ]
                        print(f"  {name:22} {medians[0]:9.4f}  {medians[1]:9.4f}")
                continue
            builds, runs = (summaries, runtime) if limit is None else (inline_builds, inline_runs)
            expected = meta["runs"]
            for (pair, arm), row in sorted(group.items()):
                if not expected or len(row["runs"]) != expected:
                    raise ValueError(f"Missing program runs in {folder}")
                for metric in ("wall_s", "cpu_s"):
                    if row["run"][metric] != median(t[metric] for t in row["runs"]):
                        raise ValueError(f"Inconsistent program time in {folder}")
                if ("core" in row) != (package == "turbopack-cli"):
                    raise ValueError(f"Unexpected edit stages in {folder}")
                label = {**tag, "pair": pair, "arm": arm}
                flat = {**label, "load_1m": round(row["load"], 2), "bytes": row["bytes"]}
                for stage in STAGES:
                    if stage != "run":
                        flat[stage + "_compiled"] = row.get(stage, {}).get("compiled", "")
                    for k in ("wall_s", "cpu_s"):
                        flat[stage + "_" + k] = round(row[stage][k], 6) if stage in row else ""
                builds.append(flat)
                for i, t in enumerate(row["runs"], start=1):
                    runs.append({**label, "run": i, **{k: round(v, 6) for k, v in t.items()}})
            for stage in STAGES:
                if stage not in group[1, arms[0]]:
                    continue
                for key in ("wall_s", "cpu_s"):
                    a = [group[i, arms[0]][stage][key] for i in pairs]
                    if reference:
                        print(f"  {stage:6} {key:6} {median(a):9.5f}  stock ThinLTO")
                        continue
                    b = [group[i, arms[1]][stage][key] for i in pairs]
                    wins = sum(y < x for x, y in zip(a, b, strict=True))
                    change = (median(b) / median(a) - 1) * 100
                    print(
                        f"  {stage:6} {key:6} {median(a):9.5f}  {median(b):9.5f}  "
                        f"{change:+6.1f}%   {wins}/{len(a)} lower"
                    )
            print(
                "  size in bytes", *(median(group[i, arm]["bytes"] for i in pairs) for arm in arms)
            )
    if len(size_packages) == 2 and size_packages["s"] != size_packages["z"]:
        raise ValueError("Size modes covered different crates or object counts")
    if args.out:
        args.out.mkdir(exist_ok=True, parents=True)
        save(args.out / "scale-builds.csv", summaries)
        save(args.out / "scale-runs.csv", runtime)
        save(args.out / "scale-coverage.csv", audits)
        save(args.out / "scale-size.csv", sizes)
        save(args.out / "scale-layout.csv", layouts)
        save(args.out / "scale-phases.csv", phases)
        save(args.out / "scale-inline-builds.csv", inline_builds)
        save(args.out / "scale-inline-runs.csv", inline_runs)


if __name__ == "__main__":
    main()
