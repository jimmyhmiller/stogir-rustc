#!/bin/bash
# Shared by the local toolchain build and Cargo launcher.
root="$(cd "${BASH_SOURCE[0]%/*}" && pwd)"
build="${SG_OUT:-$root/../out/rustc}"
toolchain=nightly-2026-08-20
case "$(uname -sm)" in
    "Darwin arm64") target=aarch64-apple-darwin ;;
    "Linux x86_64") target=x86_64-unknown-linux-gnu ;;
    *) echo "Stogir for rustc runs on Apple silicon and on x86-64 Linux, not on $(uname -sm)" >&2; exit 1 ;;
esac
# LLVM's headers, and the tool that says how to build with them: those of rustc's
# own version, which LLVM_PREFIX has where the system has none.
export PATH="${LLVM_PREFIX:-/opt/homebrew/opt/llvm}/bin:$HOME/.cargo/bin:$PATH"
