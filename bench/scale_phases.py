"""Summarize one Cargo build traced by tools/src/trace.coil and the rustc plugin."""

import json
import re
import subprocess
from collections import Counter

OPTIMIZATION = {"pre", "post", "index", "import", "serialize"}
BACKEND = OPTIMIZATION | {"stogir", "llvm_emit", "decline"}
WORKERS = BACKEND | {"mono", "lower"}


def binary_sizes(binary, env, *, relocatable=False):
    """Measure Mach-O sections outside the Cargo and runtime timers."""
    sections = subprocess.check_output(["llvm-size", "-m", binary], env=env, text=True)
    headers = subprocess.check_output(
        ["llvm-objdump", "--macho", "--private-headers", binary], env=env, text=True
    )
    result = {"binary_bytes": binary.stat().st_size}
    names = ["__text", "__eh_frame"]
    names += ["__compact_unwind"] if relocatable else ["__unwind_info", "__LINKEDIT"]
    for name in names:
        # llvm-size -m uses (segment, section) for relocatable objects.
        amounts = re.findall(rf"(?:Section|Segment) (?:\(\w+, )?{name}\)?: (\d+)", sections)
        if not amounts and not relocatable and name in ("__text", "__LINKEDIT"):
            raise ValueError(f"Missing {name} in {binary}")
        result[name[2:].lower() + "_bytes"] = sum(map(int, amounts))
    for key in ("nsyms", "strsize"):
        [value] = re.findall(rf"^\s*{key}\s+(\d+)$", headers, re.MULTILINE)
        result[key] = int(value)
    return result


def summarize(folder, origin, build, package, arm, stage="clean"):
    """Sum thread CPU for workers and wait4 CPU for rustc and its subprocesses."""
    emitters = Counter()
    for line in (folder / "units.log").read_text().splitlines():
        emitter, _, _, _, _, _, reason = line.split("\t", 6)
        if emitter not in ("stogir", "llvm") or (arm == "forced") != (reason == "forced LLVM"):
            raise ValueError(f"Wrong emission route in {folder}")
        emitters[emitter] += 1
    totals = Counter()
    counts = Counter()
    roles = {"host": Counter(), "target": Counter()}
    occupied = []
    crates = []
    failed = []
    for path in sorted(folder.glob("*.tsv")):
        role = "host" if path.name.startswith("host-") else "target"
        lines = [s.split("\t") for s in path.read_text().splitlines()]
        if not lines or lines[-1][0] not in ("compiler", "failed"):
            raise ValueError(f"Missing compiler totals in {path}")
        kind, pid, name, begin, end, cpu = lines.pop()
        begin, end = int(begin), int(end)
        if not origin <= begin <= end:
            raise ValueError(f"Invalid compiler trace in {path}")
        if kind == "failed":
            if any(fields[2] in BACKEND for fields in lines):
                raise ValueError(f"Failed probe ran the backend in {path}")
            failed.append(int(cpu))
            continue
        costs = Counter(cpu=int(cpu))
        last = {}
        for fields in lines:
            if fields[0] == "queries":
                continue
            process, thread, phase, *times = fields
            a, b, used, p0, p1, c0, c1 = map(int, times)
            if process != pid or not begin <= a <= b <= end:
                raise ValueError(f"Inconsistent {phase} span in {path}")
            counts[phase] += 1
            if phase == "link":
                # Linking and archiving can spawn children. They run after worker join.
                costs[phase] += p1 - p0 + c1 - c0
                costs["link_wall"] += b - a
            if phase in WORKERS:
                if last.get(thread, 0) > a:
                    raise ValueError(f"Overlapping worker intervals in {path}")
                last[thread] = b
                costs[phase] += used
                if phase in BACKEND:
                    occupied.append((a, b))
        costs["backend"] = sum(costs[k] for k in BACKEND)
        costs["llvm_opt"] = sum(costs[k] for k in OPTIMIZATION)
        costs["other"] = costs["cpu"] - sum(costs[k] for k in WORKERS | {"link"})
        if min(costs.values()) < 0:
            raise ValueError(f"Invalid CPU balance in {path}")
        totals.update(costs)
        roles[role].update(costs)
        roles[role]["compilers"] += 1
        crates.append(
            dict(
                role=role,
                name=name,
                start=(begin - origin) / 1e9,
                stop=(end - origin) / 1e9,
                **{k: v / 1e9 for k, v in costs.items()},
            )
        )
    if (
        not emitters
        or counts["stogir"] != emitters["stogir"]
        or counts["llvm_emit"] != emitters["llvm"]
        or (arm == "forced" and counts["stogir"])
        or (arm == "stogir" and any(counts[k] for k in BACKEND - {"stogir"}))
    ):
        raise ValueError(f"Inconsistent object counts in {folder}: {counts} vs {emitters}")
    # The union is an upper bound on wall time directly occupied by backend
    # workers. Those intervals can still overlap other work in the build.
    busy, last = 0, origin
    for a, b in sorted(occupied):
        busy += max(0, b - max(last, a))
        last = max(last, b)
    residual = build["cpu_s"] - totals["cpu"] / 1e9
    if residual < 0 or busy / 1e9 > build["wall_s"]:
        raise ValueError(f"Phase totals exceed the Cargo build in {folder}")
    crates.sort(key=lambda c: c["start"])
    (folder / "crates.json").write_text(json.dumps(crates, indent=2) + "\n")
    library = "tokio" if package == "check-tokio" else "turbopack_core"
    result = {
        "stogir_objects": emitters["stogir"],
        "llvm_objects": emitters["llvm"],
        "cargo_etc_s": residual,
        "failed_probes": len(failed),
        "failed_probe_s": sum(failed) / 1e9,
        "backend_busy_wall_s": busy / 1e9,
    }
    for role, costs in roles.items():
        if stage == "clean" and not costs["backend"]:
            raise ValueError(f"No backend work for {role} in {folder}")
        result[role + "_compilers"] = costs["compilers"]
        result[role + "_s"] = costs["cpu"] / 1e9
        result[role + "_backend_s"] = costs["backend"] / 1e9
    for k in (
        "mono",
        "lower",
        "link",
        "other",
        "backend",
        "llvm_opt",
        "llvm_emit",
        "decline",
        "stogir",
    ):
        result[k + "_s"] = totals[k] / 1e9
    for label, name in [("library", library), ("app", package.replace("-", "_"))]:
        # Turbopack has a library and a binary named turbopack_cli. The
        # binary depends on the library and is the last one to finish.
        items = [c for c in crates if c["role"] == "target" and c["name"] == name]
        if not items and not (stage == "edit" and label == "library"):
            raise ValueError(f"Missing {name} in {folder}")
        item = max(items, key=lambda c: c["stop"]) if items else None
        result[label + "_start_s"] = item["start"] if item else None
        result[label + "_wall_s"] = item["stop"] - item["start"] if item else None
        result[label + "_cpu_s"] = item["cpu"] if item else None
        result[label + "_backend_s"] = item["backend"] if item else None
        result[label + "_link_wall_s"] = item.get("link_wall", 0) if item else None
        result[label + "_link_cpu_s"] = item.get("link", 0) if item else None
    return result
