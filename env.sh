#!/bin/bash
# Shared by the local toolchain build and Cargo launcher.
root="$(cd "${BASH_SOURCE[0]%/*}" && pwd)"
build="${SG_OUT:-$root/../out/rustc}"
toolchain=nightly-2026-08-20
target=aarch64-apple-darwin
export PATH="${LLVM_PREFIX:-/opt/homebrew/opt/llvm}/bin:$HOME/.cargo/bin:$PATH"
