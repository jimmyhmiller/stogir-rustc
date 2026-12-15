"""Regenerate the local test data using the reference Brotli command line."""

import subprocess
from pathlib import Path

data = b"".join(
    b"Rust compiler benchmark, compressed record "
    + i.to_bytes(4, "little")
    + bytes((i + j) % 256 for j in range(256))
    for i in range(2048)
)
compressed = subprocess.check_output(["brotli", "-q", "6", "-c"], input=data)
Path(__file__).with_name("src").joinpath("records.br").write_bytes(compressed)
