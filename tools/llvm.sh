#!/bin/bash
# The headers and tools of the LLVM that a nightly's rustc is linked with, as Rust's own
# builds share them: fetched once for each nightly, into the folder that is printed.
set -euo pipefail
source "$(dirname "$0")/../env.sh"
if [[ ! -x $own_llvm/bin/llvm-config ]]; then
    commit="$(rustc "+$toolchain" -vV | sed -n 's/^commit-hash: //p')"
    name="rust-dev-nightly-$target"
    mkdir -p "$own_llvm.part"
    curl -fsSL "https://ci-artifacts.rust-lang.org/rustc-builds/$commit/$name.tar.xz" -o "$own_llvm.part/all.tar.xz" ||
        { echo "Rust's builds no longer have LLVM for $toolchain on $target. Set LLVM_PREFIX to one of its version" >&2; exit 1; }
    tar -xf "$own_llvm.part/all.tar.xz" -C "$own_llvm.part"
    rm -rf "$own_llvm"
    mv "$own_llvm.part/$name/rust-dev" "$own_llvm"
    rm -rf "$own_llvm.part"
fi
echo "$own_llvm"
