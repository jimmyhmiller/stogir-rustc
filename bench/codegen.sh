#!/bin/bash
# Code generation cost of the captured units, LLVM against Stogir.
# codegen.sh [APP-PROFILE:LEVEL...]; SKIP_LLVM=1 reuses the last LLVM numbers.
set -euo pipefail
source "$(dirname "$0")/../env.sh"
use_llvm
out="$(cd "$build/.." && pwd)"
replay="$build/night/replay"; "$root/bench/tools.sh" replay "$replay"
sets=("$@"); [[ $# == 0 ]] && sets=(tokio-release:3 brotli-release:3 corpus-release:3 regex-release:3 tokio-debug:0 brotli-debug:0 corpus-debug:0 regex-debug:0 tokio-release:1)
printf '%-18s %12s %12s %8s %8s\n' units 'LLVM Minst' 'Stogir Minst' ratio 'ms ratio'
for s in "${sets[@]}"; do
  d=${s%:*}; l=${s#*:}; cache="$out/bc/llvm-$d-$l"
  [[ -f $cache ]] || "$replay" "$l" llvm - "$out/bc/$d"/*.bc | tail -1 > "$cache"
  mine="$("$replay" "$l" sg - "$out/bc/$d"/*.bc | tail -1)"
  awk -v n="$s" -v a="$(cat "$cache")" -v b="$mine" 'function f(s,k,  p){split(s,p," ");return p[k]}
    BEGIN{printf "%-18s %12.0f %12.0f %8.1f %8.1f%s\n", n, f(a,6), f(b,6), f(a,6)/f(b,6), f(a,9)/f(b,9), (f(b,12)!="0"?"  FAILED "f(b,12):"")}'
done
