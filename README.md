# Stogir for rustc on Apple silicon

This experimental backend lets Cargo build Rust packages with Stogir on
`aarch64-apple-darwin`. Start with a release build. The default dev profile
still needs LLVM for debug information.

[Measured build times and object coverage](bench/RESULTS.md)

## Build and run

Run these commands from the repository root. The build uses Coil, rustup,
Python 3.11 or newer, patch, the macOS Command Line Tools and LLVM 23.1.4
headers and tools. Use Coil 0.2.1 at `f3fc6ce614c7`. This checkout uses
the `reader-provider` syntax, which changed in later builds of 0.2.1.
Set `COIL` to the absolute path of that compiler if you have several builds.
Set `LLVM_PREFIX` if LLVM lives outside
`/opt/homebrew/opt/llvm`. The scripts select the Command Line Tools SDK
when installed. The tested SDK was macOS 26.5.

```sh
rustup toolchain install nightly-2026-08-20 --component rustc-dev --component rust-src
./rustc/build.sh
SG_ONLY=1 ./rustc/cargo-stogir run --release --locked --manifest-path rustc/examples/brotli/Cargo.toml
SG_ONLY=1 ./rustc/cargo-stogir test --release --locked --manifest-path rustc/examples/rustc-unwind/Cargo.toml
```

To try your own package, run the launcher's absolute path in your project
directory with the usual Cargo arguments. For example, from this checkout
you can run the following against a specific manifest.

```sh
SG_REPORT=1 ./rustc/cargo-stogir build --release --manifest-path /path/to/Cargo.toml
```

You can also select the [codegen backend](https://doc.rust-lang.org/unstable-book/compiler-flags/codegen-backend.html)
for a single compiler invocation.

```sh
SG_ONLY=1 rustc +nightly-2026-08-20 -O \
    -Zcodegen-backend="$PWD/out/rustc/night/libstogir.dylib" \
    rustc/examples/demo.rs -o out/demo
./out/demo
```

The build patches a copy of the pinned `rustc_codegen_llvm` source and
builds a loadable backend in `out/rustc`. It checks hashes of the patched
sources. Both the importer and the Rust compiler wrappers link to the
nightly's own LLVM. The private compiler ABI is specific to this nightly.
The installed compiler, global Cargo settings and application sources stay
unchanged. Run `./rustc/build.sh` again after changing the backend.

## What gets compiled

Rustc handles type checking, MIR, monomorphization, Rust ABI lowering and
LLVM optimization, including local ThinLTO. At the point where rustc
requests a native object, [the hook](night/rustc.patch) gives the live
optimized LLVM module to [the importer](import.cpp). It constructs CIR in
memory, runs the AArch64 backend and publishes a Mach-O object at rustc's
usual output path. Cargo still controls caching and linking. The normal
path needs no textual IR, saved bitcode or separate compiler process.

The [adapter](../adapter/rustc/) emits compact unwind entries for frameless
functions, DWARF frame records for stack frames, and exception tables for
the pinned [Rust personality](https://github.com/rust-lang/rust/blob/f7d782a3be46d6bb4b9792fe69a61db389ba1769/library/std/src/sys/personality/gcc.rs).
The examples use normal release settings including panic unwinding.
Unwind information is independent of source-level debugging information.
The Mach-O writer uses the [Darwin linker-private prefix](https://github.com/llvm/llvm-project/blob/release/23.x/llvm/lib/MC/MCAsmInfoDarwin.cpp#L56)
for LLVM private definitions. This lets the linker discard their names
while keeping the data they reference.

The launcher configures the Apple silicon target. Host build scripts and
procedural macros use the standard host backend. Prebuilt libraries such
as `std` stay as supplied by rustup. Assembly, metadata and bitcode-only
outputs are separate from the native object hook. This is an experimental
subset of LLVM IR. Unsupported units go through the original LLVM writer
as a whole. Examples include DWARF source information, size optimization
(`s` and `z`), TLS, non-Rust exception personalities and some calling
conventions, vector instructions, intrinsics and inline assembly.

| Environment variable | Effect |
| --- | --- |
| `SG_ONLY=1` | Fail if the plugin declines a requested target object. |
| `SG_FORCE_LLVM=1` | Load the same plugin and use the original LLVM object writer for every unit. |
| `SG_REPORT=1` | Print per-unit import, machine code and object times, or the reason for declining. |
| `SG_LOG=/absolute/path.tsv` | Append emitter, object path, Stogir attempt time in ms, bytes, IR instruction count, optimization level and reason. |
| `SG_TIMINGS=/absolute/path.tsv` | Append path, worker CPU ns and elapsed ns for the full object writer, including the selected emitter and file output. |

Unset a mode variable to turn it off. The launcher keeps distinct backend
paths for each build and mode so Cargo sees a changed flag on a switch.
An unchanged cached build may produce no trace. To measure coverage, use
a fresh `CARGO_TARGET_DIR` and an empty log. The tests compare the log to
actual saved target objects and final bitcode, catching unaccounted units
as well as reported fallbacks. Counts exclude host and prebuilt code.

## Find a workload with expensive object generation

`bench/profile.py` wraps each target rustc and times the LLVM writer
using a per-worker CPU clock. It ranks crates by total emission CPU by
default. Use `--sort share` to find crates where the object writer takes
the largest fraction of compiler CPU. Check both numbers, since a large
fraction of a very short build still saves little time. Use a locked manifest with
dependencies already fetched. The sample survey compiles 18 direct
dependencies and their transitive dependencies. It is a screening tool.
The Brotli application then exercises the chosen library's public API and
checks every byte of the decoded records. The regex application runs
1,024 patterns through `regex-syntax`, extracting prefixes and checking
lengths. It also verifies rejection of invalid patterns.

```sh
cargo +nightly-2026-08-20 fetch --locked --manifest-path rustc/bench/survey/Cargo.toml
./rustc/bench/profile.py rustc/bench/survey/Cargo.toml --sort share --out out/survey.json
./rustc/bench/profile.py rustc/examples/brotli/Cargo.toml --out out/profile.json
./rustc/bench/profile.py rustc/examples/brotli/Cargo.toml --level 2 --sort share --out out/profile-O2.json
```

## Tests and benchmarks

The Python checks and timed builds run locked and offline. Fetch the
examples once if needed. The differential test also needs the `brotli`
command. The example itself uses a checked-in stream generated from
local test records by [generate.py](examples/brotli/generate.py).

```sh
for app in cargo-demo rustc-unwind brotli corpus regex; do
    cargo +nightly-2026-08-20 fetch --locked --manifest-path "rustc/examples/$app/Cargo.toml"
done
python3 rustc/test/rustc.py --out out/rustc-tests.json
python3 rustc/test/differential.py
python3 rustc/test/launcher.py
python3 rustc/bench/stages.py --pairs 5 --out out/stages.json
python3 rustc/bench/cargo.py brotli --strict --force-comparison --out out/brotli-release.json
python3 rustc/bench/cargo.py brotli --strict --level 2 --out out/brotli-O2.json
python3 rustc/bench/cargo.py brotli --strict -j 12 --out out/brotli-12.json
python3 rustc/bench/cargo.py brotli --strict --edit-decoder --runs 3 --phase-pairs 0 --out out/decoder-edit.json
python3 rustc/bench/cargo.py regex --strict --pairs 7 --runs 3 --out out/regex.json
python3 rustc/bench/cargo.py regex --strict --pairs 7 --runs 3 -j 12 --out out/regex-12.json
python3 rustc/bench/cargo.py corpus --strict --pairs 7 --runs 3 --out out/corpus.json
python3 rustc/bench/cargo.py cargo-demo --strict --runs 3 --force-comparison --out out/demo.json
python3 rustc/bench/decode.py --out out/decode.csv
```

The tests exercise a stock Rust caller and callback around three generated
frames, a 40 KiB stack frame, drops during panic, typed payloads, a
resumed panic and packed values passed across the compiler boundary.
They compare stock and strict release results at levels
2 and 3, and check fallback on ordinary dev builds. Separate tests compare
28 Brotli streams, short buffers, truncated input, 50,006 floating-point
serialization cases, 3,077 regex cases, caller flags and Cargo cache isolation.

The default benchmark edits only the caller after each clean build.
`--edit-decoder` uses a temporary path override for the locked version of
`brotli-decompressor` and edits the library instead. The registry remains
unchanged. Both arms check that the caller reports the modified success
message and the same decoded content.

`stages.py` compares startup, metadata, object-only and linked builds of
the small examples with rustc pass reporting enabled. Use `profile.py`
for the fraction of each crate that runs in the object writer.
`decode.py` measures executable speed separately. It builds the same
decoder example twice, checks native object coverage, then times 256
decodes per process on the calling thread, with verification outside
the timer.
