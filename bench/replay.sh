#!/bin/bash
# Build out/rustc/night/replay against the current importer.
set -euo pipefail
source "$(dirname "$0")/../env.sh"
sys="$(sed -n 1p "$build/paths")"
read -ra flags <<< "$(llvm-config --cxxflags)"

clang++ "${flags[@]}" -std=c++20 -O2 "$root/bench/replay.cpp" -o "$build/night/replay" \
  -L"$build/night" -lstogir_import -L"$sys/lib" -lLLVM -Wl,-rpath,"$build/night" -Wl,-rpath,"$sys/lib"
