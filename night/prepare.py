"""Apply the adapter only to a local copy of the nightly's own sources of its LLVM backend."""

import os
import re
import shutil
import subprocess
import tomllib
from pathlib import Path

source = Path(os.environ["COMPILER"]) / "rustc_codegen_llvm"
dest = Path("night/src")
shutil.rmtree(dest, ignore_errors=True)
shutil.copytree(source / "src", dest)
for module in ("timing.rs", "phases.rs", "pipeline.rs"):
    shutil.copyfile(Path(__file__).with_name(module), dest / module)
shutil.copytree(Path(__file__).with_name("direct"), dest / "direct")


def operation_numbers():
    """Publish the same instruction numbers as lang.ops to the rustc traits."""
    importer = Path(__file__).resolve().parents[1] / "importer"
    used = set()
    for name in ("llvm.ops", "builder.ops"):
        source = re.sub(r"(?m)#.*$", "", (importer / name).read_text())
        highest = 0
        for declaration in re.split(r"(?m)^op\s+", source)[1:]:
            match = re.match(r'(\[[^]]+\]|[\w-]+)\s+(\d+|")', declaration)
            if not match:
                raise SystemExit(f"unknown operation syntax in {name}: {declaration!r}")
            names, number = match.groups()
            for op in names.strip("[]").split(","):
                code = max(256, highest + 1) if number == '"' else int(number)
                if code in used:
                    raise SystemExit(f"duplicate operation number {code} in {name}")
                highest = max(highest, code)
                used.add(code)
                symbol = op.strip().upper().replace("-", "_")
                yield f"pub const {symbol}: u32 = {code};"


(dest / "direct" / "op.rs").write_text("\n".join(operation_numbers()) + "\n")
patch = Path(__file__).with_name("rustc.patch").resolve()
# Where the lines around a change are not as they were, someone has to look at it again.
done = subprocess.run(["patch", "-s", "-p1", "-F0", "-i", str(patch)], cwd=dest, capture_output=True, text=True)
if done.returncode:
    raise SystemExit(f"{patch.name} is not for this nightly's rustc_codegen_llvm:\n{done.stdout}{done.stderr}")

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
