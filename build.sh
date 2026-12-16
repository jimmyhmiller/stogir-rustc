#!/bin/bash
# A local rustc codegen backend. Only the source copy inside out/ is patched.
set -euo pipefail
source "$(dirname "$0")/env.sh"
if [[ $target == *-apple-darwin ]]; then
    SDKROOT="$("$root/tools/sdk.sh")"
    export SDKROOT
fi
[[ $(llvm-config --version) == 23.1.* ]] || { echo "Expected LLVM 23.1 headers: LLVM_PREFIX says where" >&2; exit 1; }
sys="$(rustc "+$toolchain" --print sysroot)"
export COMPILER="$sys/lib/rustlib/rustc-src/rust/compiler"
export RLIB="$sys/lib/rustlib/$target/lib"
CFG_VERSION="$(rustc "+$toolchain" -V | cut -c7-)"
export CFG_VERSION
[[ -f "$COMPILER/rustc_codegen_llvm/src/lib.rs" ]] || { echo "Install rustc-dev for $toolchain" >&2; exit 1; }
mkdir -p "$build/night"
cd "$build"
build="$PWD"
read -ra cxxflags <<< "$(llvm-config --cxxflags)"
cxxflags+=(-std=c++20 -O3 -fexceptions -Wall -fPIC -fvisibility-inlines-hidden)
case "${1:-all}" in
    all|backend|rustc|link) ;;
    *) echo "usage: $0 [all|backend|rustc|link]" >&2; exit 2;;
esac
if [[ ${1:-all} == all || ${1:-all} == backend ]]; then
    include="$(llvm-config --includedir)"
    (cd "$root/../adapter/rustc"; CPATH="$include" C_INCLUDE_PATH="$include" "${COIL:-coil}" build emit.coil --lib --release -o "$build/libstogir_backend.a")
fi
if [[ ${1:-all} == all || ${1:-all} == rustc ]]; then
    python3 "$root/night/prepare.py"
    rustc "+$toolchain" --edition=2024 --crate-type=dylib --crate-name rustc_codegen_stogir \
        -Cprefer-dynamic -Copt-level=2 --emit=obj=night/stogir_backend.o \
        -Ccodegen-units=1 @night/deps.args night/src/lib.rs
    for w in RustWrapper PassWrapper CoverageMappingWrapper Linker SymbolWrapper; do
        clang++ "${cxxflags[@]}" -fno-rtti -DNDEBUG -DLLVM_COMPONENT_AARCH64 -DLLVM_COMPONENT_X86 \
            -c "$COMPILER/rustc_llvm/llvm-wrapper/$w.cpp" -o "night/$w.o"
    done
fi
# Both components bind to the compiler's LLVM.
if [[ $target == *-apple-darwin ]]; then
    clang -dynamiclib -o night/libstogir_import.dylib -Wl,-force_load,libstogir_backend.a \
      -L"$sys/lib" -lLLVM -Wl,-rpath,"$sys/lib" -Wl,-install_name,@loader_path/libstogir_import.dylib
    clang++ -dynamiclib -o night/libstogir.dylib night/stogir_backend.o night/*Wrapper.o \
      night/Linker.o -Lnight -lstogir_import -L"$sys/lib" -lLLVM "$sys"/lib/librustc_driver*.dylib \
      "$RLIB"/libstd-*.dylib -Wl,-rpath,"$sys/lib" -Wl,-rpath,"$RLIB"
else
    llvm=("$sys"/lib/libLLVM.so.*)
    clang -shared -o night/libstogir_import.so -Wl,--whole-archive libstogir_backend.a -Wl,--no-whole-archive \
      "${llvm[0]}" -lm -lpthread -ldl -Wl,-rpath,"$sys/lib" -Wl,-soname,libstogir_import.so -Wl,-z,defs
    clang++ -shared -o night/libstogir.so night/stogir_backend.o night/*Wrapper.o night/Linker.o \
      -Lnight -lstogir_import "${llvm[0]}" "$sys"/lib/librustc_driver*.so "$RLIB"/libstd-*.so \
      -Wl,-rpath,'$ORIGIN' -Wl,-rpath,"$sys/lib" -Wl,-rpath,"$RLIB" -Wl,-z,defs
fi
python3 "$root/night/install.py" "$target" "$sys"
echo "Ready: $build/rustc.toml"
