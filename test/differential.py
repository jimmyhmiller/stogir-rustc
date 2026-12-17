"""Compare fresh builds on Brotli streams, floating point data and regex syntax."""

import hashlib
import os
import random
import shutil
import struct
import subprocess
import tempfile
from pathlib import Path

import host

root = Path(__file__).resolve().parents[1]
env = {
    k: v
    for k, v in os.environ.items()
    if k == "SG_OUT" or not k.startswith(("SG_", "CARGO_PROFILE_", "DECLARATIVE_"))
}
for name in (
    "RUSTFLAGS",
    "CARGO_ENCODED_RUSTFLAGS",
    "RUSTC",
    "RUSTC_WRAPPER",
    "RUSTC_WORKSPACE_WRAPPER",
    "CARGO_INCREMENTAL",
):
    env.pop(name, None)
env = host.settings(env)
target = host.TARGET
channel = host.CHANNEL


# The reference encoder, or the same in Node where that is what there is.
NODE = """const z = require('zlib'), raw = require('fs').readFileSync(0)
process.stdout.write(z.brotliCompressSync(raw, {params: {[z.constants.BROTLI_PARAM_QUALITY]: +process.argv[1]}}))"""


def brotli(raw, quality):
    found = shutil.which("brotli")
    command = [found, "-q", str(quality), "-c"] if found else ["node", "-e", NODE, str(quality)]
    return subprocess.check_output(command, input=raw)


def compressed_cases():
    rng = random.Random(275)
    samples = [
        b"",
        b"one",
        bytes(range(256)) * 19,
        b"r" * 65537,
        b"Data read from the dictionary. " * 10_000,
        rng.randbytes(128_000),
        b"".join(rng.randbytes(127) * i for i in range(1, 80)),
    ]
    cases = bytearray()
    for quality in (0, 4, 9, 11):
        for raw in samples:
            packed = brotli(raw, quality)
            cases.extend(struct.pack("<II", len(raw), len(packed)))
            cases.extend(raw)
            cases.extend(packed)
    return cases


def syntax_cases():
    rng = random.Random(91)
    patterns = ["", "(?i)ß", r"\b[\p{Greek}&&\pL]+\b", r"\P{Alphabetic}", "(a|b){2,7}"]
    for _ in range(1024):
        a, b, c, d = sorted(rng.sample(range(256), 4))
        left = rf"\x{a:02x}-\x{c:02x}"
        right = rf"\x{b:02x}-\x{d:02x}"
        op = rng.choice(["&&", "--", "~~", ""])
        flags = rng.choice(["-u", "i-u", "is-u", "imU-u"])
        pattern = f"(?{flags}:[{left}{op}[{right}]]+)"
        patterns.extend([pattern, f"^({pattern}|abc|abd)$", pattern[:-1]])
    return ("\n".join(patterns) + "\n").encode()


def check(example, test, binary, data):
    with tempfile.TemporaryDirectory(prefix="rustc-diff-") as tmp:
        app = Path(tmp) / "app"
        shutil.copytree(root / "examples" / example, app, ignore=shutil.ignore_patterns("target"))
        shutil.copyfile(root / "test" / (test + ".rs"), app / "src/main.rs")
        expected = None
        for level in (0, 2, 3):
            profile = "release" if level else "debug"
            for native in (False, True):
                folder = Path(tmp) / f"{level}-{native}"
                settings = dict(
                    env, CARGO_TARGET_DIR=str(folder), CARGO_PROFILE_RELEASE_OPT_LEVEL=str(level)
                )
                if native:
                    cmd = [root / "cargo-stogir"]
                    log = Path(tmp) / f"{level}.tsv"
                    settings.update(SG_ONLY="1", SG_LOG=str(log))
                else:
                    cmd = ["cargo", channel]
                cmd.extend(
                    [
                        "build",
                        *(["--release"] if level else []),
                        "--offline",
                        "--locked",
                        "--target",
                        target,
                        "-j2",
                        "--quiet",
                    ]
                )
                subprocess.run(cmd, cwd=app, env=settings, check=True)
                output = subprocess.check_output(
                    [folder / target / profile / binary], input=data, cwd=app, env=settings
                )
                if native and (
                    not log.stat().st_size
                    or any(not row.startswith("stogir\t") for row in log.read_text().splitlines())
                ):
                    raise SystemExit("Not all target objects used Stogir")
                if expected is None:
                    expected = output
                if not output or output != expected:
                    raise SystemExit(f"{test} output mismatch at -O{level}, Stogir={native}")
        print(
            test,
            len(expected.splitlines()),
            "cases",
            hashlib.sha256(expected).hexdigest(),
            flush=True,
        )


check("brotli", "decode", "check-brotli", compressed_cases())
check("corpus", "numeric", "roundtrip", b"")
check("regex", "syntax", "check-regex", syntax_cases())
