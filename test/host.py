"""What differs between the machines the suites run on: Apple silicon and x86-64 Linux."""

import os
import platform
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TARGET = {
    ("Darwin", "arm64"): "aarch64-apple-darwin",
    ("Linux", "x86_64"): "x86_64-unknown-linux-gnu",
}[platform.system(), platform.machine()]
MAC = TARGET.endswith("darwin")
X64 = TARGET.startswith("x86_64")
# Where a program looks for libraries first.
LIBRARIES = "DYLD_LIBRARY_PATH" if MAC else "LD_LIBRARY_PATH"
SUFFIX = ".dylib" if MAC else ".so"


def settings(env):
    """`env` with what a compiler has to be told here."""
    env = dict(env)
    if MAC:
        env["SDKROOT"] = subprocess.check_output([ROOT / "tools/sdk.sh"], text=True).strip()
    return env


def plugin(build):
    """The backend that a build in `build` made."""
    return Path(build) / "night" / ("libstogir" + SUFFIX)


def build_folder():
    return Path(os.environ.get("SG_OUT", ROOT.parent / "out/rustc")).resolve()
