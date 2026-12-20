"""Run the tests of test/ that a build has to pass, on the build in SG_OUT or out/rustc.
What each printed is beside the build, and here if it failed.

    python3 tools/gates.py [--only rustc,abi] [--without toolchain]
"""

import argparse
import os
import subprocess
import sys
import time
from pathlib import Path

root = Path(__file__).resolve().parents[1]
GATES = {
    "importer": [],
    "builder": [], "rustc": ["--strict"], "abi": [], "launcher": [], "differential": [], "listing": [], "debug": [],
    "entries": [], "simd": ["--no-half"], "toolchain": [],
}


def names(text):
    chosen = text.split(",")
    if unknown := [name for name in chosen if name not in GATES]:
        raise argparse.ArgumentTypeError(f"{', '.join(unknown)} is none of {', '.join(GATES)}")
    return chosen


parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
parser.add_argument("--only", type=names, default=list(GATES))
parser.add_argument("--without", type=names, default=[])
args = parser.parse_args()
build = Path(os.environ.get("SG_OUT", root / "out/rustc")).resolve()
failed = []
for name in args.only:
    if name in args.without:
        continue
    log, start = build / f"{name}.txt", time.monotonic()
    with log.open("w") as to:
        code = subprocess.run([sys.executable, "-B", root / "test" / f"{name}.py", *GATES[name]], stdout=to, stderr=subprocess.STDOUT, check=False).returncode
    print(f"{name}: {'passes' if code == 0 else 'FAILS'} in {time.monotonic() - start:.0f} s", flush=True)
    if code:
        failed.append(name)
        print("\n".join("    " + line for line in log.read_text(errors="replace").splitlines()[-40:]), flush=True)
raise SystemExit(f"{', '.join(failed)} failed" if failed else 0)
