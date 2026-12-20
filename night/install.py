"""Publish immutable local libraries and Cargo configurations for this build."""

import hashlib
import json
import os
import shutil
import sys
from pathlib import Path

root = Path.cwd()
target = sys.argv[1]
sysroot = Path(sys.argv[2]).resolve(strict=True)
suffix = ".dylib" if sys.platform == "darwin" else ".so"
names = ("libstogir" + suffix, "libstogir_import" + suffix)
# Where Apple's headers and libraries are; other systems have one place for theirs.
sdk = os.environ.get("SDKROOT", "")
sdk_setting = f"[env]\nSDKROOT = {json.dumps(sdk)}\n" if sdk else ""
# Cargo fingerprints the spelling of the backend flag. An in-place rebuild
# at a fixed path otherwise reuses objects from the previous emitter.
stamp = hashlib.sha256()
for name in names:
    stamp.update(hashlib.sha256((root / "night" / name).read_bytes()).digest())
dest = root / "backends" / stamp.hexdigest()
dest.mkdir(parents=True, exist_ok=True)
for name in names:
    src = root / "night" / name
    if not (dest / name).exists():
        shutil.copy2(src, dest / name)

# A fresh backend path also prevents strict mode from accepting a warm
# fallback object, or an LLVM control from reusing a native result.
for mode in ("rustc", "strict", "llvm", "direct", "direct-strict", "import", "import-strict"):
    path = dest / (mode + suffix)
    if not path.exists():
        path.symlink_to(names[0])
    text = f"""{sdk_setting}[build]
target = "{target}"
[target.{target}]
rustflags = [{json.dumps("-Zcodegen-backend=" + str(path))}]
"""
    tmp = root / (mode + ".toml.tmp")
    tmp.write_text(text)
    tmp.replace(root / (mode + ".toml"))
    # A separate host configuration avoids passing the workspace's target
    # linker, cfg or CPU flags to procedural macros and build scripts.
    host = f"""target-applies-to-host = false
[host]
rustflags = [{json.dumps("-Zcodegen-backend=" + str(path))}]
"""
    tmp = root / ("host-" + mode + ".toml.tmp")
    tmp.write_text(host)
    tmp.replace(root / ("host-" + mode + ".toml"))

# These paths are fixed for this build. Save them after publishing the
# config files so the launcher needs neither rustc nor Python to find them.
paths = root / "paths.tmp"
paths.write_text(f"{sysroot}\n{dest}\n{sdk}\n")
paths.replace(root / "paths")
