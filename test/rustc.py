"""Run Rust programs with stock and experimental rustc. Audit every fresh target unit."""

import argparse
import collections
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import host

root = Path(__file__).resolve().parents[1]
build = host.build_folder()
target = host.TARGET
channel = host.CHANNEL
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
base["PATH"] = str(host.LLVM / "bin") + os.pathsep + base["PATH"]


def execute(cmd, env, expect_failure=False):
    p = subprocess.run(cmd, cwd=root, env=env, check=False, capture_output=True, text=True)
    if bool(p.returncode) != expect_failure or "warning: stripping debug info" in p.stderr:
        raise SystemExit(f"Unexpected status {p.returncode} for {cmd}\n{p.stderr}\n{p.stdout}")
    return p.stderr if expect_failure else p.stdout


# Only a tool as new as rustc's own LLVM reads its bitcode and profiles: the toolchain's, if it has it.
tools = Path(execute(["rustc", channel, "--print", "target-libdir"], base).strip()).parent / "bin"
disassembler, merger, reporter = (
    tools / name if (tools / name).exists() else name for name in ("llvm-dis", "llvm-profdata", "llvm-cov")
)


def check_rustc(tmp, source, alone=False, like=None):
    """One program at every level: all of it native, and saying what stock rustc's says,
    or stock rustc's of the program `like`. One that stock rustc gets wrong checks itself."""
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
            execute(flags if like is None else [*flags[:2], like, *flags[3:], "--cfg=plainly"], base)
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


def check_handed_over(tmp, source):
    """A module that is refused is LLVM's to compile, as rustc made it: whatever was read
    of it before, and changed for that, is as it was."""
    results = {}
    for level in ("0", "2"):
        flags = ["rustc", channel, source, "-Awarnings", "-Zstack-protector=all", "-Copt-level=" + level, "-o", tmp / "over"]
        execute(flags, base)
        expected = execute([tmp / "over"], base)
        p = subprocess.run([*map(str, flags), "-Zcodegen-backend=" + str(host.plugin(build))], env=dict(base, SG_REPORT="1"), capture_output=True, text=True)
        if p.returncode or "Stogir declined" not in p.stderr:
            raise SystemExit(f"{source} should have been refused at {level}, and built\n{p.stderr[-2000:]}")
        if execute([tmp / "over"], base) != expected:
            raise SystemExit(f"{source} at {level} is not what stock rustc makes once it is refused")
        results[level] = len(expected.splitlines())
    print(source, "handed over", results, flush=True)
    return results


def check_features(tmp):
    """Functions that ask for more than the program has, and what is between them and the rest.
    Where one uses 32-byte registers, what it leaves or calls finds the upper halves clean. On a
    processor without AVX, if QEMU is here to be one, no such instruction may come to be run."""
    source, old = "test/features_x64.rs", shutil.which("qemu-x86_64")
    results = check_rustc(tmp, source)
    for level in ("0", "2", "3", "s"):
        flags = ["rustc", channel, source, "-Awarnings", "-Copt-level=" + level, "-o", tmp / "features"]
        env = dict(base, SG_ONLY="1")
        execute([*flags, "-Zcodegen-backend=" + str(host.plugin(build))], env)
        asm = execute(["llvm-objdump", "--no-show-raw-insn", "-d", tmp / "features"], base)
        body = re.search(r"(?m)^[0-9a-f]+ <\w*10over_calls\w*>:\n([^\n]+\n)+", asm).group()
        wide = False
        for line in body.splitlines()[1:]:
            code = line.split(":", 1)[1]
            wide = (wide or "%ymm" in code) and "vzeroupper" not in code
            if wide and re.search(r"\b(callq?|retq?)\b", code):
                raise SystemExit(f"Upper halves are left in use at {level}: {line}\n{body}")
        body = re.search(r"(?m)^[0-9a-f]+ <\w*12known_shifts\w*>:\n([^\n]+\n)+", asm).group()
        if level in "23" and (apart := re.search(r"\b(pextr|pinsr|shl|shr|sar)\w*", body)):
            raise SystemExit(f"Lanes are shifted one by one at {level}, by {apart.group()}\n{body}")
        if old:
            said = execute([old, "-cpu", "Nehalem", tmp / "features"], env)
            if not said or not results[level]["output"].startswith(said.strip()[:200]):
                raise SystemExit(f"{source} at {level} says otherwise without AVX:\n{said}")
    print(source, "without AVX" if old else "with no QEMU to be a processor without AVX", flush=True)
    return results


def check_tails(tmp):
    """Calls that end a function, against the same by functions and calls like any others:
    LLVM cannot compile all of these on AArch64, and miscompiles some on x86-64."""
    plain = tmp / "plainly.rs"
    plain.write_text((root / "test/tails.rs").read_text().replace('extern "tail" fn', "fn").replace("become ", "return "))
    return check_rustc(tmp, "test/tails.rs", like=plain)


# How each machine's code and object files say what the checks below look for.
SAID = {
    "decrement": r"\bsub\s+[wx]\d+, [wx]\d+, #0x7\b",
    "call through": r"\bblr\s+x\d+",
    "table": "ARM64_RELOC_PAGE21",
    "call": lambda last, name: rf":\s+{'b' if last else 'bl'}\s+[^\n]+\n\s*[0-9a-f]+:\s+ARM64_RELOC_BRANCH26\s+_{name}\b",
    "literal": (r"ARM64_RELOC_PAGE(?:21|OFF12)\s+(l_\S+)", 2),
    "name": "_",
    "operations": ["ARM64_RELOC_TLVP_LOAD_PAGE21", "ARM64_RELOC_TLVP_LOAD_PAGEOFF12", "casal", "ldaddal", "isb", "xpaclri", "crc32b",
                   "crc32x", "crc32cx", "frintn", "fsqrt", "fmadd"],
    "startup": ["__text_startup", "__mod_init_func"],
    "thread's": "DW_OP_form_tls_address",
    "debug": b"__debug_info",
    "source": "arm64",
    "assembly": ["assembly.rs", "module_assembly.rs"],
} if host.MAC else {
    "decrement": r"\bsub\s+[wx]\d+, [wx]\d+, #0x7\b",
    "call through": r"\bblr\s+x\d+",
    "table": "R_AARCH64_ADD_ABS_LO12_NC",
    "call": lambda last, name: rf":\s+{'b' if last else 'bl'}\s+[^\n]+\n\s*[0-9a-f]+:\s+R_AARCH64_(?:JUMP|CALL)26\s+{name}\b",
    "literal": (r"R_AARCH64_(?:ADR_PREL_PG_HI21|\w+_LO12_NC)\s+(\S+)", 2),
    "name": "",
    # Without a machine said, no instruction later than the first AArch64's: two to change memory, not one.
    "operations": ["R_AARCH64_TLSIE_ADR_GOTTPREL_PAGE21", "R_AARCH64_TLSIE_LD64_GOTTPREL_LO12_NC", "ldaxr", "stlxr", "isb", "xpaclri", "crc32b",
                   "crc32x", "crc32cx", "frintn", "fsqrt", "fmadd"],
    "startup": [".text.startup", ".init_array"],
    "thread's": None,  # Not every linker could fill it in, so stock's says none either.
    "debug": b".debug_info",
    "source": "arm64",
    "assembly": ["assembly.rs", "module_assembly.rs"],
} if not host.X64 else {
    "decrement": r"\b(?:addl\s+\$-0x7|addl\s+\$0xfffffff9|subl\s+\$0x7|leal\s+-0x7\(|movl\s+\$0xfffffff9, %e\w+[^\n]*\n[^\n]*\baddl\s+\()",
    "call through": r"\bcallq\s+\*",
    "table": "R_X86_64_PC32",
    "call": lambda last, name: rf":\s+{'jmp' if last else 'callq?'}\s+[^\n]+\n\s*[0-9a-f]+:\s+R_X86_64_PLT32\s+{name}\b",
    "literal": (r"R_X86_64_PC32\s+(\S+?)-0x4", 1),
    "name": "",
    "operations": ["R_X86_64_(?:TPOFF32|GOTTPOFF|TLSGD)", r"lock\s+(?:[0-9a-f]+:\s+)?cmpxchg\w*", r"lock\s+(?:[0-9a-f]+:\s+)?xadd\w*", "pause", "crc32b", "crc32w", "crc32l", "crc32q", "sqrtsd",
                   "cvtsd2si"],
    "startup": [".text.startup", ".init_array"],
    "thread's": "DW_OP_GNU_push_tls_address",
    "debug": b".debug_info",
    "source": "x64",
    "assembly": ["assembly_x64.rs", "module_assembly_x64.rs", "conventions_x64.rs"],
}


def check_instructions(objects):
    asm = execute(["llvm-objdump", "--no-show-raw-insn", "-dr", *objects], base)

    def body(name):
        block = re.search(rf"(?m)^[0-9a-f]+ <\w+{name}>:\n([^\n]+\n)+", asm)
        if not block:
            raise SystemExit(f"Missing generated function {name}")
        return block.group()

    if not re.search(SAID["decrement"], body("subtract_word")):
        raise SystemExit("Expected an immediate decrement of a stored u32")
    if "memcpy" in body("lookup") or SAID["table"] not in body("lookup"):
        raise SystemExit("Read-only indexing must use the constant table directly")
    for name in ("change", "pass_to_caller"):
        if "memcpy" not in body(name):
            raise SystemExit(f"Missing independent writable copy in {name}")
    guarded = body("guarded_pair")
    if "pair_helper" in guarded or len(re.findall(SAID["call through"], guarded)) != 2:
        raise SystemExit("Expected both throwing callbacks inside the guarded frame")
    # The call target is named by the relocation immediately after the
    # branch. Inspect the opcode too: one relocation serves both kinds.
    for function, target_name, last in (
        ("copy_bytes", "memcpy", True),
        ("move_bytes", "memmove", True),
        ("fill_bytes", "memset", True),
        ("copy_local", "memcpy", False),
    ):
        if not re.search(SAID["call"](last, target_name), body(function)):
            raise SystemExit(f"Expected {'the last' if last else 'a'} call to be of {target_name} in {function}")
    # Before optimization Rust's private string can be an unnamed global.
    # Get its actual spelling from the reference in private_literal.
    said, times = SAID["literal"]
    targets = re.findall(said, body("private_literal"))
    if len(targets) != times or len(set(targets)) != 1:
        raise SystemExit("Expected references to one private literal")
    return targets[0]


def check_smaller(tmp):
    """Copies, functions and tests for null that optimizing leaves out, and those it has to keep."""
    results = {}
    for level, more in (("2", []), ("3", []), ("s", []), ("3", ["-Zmerge-functions=disabled"]), ("1", [])):
        obj = tmp / "smaller.o"
        execute(
            ["rustc", channel, "--edition=2021", "test/smaller.rs", "-Awarnings", "--emit=obj", "-Copt-level=" + level,
             *more, "-Zcodegen-backend=" + str(host.plugin(build)), "-o", obj],
            dict(base, SG_ONLY="1"),
        )
        at = {}
        # Where each is: of ELF, in which section and where in that.
        for line in execute(["llvm-nm", obj] if host.MAC else ["llvm-readelf", "-sW", obj], base).splitlines():
            found = re.search(r"^([0-9a-f]+) [tT] \S*?((?:triple|odd|count)_\w+)$" if host.MAC
                              else r":\s+([0-9a-f]+)\s.*\sFUNC\s.*\s(\d+)\s+\S*?((?:triple|odd|count)_\w+)$", line)
            if found:
                at[found[found.re.groups]] = found.groups()[:-1]
        if len(at) != 7:
            raise SystemExit(f"Functions missing at -O{level}: {at}")
        folded = [at[name + "_u"] == at[name + "_i"] for name in ("triple", "odd", "count")]
        if folded != [level != "1" and not more] * 3 or at["odd_more"] in (at["odd_u"], at["odd_i"]):
            raise SystemExit(f"Wrong functions are one at -O{level} {more}: {at}")
        asm = execute(["llvm-objdump", "-dr", "--no-show-raw-insn", obj], base)
        for name, copies in (("moved", 0), ("wrapped", 0), ("handed", 0), ("looked", 2)):
            body = re.search(rf"(?m)^[0-9a-f]+ <{SAID['name']}{name}>:\n([^\n]+\n)+", asm).group()
            if body.count("memcpy") != copies:
                raise SystemExit(f"{body.count('memcpy')} copies in {name} at -O{level}, not {copies}")
        for name, asks in (("asked_reference", False), ("asked_inside", False), ("asked_read", False), ("asked_vector", False), ("asked_read_maybe", True), ("asked_anywhere", True), ("asked_maybe", True)):
            body = re.search(rf"(?m)^[0-9a-f]+ <{SAID['name']}{name}>:\n([^\n]+\n)+", asm).group()
            if level != "1" and bool(re.search(r"\t(cmp|test|set|cset)", body)) != asks:
                raise SystemExit(f"{name} {'does not ask' if asks else 'asks'} for null at -O{level} {more}:\n{body}")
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


def check_wrong(tmp):
    """Assembly that is none is told of, as stock's tells of it, but for the registers in it."""
    for level, of, count in (("0", [], 2), ("2", [], 2), ("0", ["--cfg=of_module"], 1), ("2", ["--cfg=of_module"], 1)):
        said = [
            re.sub(r" +|%?\b(?:[wx]\d+|[er](?:[a-d]x|[sd]i|[sb]p|\d+d?))\b", lambda m: " " if m[0][0] == " " else "REGISTER", execute(
                ["rustc", channel, "--crate-type=lib", "--emit=obj", "-Copt-level=" + level, "-Ccodegen-units=1", "-Aunused", "test/wrong_assembly.rs",
                 *of, *more, "-o", tmp / "wrong.o"], base, expect_failure=True))
            for more in ([], ["-Zcodegen-backend=" + str(host.plugin(build))])
        ]
        if said[0] != said[1] or said[0].count("instantiated into assembly here") != count:
            raise SystemExit(f"Wrong assembly is told of so:\n{said[1]}\nnot so:\n{said[0]}")
    print("wrong assembly: told of", flush=True)
    return True


def check_shared(tmp):
    """A library and the program that loads it, either of them stock's: all say the same."""
    ours = ["-Zcodegen-backend=" + str(host.plugin(build))]
    suffix = ".dylib" if host.MAC else ".so"
    for level in ("0", "1", "2", "3", "s", "z"):
        said = {}
        for whose, (library, program) in {
            "stock's": ([], []), "ours": (ours, ours), "our library": (ours, []), "our program": ([], ours)
        }.items():
            folder = tmp / "shared"
            folder.mkdir(exist_ok=True)
            opened = folder / ("libopened" + suffix)
            flags = ["rustc", channel, "--edition=2024", "-Copt-level=" + level]
            strict = dict(base, SG_ONLY="1")
            for name in (folder / ("libshared" + suffix), opened):
                execute([*flags, "--crate-type=cdylib", "test/shared.rs", *library, "-o", name], strict)
            execute([*flags, "test/uses_shared.rs", *program, "-L", folder, "-o", folder / "uses"], strict)
            said[whose] = execute([folder / "uses", opened], {**base, host.LIBRARIES: str(folder)})
        if len(set(said.values())) != 1 or not said["ours"]:
            raise SystemExit(f"A shared library at -O{level} says: {said}")
    print("shared: the same of stock's and ours", flush=True)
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
                execute([disassembler, obj.with_suffix(".bc"), "-o", "-"], base) for obj in objects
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
            image = execute(["llvm-nm", "--defined-only", host.image(folder / "check_frames")], base)
            # In an ELF file one that is private has no name at all.
            if len(names) != 1 or (literal in labels.split()) != host.MAC or literal in image.split():
                raise SystemExit("Expected a private label in no file but a Mach-O object")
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
        # rustc writes one itself, of the names the linker is to keep.
        objects = [p for p in folder.glob("*.rcgu.o") if "rustc_link_symbols" not in p.name]
        rows = [line.split("\t") for line in log.read_text().splitlines()]
        if (
            not objects
            or {Path(r[1]) for r in rows} != set(objects)
            or any(r[0] != "stogir" for r in rows)
            or not any(r[5] == level for r in rows)
        ):
            raise SystemExit("Missing target objects from the scale test")
        disassembly = execute(["llvm-objdump", "--no-show-raw-insn", "-dr", *objects], base)
        for token in SAID["operations"]:
            if not re.search(rf"\b{token}\b", disassembly):
                raise SystemExit(f"Missing {token} at -O{level}")
        sections = execute(["llvm-objdump", "--section-headers", *objects], base)
        if any(x not in sections for x in SAID["startup"]):
            raise SystemExit("Missing startup sections")
        execute(["llvm-dwarfdump", "--verify", *objects], base)
        lines = execute(["llvm-dwarfdump", "--debug-line", *objects], base)
        if not all(f'{name}.rs"' in lines for name in ("scale", SAID["source"])):
            raise SystemExit(f"Missing Rust source lines at -O{level}")
        # An ELF file leaves most of it to one beside it, which no linker reads.
        # Read alone, that has places in what only the linked program has, stock's as well.
        dwarf = subprocess.run(["llvm-dwarfdump", "--debug-info", *objects, *folder.glob("*.dwo")], env=base, capture_output=True, text=True).stdout
        if debug and (re.search(r"DW_OP_\w*tls_address", dwarf) or [None])[0] != SAID["thread's"]:
            raise SystemExit("Debug location of what each thread has is not as stock's")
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
    if host.TARGET != host.HERE:
        print("instrumented: not through an emulator, which the sanitizers do not run in", flush=True)
        return results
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
                    execute([merger, "merge", f"{program}.profraw", "-o", f"{program}.profdata"], base)
                    report = execute([reporter, "report", program, f"--instr-profile={program}.profdata"], base)
                    said[-1] += report.splitlines()[-1]
            if not said[0].strip() or said[0] != said[1]:
                raise SystemExit(f"{name} differs from stock:\n{said[1]}\nnot\n{said[0]}")
            results[name] = said[0].strip()
            print(name, "the same", flush=True)
    return results


def check_original_ir(directory, objects):
    # Final bitcode carries a module summary and GUIDs which renumber
    # metadata, and names globals that have none by what the module exports and
    # their number. Compare the instruction lines, including debug records,
    # ignoring only those IDs and names. The synthetic allocator has no no-opt file.
    def instructions(path):
        ir = execute([disassembler, path, "-o", "-"], base)
        lines = [line for line in ir.splitlines() if line.startswith("  ")]
        return [re.sub(r"!\d+", "!", re.sub(r"@anon\.[0-9a-f]+\.(\d+)", r"@\1", line)) for line in lines]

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
        if not any(SAID["debug"] in obj.read_bytes() for obj in objects):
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
        "promised": check_rustc(tmp, "test/promised.rs"),
        "masks": check_rustc(tmp, "test/masks.rs", alone=True),
        "sure": check_rustc(tmp, "test/sure.rs", alone=True),
        "nans": check_rustc(tmp, "test/nans.rs", alone=True),
        "corners": check_rustc(tmp, "test/corners.rs"),
        "atomics": check_rustc(tmp, "test/atomics.rs"),
        "tails": check_tails(tmp),
        **{name.removesuffix(".rs"): check_rustc(tmp, "test/" + name) for name in SAID["assembly"]},
        **({"features": check_features(tmp)} if SAID["source"] == "x64" else {}),
        "handed over": {name: check_handed_over(tmp, "test/" + name) for name in SAID["assembly"] if name.startswith("conventions")},
        "smaller": check_smaller(tmp),
        "stops": check_stops(tmp),
        "wrong": check_wrong(tmp),
        "shared": check_shared(tmp),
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
