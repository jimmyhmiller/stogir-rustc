"""Derive numeric operations and types from the same CIR definitions as Coil."""

import re
from pathlib import Path

definitions = (Path(__file__).resolve().parents[2] / "cir/cir.ops").read_text()
entries = []
for tag, prefix in [("type", "T_"), ("op", "OP_")]:
    matches = re.findall(r"^" + tag + r" ([A-Z0-9-]+) (?:= )?([0-9]+)", definitions, re.MULTILINE)
    if not matches:
        raise SystemExit("Missing CIR " + tag + " definitions")
    for name, number in matches:
        entries.append(f"  {prefix}{name.replace('-', '_')} = {number},\n")
Path("ops.h").write_text("enum {\n" + "".join(entries) + "};\n")
