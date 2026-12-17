"""What differs between the machines the suites run on: Apple silicon, and Linux on x86-64
and on AArch64. SG_TARGET names another than this one, for a `rustc` found first that compiles
for it and links programs that run here, through an emulator if they have to."""

import os
import platform
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HERE = {
    ("Darwin", "arm64"): "aarch64-apple-darwin",
    ("Linux", "x86_64"): "x86_64-unknown-linux-gnu",
    ("Linux", "aarch64"): "aarch64-unknown-linux-gnu",
}[platform.system(), platform.machine()]
TARGET = os.environ.get("SG_TARGET", HERE)
MAC = TARGET.endswith("darwin")
X64 = TARGET.startswith("x86_64")
# The nightly that the backend is for, as it is called, and as rustup's programs are told.
NIGHTLY = os.environ.get("STOGIR_NIGHTLY") or (ROOT / "nightly").read_text().strip()
CHANNEL = "+" + NIGHTLY
# The tools of its LLVM, as env.sh has them.
LLVM = Path(os.environ.get("LLVM_PREFIX") or ROOT.parent / "out/llvm" / NIGHTLY)
# Where a program looks for libraries first.
LIBRARIES = "DYLD_LIBRARY_PATH" if MAC else "LD_LIBRARY_PATH"
SUFFIX = ".dylib" if HERE.endswith("darwin") else ".so"     # the backend's own


def settings(env):
    """`env` with what a compiler has to be told here."""
    env = dict(env)
    if HERE.endswith("darwin"):
        env["SDKROOT"] = subprocess.check_output([ROOT / "tools/sdk.sh"], text=True).strip()
    return env


def image(program):
    """What was linked as `program`, which may be beside something that runs it elsewhere."""
    beside = Path(str(program) + ".elf")
    return beside if beside.exists() else program


def plugin(build):
    """The backend that a build in `build` made."""
    return Path(build) / "night" / ("libstogir" + SUFFIX)


def build_folder():
    return Path(os.environ.get("SG_OUT", ROOT.parent / "out/rustc")).resolve()
