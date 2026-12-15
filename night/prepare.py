"""Apply the adapter only to a local copy of the pinned rustc-dev sources."""

import hashlib
import os
import shutil
import subprocess
import tomllib
from pathlib import Path

source = Path(os.environ["COMPILER"]) / "rustc_codegen_llvm"
dest = Path("night/src")
expected = {
    "lib.rs": "c385eae46752ab20e882d1fbfe61c3fc817f30b88c0fd15c3b92333a54838b19",
    "back/write.rs": "db88db2fac913b8b1ec4f1bc372589491ae07bc40607d5ee8b5b477f7e68a5e9",
}
for name, checksum in expected.items():
    if hashlib.sha256((source / "src" / name).read_bytes()).hexdigest() != checksum:
        raise SystemExit(f"rustc-dev source differs at {name}. Expected nightly-2026-08-20.")
shutil.copytree(source / "src", dest, dirs_exist_ok=True)
shutil.copyfile(Path(__file__).with_name("timing.rs"), dest / "back/timing.rs")
patch = Path(__file__).with_name("rustc.patch").resolve()
subprocess.run(["patch", "-s", "-p1", "-i", str(patch)], cwd=dest, check=True)

# Get rustc_private dependencies from the exact sysroot that will load this backend.
deps = tomllib.loads((source / "Cargo.toml").read_text())["dependencies"]
libdir = Path(os.environ["RLIB"])
args = []
for dep in deps:
    name = dep.replace("-", "_")
    metas = list(libdir.glob(f"lib{name}-*.rmeta"))
    if len(metas) > 1:
        metas = [p for p in metas if not p.with_suffix(".rlib").exists()]
    if len(metas) > 1:
        raise SystemExit(f"Ambiguous rustc-dev dependency {name}")
    args.extend(["--extern", name + "=" + str(metas[0]) if metas else name])
Path("night/deps.args").write_text("\n".join(args) + "\n")
