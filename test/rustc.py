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

root = Path(__file__).resolve().parents[1]
build = root.parent / "out" / "rustc"
target = "aarch64-apple-darwin"
channel = "+nightly-2026-08-20"
parser = argparse.ArgumentParser()
parser.add_argument("--out", type=Path)
parser.add_argument(
    "--strict",
    action="store_true",
    help="Run only strict tests. Omit the debug-info fallback checks.",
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
base["SDKROOT"] = subprocess.check_output([root / "tools/sdk.sh"], text=True).strip()
prefix = Path(base.get("LLVM_PREFIX", "/opt/homebrew/opt/llvm"))
base["PATH"] = str(prefix / "bin") + os.pathsep + base["PATH"]


def execute(cmd, env, expect_failure=False):
    p = subprocess.run(cmd, cwd=root, env=env, check=False, capture_output=True, text=True)
    if bool(p.returncode) != expect_failure or "warning: stripping debug info" in p.stderr:
        raise SystemExit(f"Unexpected status {p.returncode} for {cmd}\n{p.stderr}\n{p.stdout}")
    return p.stderr if expect_failure else p.stdout


def check_rustc(tmp):
    results = {}
    for level in ("0", "1", "2", "3", "s", "z"):
        flags = [
            "rustc",
            channel,
            "examples/demo.rs",
            "-Copt-level=" + level,
            "-o",
            str(tmp / "demo"),
        ]
        execute(flags, base)
        expected = execute([tmp / "demo"], base)
        log = tmp / ("level-" + level)
        flags.append("-Zcodegen-backend=" + str(build / "night/libstogir.dylib"))
        env = dict(base, SG_LOG=str(log), SG_ONLY="1")
        if level in ("s", "z"):
            err = execute(flags, env, expect_failure=True)
            if "size optimization" not in err:
                raise SystemExit("Unsupported size policy escaped strict rejection")
            results[level] = "strict rejection"
            continue
        execute(flags, env)
        rows = [line.split("\t") for line in log.read_text().splitlines()]
        if (
            not rows
            or not any(r[5] == level for r in rows)
            or any(r[0] != "stogir" for r in rows)
            or execute([tmp / "demo"], env) != expected
        ):
            raise SystemExit(f"Failed strict Rust level {level}")
        results[level] = {"native": len(rows), "output": expected.strip()}
    print("rustc controls", results, flush=True)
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
                "-Zcodegen-backend=" + str(build / "night/libstogir.dylib"),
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
            check_instructions(objects)
            # Confirm that this nightly still generates the packed accesses
            # and a private, live constant tested by the mixed caller.
            ir = "".join(
                execute(["llvm-dis", obj.with_suffix(".bc"), "-o", "-"], base) for obj in objects
            )
            for width in (24, 40, 48, 56):
                if f"load i{width}," not in ir or f"store i{width} " not in ir:
                    raise SystemExit(f"Missing i{width} memory operations")
            names = [
                line.split(" =", 1)[0][1:]
                for line in ir.splitlines()
                if line.startswith("@") and " = private " in line and "linked private data" in line
            ]
            labels = execute(["llvm-nm", "--defined-only", *objects], base)
            image = execute(["llvm-nm", "--defined-only", folder / "check_frames"], base)
            if len(names) != 1 or " l_" + names[0] not in labels or names[0] in image:
                raise SystemExit("Expected a linker-private label only in the object file")
        msg = execute([folder / "check_frames"], base).strip()
        if msg != "walked 3 frames, 2 drops and 1 caught panic":
            raise SystemExit("Unexpected stack test output " + msg)
        print(f"mixed frames O{level}", msg, flush=True)
        results[level] = msg
    return results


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
            config = ["--config", str(build / ("strict.toml" if release else "rustc.toml"))]
            env["SG_LOG"] = str(log)
            if release:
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
            }[crate]
            outputs.append(execute([artifact / program], env).splitlines())
    if not outputs[0] or outputs[0] != outputs[1]:
        raise SystemExit(f"Stock output mismatch: {name}")
    data = json.loads(execute([sys.executable, "tools/audit.py", artifact / "build", log], base))
    if data["bypassed"] or (release and data["fallback"]):
        raise SystemExit(f"Missing native or unaccounted units: {name}")
    levels = {r["level"] for r in data["traced"]}
    if (level if level is not None else (3 if release else 0)) not in levels:
        raise SystemExit(f"Missing profile in trace: {name}")
    reasons = collections.Counter(r["reason"].split(":")[0] for r in data["traced"] if r["reason"])
    if not release and not any("DWARF debug info" in reason for reason in reasons):
        raise SystemExit("Expected debug metadata to remain on the LLVM path")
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
        "rustc": check_rustc(tmp),
        "frames": check_frames(tmp),
    }
    for name, crate in [
        ("demo", "cargo-demo"),
        ("test", "rustc-unwind"),
        ("brotli", "brotli"),
        ("json", "corpus"),
        ("regex", "regex"),
    ]:
        for level in (None, 2):
            key = name + ("-release" if level is None else "-O2")
            report[key] = check_cargo(tmp, key, crate, True, level)
        if not args.strict:
            key = name + "-dev"
            report[key] = check_cargo(tmp, key, crate, False)
    if args.out:
        args.out.write_text(json.dumps(report, indent=2) + "\n")
