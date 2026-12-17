#!/bin/bash
# Save every target unit's unoptimized bitcode for replay, in out/bc/APP-PROFILE.
set -euo pipefail
source "$(dirname "$0")/../env.sh"
use_llvm
bc="$(cd "$build/.." && pwd)/bc"
mkdir -p "$bc"
for app in ${APPS:-tokio brotli corpus regex}; do
  for profile in release debug; do
    flags=(--target "$target"); [[ $profile == release ]] && flags+=(--release)
    (cd "$root/examples/$app"; RUSTFLAGS=-Csave-temps CARGO_PROFILE_RELEASE_LTO=off CARGO_TARGET_DIR="$bc/t-$app" \
      cargo "+$toolchain" build --locked --offline "${flags[@]}" 2>&1 | tail -1)
    rm -rf "$bc/$app-$profile"; mkdir "$bc/$app-$profile"
    find "$bc/t-$app/$target/$profile" -name '*.no-opt.bc' -exec cp {} "$bc/$app-$profile/" \;
    echo "$app $profile $(ls "$bc/$app-$profile" | wc -l) units"
  done
done
