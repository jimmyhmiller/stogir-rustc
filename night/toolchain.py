"""Put together a toolchain that rustup can link: the nightly's own programs, with Stogir
as the backend of its rustc, and `std` compiled by that."""

import ctypes
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

build = Path.cwd()
target, sysroot = sys.argv[1], Path(sys.argv[2]).resolve(strict=True)
mac = target.endswith("darwin")
suffix = ".dylib" if mac else ".so"
WANTED = ("rustc", "cargo", "rust-std", "rustfmt-preview", "clippy-preview", "llvm-tools", "llvm-tools-preview")
kept, made = build / "toolchain", build / "toolchain.part"
for old in (made, build / "toolchain.old"):
    shutil.rmtree(old, ignore_errors=True)


def put(name, source=None):
    """A file of the nightly's, or `source` in its place. What is the same takes no room: but
    a Mac says of a file with two names either of them, and rustc goes by its own, so there
    it is a copy whose contents are shared."""
    source, dest = source or sysroot / name, made / name
    dest.parent.mkdir(parents=True, exist_ok=True)
    if mac and ctypes.CDLL(None).clonefile(os.fsencode(source), os.fsencode(dest), 0) == 0:
        return
    try:
        if mac:
            raise OSError
        os.link(source, dest, follow_symlinks=False)
    except OSError:
        shutil.copy2(source, dest, follow_symlinks=False)


def manifest(component):
    for name in (component + "-" + target, component):
        path = sysroot / "lib/rustlib" / ("manifest-" + name)
        if path.exists():
            return [line.split(":", 1) for line in path.read_text().splitlines()]
    return []


for component in WANTED:
    files = manifest(component)
    if not files and component in ("rustc", "cargo", "rust-std"):
        raise SystemExit(f"{sysroot} has no {component}")
    for kind, name in files:
        if kind == "dir":
            for path in sorted((sysroot / name).rglob("*")):
                if not path.is_dir():
                    put(path.relative_to(sysroot))
        elif name != "bin/rustc":
            put(name)
# rustc itself is told which backend to take by what has its name.
put("libexec/rustc", sysroot / "bin/rustc")
put("bin/rustc", build / "moved/rustc")
backends = f"lib/rustlib/{target}/codegen-backends/"
put(backends + "librustc_codegen_stogir" + suffix, build / ("moved/libstogir" + suffix))
put(backends + "libstogir_import" + suffix, build / ("moved/libstogir_import" + suffix))

# ---------------------------------------------------------------- std

gone = [name for kind, name in manifest("rust-src") if kind == "file" and not (sysroot / name).exists()]
if gone or not manifest("rust-src"):
    raise SystemExit(f"{sysroot} does not have all of rust-src ({len(gone)} files are gone, as {gone[:1]}):\n"
                     "  rustup component remove rust-src and rustup component add rust-src, for that toolchain")
source = made / "lib/rustlib/src/rust/library"
shutil.copytree(sysroot / "lib/rustlib/src/rust/library", source)
version = dict(
    line.split(": ", 1)
    for line in subprocess.check_output([made / "bin/rustc", "-vV"], text=True).splitlines()[1:]
)
if "Stogir version" not in version:
    raise SystemExit("The toolchain's rustc does not take Stogir")
libraries = made / "lib/rustlib" / target / "lib"
env = {k: v for k, v in os.environ.items()
       if not k.startswith(("CARGO", "RUST", "SG_", "DECLARATIVE_")) or k in ("CARGO_HOME", "RUSTUP_HOME")}
work = build / "toolchain-std"
shutil.rmtree(work, ignore_errors=True)
work.mkdir()
# What counts how often code runs is in C, which the nightly has compiled.
runtime = work / "libprofiler.a"
shipped = next(libraries.glob("libprofiler_builtins-*.rlib"))
shutil.copy2(shipped, runtime)
members = subprocess.check_output(["llvm-ar", "t", runtime], text=True).split()
subprocess.run(["llvm-ar", "d", runtime, *(m for m in members if "rcgu" in m or m.endswith((".rmeta", ".rmeta-link")))], check=True)
flags = [
    "-Zforce-unstable-if-unmarked", "-Cprefer-dynamic=no",
    f"--remap-path-prefix={source}=/rustc/{version['commit-hash']}/library",
    *(["-Zosx-rpath-install-name"] if mac else []),
]
env.update(
    RUSTC=str(made / "bin/rustc"), RUSTC_BOOTSTRAP="1", SG_ONLY="1", CARGO_TARGET_DIR=str(work / "target"),
    CARGO_INCREMENTAL="0", CARGO_ENCODED_RUSTFLAGS="\x1f".join(flags), __CARGO_DEFAULT_LIB_METADATA="stogir" + version["Stogir version"],
    LLVM_PROFILER_RT_LIB=str(runtime),
)
done = subprocess.run(
    [made / "bin/cargo", "build", "--profile=dist", "--locked", "--target", target, "-p", "sysroot",
     "--features", "backtrace panic-unwind profiler", "--message-format=json-render-diagnostics"],
    cwd=source, env=env, stdout=subprocess.PIPE, text=True,
)
if done.returncode:
    raise SystemExit("std was not built")
built = [
    Path(name)
    for line in done.stdout.splitlines()
    if (said := json.loads(line))["reason"] == "compiler-artifact" and "custom-build" not in said["target"]["kind"]
    for name in said["filenames"]
    if f"/{target}/" in name and name.endswith((".rlib", ".rmeta"))
]
# A shared library Cargo says by a name that is not its own; its own is beside the others.
built += {p.with_suffix(suffix) for p in built if p.suffix == ".rlib" and p.with_suffix(suffix).exists()}
if not {".rlib", ".rmeta", suffix} <= {p.suffix for p in built if p.name.startswith("libstd-")}:
    raise SystemExit("std is not among what was built")
for path in libraries.iterdir():
    if path.suffix in (".rlib", ".rmeta") or path.name.startswith(("libstd-", "libtest-")):
        path.unlink()
for path in built:
    shutil.copy2(path, libraries / path.name)
shutil.rmtree(work)

if kept.exists():
    kept.rename(build / "toolchain.old")
made.rename(kept)
shutil.rmtree(build / "toolchain.old", ignore_errors=True)
print(f"Ready: rustup toolchain link stogir {kept}")
