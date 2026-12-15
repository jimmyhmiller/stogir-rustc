# Historical measurements with LLVM optimization

These measurements used the earlier backend at `dc89506`. LLVM performed
IR optimization and local ThinLTO before Stogir generated objects. See
[the current debug and release comparison](BROTLI.md) for builds that
hand off before those stages. The commands below describe the old checkout.

Stogir saved **21% of clean build time** on a Brotli release build with two
Cargo jobs. Rebuilding after a change to the decoder saved **26%**.
All 27 clean Brotli comparisons across two optimization levels and two
job counts favored Stogir. Pure decoding took 4–8% more CPU in the
resulting binary.

The [setup and reproduction commands](../README.md) use normal panic
unwinding. The test machine was an Apple M2 Max running macOS 27.2.1
with the 26.5 SDK and rustc `1.100.0-nightly (f7d782a3b 2026-08-19)`
with LLVM 23.1.0.

## Choosing the workloads

The original 6.4 ms figure described an LLVM pass interval for a single
small crate. The roughly 300 ms denominator covered a whole Cargo build.
To measure how much work the plugin can replace, the profiler now times
the object writer **after** LLVM IR optimization. It sums the CPU actually
used by the codegen workers inside that function. The denominator for each
crate is CPU consumed by its rustc invocation and children.

A [compile-only survey](survey.csv) profiled 27 target crates. The decoder
had the highest emission fraction, 876 of 2,478 ms (35.4%). The regex
parser had the highest absolute emission cost, 988 of 4,279 ms (23.1%).
A second survey from a clean source snapshot identified the same two
leaders. The decoder spent 34.5% of its CPU time in emission. The regex
parser spent 1,194 ms (23.1%).

The [stand-alone Brotli project](profile.csv) confirmed the split. Its
decoder spent 878 of 2,497 ms in emission (35.2%). Its caller spent just
6.9 of 185.5 ms (3.7%). At opt level 2 the decoder still spent 922 of
2,744 ms in emission (33.6%), compared with 4.9% for its caller.
These profiles use a separate process to measure each rustc invocation.
All timed comparisons below run without that profiler.

## What was timed

* Each pair used the same locked project in fresh target directories.
  The registry and filesystem caches were warm. Both arms used release,
  the same target, SDK, rustup toolchain, job count and offline Cargo.
  Stock ran the pinned Cargo via rustup. Stogir ran the full
  `SG_ONLY=1 ./rustc/cargo-stogir` launcher, which calls that same Cargo.
  The launcher caches the sysroot path selected when the plugin was built.
* One warm-up round was discarded. The order reversed each round.
  The [build samples](builds.csv) give milliseconds per invocation.
  Savings compare medians for elapsed wall time and for CPU consumed by
  the build. Wins count the pairs with a shorter Stogir wall time.
  The data include all measured samples, including outliers.
  Other builds were running on this Mac. The CSV files include the one-minute
  load average at the start of each invocation. Compare each row within its
  pairs. The job counts and optimization levels were timed at different times.
* An extra control (`forced`) loads the plugin and delegates every object
  to the original LLVM writer. In three additional [phase pairs](emission.csv)
  each arm loads the plugin. The measured Stogir time includes importing
  IR, code generation, writing unwind information and publishing the file.
  Worker CPU is divided by whole Cargo build CPU, including child processes.
  Parallel work overlaps, so these measurements cannot be subtracted from
  wall time. Tracing and saving bitcode for the coverage audit happen in
  separate builds.
* Each binary had to run and give identical output. The Brotli program
  decodes 620,544 bytes 16 times, verifies every byte and computes a
  checksum. The regex program parses 1,024 patterns and extracts literals.
  The JSON application serializes 5,000 rows and round-trips them through
  zlib at three compression levels. The ordinary edit adds a print to
  `main`, rebuilds with the same target directory and verifies changed output.

## Clean release builds

| Project | Opt level | Jobs | Stock wall ms | Stogir wall ms | Wall saved | CPU saved | Wall wins |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Brotli | 3 | 2 | 2,659 | 2,100 | 21.0% | 27.5% | 9/9 |
| Brotli | 2 | 2 | 4,295 | 3,036 | 29.3% | 27.7% | 9/9 |
| Brotli | 3 | 12 | 2,951 | 2,066 | 30.0% | 27.5% | 9/9 |
| Regex syntax | 3 | 2 | 5,099 | 4,247 | 16.7% | 17.7% | 6/7 |
| Regex syntax | 3 | 12 | 2,209 | 1,877 | 15.0% | 20.8% | 7/7 |
| JSON + zlib | 3 | 2 | 4,067 | 3,867 | 4.9% | 6.0% | 4/7 |
| Two crates | 3 | 2 | 650 | 604 | 7.1% | −2.7% | 8/9 |

The forced-LLVM launcher took 2,678 ms on Brotli and 644 ms on the small
project. The small project saves roughly 6 ms of emission CPU. The
launcher, plugin and ordinary measurement variation can easily absorb
that saving. The decoder offers about a second of CPU work to replace.

In the small project, wall time and CPU moved in opposite directions.
The gap in wall time on a busy Mac is larger than the work saved in the
emitter. A [separate repeat](tiny.csv) with just the two compilers took
664 and 669 ms of wall time and 415 and 425 ms of CPU for stock and Stogir
respectively. Stogir won 5 of those 15 pairs.

```sh
python3 rustc/bench/cargo.py cargo-demo --pairs 15 --strict --phase-pairs 0 --runs 1
```

The separate [driver probes](stages.py) show some of those fixed costs.
Across [five stock trials per command](stages.csv), a configuration query alone
took 31 ms at the median. Compiling the small single-file example to an
object took 53 ms. Building a linked executable took 127 ms. These are
independent commands. Each includes startup and has pass reporting enabled.

## Object generation

Each percentage is the median of the three measured fractions for
that emitter. All times here are worker CPU milliseconds.

| Project | Level | Jobs | LLVM | Share of build | Stogir | Share of build |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Brotli | 3 | 2 | 1,023.1 | 28.5% | 52.8 | 2.0% |
| Brotli | 2 | 2 | 1,042.9 | 30.3% | 60.1 | 2.4% |
| Brotli | 3 | 12 | 940.4 | 29.5% | 53.8 | 2.2% |
| Regex syntax | 3 | 2 | 1,143.0 | 21.5% | 154.0 | 3.3% |
| Regex syntax | 3 | 12 | 1,201.2 | 21.3% | 157.8 | 3.5% |
| JSON + zlib | 3 | 2 | 665.0 | 11.0% | 107.1 | 1.9% |
| Two crates | 3 | 2 | 7.8 | 1.7% | 2.2 | 0.5% |

For Brotli at opt level 3 with two jobs, the LLVM writer took
19.4 times as much worker CPU as Stogir. The cost of the front end,
LLVM optimization, linking and process startup remains. Parallelism
also matters. With 12 jobs, for example, the regex build consumed
5,493 ms of CPU on stock Rust and 4,348 ms with Stogir. The wall time
saving was 331 ms.

## Changes to the caller and the library

With two jobs the median Brotli caller edit took 232 and 230 ms for stock
Rust and Stogir respectively. Cargo reused the entire decoder. Editing
the regex caller took 394 and 484 ms, and editing the JSON caller took
575 and 536 ms.

For the decoder edit, the harness makes a temporary path dependency out of
the locked, published source. It checks that the set of package versions
is unchanged. That crate checks a configuration value missing from its
manifest, so the temporary copy declares the expected value via
[Cargo's check-cfg setting](https://doc.rust-lang.org/rustc/check-cfg/cargo-specifics.html).
This keeps warnings enabled and leaves the feature inactive. After the clean
build, the benchmark edits the success message in `src/state.rs`. The
caller is unchanged and has to print the new status while decoding the
same records correctly.

Editing the decoder itself took **2,429 ms with stock Rust and 1,790 ms with
Stogir**. Stogir saved 26.3% of median wall time and won 9 of 9 pairs.

## Executable speed and size

The times below are the median process CPU milliseconds for each full
example, including its output checks. Each two-job default release build
ran five trials for Brotli and three for the others. The table compares
the medians of those per-build medians. Very short runtimes are noisy.

| Project | Stock CPU ms | Stogir CPU ms | Stock bytes | Stogir bytes | Growth |
| --- | ---: | ---: | ---: | ---: | ---: |
| Brotli | 9.83 | 10.59 | 624,464 | 640,992 | 2.6% |
| Regex syntax | 18.42 | 19.75 | 1,380,016 | 1,461,984 | 5.9% |
| JSON + zlib | 29.26 | 30.64 | 593,344 | 642,704 | 8.3% |

The [decoder-only test](../examples/brotli/examples/decode.rs) checks
every byte before and after the timer. It warms up once, reuses a buffer,
checks the status and length of every decode and passes the output to
`black_box`. It measures 256 decodes with the macOS thread CPU clock.
The [two batches](decode.csv) each contained 41 alternating pairs
after discarding two warm-up pairs. Both show a runtime cost for this
input despite the faster builds.

| Batch | Stock CPU ms | Stogir CPU ms | Extra time | Stogir wins |
| --- | ---: | ---: | ---: | ---: |
| 1 | 24.89 | 25.88 | 3.9% | 10/41 |
| 2 | 26.57 | 28.62 | 7.7% | 10/41 |

The initial decoder profile led to three changes. AArch64 can combine
unsigned bounds tests, and variable-length copies can use a sibling
branch when the caller's frame can be released. Neither change by
itself showed a clear decoder speedup. The importer had also expanded
negative 32-bit addends to large positive 64-bit constants. Preserving
the sign until truncation lets the backend use an immediate subtraction.
In the decoder's main command loop this cut the number of `movk`
instructions from 37 to 10. The loop still has more instructions than
the LLVM version.

## Object coverage

The five acceptance projects produced 52 target objects at the default
release level and another 52 at level 2. Every one used Stogir. This
included the two-crate library and caller, the unwind tests, Brotli,
the JSON application and the regex parser. In the default dev profile,
LLVM emitted all 214 objects because they required DWARF debug
information. The comparisons use the existing
Rust standard library, build scripts and host tools.

In the [broader survey](survey.csv), Stogir emitted 57 of 106 target
objects and all the objects in 15 of 27 target crates. LLVM emitted the
other 49. The last column records the first reason for each fallback.
Atomic updates were the most frequent first blocker. Thirteen objects
encountered `atomicrmw` and two hit `cmpxchg`. Other reasons included
thread-local storage, intrinsics, inline assembly, vector operations and
pattern fills. The survey checks compile-time coverage only. The
acceptance projects exercise their libraries at runtime.

To reproduce that audit after fetching the locked dependencies, use a
fresh target directory and retain the final bitcode and objects. Run
from the worktree root.

```sh
dir="$(mktemp -d "$PWD/out/survey.XXXXXXXX")"
CARGO_TARGET_DIR="$dir" SG_LOG="$dir/units.tsv" RUSTFLAGS=-Csave-temps \
    ./rustc/cargo-stogir build --release --locked --offline -j 2 \
    --manifest-path rustc/bench/survey/Cargo.toml
python3 rustc/tools/audit.py "$dir/aarch64-apple-darwin/release/build" "$dir/units.tsv"
```
