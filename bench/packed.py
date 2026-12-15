"""Compare the LLVM IR importer and packed CIR on eight-byte equality masks."""

import ctypes as c
import re
import subprocess
import tempfile
from collections import Counter
from pathlib import Path

from scale import BENCH, BUILD, environment


def check(library):
    binary = c.CDLL(str(library))
    functions = (binary.from_ir, binary.from_cir)
    for fn in functions:
        fn.argtypes = (c.c_void_p, c.c_void_p, c.c_void_p)
        fn.restype = None
    out = c.create_string_buffer(10)
    for x in range(256):
        a = bytes((x + 33 * i) & 255 for i in range(8))
        for mask in range(256):
            expected = bytes(255 if mask & (1 << i) else 0 for i in range(8))
            b = bytes(v if m else v ^ 255 for v, m in zip(a, expected, strict=True))
            for fn in functions:
                out.raw = b"\xa5" * 10
                fn(a, b, c.byref(out, 1))
                if out.raw != b"\xa5" + expected + b"\xa5":
                    raise ValueError(f"{fn.__name__} gave the wrong result for {x}, {mask}")


def main():
    env, _, backend = environment()
    include = subprocess.check_output(["llvm-config", "--includedir"], env=env, text=True).strip()
    lib = Path(env["RUSTC"]).parents[1] / "lib"
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        # The plugin's install name uses @loader_path.
        name = "libstogir_import.dylib"
        (work / name).symlink_to(BUILD / "backends" / backend / name)
        subprocess.run(
            [
                "clang++",
                "-std=c++20",
                "-O2",
                f"-I{include}",
                f"-I{BUILD}",
                BENCH / "packed.cpp",
                "-L.",
                "-lstogir_import",
                f"-L{lib}",
                "-lLLVM",
                f"-Wl,-rpath,{lib}",
                "-o",
                "emit",
            ],
            cwd=work,
            env=env,
            check=True,
        )
        for level in ("0", "1", "2", "3"):
            subprocess.run([work / "emit", level], cwd=work, env=env, check=True)
            shared = work / f"test-{level}.dylib"
            subprocess.run(
                ["clang", "-dynamiclib", "imported.o", "packed.o", "-o", shared],
                cwd=work,
                env=env,
                check=True,
            )
            check(shared)
            for obj in ("imported.o", "packed.o"):
                disassembly = subprocess.check_output(
                    ["llvm-objdump", "-d", "--no-show-raw-insn", work / obj], env=env, text=True
                )
                instructions = Counter(re.findall(r"(?m)^\s*[0-9a-f]+:\s+(\w+)", disassembly))
                if not instructions["ret"] or (obj == "packed.o" and not instructions["cmeq"]):
                    raise ValueError(f"Unexpected code in {obj}")
                print(
                    f"-O{level} {obj} {instructions.total()} instructions, "
                    f"{instructions['cmeq']} packed comparisons, 65,536 checks passed"
                )


if __name__ == "__main__":
    main()
