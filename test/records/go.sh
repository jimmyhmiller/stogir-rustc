R="rustc +nightly-2026-12-16 --edition 2021 -Awarnings"; $R --crate-type rlib -Copt-level=2 --crate-name llvm lib.rs -o libllvm.rlib || exit 1
for o in 0 2 3 s; do SG_ONLY=1 $R --crate-type rlib -Copt-level=$o -Zcodegen-backend=$1 --crate-name ours lib.rs -o libours.rlib && $R main.rs --extern ours=libours.rlib --extern llvm=libllvm.rlib -o m && echo "== $o" && ./m; done
