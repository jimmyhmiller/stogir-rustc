"""Audit fresh, saved target objects independently of the optional emitter trace."""

import json
import sys
from pathlib import Path

root, log = map(Path, sys.argv[1:])
# rustc writes one itself, of the names the linker is to keep.
objects = {p.resolve() for p in root.glob("*/*/out/*.rcgu.o") if "rustc_link_symbols" not in p.name}
inputs = {p.with_suffix(".o").resolve() for p in root.glob("*/*/out/*.rcgu.bc")}
if not objects or inputs != objects:
    raise SystemExit("Missing target units or mismatch between final bitcode and objects")
entries = {}
for line in log.read_text().splitlines() if log.exists() else []:
    emitter, filename, _, _, ir, level, reason = line.split("\t", 6)
    obj = Path(filename).resolve()
    if obj not in objects or obj in entries or emitter not in ("llvm", "stogir"):
        raise SystemExit("Unmatched, duplicate or invalid record for " + filename)
    if level not in {"0", "1", "2", "3", "s", "z", "offload"}:
        raise SystemExit("Unknown optimization level: " + level)
    entries[obj] = {
        "unit": obj.name,
        "emitter": emitter,
        "ir": int(ir),
        "level": int(level) if level.isdecimal() else level,
        "reason": reason,
    }
accepted = sum(r["emitter"] == "stogir" for r in entries.values())
print(
    json.dumps(
        {
            "objects": len(objects),
            "stogir": accepted,
            "fallback": len(entries) - accepted,
            "bypassed": len(objects) - len(entries),
            "traced": [entries[p] for p in sorted(entries)],
            "untraced": sorted(p.name for p in objects - entries.keys()),
        },
        indent=2,
    )
)
