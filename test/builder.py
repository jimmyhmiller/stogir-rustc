"""Ensure native rustc builds really bypass LLVM instruction construction."""

import os
import re
import subprocess
import tempfile
from pathlib import Path

import host

root = host.ROOT
build = host.build_folder()
base = host.settings({
    k: v for k, v in os.environ.items()
    if not k.startswith(("SG_", "CARGO_PROFILE_", "DECLARATIVE_"))
    and k not in ("RUSTFLAGS", "CARGO_ENCODED_RUSTFLAGS", "RUSTC", "RUSTC_WRAPPER",
                  "RUSTC_WORKSPACE_WRAPPER", "CARGO_INCREMENTAL")
})
base["SG_OUT"] = str(build)
rustc = ["rustc", host.CHANNEL, "--edition=2021"]
backend = f"-Zcodegen-backend={host.plugin(build)}"
source = root / "test/builder.rs"
report = re.compile(
    r"Stogir builder=direct functions=(\d+) direct_ops=(\d+) llvm_instructions=(\d+) "
    r"abi_calls=(\d+) abi_entries=(\d+) intrinsic_helpers=(\d+)"
)


def run(command, *, expect_failure=False, **settings):
    p = subprocess.run(command, env=dict(base, **settings), cwd=folder, capture_output=True, text=True)
    if bool(p.returncode) != expect_failure:
        raise SystemExit(f"Unexpected exit {p.returncode} for {command}\n{p.stderr}\n{p.stdout}")
    return p


def audit(command, direct, *, expect_units=None, **settings):
    log = folder / "units.tsv"
    log.unlink(missing_ok=True)
    p = run(command, SG_ONLY="1", SG_REPORT="1", SG_LOG=str(log), **settings)
    rows = [line.split("\t") for line in log.read_text().splitlines()]
    if not rows or any(row[0] != "stogir" for row in rows):
        raise SystemExit(f"Unexpected emitter for {command}: {rows}")
    if expect_units is not None and len(rows) != expect_units:
        raise SystemExit(f"Expected {expect_units} emitted units for {command}, got {rows}")
    units = [tuple(map(int, m)) for m in report.findall(p.stderr)]
    if direct:
        counts = sorted(int(row[4]) for row in rows)
        if sorted(u[1] for u in units) != counts or not any(counts) or any(u[2] for u in units):
            raise SystemExit(f"Expected only direct units with no LLVM instructions\n{p.stderr}")
        if source in command and any(any(u[3:]) for u in units):
            raise SystemExit(f"Unexpected helper functions on ordinary Rust code\n{p.stderr}")
    elif "Stogir builder=direct" in p.stderr or not any(int(row[4]) for row in rows):
        raise SystemExit(f"Expected the LLVM IR builder with Stogir emission\n{p.stderr}")
    return p.stdout


with tempfile.TemporaryDirectory(prefix="builder-", dir=build) as tmp:
    folder = Path(tmp)
    binary = folder / "builder"
    run([*rustc, source, "-o", binary])
    expected = run([binary]).stdout
    for level in ("0", "2"):
        cmd = [*rustc, backend, source, "-g", "--cfg=extended_floats",
               "-Ccodegen-units=3", f"-Copt-level={level}", "-o", binary]
        for builder in (None, "direct", "llvm"):
            settings = {"SG_BUILDER": builder} if builder else {}
            audit(cmd, builder != "llvm", **settings)
            if run([binary]).stdout != expected:
                raise SystemExit(f"Different program output at -O{level} with {builder or 'default'} builder")
    print("Native bodies and allocator shims agree with stock rustc. No LLVM instructions in direct units.")

    # Both builders receive the same callee and should keep the cold
    # branch out of the fallthrough path, even when the caller is cold.
    probe = folder / "layout.rs"
    probe.write_text("""#![no_std]
extern "C" {
    #[cfg_attr(left_cold, cold)] fn left(x: u32) -> u32;
    #[cfg_attr(right_cold, cold)] fn right(x: u32) -> u32;
}
#[cfg_attr(caller_cold, cold)]
#[no_mangle]
pub unsafe extern "C" fn choose(x: u32) -> u32 {
    if x < 100 { left(x) } else { right(x) }
}
""")
    layout = folder / "layout.o"
    cmd = [*rustc, backend, probe, "--crate-type=lib", "-Copt-level=3", "-Cpanic=abort",
           "-Cembed-bitcode=no", "-Ccodegen-units=1", f"--emit=obj={layout}"]
    for builder in ("direct", "llvm"):
        for cold, warm in (("left", "right"), ("right", "left")):
            for extra in ([], ["--cfg=caller_cold"]):
                audit([*cmd, f"--cfg={cold}_cold", *extra], builder == "direct",
                      expect_units=1, SG_BUILDER=builder)
                asm = run([host.LLVM / "bin/llvm-objdump", "-dr", layout]).stdout
                calls = re.findall(r"\s_?(left|right)(?=[\s+-]|$)", asm)
                if calls != [warm, cold]:
                    raise SystemExit(f"Wrong {builder} layout with {cold} cold, {extra}: {calls}\n{asm}")
    print("A cold callee goes last in both builders, independent of the caller.")

    # A request for original LLVM IR must include the bodies. Strict direct
    # builds have no IR to give and must refuse before publishing an object.
    ir = folder / "original.ll"
    obj = folder / "original.o"
    cmd = [*rustc, backend, source, "-Ccodegen-units=1", f"--emit=llvm-ir={ir},obj={obj}"]
    audit(cmd, False)
    if "define " not in ir.read_text() or not obj.stat().st_size:
        raise SystemExit("Missing LLVM function definitions or native object")
    ir.unlink()
    obj.unlink()
    p = run(cmd, SG_BUILDER="direct", expect_failure=True)
    if ir.exists() or obj.exists() or "requiring LLVM IR" not in p.stderr:
        raise SystemExit(f"An incompatible direct request published output or lacked a diagnostic\n{p.stderr}")
    print("LLVM IR requests contain definitions. Forced direct mode rejects incompatible output.")

    # std is built as both an rlib and a dylib. Its allocator shim must
    # follow the same choice as its code, even with embedded bitcode.
    library = folder / "library.rs"
    library.write_text("pub fn words(n: u32) -> Vec<u32> { (0..n).collect() }\n")
    cmd = [*rustc, backend, library, "--crate-type=rlib,dylib", "-Ccodegen-units=1"]
    audit([*cmd, "-Cembed-bitcode=yes"], False, expect_units=2)
    audit([*cmd, "-Cembed-bitcode=no"], True, expect_units=2, SG_BUILDER="direct")
    print("Mixed library outputs and allocator shims respect embed-bitcode.")

    hooks = root / "test/retag.rs"
    tagged = folder / "libtagged.rlib"
    for level in ("0", "2"):
        audit([*rustc, backend, hooks, "--cfg=tagged", "--crate-name=tagged", "--crate-type=rlib",
               "-Zcodegen-emit-retag", "-Cembed-bitcode=no", f"-Copt-level={level}", "-o", tagged],
              True, SG_BUILDER="direct")
        run([*rustc, hooks, "--extern", f"tagged={tagged}", "-o", binary])
        run([binary])
    print("Both pointer retag hooks receive the expected arguments.")

    # A shared Cargo target directory should not disguise a change of builder.
    cmd = [root / "cargo-stogir", "run", "--quiet", "--locked", "--offline",
           "--manifest-path", root / "examples/cargo-demo/Cargo.toml"]
    settings = dict(CARGO_TARGET_DIR=str(folder / "cargo"), SG_HOST="1")
    imported = audit(cmd, False, SG_BUILDER="llvm", **settings)
    native = audit(cmd, True, SG_BUILDER="direct", **settings)
    default = audit(cmd, True, **settings)
    if native != imported or default != imported:
        raise SystemExit("Cargo demo output differs between builders")
    print("Cargo rebuilt with the selected builder in the same target directory.")
