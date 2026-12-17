#!/bin/bash
# A local rustc codegen backend. Only the source copy inside out/ is patched.
#
#   build.sh [all]            the backend, for the nightly as it is installed
#   build.sh toolchain        that, and a toolchain for rustup to link
#   build.sh rustc            all but what Coil compiles, libstogir_backend.a, which is there
#   build.sh backend          only that, put together with the rest, which is there
#   build.sh backend TARGET   only that, for another machine and by itself
#   build.sh link             only put what there is together
set -euo pipefail
source "$(dirname "$0")/env.sh"
use_llvm
if [[ $target == *-apple-darwin ]]; then
    SDKROOT="$("$root/tools/sdk.sh")"
    export SDKROOT
fi
[[ $LLVM_PREFIX != "$own_llvm" ]] || "$root/tools/llvm.sh" > /dev/null
version="$(rustc "+$toolchain" -vV | sed -n 's/^LLVM version: //p')"
[[ $(llvm-config --version) == "$version"* ]] || { echo "$toolchain has LLVM $version, and LLVM_PREFIX $(llvm-config --version)" >&2; exit 1; }
sys="$(rustc "+$toolchain" --print sysroot)"
export COMPILER="$sys/lib/rustlib/rustc-src/rust/compiler"
export RLIB="$sys/lib/rustlib/$target/lib"
CFG_VERSION="$(rustc "+$toolchain" -V | cut -c7-)"
export CFG_VERSION
[[ -f "$COMPILER/rustc_codegen_llvm/src/lib.rs" ]] || { echo "Install rustc-dev for $toolchain" >&2; exit 1; }
mkdir -p "$build/night"
cd "$build"
build="$PWD"
export STOGIR_ARCH="${target%%-*}"
read -ra cxxflags <<< "$(llvm-config --cxxflags)"
cxxflags+=(-std=c++20 -O3 -fexceptions -Wall -fPIC -fvisibility-inlines-hidden)
case "${1:-all}" in
    all|backend|rustc|link|toolchain) ;;
    *) echo "usage: $0 [all|backend [TARGET]|rustc|link|toolchain]" >&2; exit 2;;
esac
if [[ ${1:-all} == all || $1 == toolchain || $1 == backend ]]; then
    engine="$root/../coil-stogir-declarative"
    [[ -f "$engine/Coil.toml" ]] || { echo "The backend is not at $engine: clone https://github.com/jimmyhmiller/coil-stogir-declarative there" >&2; exit 1; }
    pinned="$(<"$root/backend")" found="$(git -C "$engine" rev-parse HEAD)"
    [[ $found == "$pinned" ]] || echo "Note: the backend beside this is at $found, and \`backend\` names $pinned" >&2
    include="$(llvm-config --includedir)" other=()
    if [[ ${1:-all} == backend && -n ${2:-} && $2 != "$target" ]]; then
        other=(--target "$2")
        export STOGIR_ARCH="${2%%-*}"
    fi
    (cd "$root/importer"; CPATH="$include" C_INCLUDE_PATH="$include" \
        "${COIL:-coil}" build emit.coil --lib --release ${other[@]+"${other[@]}"} -o "$build/libstogir_backend.a")
    [[ ${#other[@]} == 0 ]] || { echo "Ready for $2: $build/libstogir_backend.a"; exit; }
fi
if [[ ${1:-all} == all || $1 == toolchain || $1 == rustc ]]; then
    python3 "$root/night/prepare.py"
    STOGIR_VERSION="$(python3 -c 'import hashlib, sys; print(hashlib.sha256(open(sys.argv[1], "rb").read()).hexdigest()[:16])' libstogir_backend.a)"
    export STOGIR_VERSION
    rustc "+$toolchain" --edition=2024 --crate-type=dylib --crate-name rustc_codegen_stogir \
        -Cprefer-dynamic -Copt-level=2 --emit=obj=night/stogir_backend.o \
        -Ccodegen-units=1 @night/deps.args night/src/lib.rs
    for w in RustWrapper PassWrapper CoverageMappingWrapper Linker SymbolWrapper; do
        clang++ "${cxxflags[@]}" -fno-rtti -DNDEBUG -DLLVM_COMPONENT_AARCH64 -DLLVM_COMPONENT_X86 \
            -c "$COMPILER/rustc_llvm/llvm-wrapper/$w.cpp" -o "night/$w.o"
    done
fi
# join FOLDER PATH...: the backend, in FOLDER, which looks for the compiler's libraries in
# each PATH. Both components bind to the compiler's LLVM, and to the `std` in its driver.
join() {
    local out=$1 paths=() path; shift
    for path; do paths+=("-Wl,-rpath,$path"); done
    if [[ $target == *-apple-darwin ]]; then
        clang -dynamiclib -o "$out/libstogir_import.dylib" -Wl,-force_load,libstogir_backend.a \
          -L"$sys/lib" -lLLVM "${paths[@]}" -Wl,-install_name,@loader_path/libstogir_import.dylib
        clang++ -dynamiclib -o "$out/libstogir.dylib" night/stogir_backend.o night/*Wrapper.o \
          night/Linker.o -L"$out" -lstogir_import -L"$sys/lib" -lLLVM "$sys"/lib/librustc_driver*.dylib \
          "${paths[@]}"
    else
        local llvm=("$sys"/lib/libLLVM.so.*)
        clang -shared -o "$out/libstogir_import.so" -Wl,--whole-archive libstogir_backend.a -Wl,--no-whole-archive \
          "${llvm[0]}" -lm -lpthread -ldl "${paths[@]}" -Wl,-soname,libstogir_import.so -Wl,-z,defs
        clang++ -shared -o "$out/libstogir.so" night/stogir_backend.o night/*Wrapper.o night/Linker.o \
          -L"$out" -lstogir_import "${llvm[0]}" "$sys"/lib/librustc_driver*.so \
          -Wl,-rpath,'$ORIGIN' "${paths[@]}" -Wl,-z,defs
    fi
}
join night "$sys/lib"
python3 "$root/night/install.py" "$target" "$sys"
echo "Ready: $build/rustc.toml"
if [[ ${1:-all} == toolchain ]]; then
    # One that is moved finds everything from where it is itself.
    mkdir -p moved
    if [[ $target == *-apple-darwin ]]; then here=@loader_path; else here='$ORIGIN'; fi
    join moved "$here/../../.."
    (cd "$root/importer"; "${COIL:-coil}" build start.coil --release -o "$build/moved/rustc")
    python3 "$root/night/toolchain.py" "$target" "$sys"
fi
