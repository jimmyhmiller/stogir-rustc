"""Check cached builds, caller flags and strict mode with the Cargo launcher."""

import os
import re
import subprocess
import tempfile
from pathlib import Path

import host

root = Path(__file__).resolve().parents[1]
base = {
    k: v
    for k, v in os.environ.items()
    if k == "SG_OUT" or not k.startswith(("SG_", "CARGO_PROFILE_", "DECLARATIVE_"))
}
for key in (
    "RUSTFLAGS",
    "CARGO_ENCODED_RUSTFLAGS",
    "RUSTC",
    "RUSTC_WRAPPER",
    "RUSTC_WORKSPACE_WRAPPER",
    "CARGO_INCREMENTAL",
):
    base.pop(key, None)


def run(name, release=True, refusal=None, options=(), **extra):
    log = folder / (name + ".tsv")
    env = dict(base, CARGO_TARGET_DIR=str(folder / "target"), SG_LOG=str(log), **extra)
    cmd = [root / "cargo-stogir", "run", "--quiet", "--offline", "--locked", *options]
    if release:
        cmd.append("--release")
    p = subprocess.run(
        cmd, cwd=root / "examples/cargo-demo", env=env, check=False, capture_output=True, text=True
    )
    if refusal:
        if p.returncode == 0 or refusal not in p.stderr:
            raise SystemExit(name + " should have been rejected\n" + p.stderr)
    elif p.returncode or p.stderr or p.stdout.strip() != "3696561948022790267 138":
        raise SystemExit(f"{name} failed\n{p.stdout}\n{p.stderr}")
    rows = [line.split("\t") for line in log.read_text().splitlines()] if log.exists() else []
    print(name, len(rows), "new target objects", sorted({r[0] for r in rows}), flush=True)
    return rows


def verify(rows, backend, level=None):
    if not rows or any(r[0] != backend for r in rows):
        raise SystemExit("backend selection or cache isolation failed")
    # The allocator's own module has no level, but when it is joined with others.
    if level is not None and {r[5] for r in rows} - {"0"} != {str(level)} - {"0"}:
        raise SystemExit("the caller's optimization level was lost")


def check_host(folder, level):
    log = folder / f"host-{level}.tsv"
    target = folder / "host-target"
    env = dict(base, CARGO_TARGET_DIR=str(target), SG_LOG=str(log), SG_HOST="1", SG_ONLY="1")
    cmd = [root / "cargo-stogir", "run", "--quiet", "--offline", "--locked"]
    if level == "release":
        cmd.append("--release")
    output = subprocess.check_output(cmd, cwd=root / "examples/tokio", env=env, text=True)
    if output.strip() != "262144 frames, 67108864 bytes, sum 34359607296":
        raise SystemExit("Incorrect Tokio output")
    records = [line.split("\t") for line in log.read_text().splitlines()]
    verify(records, "stogir")
    objects = [Path(r[1]) for r in records]
    built = [p.name for p in objects if p.is_relative_to(target / level)]
    for prefix in ("build_script_build", "tokio_macros"):
        if not any(name.startswith(prefix) for name in built):
            raise SystemExit(f"Missing {level} host compilation of {prefix}")
    if not any(
        p.is_relative_to(target / host.TARGET / level)
        and p.name.startswith("check_tokio")
        for p in objects
    ):
        raise SystemExit("Missing Tokio target compilation")
    print(
        level, len(built), "host objects and", len(objects) - len(built), "target objects", flush=True
    )


def check_decline(folder, level):
    # The stack protector's checks are LLVM's to make.
    # Check the original modules still reach LLVM on a normal decline,
    # and the strict route fails before the LLVM optimizer can run.
    source = folder / "fallback.rs"
    source.write_text("""#[inline(never)]
fn same(x: u64) -> u64 { x }
fn main() { if same(std::hint::black_box(5)) == 5 { println!("ok") } }
""")
    backend = host.plugin(host.build_folder())
    for strict in (False, True):
        out = folder / f"decline-{level}-{strict}"
        out.mkdir()
        log, phases = out / "trace", out / "phases"
        env = host.settings(dict(base, SG_LOG=str(log), SG_PHASES=str(phases)))
        if strict:
            env["SG_ONLY"] = "1"
        cmd = [
            "rustc",
            host.CHANNEL,
            f"-Zcodegen-backend={backend}",
            "-Cembed-bitcode=no",
            "-Ccodegen-units=1",
            "-Zstack-protector=all",
            f"-Copt-level={level}",
            *(["-g"] if not level else []),
            source,
            "--out-dir",
            out,
        ]
        p = subprocess.run(cmd, env=env, capture_output=True, text=True, check=False)
        records = [s.split("\t") for s in log.read_text().splitlines()]
        events = [s.split("\t")[2] for s in phases.read_text().splitlines()]
        declined = [r for r in records if r[0] != "stogir"]
        if not declined or declined != records or any("sspreq" not in r[-1] for r in declined):
            raise SystemExit(f"Unexpected decline: {records}")
        used = [e for e in events if e in ("pre", "post", "llvm_emit")]
        if strict:
            if (
                not p.returncode
                or any(r[0] != "rejected" for r in declined)
                or used
                or (out / "fallback").exists()
            ):
                raise SystemExit("Strict rejection reached LLVM")
        elif (
            p.returncode
            or any(r[0] != "llvm" for r in declined)
            or used.count("llvm_emit") != len(declined)
            or "pre" not in used  # the allocator's module has none
            or "post" in used
            or events.count("decline") != len(declined)
            or subprocess.check_output([out / "fallback"]) != b"ok\n"
        ):
            raise SystemExit(f"Broken LLVM fallback {events}\n{p.stderr}")
    print(f"-O{level} normal decline and strict rejection verified", flush=True)


def check_flags(folder):
    # A flag is kept to or refused, never dropped without a word.
    source = folder / "flags.rs"
    source.write_text("""#![crate_type = "lib"]
#![no_builtins]
#[unsafe(no_mangle)]
pub fn leaf(a: &mut [u64; 8], b: u64) -> u64 {
    for x in a.iter_mut() { *x = x.wrapping_mul(b) ^ b; }
    a[3]
}
#[unsafe(no_mangle)]
pub unsafe fn clear(p: *mut u8, n: usize) {
    let mut i = 0;
    while i < n { unsafe { *p.add(i) = 0 }; i += 1; }
}
""")
    backend = host.plugin(host.build_folder())
    prefix = host.LLVM / "bin"
    output = folder / "flags.o"

    def build(level, *flags):
        output.unlink(missing_ok=True)
        cmd = ["rustc", host.CHANNEL, f"-Zcodegen-backend={backend}", "-Cembed-bitcode=no",
               f"-Copt-level={level}", "--emit=obj", *flags, source, "-o", output]
        return subprocess.run(cmd, env=dict(base, SG_ONLY="1"), capture_output=True, text=True, check=False)

    for level in (0, 1, 2, 3, "s", "z"):
        for flag in ("yes", "no"):
            p = build(level, f"-Cforce-frame-pointers={flag}")
            if p.returncode:
                raise SystemExit(f"-O{level} is not native\n{p.stderr}")
            code = subprocess.check_output([prefix / "llvm-objdump", "-d", output], text=True)
            records = len(re.findall(r"x29, sp|%rsp, %rbp|\(%rsp\), %rbp", code))
            if flag == "yes" and records < 2 or flag == "no" and level not in (0, 1) and records:
                raise SystemExit(f"-O{level} force-frame-pointers={flag}: {records} frame records")
        if "memset" in subprocess.check_output([prefix / "llvm-nm", output], text=True):
            raise SystemExit(f"-O{level} calls memset from a crate with no_builtins")
    for flag in ("-Zpatchable-function-entry=8", "-Zinstrument-mcount", "-Zinstrument-xray=always",
                 "-Zstack-protector=all", "-Zemit-stack-sizes"):
        p = build(3, flag)
        if not p.returncode or "Stogir declined" not in p.stderr:
            raise SystemExit(f"{flag} should have been refused\n{p.stderr}")
    p = build(3, "-Cllvm-args=-fp-contract=off")
    if p.returncode or "takes nothing from `-Cllvm-args`" not in p.stderr:
        raise SystemExit(f"-Cllvm-args should have been compiled without, and said so\n{p.stderr}")
    print("flags kept to or refused", flush=True)
    check_targets(folder)


# A crate that needs nothing compiled for its target.
BARE = """#![feature(no_core, lang_items)]
#![no_core]
#![crate_type = "rlib"]
#[lang = "pointee_sized"] pub trait PointeeSized {}
#[lang = "meta_sized"] pub trait MetaSized: PointeeSized {}
#[lang = "sized"] pub trait Sized: MetaSized {}
#[lang = "copy"] pub trait Copy {}
impl Copy for u32 {}
#[no_mangle] pub fn second(_: u32, b: u32) -> u32 { b }
"""


def check_targets(folder):
    """Another machine's or system's code is LLVM's to make, and never this machine's."""
    source, output = folder / "bare.rs", folder / "bare.o"
    source.write_text(BARE)
    for target, magic in {
        "x86_64-apple-darwin": b"\xcf\xfa\xed\xfe\x07\x00\x00\x01",
        "aarch64-apple-ios": b"\xcf\xfa\xed\xfe\x0c\x00\x00\x01",
        "aarch64-unknown-none": b"\x7fELF",
        "wasm32-unknown-unknown": b"\0asm",
        "x86_64-pc-windows-msvc": b"\x64\x86",
    }.items():
        cmd = ["rustc", host.CHANNEL, f"-Zcodegen-backend={host.plugin(host.build_folder())}",
               "-Awarnings", "--target", target, "--emit=obj", source, "-o", output]
        strict = subprocess.run(cmd, env=dict(base, SG_ONLY="1"), capture_output=True, text=True, check=False)
        if not strict.returncode or "another machine or system" not in strict.stderr:
            raise SystemExit(f"{target} should have been refused\n{strict.stderr}")
        p = subprocess.run(cmd, env=base, capture_output=True, text=True, check=False)
        if p.returncode or not output.read_bytes().startswith(magic):
            raise SystemExit(f"{target} is not LLVM's\n{p.stderr}")
        output.unlink()
    print("other targets compiled by LLVM", flush=True)


def check_environment(folder):
    """A build script finds the tools its user has, and is told nothing of ours."""
    package = folder / "environment"
    (package / "src").mkdir(parents=True)
    (package / "Cargo.toml").write_text('[package]\nname = "environment"\nversion = "0.1.0"\nedition = "2024"\n')
    (package / "build.rs").write_text("""fn main() {
    let path = std::env::var("PATH").unwrap();
    let ours = std::env::vars().any(|(name, _)| name.starts_with("LLVM") || name.starts_with("STOGIR"));
    println!("cargo::rustc-env=SAID={ours} {path}");
}
""")
    (package / "src/main.rs").write_text('fn main() { println!("{}", env!("SAID")) }\n')
    env = {k: v for k, v in base.items() if not k.startswith(("LLVM", "STOGIR"))}
    said = subprocess.check_output([root / "cargo-stogir", "run", "--quiet", "--offline"], cwd=package, env=env, text=True).strip()
    ours, _, path = said.partition(" ")
    if ours != "false" or not path.endswith(env["PATH"]) or str(host.LLVM) in path.removesuffix(env["PATH"]):
        raise SystemExit(f"The launcher changes what a build script finds: {said}")
    print("build scripts have their user's environment", flush=True)


with tempfile.TemporaryDirectory(prefix="stogir-launch-") as tmp:
    folder = Path(tmp)
    check_environment(folder)
    check_flags(folder)
    for level in (0, 3):
        check_decline(folder, level)
    verify(run("forced", SG_FORCE_LLVM="1"), "llvm", 3)
    verify(run("strict", SG_ONLY="1"), "stogir", 3)
    if run("cached", SG_ONLY="1"):
        raise SystemExit("fresh objects in an unchanged build")
    verify(run("flags", SG_ONLY="1", RUSTFLAGS="-Copt-level=2"), "stogir", 2)
    for level in ("s", "z"):
        verify(
            run("size-" + level, SG_ONLY="1", CARGO_PROFILE_RELEASE_OPT_LEVEL=level),
            "stogir",
            level,
        )
    verify(run("encoded", SG_ONLY="1", CARGO_ENCODED_RUSTFLAGS="-C\x1fopt-level=1"), "stogir", 1)
    # Cargo would forget the launcher's own.
    verify(run("configured", SG_ONLY="1", options=["--config", "profile.release.opt-level=1"]), "stogir", 1)
    verify(run("debug", release=False), "stogir", 0)
    verify(run("debug-strict", release=False, SG_ONLY="1"), "stogir", 0)
    verify(
        run("optimized-lines", CARGO_PROFILE_RELEASE_DEBUG="line-tables-only", SG_ONLY="1"),
        "stogir",
        3,
    )
    verify(run("optimized-debug", CARGO_PROFILE_RELEASE_DEBUG="2", SG_ONLY="1"), "stogir", 3)
    for kind in ("fat", "thin"):
        verify(run("lto-" + kind, SG_ONLY="1", CARGO_PROFILE_RELEASE_LTO=kind), "stogir", 3)
    # Build scripts are for this machine, which another's backend is not.
    for profile in ("debug", "release") if host.TARGET == host.HERE else ():
        check_host(folder, profile)
