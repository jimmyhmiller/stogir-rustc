"""The toolchain that `build.sh toolchain` puts together, as someone who linked it has it:
plain cargo and rustc, nothing said of a backend."""

import os
import re
import subprocess
import tempfile
from pathlib import Path

import host

folder = host.build_folder() / "toolchain"
base = host.settings({k: v for k, v in os.environ.items() if not k.startswith(("SG_", "CARGO_", "RUST", "DECLARATIVE_"))})
base["PATH"] = str(folder / "bin") + os.pathsep + base["PATH"]


def run(*cmd, where, **env):
    p = subprocess.run(list(map(str, cmd)), cwd=where, env={**base, **env}, capture_output=True, text=True, check=False)
    if p.returncode:
        raise SystemExit(f"{cmd} in {where}: {p.returncode}\n{p.stdout}\n{p.stderr}")
    return p.stdout


MAIN = """
use std::collections::HashMap;
fn main() {
    let words: HashMap<String, usize> = "a bc def a".split(' ').map(|w| (w.to_string(), w.len())).collect();
    let mut all: Vec<_> = words.into_iter().collect();
    all.sort();
    let caught = std::panic::catch_unwind(|| std::fs::read_to_string("/nowhere/at/all").unwrap()).is_err();
    let sum: u64 = std::thread::spawn(|| (1..=10u64).sum()).join().unwrap();
    println!("{all:?} {caught} {sum} {:.3} {}", 2f64.sqrt(), made::made!());
}
#[test]
fn adds() { assert_eq!(1 + 1, 2) }
"""
SAYS = "[(\"a\", 1), (\"bc\", 2), (\"def\", 3)] true 55 1.414 7"
LIBRARY = """
/// Twice it.
///
/// ```
/// assert_eq!(used::twice(4), 8);
/// ```
pub fn twice(x: u32) -> u32 { x * 2 }
"""
with tempfile.TemporaryDirectory(prefix="toolchain-test-") as name:
    tmp = Path(name).resolve()
    said = run("rustc", "-vV", where=tmp)
    if not re.search(r"^Stogir version: [0-9a-f]{16}$", said, re.M) or "LLVM version" not in said:
        raise SystemExit("rustc does not say it has Stogir:\n" + said)
    if Path(run("rustc", "--print=sysroot", where=tmp).strip()) != folder.resolve():
        raise SystemExit("The toolchain takes another's libraries")

    for crate, kind, text in (("made", "proc-macro = true", "#[proc_macro]\npub fn made(_: proc_macro::TokenStream) -> proc_macro::TokenStream { \"7\".parse().unwrap() }"),
                              ("used", "", LIBRARY), ("program", None, MAIN)):
        (tmp / crate / "src").mkdir(parents=True)
        (tmp / crate / "src" / ("main.rs" if kind is None else "lib.rs")).write_text(text)
        needs = 'made = { path = "../made" }\nused = { path = "../used" }' if kind is None else ""
        (tmp / crate / "Cargo.toml").write_text(
            f'[package]\nname = "{crate}"\nversion = "0.1.0"\nedition = "2024"\n' + (f"[lib]\n{kind}\n" if kind else "") + f"[dependencies]\n{needs}\n")
    (tmp / "program/build.rs").write_text('fn main() { println!("cargo::rustc-env=BUILT=1") }\n')
    (tmp / "Cargo.toml").write_text('[workspace]\nmembers = ["made", "used", "program"]\nresolver = "3"\n')

    # Every unit is Stogir's, with nothing asked of Cargo but the usual.
    for how, env in {
        "dev": {}, "release": {}, "release, fat LTO": {"CARGO_PROFILE_RELEASE_LTO": "fat"},
        "release, thin LTO": {"CARGO_PROFILE_RELEASE_LTO": "thin"}, "release, s": {"CARGO_PROFILE_RELEASE_OPT_LEVEL": "s"},
    }.items():
        log = tmp / "log"
        log.unlink(missing_ok=True)
        out = run("cargo", "run", "--quiet", "--offline", *(["--release"] if how != "dev" else []), where=tmp, SG_LOG=str(log),
                  CARGO_TARGET_DIR=str(tmp / ("target-" + how.replace(", ", "-").replace(" ", "-"))), **env).strip()
        units = [line.split("\t")[0] for line in log.read_text().splitlines()]
        if out != SAYS or not units or set(units) != {"stogir"}:
            raise SystemExit(f"{how}: {out}, units by {set(units)}")
        print(f"{how}: {len(units)} units, all native", flush=True)
    for cmd in (["test", "--offline"], ["test", "--offline", "--release"], ["clippy", "--offline"], ["fmt"], ["doc", "--offline", "--no-deps"]):
        run("cargo", *cmd, where=tmp)
        print("cargo", *cmd, flush=True)

    # With no unwinding, by std's shared library, without std, and by LLVM when asked.
    source = tmp / "one.rs"
    source.write_text('fn main() { println!("{:?}", std::env::args().skip(1).map(|x| x.len()).collect::<Vec<_>>()) }')
    libraries = run("rustc", "--print=target-libdir", where=tmp).strip()
    for flags in (["-Cpanic=abort"], ["-Cpanic=abort", "-Clto=fat", "-O"], ["-Cprefer-dynamic"], ["-O", "-Cinstrument-coverage"], ["-Zcodegen-backend=llvm", "-O"]):
        run("rustc", *flags, source, "-o", tmp / "one", where=tmp)
        if run(tmp / "one", "ab", "c", where=tmp, **{host.LIBRARIES: libraries, "LLVM_PROFILE_FILE": str(tmp / "counts.profraw")}).strip() != "[2, 1]":
            raise SystemExit(f"{flags}: wrong")
        print("rustc", *flags, flush=True)
    if not (tmp / "counts.profraw").exists():
        raise SystemExit("Nothing counted")

    # What std is made of, and where its sources are said to be.
    crash = tmp / "crash.rs"
    crash.write_text("fn main() { let x: Vec<u8> = Vec::new(); println!(\"{}\", x[std::env::args().count()]) }")
    run("rustc", "-g", crash, "-o", tmp / "crash", where=tmp)
    told = subprocess.run([tmp / "crash"], env=dict(base, RUST_BACKTRACE="full"), capture_output=True, text=True, check=False).stderr
    if "crash.rs:1" not in told or "library/std/src/panicking.rs" not in told:
        raise SystemExit("A panic does not say where it was:\n" + told)
    print("a panic's trace, through std's own lines")
