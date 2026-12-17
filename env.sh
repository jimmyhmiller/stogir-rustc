#!/bin/bash
# Shared by the local toolchain build and Cargo launcher.
root="$(cd "${BASH_SOURCE[0]%/*}" && pwd)"
build="${SG_OUT:-$root/../out/rustc}"
# The nightly this is for; STOGIR_NIGHTLY is another, to try.
toolchain="${STOGIR_NIGHTLY:-$(<"$root/nightly")}"
case "$(uname -sm)" in
    "Darwin arm64") target=aarch64-apple-darwin ;;
    "Linux x86_64") target=x86_64-unknown-linux-gnu ;;
    "Linux aarch64") target=aarch64-unknown-linux-gnu ;;
    *) echo "Stogir for rustc runs on Apple silicon and on Linux of x86-64 or AArch64, not on $(uname -sm)" >&2; exit 1 ;;
esac
command -v rustup > /dev/null || export PATH="$HOME/.cargo/bin:$PATH"
# LLVM's headers and tools, of rustc's own version: where LLVM_PREFIX says, or what
# tools/llvm.sh has fetched. Only what builds the backend or measures it has them found:
# the launcher's user keeps the environment they have.
own_llvm="$root/../out/llvm/$toolchain"
use_llvm() {
    export LLVM_PREFIX="${LLVM_PREFIX:-$own_llvm}"
    export PATH="$LLVM_PREFIX/bin:$HOME/.cargo/bin:$PATH"
}
