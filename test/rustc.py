"""Run Rust programs with stock and experimental rustc. Audit every fresh target unit."""

import argparse
import collections
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

import host

root = Path(__file__).resolve().parents[1]
build = Path(os.environ.get("SG_OUT", root.parent / "out/rustc"))
target = host.TARGET
channel = "+nightly-2026-08-20"
parser = argparse.ArgumentParser()
parser.add_argument("--out", type=Path)
parser.add_argument(
    "--strict",
    action="store_true",
    help="Use strict mode for both Cargo profiles. All tests require full native coverage.",
)
args = parser.parse_args()
base = {
    k: v
    for k, v in os.environ.items()
    if not k.startswith(("SG_", "CARGO_PROFILE_", "DECLARATIVE_"))
}
for name in (
    "RUSTFLAGS",
    "CARGO_ENCODED_RUSTFLAGS",
    "RUSTC",
    "RUSTC_WRAPPER",
    "RUSTC_WORKSPACE_WRAPPER",
):
    base.pop(name, None)
base = host.settings(base)
prefix = Path(base.get("LLVM_PREFIX", "/opt/homebrew/opt/llvm"))
base["PATH"] = str(prefix / "bin") + os.pathsep + base["PATH"]


def execute(cmd, env, expect_failure=False):
    p = subprocess.run(cmd, cwd=root, env=env, check=False, capture_output=True, text=True)
    if bool(p.returncode) != expect_failure or "warning: stripping debug info" in p.stderr:
        raise SystemExit(f"Unexpected status {p.returncode} for {cmd}\n{p.stderr}\n{p.stdout}")
    return p.stderr if expect_failure else p.stdout


def check_rustc(tmp, source, alone=False):
    """One program at every level: all of it native, and saying what stock rustc's says.
    One that stock rustc gets wrong checks itself."""
    results = {}
    for level in ("0", "1", "2", "3", "s", "z"):
        flags = [
            "rustc",
            channel,
            source,
            "-Copt-level=" + level,
            "-o",
            str(tmp / "demo"),
        ]
        if not alone:
            execute(flags, base)
            expected = execute([tmp / "demo"], base)
        log = tmp / (Path(source).stem + "-level-" + level)
        flags.append("-Zcodegen-backend=" + str(host.plugin(build)))
        env = dict(base, SG_LOG=str(log), SG_ONLY="1")
        execute(flags, env)
        rows = [line.split("\t") for line in log.read_text().splitlines()]
        if alone:
            expected = execute([tmp / "demo"], env)
        if (
            not rows
            or not any(r[5] == level for r in rows)
            or any(r[0] != "stogir" for r in rows)
            or execute([tmp / "demo"], env) != expected
        ):
            raise SystemExit(f"Failed strict Rust level {level} of {source}")
        results[level] = {"native": len(rows), "output": expected.strip()[:200]}
    print(source, results, flush=True)
    return results


def check_instructions(objects):
    asm = execute(["llvm-objdump", "--no-show-raw-insn", "-dr", *objects], base)

    def body(name):
        block = re.search(rf"(?m)^[0-9a-f]+ <\w+{name}>:\n([^\n]+\n)+", asm)
        if not block:
            raise SystemExit(f"Missing generated function {name}")
        return block.group()

    if not re.search(r"\bsub\s+[wx]\d+, [wx]\d+, #0x7\b", body("subtract_word")):
        raise SystemExit("Expected an immediate decrement of a stored u32")
    if "_memcpy" in body("lookup") or "ARM64_RELOC_PAGE21" not in body("lookup"):
        raise SystemExit("Read-only indexing must use the constant table directly")
    for name in ("change", "pass_to_caller"):
        if "_memcpy" not in body(name):
            raise SystemExit(f"Missing independent writable copy in {name}")
    guarded = body("guarded_pair")
    if "pair_helper" in guarded or len(re.findall(r"\bblr\s+x\d+", guarded)) != 2:
        raise SystemExit("Expected both throwing callbacks inside the guarded frame")
    # The call target is named by the relocation immediately after the
    # branch. Inspect the opcode too. Both B and BL use BRANCH26.
    for function, target_name, opcode in (
        ("copy_bytes", "memcpy", "b"),
        ("move_bytes", "memmove", "b"),
        ("fill_bytes", "memset", "b"),
        ("copy_local", "memcpy", "bl"),
    ):
        branch = rf":\s+{opcode}\s+[^\n]+\n\s*[0-9a-f]+:\s+ARM64_RELOC_BRANCH26\s+_{target_name}\b"
        if not re.search(branch, body(function)):
            raise SystemExit(f"Expected {opcode} to {target_name} in {function}")
    # Before optimization Rust's private string can be an unnamed global.
    # Get its actual Mach-O spelling from the reference in private_literal.
    targets = re.findall(r"ARM64_RELOC_PAGE(?:21|OFF12)\s+(l_\S+)", body("private_literal"))
    if len(targets) != 2 or targets[0] != targets[1]:
        raise SystemExit("Expected a pair of references to the same private literal")
    return targets[0]


def check_smaller(tmp):
    """Copies and functions that optimizing leaves out, and those it has to keep."""
    results = {}
    for level, more in (("2", []), ("3", []), ("s", []), ("3", ["-Zmerge-functions=disabled"]), ("1", [])):
        obj = tmp / "smaller.o"
        execute(
            ["rustc", channel, "--edition=2021", "test/smaller.rs", "-Awarnings", "--emit=obj", "-Copt-level=" + level,
             *more, "-Zcodegen-backend=" + str(host.plugin(build)), "-o", obj],
            dict(base, SG_ONLY="1"),
        )
        at = {}
        for line in execute(["llvm-nm", obj], base).splitlines():
            found = re.search(r"^([0-9a-f]+) [tT] \S*?((?:triple|odd|count)_\w+)$", line)
            if found:
                at[found[2]] = found[1]
        if len(at) != 7:
            raise SystemExit(f"Functions missing at -O{level}: {at}")
        folded = [at[name + "_u"] == at[name + "_i"] for name in ("triple", "odd", "count")]
        if folded != [level != "1" and not more] * 3 or at["odd_more"] in (at["odd_u"], at["odd_i"]):
            raise SystemExit(f"Wrong functions are one at -O{level} {more}: {at}")
        if level != "1":
            asm = execute(["llvm-objdump", "-dr", "--no-show-raw-insn", obj], base)
            for name, copies in (("moved", 0), ("wrapped", 0), ("handed", 0), ("looked", 2)):
                body = re.search(rf"(?m)^[0-9a-f]+ <_{name}>:\n([^\n]+\n)+", asm).group()
                if body.count("_memcpy") != copies:
                    raise SystemExit(f"{body.count('_memcpy')} copies in {name} at -O{level}, not {copies}")
        results[" ".join([level, *more])] = at
    print("smaller: copies left out and functions folded", flush=True)
    return results


def check_stops(tmp):
    """Programs that stop where they are to, at every level."""
    for level in ("0", "1", "2", "3", "s", "z"):
        execute(["rustc", channel, "--edition=2021", "test/stops.rs", "-Copt-level=" + level,
                 "-Zcodegen-backend=" + str(host.plugin(build)), "-o", tmp / "stops"], dict(base, SG_ONLY="1"))
        for x, which, said in (("2", "0", "5"), ("2", "1", "5"), ("6", "1", "3"), ("6", "2", "6")):
            if execute([tmp / "stops", x, which], base).strip() != said:
                raise SystemExit(f"stops {x} {which} at -O{level} does not say {said}")
        for x, which in (("3", "0"), ("7", "0"), ("7", "1"), ("99", "1"), ("7", "2")):
            execute([tmp / "stops", x, which], base, expect_failure=True)
    print("stops: where they are to", flush=True)
    return True


def check_frames(tmp):
    results = {}
    for level in ("0", "1", "2", "3"):
        folder = tmp / ("frames-" + level)
        folder.mkdir()
        lib = folder / "libframes.rlib"
        log = folder / "trace.tsv"
        # The caller and its callback both use the stock emitter. The rlib
        # between them must walk and unwind with the platform unwinder.
        execute(
            [
                "rustc",
                channel,
                "--crate-type=rlib",
                "--edition=2021",
                "-Zcodegen-backend=" + str(host.plugin(build)),
                "-Copt-level=" + level,
                "-Cembed-bitcode=no",
                "-Csave-temps",
                "test/frames.rs",
                "--out-dir",
                str(folder),
            ],
            dict(base, SG_LOG=str(log), SG_ONLY="1"),
        )
        rows = [line.split("\t") for line in log.read_text().splitlines()]
        objects = list(folder.glob("*.rcgu.o"))
        if (
            not rows
            or any(r[0] != "stogir" or r[5] != level for r in rows)
            or {Path(r[1]) for r in rows} != set(objects)
        ):
            raise SystemExit("Missing native frame objects at level " + level)
        for obj in objects:
            execute(["llvm-dwarfdump", "--verify", "--eh-frame", obj], base)
        execute(
            [
                "rustc",
                channel,
                "--edition=2021",
                "-O",
                "test/check_frames.rs",
                "--extern",
                f"frames={lib}",
                "--out-dir",
                str(folder),
            ],
            base,
        )
        if level == "3":
            literal = check_instructions(objects)
            # Confirm that this nightly still generates the packed accesses
            # and a private, live constant tested by the mixed caller.
            ir = "".join(
                execute(["llvm-dis", obj.with_suffix(".bc"), "-o", "-"], base) for obj in objects
            )
            for width in (24, 40, 48, 56):
                if f"load i{width}," not in ir or f"store i{width} " not in ir:
                    raise SystemExit(f"Missing i{width} memory operations")
            if not re.search(r"invoke \{ i64, i64 \} @\w+pair_helper\(", ir):
                raise SystemExit("Missing original pair_helper invoke")
            names = [
                line.split(" =", 1)[0][1:]
                for line in ir.splitlines()
                if line.startswith("@") and " = private " in line and "linked private data" in line
            ]
            labels = execute(["llvm-nm", "--defined-only", *objects], base)
            image = execute(["llvm-nm", "--defined-only", folder / "check_frames"], base)
            if len(names) != 1 or literal not in labels.split() or literal in image.split():
                raise SystemExit("Expected a linker-private label only in the object file")
        msg = execute([folder / "check_frames"], base).strip()
        if msg != "walked 3 frames, 2 drops and 1 caught panic":
            raise SystemExit("Unexpected stack test output " + msg)
        print(f"mixed frames O{level}", msg, flush=True)
        results[level] = msg
    return results


def check_scale(tmp):
    """Compare the codes and results exercised by the larger graphs."""
    results = {}
    for level in ("0", "1", "2", "3", "s", "z"):
        debug = level in ("0", "1")
        flags = [
            "rustc",
            channel,
            "--edition=2021",
            "test/scale.rs",
            "-Ccodegen-units=4",
            "-Cembed-bitcode=no",
            f"-Copt-level={level}",
            "-g" if debug else "-Cdebuginfo=line-tables-only",
            "-Csplit-debuginfo=unpacked",
        ]
        folder = tmp / f"scale-{level}"
        folder.mkdir()
        # Unpacked debug builds keep a set of objects for each compiler.
        stock = folder / "stock"
        stock.mkdir()
        execute([*flags, "--out-dir", stock], base)
        expected = execute([stock / "scale"], base)
        log = folder / "trace.tsv"
        execute(
            [
                *flags,
                "-Zcodegen-backend=" + str(host.plugin(build)),
                "-Csave-temps",
                "--out-dir",
                folder,
            ],
            dict(base, SG_ONLY="1", SG_LOG=str(log)),
        )
        objects = list(folder.glob("*.rcgu.o"))
        rows = [line.split("\t") for line in log.read_text().splitlines()]
        if (
            not objects
            or {Path(r[1]) for r in rows} != set(objects)
            or any(r[0] != "stogir" for r in rows)
            or not any(r[5] == level for r in rows)
        ):
            raise SystemExit("Missing target objects from the scale test")
        disassembly = execute(["llvm-objdump", "-dr", *objects], base)
        for token in (
            "ARM64_RELOC_TLVP_LOAD_PAGE21",
            "ARM64_RELOC_TLVP_LOAD_PAGEOFF12",
            "casal",
            "ldaddal",
            "isb",
            "xpaclri",
            "crc32b",
            "crc32x",
            "crc32cx",
            "frintn",
            "fsqrt",
            "fmadd",
        ):
            if not re.search(rf"\b{token}\b", disassembly):
                raise SystemExit(f"Missing {token} at -O{level}")
        sections = execute(["llvm-objdump", "--section-headers", *objects], base)
        if "__text_startup" not in sections or "__mod_init_func" not in sections:
            raise SystemExit("Missing startup sections")
        execute(["llvm-dwarfdump", "--verify", *objects], base)
        lines = execute(["llvm-dwarfdump", "--debug-line", *objects], base)
        if not all(f'{name}.rs"' in lines for name in ("scale", "arm64")):
            raise SystemExit(f"Missing Rust source lines at -O{level}")
        dwarf = execute(["llvm-dwarfdump", "--debug-info", *objects], base)
        if debug and "DW_OP_form_tls_address" not in dwarf:
            raise SystemExit("Missing Darwin TLS debug location")
        if not debug and "DW_TAG_inlined_subroutine" not in dwarf:
            raise SystemExit(f"Missing optimized inline scopes at -O{level}")
        for _ in range(3):
            if not expected.strip() or expected != execute([folder / "scale"], base):
                raise SystemExit(f"Scale test result differs from stock at -O{level}")
        results[str(level)] = expected.strip()
        print(
            f"concurrency, registration and numeric checks O{level}", expected.strip(), flush=True
        )
    return results


def check_instrumented(tmp):
    """Programs of several units, with what LLVM's passes put in them when asked."""
    results = {}
    # What the address sanitizer puts around scale's table of initializers is called as they are.
    for source, what in (("vectors", "-Zsanitizer=address"), ("scale", "-Zsanitizer=thread"), ("scale", "-Cinstrument-coverage")):
        for flags in (["-Copt-level=0"], ["-Copt-level=3"], ["-Copt-level=3", "-Clto=fat"]):
            name = what.split("=")[-1].strip("-") + "".join(flags)
            said = []
            for native in (False, True):
                program = tmp / f"{name}-{native}"
                command = ["rustc", channel, "--edition=2021", f"test/{source}.rs", "-Awarnings", "-Ccodegen-units=4", what, *flags,
                           "-Cunsafe-allow-abi-mismatch=sanitizer", "-o", program]
                if native:
                    command.append("-Zcodegen-backend=" + str(host.plugin(build)))
                log = tmp / (name + ".tsv")
                execute(command, dict(base, **({"SG_ONLY": "1", "SG_LOG": str(log)} if native else {})))
                if native and "lto" not in name and len(log.read_text().splitlines()) < 3:
                    raise SystemExit("Expected several units of " + name)
                said.append(execute([program], dict(base, LLVM_PROFILE_FILE=str(program) + ".profraw")))
                if "coverage" in what:
                    execute(["llvm-profdata", "merge", f"{program}.profraw", "-o", f"{program}.profdata"], base)
                    report = execute(["llvm-cov", "report", program, f"--instr-profile={program}.profdata"], base)
                    said[-1] += report.splitlines()[-1]
            if not said[0].strip() or said[0] != said[1]:
                raise SystemExit(f"{name} differs from stock:\n{said[1]}\nnot\n{said[0]}")
            results[name] = said[0].strip()
            print(name, "the same", flush=True)
    return results


def check_original_ir(directory, objects):
    # Final bitcode carries a module summary and GUIDs which renumber
    # metadata. Compare the instruction lines, including debug records,
    # ignoring only those IDs. The synthetic allocator has no no-opt file.
    def instructions(path):
        ir = execute(["llvm-dis", path, "-o", "-"], base)
        return [re.sub(r"!\d+", "!", line) for line in ir.splitlines() if line.startswith("  ")]

    inputs = list(directory.glob("*/*/out/*.rcgu.no-opt.bc"))
    if len(inputs) + 1 != objects:
        raise SystemExit("Missing original Rust IR")
    for source in inputs:
        final = source.with_name(source.name.removesuffix(".no-opt.bc") + ".bc")
        if instructions(source) != instructions(final):
            raise SystemExit("IR instructions changed before emission in " + source.name)


def check_cargo(tmp, name, crate, release, level=None):
    testing = crate == "rustc-unwind"
    manifest = str(root / "examples" / crate / "Cargo.toml")
    profile = "release" if release else "debug"
    command = [
        "test" if testing else "build",
        "--offline",
        "--locked",
        "--target",
        target,
        "-j2",
        "--manifest-path",
        manifest,
    ]
    if release:
        command.append("--release")
    if testing:
        command += ["--test", "unwind", "--", "--test-threads=1"]
    outputs = []
    log = tmp / (name + ".tsv")
    for backend in ("stock", "stogir"):
        folder = tmp / (name + "-" + backend)
        env = dict(base, CARGO_TARGET_DIR=str(folder))
        config = []
        if backend == "stogir":
            strict = args.strict or release
            config = ["--config", str(build / ("strict.toml" if strict else "rustc.toml"))]
            env["SG_LOG"] = str(log)
            if strict:
                env["SG_ONLY"] = "1"
        if level is not None:
            env["CARGO_PROFILE_RELEASE_OPT_LEVEL"] = str(level)
        config += ["--config", f'target.{target}.rustflags=["-Csave-temps"]']
        output = execute(["cargo", channel, *config, *command], env)
        artifact = folder / target / profile
        if testing:
            tests = [
                line.strip()
                for line in output.splitlines()
                if line.startswith("test ") and line.endswith(" ... ok")
            ]
            if len(tests) != 3 or "3 passed; 0 failed" not in output:
                raise SystemExit(f"Unwind cases did not run in full\n{output}")
            outputs.append(tests)
        else:
            program = {
                "cargo-demo": "check-cargo",
                "brotli": "check-brotli",
                "corpus": "roundtrip",
                "regex": "check-regex",
                "tokio": "check-tokio",
            }[crate]
            outputs.append(execute([artifact / program], env).splitlines())
    if not outputs[0] or outputs[0] != outputs[1]:
        raise SystemExit(f"Stock output mismatch: {name}")
    data = json.loads(execute([sys.executable, "tools/audit.py", artifact / "build", log], base))
    if data["bypassed"] or data["fallback"]:
        raise SystemExit(f"Missing native or unaccounted units: {name}")
    if crate == "brotli":
        check_original_ir(artifact / "build", data["objects"])
    levels = {r["level"] for r in data["traced"]}
    if (level if level is not None else (3 if release else 0)) not in levels:
        raise SystemExit(f"Missing profile in trace: {name}")
    reasons = collections.Counter(r["reason"].split(":")[0] for r in data["traced"] if r["reason"])
    if not release:
        objects = list((artifact / "build").glob("*/*/out/*.rcgu.o"))
        execute(["llvm-dwarfdump", "--verify", *objects], base)
        if not any(b"__debug_info" in obj.read_bytes() for obj in objects):
            raise SystemExit("No native DWARF in " + name)
    data.update(output=outputs[1], first_rejections=dict(reasons))
    print(
        name,
        data["stogir"],
        "/",
        data["objects"],
        "native,",
        data["bypassed"],
        "bypassed",
        dict(reasons),
        flush=True,
    )
    return data


with tempfile.TemporaryDirectory(prefix="rustc-test-", dir=build) as path:
    tmp = Path(path)
    report = {
        "compiler": execute(["rustc", channel, "-Vv"], base).splitlines(),
        "rustc": check_rustc(tmp, "examples/demo.rs"),
        "unwinding": check_rustc(tmp, "test/unwinding.rs"),
        "references": check_rustc(tmp, "test/references.rs"),
        "choices": check_rustc(tmp, "test/choices.rs"),
        "vectors": check_rustc(tmp, "test/vectors.rs"),
        "masks": check_rustc(tmp, "test/masks.rs", alone=True),
        "sure": check_rustc(tmp, "test/sure.rs", alone=True),
        "corners": check_rustc(tmp, "test/corners.rs"),
        "smaller": check_smaller(tmp),
        "stops": check_stops(tmp),
        "frames": check_frames(tmp),
        "scale": check_scale(tmp),
        "instrumented": check_instrumented(tmp),
    }
    for name, crate in [
        ("demo", "cargo-demo"),
        ("test", "rustc-unwind"),
        ("brotli", "brotli"),
        ("json", "corpus"),
        ("regex", "regex"),
        ("tokio", "tokio"),
    ]:
        for level in (None, 2):
            key = name + ("-release" if level is None else "-O2")
            report[key] = check_cargo(tmp, key, crate, True, level)
        key = name + "-dev"
        report[key] = check_cargo(tmp, key, crate, False)
    if args.out:
        args.out.write_text(json.dumps(report, indent=2) + "\n")
