#!/bin/bash
# Build the tools the benchmarks run, which are Coil: tools.sh replay|trace OUT.
#   replay   compiles saved bitcode, or counts its instructions (tests/rustc-bench/src/replay.coil)
#   trace    Cargo's RUSTC_WRAPPER, which takes each rustc's time (tests/rustc-bench/src/trace.coil)
set -euo pipefail
source "$(dirname "$0")/../env.sh"
use_llvm
[[ $# == 2 ]] || { echo "usage: $0 replay|trace OUT" >&2; exit 2; }
mkdir -p "$(dirname "$2")"; out="$(cd "$(dirname "$2")" && pwd)/$(basename "$2")"
SDKROOT="$("$root/tools/sdk.sh")"; export SDKROOT
flags=()
if [[ $1 == replay ]]; then
    include="$(llvm-config --includedir)"; export CPATH="$include" C_INCLUDE_PATH="$include"
    lib="$(rustc "+$toolchain" --print sysroot)/lib"
    flags=(--link-flag "-L$lib" -lLLVM --link-flag "-Wl,-rpath,$lib")
fi
cd "$root/../tests/rustc-bench"
"${COIL:-coil}" build "src/$1.coil" --release -o "$out" ${flags[@]+"${flags[@]}"} | grep -v Built || test "${PIPESTATUS[0]}" = 0
