# Stogir for rustc

This experimental backend lets Cargo build Rust packages with Stogir on
Apple silicon (`aarch64-apple-darwin`) and on Linux (`x86_64-unknown-linux-gnu`
and `aarch64-unknown-linux-gnu`). Both Cargo's default dev profile with debug symbols
and the release profile use Stogir's instruction builder by default for
ordinary native builds. This also works for build scripts and proc macros
when the launcher is given `SG_HOST=1`.

[Debug and release measurements, including the Brotli breakdown](bench/BROTLI.md)

[Tokio and Turbopack builds, source edits and program runtimes](bench/SCALE.md)

## Build and run

Run these commands from the repository root. The build uses Coil, rustup,
Python 3.11 or newer, patch, clang, and on a Mac the Command Line Tools,
whose SDK the scripts select when installed. [coil](coil) names the
commit of Coil this is written for, with its standard library: an older one
does not read it. Set `COIL` to the absolute path of that compiler if you
have several builds. A compiler in a changing checkout can pick up newer
macros even when the executable stays the same. Check both `"$COIL" -V` and
`"$COIL" --print-stdlib-path`. Use a matching installation outside this
repository so Coil's namespace search sees only one copy of the backend.

The backend itself is another repository, which is to be beside this one:

```sh
git clone https://github.com/jimmyhmiller/coil-stogir-declarative ../coil-stogir-declarative
git -C ../coil-stogir-declarative checkout "$(cat backend)"
```

[backend](backend) names the commit of it that this was last tested with, and the build
says when another is there. A worktree of this repository needs one beside it as well:
make it as `.worktrees/NAME/stogir-rustc`, with a link `.worktrees/NAME/coil-stogir-declarative`.

What Coil compiles can be made on another machine than it is for, by
`./build.sh backend aarch64-unknown-linux-gnu` say, and `libstogir_backend.a`
copied to `out/rustc` there, where `./build.sh rustc` does the rest.

[nightly](nightly) names the one rustc this is for. The headers and tools of the LLVM
that rustc is linked with come from Rust's own builds: the first build has
[llvm.sh](tools/llvm.sh) put them in `out/llvm`. Set `LLVM_PREFIX` to use another copy of that version.

```sh
rustup toolchain install "$(cat nightly)" --component rustc-dev --component rust-src --component llvm-tools
./build.sh toolchain
rustup toolchain link stogir "$PWD/out/rustc/toolchain"
cargo +stogir build --release
```

That is a whole toolchain: the nightly's Cargo, rustc, Clippy, rustdoc and rustfmt, with
Stogir as the backend of every compilation and `std` compiled by it. `rustc +stogir -vV`
says which Stogir it has, and `-Zcodegen-backend=llvm` still asks for LLVM. What is the
same as the nightly's shares its room on disk.

`./build.sh` alone builds the backend for the nightly as it is installed, and the
launcher `cargo-stogir` runs Cargo with that.

```sh
./build.sh
SG_ONLY=1 ./cargo-stogir run --locked --manifest-path examples/brotli/Cargo.toml
SG_ONLY=1 ./cargo-stogir run --release --locked --manifest-path examples/brotli/Cargo.toml
SG_ONLY=1 SG_HOST=1 ./cargo-stogir run --release --locked --manifest-path examples/tokio/Cargo.toml
SG_ONLY=1 ./cargo-stogir test --release --locked --manifest-path examples/rustc-unwind/Cargo.toml
```

To try your own package, run the launcher's absolute path in your project
directory with the usual Cargo arguments. For example, from this checkout
you can run the following against a specific manifest.

```sh
SG_ONLY=1 SG_HOST=1 ./cargo-stogir build --manifest-path /path/to/Cargo.toml
SG_ONLY=1 SG_HOST=1 ./cargo-stogir build --release --manifest-path /path/to/Cargo.toml
```

The packaged standard library retains LLVM bitcode for link-time optimization.
To compile `std` and the host tools with the direct builder for a native
project, install `rust-src` and use Cargo's `-Zbuild-std`. This example also
requires Stogir to emit every object and prints the per-unit builder counts.

```sh
target=$(rustc "+$(cat nightly)" -vV | sed -n 's/^host: //p')
SG_BUILDER=direct SG_ONLY=1 SG_HOST=1 SG_REPORT=1 ./cargo-stogir run \
    -Zbuild-std --target "$target" --release --locked --manifest-path test/coverage/std/Cargo.toml
```

Profiles can ask for `lto = "fat"` or `"thin"`, `debug = true` at any level,
and `opt-level = "s"` or `"z"` for a package.

You can also select the [codegen backend](https://doc.rust-lang.org/unstable-book/compiler-flags/codegen-backend.html)
for a single compiler invocation.

```sh
SG_ONLY=1 rustc "+$(cat nightly)" -O \
    -Zcodegen-backend="$PWD/out/rustc/night/libstogir.dylib" \
    examples/demo.rs -o out/demo
./out/demo
```

The build patches a copy of the nightly's `rustc_codegen_llvm` source and
builds a loadable backend in `out/rustc`. It stops if [the patch](night/rustc.patch)
does not fit that source exactly. Both the importer and the Rust compiler wrappers link to the
nightly's own LLVM. The private compiler ABI is specific to this nightly.
The installed compiler, global Cargo settings and application sources stay
unchanged. Run `./build.sh` again after changing the backend.

[follow.py](tools/follow.py) moves to another nightly, the newest if none is named: it
installs it, builds, runs the tests, and changes [nightly](nightly) only if they all pass.
[CI](.github/workflows/rustc.yml) builds and tests on all three machines, and tries the
newest nightly each week.

A build compiles code for the machine it is of: AArch64 or x86-64. The one on a
Mac also compiles for AArch64 Linux, given a linker for that. Code for any other
target is left to LLVM, which is said, or an error with `SG_ONLY=1`.

## What gets compiled

Rustc handles expansion, type and borrow checking, MIR optimization,
monomorphization and ABI lowering. For native code, rustc_codegen_ssa
calls the [Stogir builder](night/direct/). It records blocks, instructions
and their operands in tables owned by the codegen unit. The worker borrows
those tables once. [The reader](importer/builder.pass) groups instructions
by block, visits reachable blocks in reverse postorder and lowers the
operations to CIR. Rust function bodies, entry wrappers and allocator
shims take this path. Cargo still controls caching and rustc invokes the
usual linker.

The nightly still supplies the LLVM types, constants, declarations, global
initializers and debug metadata for the unit. LLVM assembles inline and
module assembly. A foreign calling convention or a wide x86 vector ABI can
require a [wrapper](importer/foreign.pass). Target intrinsics without a
Stogir rule can require a [machine-specific helper](importer/aside.pass).
LLVM generates those in separate modules. The direct reader rejects any
LLVM function body in the Rust unit.

[The pipeline](night/pipeline.rs) selects the builder before lowering MIR.
Requests for LLVM IR, bitcode (including embedded bitcode), saved temporaries,
LTO, LLVM verification or LLVM pass instrumentation keep the nightly's LLVM builder.
Both paths use the same [operation definitions](importer/llvm.ops) and
`.translate` rules. The direct path also has [control flow and call
operations](importer/builder.ops). For a standalone library, pass
`-Cembed-bitcode=no` to rustc when bitcode is unnecessary. Cargo normally
does this for native builds.

* At level 0 the direct backend compiles one function at a time.
* At levels 1, 2, 3, `s` and `z` the adapter passes a whole codegen unit to
  Stogir's module inliner. After inlining, it follows references to compile
  the reachable private functions. The [optimizing
  graph pipeline](https://github.com/jimmyhmiller/coil-stogir-declarative/blob/main/backend/plans.pipeline) handles simplification,
  promotion, memory forwarding, loop and branch transforms, instruction
  selection and register allocation.
  The importer also handles a Rust-specific case where a helper's calls
  need to unwind to the caller's cleanup. A callee with its own live
  landing pads keeps its frame. At `s`, ordinary inlining is limited to
  tiny functions. At `z`, only explicit inline requests and eligible
  single-use functions can exceed a zero instruction budget. Both use
  the optimizing graph pipeline. Level 1 is level 2: who asks for it wants
  small functions put in place and the unused ones gone, which the direct
  backend does not do.
* LLVM optimizes the units of a crate apart and then, by default, together
  by a ThinLTO of its own. Stogir makes one unit of an optimized crate, unless
  the build is incremental or asks for a number of units, and compiles its
  functions on several [threads](https://github.com/jimmyhmiller/coil-stogir-declarative/blob/main/adapter/crew.coil), as many as Cargo's
  jobserver allows. The object is the same for any number of them.
* With LTO, fat or thin, the crates' unoptimized bitcode is linked into one
  module, what is not exported is made private, and Stogir compiles that. The
  shipped `std` takes part. Crates carry that bitcode where LLVM puts its own.
* Frame objects that are never wanted at once share their room, and one copied
  whole into another that is wanted only after is made there to begin with
  ([objects.pass](https://github.com/jimmyhmiller/coil-stogir-declarative/blob/main/backend/objects.pass)): Rust moves large values often.
* A guaranteed tail call (`become`) always reuses the caller's frame, and by
  `extern "tail"` the function called may take more arguments on the stack than
  the one that calls it, which LLVM does not always manage. The calling conventions `preserve-most`, `preserve-none` and `tail`, whose
  registers only LLVM's code agrees on, are C's between functions Stogir
  compiles. A unit that has them is an error if it also has something Stogir
  does not compile, for LLVM's code would not agree with the other units'.
* The [DWARF writer](importer/debug.pass) uses Rust's source metadata
  and Stogir's instruction offsets, frame layout and variable locations. It
  emits source lines, types, lexical and inlined scopes, globals and locals.
  It says where variables are at every level, in DWARF 2 to 5, whole or split
  from the object (`-C split-debuginfo`), as rustc is asked.
* Inline assembly, naked functions and `global_asm!` are assembled by LLVM's
  assembler, which rustc has with it, and placed as Stogir's own code is.
* The object is written from a description of the file format:
  [macho.layout](importer/macho.layout) or [elf.layout](importer/elf.layout).
* Of the machine Stogir uses what `-C target-cpu` and `-C target-feature` say it
  has, and functions with features of their own use those.

The [adapter](importer/) emits compact unwind entries for frameless
functions, DWARF frame records for stack frames, and exception tables for
the pinned [Rust personality](https://github.com/rust-lang/rust/blob/f7d782a3be46d6bb4b9792fe69a61db389ba1769/library/std/src/sys/personality/gcc.rs).
The examples use normal release settings including panic unwinding.
Unwind information is independent of source-level debugging information.
The Mach-O writer uses the [Darwin linker-private prefix](https://github.com/llvm/llvm-project/blob/release/23.x/llvm/lib/MC/MCAsmInfoDarwin.cpp#L56)
for LLVM private definitions. This lets the linker discard their names
while keeping the data they reference.

On AArch64 atomic operations on 1, 2, 4 and 8 bytes use acquire/release
instructions, and where the target may lack those that update memory (as Linux's
does, unless told of a newer machine) an exclusive load and store in a loop. LLVM
calls a routine there that asks the machine which it has. The adapter also emits Darwin
thread-local initialization data and descriptors. It calls the descriptor's
resolver on each thread-local address request. Regular custom data
sections, linker retention and section boundary symbols support the
distributed registration tables used by Turbopack.

The launcher configures the target of the machine it runs on. Set `SG_HOST=1` to also
route build scripts, procedural macros and their Rust dependencies through
the selected backend. This uses Cargo's separate host flag configuration.
Prebuilt libraries such as `std` stay as supplied by rustup. Native C and
assembly build steps still use their own tools. Standalone bitcode and IR
outputs contain rustc's original IR. A direct unit reports an error if Stogir
cannot compile it. When the LLVM builder produced IR, the pipeline can use
LLVM's optimizer and writer on that IR if Stogir declines the unit. `--emit=asm` is
Stogir's own code, written out from the object ([listing.pass](importer/listing.pass)).
For `-C instrument-coverage`, `-C passes` and the address, thread and realtime
sanitizers LLVM's passes add their counters and checks to the IR of each crate,
and Stogir compiles that. Profile-guided builds, sanitizers that are part of
LLVM's code generation (CFI, KCFI, SafeStack, ShadowCallStack, MemTag) and
LLVM's plugins require LLVM for the session, which is said; so do
`-C code-model=medium` and `large`, and `-Z stack-protector`, `patchable-function-entry`,
`instrument-mcount`, `instrument-xray`, `emit-stack-sizes`, `cf-protection` and `llvm-tpde`. `-C llvm-args` has no
effect on Stogir's code, which is said too. `-C linker-plugin-lto` is accepted
for an rlib, which then holds bitcode and takes part in Stogir's LTO; a linker
that runs LTO itself needs LLVM.

| Environment variable | Effect |
| --- | --- |
| `SG_BUILDER=direct` | Require the Stogir builder. Reject requests that need LLVM IR before emitting the unit. |
| `SG_BUILDER=llvm` | Use the nightly's LLVM builder and pass its IR to Stogir. |
| `SG_ONLY=1` | Fail any plugin compilation that would require LLVM optimization or object fallback. |
| `SG_HOST=1` | Use the selected backend for Cargo host code too. Without this flag Cargo uses stock rustc for host code. |
| `SG_FORCE_LLVM=1` | Run the original LLVM pipeline, including its usual optimization and ThinLTO policy, through the same plugin. |
| `SG_REPORT=1` | Print per-unit times and diagnostics. Direct builds report operation counts, LLVM instructions in the Rust unit, and separate counts for ABI calls, entry wrappers and target helpers. |
| `SG_LOG=/absolute/path.tsv` | Append emitter, object path, Stogir attempt time in ms, bytes, direct operation or LLVM instruction count, optimization level and reason. |
| `SG_TIMINGS=/absolute/path.tsv` | Append path, worker CPU ns and elapsed ns for object output. Stogir includes import and its own optimization. The LLVM writer starts after LLVM IR optimization. |
| `SG_SURVEY=/absolute/path.tsv` | For a unit that is declined, append its path and each construct it has that Stogir does not compile. [coverage.py](test/coverage.py) sums these over programs, and [ecosystem.py](test/ecosystem.py) runs the tests that published crates come with under both compilers. |
| `SG_PHASES=/absolute/path.tsv` | Trace one rustc process. The [breakdown tool](bench/breakdown.py) assigns separate files to each target crate. |

Use `SG_BUILDER=direct SG_ONLY=1 SG_REPORT=1` together to audit a native
build. Unset a mode variable to turn it off. The launcher keeps distinct backend
paths for each build and mode so Cargo sees a changed flag on a switch.
An unchanged cached build may produce no trace. To measure coverage, use
a fresh `CARGO_TARGET_DIR` and an empty log. The tests compare the log to
actual saved objects and final bitcode, catching unaccounted units
as well as reported fallbacks. The scale audit checks both host and target
objects. The earlier target-only tests exclude host and prebuilt code.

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
cargo "+$(cat nightly)" fetch --locked --manifest-path bench/survey/Cargo.toml
./bench/profile.py bench/survey/Cargo.toml --sort share --out out/survey.json
./bench/profile.py examples/brotli/Cargo.toml --out out/profile.json
./bench/profile.py examples/brotli/Cargo.toml --level 2 --sort share --out out/profile-O2.json
```

## Tests and benchmarks

`python3 tools/gates.py` runs the tests every build has to pass.
`python3 tools/gates.py --only builder` checks the builder choice, native
output against stock rustc, embedded bitcode, LLVM IR output, and Cargo
cache invalidation when switching builders.

The Python checks and timed builds run locked and offline. Fetch the
examples once if needed. The differential test also needs the `brotli`
command. The example itself uses a checked-in stream generated from
local test records by [generate.py](examples/brotli/generate.py).

```sh
for app in cargo-demo rustc-unwind brotli corpus regex tokio; do
    cargo "+$(cat nightly)" fetch --locked --manifest-path "examples/$app/Cargo.toml"
done
python3 test/rustc.py --strict --out out/rustc-tests.json
python3 test/builder.py
python3 test/debug.py
python3 test/differential.py
python3 test/launcher.py
python3 test/simd.py --no-half
python3 test/abi.py
python3 test/ranges.py
python3 test/entries.py
python3 test/toolchain.py
python3 test/ecosystem.py --strict
python3 test/ecosystem.py --strict --profile release --lto fat
python3 test/ui.py /path/to/rust/tests/ui
python3 bench/breakdown.py --out out/breakdown.json
python3 bench/stages.py --pairs 5 --out out/stages.json
python3 bench/cargo.py brotli --strict --out out/brotli.json
python3 bench/cargo.py brotli --strict --level 2 --out out/brotli-O2.json
python3 bench/cargo.py brotli --strict --codegen-units 1 --out out/brotli-one-unit.json
python3 bench/cargo.py brotli --strict -j 12 --out out/brotli-12.json
python3 bench/cargo.py brotli --strict --edit-decoder --runs 3 --phase-pairs 0 --out out/decoder-edit.json
python3 bench/cargo.py regex --strict --pairs 7 --runs 3 --out out/regex.json
python3 bench/cargo.py regex --strict --pairs 7 --runs 3 -j 12 --out out/regex-12.json
python3 bench/cargo.py corpus --strict --pairs 7 --runs 3 --out out/corpus.json
python3 bench/cargo.py cargo-demo --strict --runs 3 --force-comparison --out out/demo.json
python3 bench/decode.py --out out/decode.csv
python3 bench/decode.py --codegen-units 1 --out out/decode-one-unit.csv
```

The tests exercise a stock Rust caller and callback around three generated
frames, a 40 KiB stack frame, drops during panic, typed payloads, a
resumed panic and packed values passed across the compiler boundary.
They compare stock and strict dev and release results at levels
0, 2 and 3. The debug test checks the objects and linked dSYM with
`llvm-dwarfdump` at levels 0 to 3 and with both kinds of LTO, then uses LLDB
to stop at a source line and inspect the caller and, at level 0, the
function argument, a structure and a scalar. Separate tests compare
28 Brotli streams, short buffers, truncated input, 50,006 floating-point
serialization cases, 3,077 regex cases, caller flags and Cargo cache isolation.
The [scale regression test](test/scale.rs) compares levels 0, 1, 2, 3,
`s` and `z` against stock rustc. It exercises contended atomics,
thread isolation and destruction, linker registrations, wide switches,
checked arithmetic and floating-point conversions. The
[Arm64 checks](test/arm64.rs) cover startup functions, CRC instructions,
vector arithmetic and volatile 128-bit memory accesses. [Inline
assembly](test/assembly.rs) is tried with operands of every kind, with every
register at once, and throwing through it. [simd.py](test/simd.py) calls every NEON function of
`std::arch` and the operations of `std::simd` on random operands, and
[abi.py](test/abi.py) calls C functions both ways between stock code and
Stogir's with random lists of arguments; each compares all six levels
with stock. Where the suites name a machine's instructions or an object format's words,
they have those of all three targets, and `SG_TARGET=aarch64-unknown-linux-gnu` runs them
for that one with a `rustc` found first that links for it and an emulator. [ui.py](test/ui.py) runs rustc's own tests that run a program, from
a checkout of its sources at the nightly's commit (one that `varies` has threads that race, and printed
what stock's did when run again), [covered.py](test/covered.py) its
tests of coverage, [debuginfo.py](test/debuginfo.py) those of what LLDB shows, and
[ecosystem.py](test/ecosystem.py) the tests of published crates, if asked with a sanitizer
or LTO. [entries.py](test/entries.py) compares all that debugging
information says of types, variables and functions with stock's, attribute by attribute.
[toolchain.py](test/toolchain.py) uses the linked toolchain as anyone would. [listing.py](test/listing.py) assembles what `--emit=asm` gives and compares it with
the object. The suite verifies the DWARF at all six levels and runs
the full-featured Tokio example with strict host and target coverage.

Benchmarks run both profiles by default. Use `--level 2` on the Cargo or
decoder benchmark to change just the release optimization level. The
same tools accept `--codegen-units 1` to let the inliner see each crate
as a whole. This changes both profiles on both compilers and reduces
the amount of work that can run in parallel within a crate. The
default Cargo benchmark edits only the caller after each clean build.
`--edit-decoder` uses a temporary path override for the locked version of
`brotli-decompressor` and edits the library instead. The registry remains
unchanged. Both arms check that the caller reports the modified success
message and the same decoded content.

`stages.py` compares startup, metadata, object-only and linked builds of
the small examples with rustc pass reporting enabled. Rustc labels the
elapsed span from first worker dispatch to coordinator completion
`LLVM_passes` for every backend. The script calls it `backend_worker_span`.
It overlaps the driver's work and can appear even with zero LLVM passes.
`breakdown.py` times the actual optimizer and emission calls. Use `profile.py`
for the fraction of each crate that runs in the object writer.
`decode.py` measures executable speed separately. It builds the same
decoder example twice, checks native object coverage, then times 256
decodes per process on the calling thread, with verification outside
the timer.
