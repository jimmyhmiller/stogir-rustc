"""Move to another nightly: install it, build for it, run its tests (gates.py), and only if all pass
make it the one this is for. Nothing is changed otherwise.

    python3 rustc/tools/follow.py [nightly-YYYY-MM-DD]     without one, the newest
"""

import argparse
import os
import re
import subprocess
import urllib.request
from pathlib import Path

root = Path(__file__).resolve().parents[1]
parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
parser.add_argument("nightly", nargs="?")
parser.add_argument("--keep", action="store_true", help="run the gates, and leave the nightly as it is")
args = parser.parse_args()


def newest():
    """The day of the last nightly that was published."""
    with urllib.request.urlopen("https://static.rust-lang.org/dist/channel-rust-nightly.toml") as page:
        return "nightly-" + re.search(r'^date = "([\d-]+)"', page.read(4096).decode(), re.M)[1]


nightly = args.nightly or newest()
if not re.fullmatch(r"nightly-\d{4}-\d\d-\d\d", nightly):
    raise SystemExit(f"{nightly} is not the name of a nightly")
before = (root / "nightly").read_text().strip()
if nightly == before and not args.keep:
    raise SystemExit(f"{nightly} is the one already")
env = dict(os.environ, STOGIR_NIGHTLY=nightly, SG_OUT=str(root.parent / "out/follow" / nightly))
print(f"from {before} to {nightly}", flush=True)
subprocess.run(["rustup", "toolchain", "install", nightly, "--profile", "minimal", "--no-self-update"]
               + [x for c in ("rustc-dev", "rust-src", "llvm-tools", "clippy", "rustfmt") for x in ("--component", c)], check=True)
subprocess.run([root / "build.sh", "toolchain"], env=env, check=True)
env["LLVM_PREFIX"] = os.environ.get("LLVM_PREFIX") or str(root.parent / "out/llvm" / nightly)
if subprocess.run(["python3", root / "tools/gates.py"], env=env, check=False).returncode:
    raise SystemExit(f"{nightly} does not pass; still {before}")
if not args.keep:
    (root / "nightly").write_text(nightly + "\n")
    print(f"now {nightly}")
