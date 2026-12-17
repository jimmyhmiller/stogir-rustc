# Rust builds at scale on Apple silicon

Stogir cut the median clean build of the **639-package Turbopack CLI by 54%** in both debug and release. The savings were smaller on the 20-package Tokio project. On the Stogir side, the backend compiled every Cargo-built Rust object, including host tools and size-optimized packages. The generated binaries were larger and ran more slowly on both workloads.

## Turbopack CLI

The table gives medians of four paired builds per profile. The baseline is the pinned stock rustc. We kept the workspace's debug profile. Both release builds kept the workspace's one codegen unit per target crate and its package size overrides. We disabled LTO on both sides. The compiler order alternated. Across the four individual pairs, clean build savings ranged from 48% to 60% in debug and 52% to 59% in release.

| Cargo build | Stock elapsed | Stogir elapsed | Change | Stock CPU | Stogir CPU | Stogir wins |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Clean debug | 191.95 s | 87.83 s | −54.2% | 1,616.85 s | 608.14 s | 4/4 |
| Clean release | 172.40 s | 78.70 s | −54.4% | 1,196.94 s | 551.18 s | 4/4 |
| CLI edit, debug | 3.25 s | 5.05 s | +55.1% | 4.49 s | 9.91 s | 0/4 |
| CLI edit, release | 3.01 s | 2.62 s | −12.9% | 3.15 s | 2.79 s | 4/4 |
| Library edit, debug | 17.10 s | 19.20 s | +12.3% | 34.97 s | 43.60 s | 1/4 |
| Library edit, release | 83.03 s | 26.77 s | −67.8% | 263.03 s | 99.80 s | 4/4 |

The CLI edit recompiled one package. Changing an exported value in `turbopack-core` rebuilt 19. A wider release rebuild is where the difference matters most during development. In these tests the library edit saved 56.25 seconds in release and cost 2.10 seconds in debug.

### Running the generated CLI

These numbers time the resulting executable bundling 512 TypeScript modules, five runs per clean build. Every output was executed and verified separately. A positive elapsed change means the generated program was slower. Size is the linked file in MiB.

| Program | Stock elapsed | Stogir elapsed | Change | Stock CPU | Stogir CPU | Stock size | Stogir size |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Debug | 799 ms | 1,055 ms | +32.1% | 2,159 ms | 2,532 ms | 274.35 | 460.39 |
| Release, LTO off | 149 ms | 247 ms | +65.8% | 354 ms | 592 ms | 79.69 | 133.50 |

The Stogir release build saved 93.70 seconds on a clean compile. Each fresh bundling run cost about 98 ms extra. For this workload, about 955 runs on the same clean binary would use up the elapsed build-time saving. After a CLI-only release edit the break-even point is about four runs. These estimates apply only to this input and the fresh-process workload.

### What the original release profile changes

The workspace explicitly enables LLVM ThinLTO. These are four additional stock runs with that configuration. The paired release comparison above disables it. This matters most for a CLI edit, where stock rustc drops from 63.72 to 3.01 seconds simply by switching off LTO.

| Release configuration | Clean | CLI edit | Library edit | Bundle |
| --- | ---: | ---: | ---: | ---: |
| Stock, original ThinLTO | 195.68 s | 63.72 s | 118.51 s | 129 ms |
| Stock, LTO off | 172.40 s | 3.01 s | 83.03 s | 149 ms |
| Stogir, LTO off | 78.70 s | 2.62 s | 26.77 s | 247 ms |

With the original release profile, stock used 1,264.16 CPU-seconds for the clean build, 370.99 for the CLI edit and 565.95 for the library edit. Its 80.17 MiB executable used 305 ms of CPU for the bundle. Moving from this configuration to Stogir saved 60% of clean build time overall and nearly doubled elapsed program time. Part of each change comes from switching off ThinLTO. The stock reference ran in a separate block on the same shared Mac, so use the paired comparison to assess the backend itself.

### Does the slowdown persist on more work?

The [input size control](scale-bundles.csv) uses one clean binary per backend and profile from the first instrumented pair. Both run without tracing at program runtime. The LLVM binary used the plugin's forced LLVM route. The [control script](bundle_controls.py) alternates order over six pairs after warmup and verifies all generated bundles in Node. Figures are seconds. Both release binaries have LTO off.

| Modules | Profile | LLVM elapsed | Stogir elapsed | Change | LLVM CPU | Stogir CPU |
| ---: | --- | ---: | ---: | ---: | ---: | ---: |
| 512 | Debug | 0.783 | 1.000 | +27.7% | 2.060 | 2.381 |
| 512 | Release | 0.122 | 0.215 | +76.1% | 0.299 | 0.534 |
| 8,192 | Debug | 11.174 | 15.251 | +36.5% | 32.901 | 38.571 |
| 8,192 | Release | 2.066 | 3.440 | +66.5% | 5.135 | 8.715 |

The large input produced the expected digest `3914944388`. It cost an extra 4.08 seconds in debug and 1.37 seconds in release with Stogir. The gap grows in absolute time with the amount of work, which rules out startup cost as the sole explanation.

## Tokio with all features

The medians below use ten pairs per configuration. Release uses the package's usual Cargo profile. The extra release comparison disables LTO on both sides. The debug build saved 0.18 s and the usual release build saved 0.85 s. Stogir's release build used about half as much CPU as stock. Several compiler workers run concurrently, so the 6.99 CPU-seconds saved on release translated to 0.85 seconds on the clock.

| Cargo build | Stock elapsed | Stogir elapsed | Time saved | Stock CPU | Stogir CPU | Stogir wins |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Clean debug | 4.811 s | 4.629 s | 3.8% | 10.028 s | 7.828 s | 10/10 |
| Clean release | 5.278 s | 4.429 s | 16.1% | 14.469 s | 7.476 s | 9/10 |
| Clean release, LTO off | 5.096 s | 4.396 s | 13.7% | 12.682 s | 7.472 s | 10/10 |
| Binary edit, debug | 276 ms | 269 ms | 2.5% | 489 ms | 434 ms | 6/10 |
| Binary edit, release | 370 ms | 233 ms | 37.1% | 956 ms | 341 ms | 10/10 |
| Binary edit, release, LTO off | 343 ms | 235 ms | 31.5% | 835 ms | 344 ms | 10/10 |

Each generated program was timed seven times per clean build. The table measures the 64 MiB transfer including process startup. The last two columns give the linked file size in MiB.

| Program | Stock elapsed | Stogir elapsed | Change | Stock CPU | Stogir CPU | Stock size | Stogir size |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Debug | 137.06 ms | 150.21 ms | +9.6% | 262.61 ms | 289.66 ms | 3.11 | 3.53 |
| Release | 14.80 ms | 22.45 ms | +51.7% | 20.47 ms | 37.52 ms | 0.87 | 1.25 |
| Release, LTO off | 16.68 ms | 22.46 ms | +34.7% | 24.72 ms | 37.29 ms | 0.90 | 1.25 |

On the same LTO setting, the Stogir-built release program needed 5.78 ms more elapsed time and 12.57 ms more CPU. There is a code quality gap even after accounting for the effect of stock rustc's implicit ThinLTO.

## Where the build time goes

The [phase measurements](scale-phases.csv) use separate builds. The [rustc wrapper](tools/src/trace.coil) measures each compiler and its children with `wait4`. The [phase reader](scale_phases.py) sums CPU on individual worker threads for monomorphization, IR lowering, optimization and object writing. Link CPU includes archiving and child linkers. The LLVM control runs through the same instrumented plugin with `SG_FORCE_LLVM=1`. The Stogir arm uses `SG_ONLY=1` and includes import, Stogir optimization, instruction selection and object writing. Both include host and target code.

The main speed comparisons use ordinary stock rustc and no phase instrumentation. Use the traces to understand which work changed. CPU and elapsed measurements have different units of work, and independently calculated medians need not add up.

### Turbopack

Two instrumented pairs per profile covered 301 host and 523 target compiler invocations in each clean build. Cargo can run more than one compiler invocation per package. Both release traces used the paired LTO-off configuration.

| Clean build CPU-seconds | Debug LLVM | Debug Stogir | Release LLVM | Release Stogir |
| --- | ---: | ---: | ---: | ---: |
| Collect and instantiate generic code | 68.14 | 51.71 | 48.72 | 38.62 |
| Lower to LLVM IR | 84.70 | 81.95 | 31.06 | 30.36 |
| Optimize and emit objects | 1,082.37 | 37.65 | 713.41 | 56.14 |
| Link and archive | 25.06 | 32.32 | 26.77 | 27.01 |
| Remaining rustc work | 358.35 | 397.55 | 344.80 | 380.60 |
| Other work including Cargo and build scripts | 34.32 | 40.82 | 39.65 | 39.53 |

The optimization and object row fell by a factor of 28.8 in debug and 12.7 in release. In debug, LLVM optimization accounted for 647.77 CPU-seconds and writing objects for 434.59. In release those figures were 443.14 and 270.27. Stogir's row includes all its own optimization. The traces show zero LLVM optimization or emission events on the Stogir side. The remaining rustc category is a residual including frontend work, metadata and coordination. Work outside the instrumented compiler processes includes native compilation and Cargo's other children.

The unusual debug profile explains why even the debug build benefits. Turbopack asks for optimization on dependencies and build tools. The host portion of the backend row alone went from 320.02 to 9.67 CPU-seconds in debug, compared with 25.00 to 4.09 in release. The target portion went from 762.35 to 27.98 in debug and 688.41 to 52.05 in release.

### What happens after an edit

| Edit | Rust objects emitted per side | LLVM backend CPU | Stogir backend CPU | Final link elapsed, LLVM | Final link elapsed, Stogir |
| --- | ---: | ---: | ---: | ---: | ---: |
| CLI, debug | 4 | 24 ms | 6 ms | 2.17 s | 4.33 s |
| Library, debug | 4 | 33 ms | 7 ms | 2.18 s | 4.33 s |
| CLI, release | 2 | 1.03 s | 0.08 s | 1.07 s | 1.78 s |
| Library, release | 21 | 176.48 s | 12.99 s | 1.08 s | 1.71 s |

Debug incremental reuse left only four objects to generate even when Cargo rebuilt 19 packages. The backend saved milliseconds. The final link added more than two seconds in both edits. A release library change forced much more code generation, and the backend savings outweighed the extra link time.

### Linked file size

Sizes in MiB come from the traced clean binaries. `__LINKEDIT` contains linker data including the symbol and string tables. Its string table is shown as a subset. Other sections are omitted.

| Mach-O component | Debug LLVM | Debug Stogir | Release LLVM | Release Stogir |
| --- | ---: | ---: | ---: | ---: |
| Machine code, `__text` | 66.03 | 114.20 | 30.34 | 50.01 |
| Frame records, `__eh_frame` | 18.32 | 49.06 | 5.08 | 10.58 |
| Compact unwind, `__unwind_info` | 3.08 | 3.16 | 0.92 | 1.67 |
| Linker data, `__LINKEDIT` | 175.14 | 275.75 | 34.67 | 60.69 |
| Of which, strings | 106.70 | 178.37 | 23.07 | 43.50 |
| Symbol count | 1,302,457 | 2,669,335 | 149,295 | 254,598 |

About 101 MiB of the 186 MiB extra debug file size is linker data. Machine code accounts for about 48 MiB more, and frame records about 31 MiB more. The size breakdown gives us specific places to investigate. It cannot assign individual portions of the measured link delay to each section.

### Tokio

Medians from three traced pairs per configuration follow. The last three rows measure elapsed time. Everything above them measures CPU-seconds.

| Work in seconds | Debug LLVM | Debug Stogir | Release LLVM | Release Stogir |
| --- | ---: | ---: | ---: | ---: |
| Optimization and object generation, host | 1.35 | 0.29 | 0.80 | 0.11 |
| Optimization and object generation, target | 1.64 | 0.41 | 7.28 | 0.53 |
| Total backend CPU | 2.99 | 0.70 | 8.08 | 0.63 |
| All host rustc processes | 4.59 | 3.50 | 3.82 | 3.15 |
| All target rustc processes | 6.90 | 5.82 | 12.80 | 5.73 |
| Time before the Tokio crate starts | 2.94 | 2.72 | 2.61 | 2.58 |
| Time compiling the Tokio crate | 2.72 | 2.89 | 3.52 | 2.85 |
| Time compiling and linking the app | 0.36 | 0.37 | 0.39 | 0.23 |

The backend rows are part of the process totals. For example, LLVM spent 5.25 CPU-seconds optimizing the standard release build and 2.86 emitting objects. With LTO explicitly disabled, total release backend CPU was 6.07 s for LLVM and 0.65 s for Stogir.

In debug, the backend saved 2.30 CPU-seconds while compiling Tokio itself took about the same elapsed time. The work overlaps other compiler threads. In release, faster code generation reduced time in the Tokio crate by 0.67 seconds and in the application by 0.15 seconds. The remaining wait for prerequisites helps explain the much smaller wall-time gain compared with the backend CPU gain.

### Which code accounts for Tokio's runtime gap?

The [Tokio control runs](scale-tokio-controls.csv) switch compilers for the application, its dependencies, or both. They also test one codegen unit per crate and raising Stogir's ordinary inline limit from 40 to 160. These are separate runtime diagnostics. Host tools use stock rustc throughout this test so the switch isolates the target crate code. The main build and program comparisons above include all host code in the strict Stogir builds.

Each cell is in milliseconds. A single set of binaries ran in a shuffled order for 21 measured rounds after warmup.

| Target crates using Stogir | Debug elapsed | Debug CPU | Release elapsed | Release CPU |
| --- | ---: | ---: | ---: | ---: |
| None | 136.66 | 261.80 | 14.69 | 19.94 |
| Only the application | 139.38 | 267.25 | 17.01 | 24.00 |
| Only dependencies | 149.23 | 287.36 | 20.43 | 31.08 |
| All | 150.50 | 289.40 | 23.39 | 36.37 |
| None, one unit per crate | 138.49 | 265.63 | 14.98 | 20.02 |
| All, one unit per crate | 151.09 | 290.84 | 20.96 | 32.20 |
| All, larger inline limit | 150.79 | 290.16 | 21.11 | 31.92 |
| All, one unit and larger limit | 151.85 | 291.91 | 19.43 | 28.87 |

Compiling just the dependencies with Stogir raised release CPU time from 19.94 to 31.08 ms. Compiling just the application with Stogir raised it to 24.00 ms. Dependencies account for more of the gap. The effects interact, so the changes need not add up. One unit per crate and the larger limit together reduced Stogir's release elapsed time by 17%. Debug uses the direct backend and changed little.

[Disassembly](scale-tokio-calls.csv) shows one specific difference. In release, stock generated no direct calls to Rust's byte-sized compare-and-exchange helpers. Stogir generated 63 calls to the weak variant and 71 to the strong one. With the higher limit those counts fell to 26 and 38. Both compilers had three weak and four strong calls in debug. The instructions themselves are native. Keeping the helper out of line leaves calls and runtime selection of memory orderings in the binary. These are static call sites, so their counts alone cannot measure the time spent there.

## A missed vector operation in the Rust adapter

Separate macOS `sample` runs on the 8,192-module fixture showed `hashbrown` calling the Arm NEON helper `vceq_u8` to compare eight hash table tags in both Stogir builds. One copy of that helper in the release executable contained 64 instructions, including 16 byte loads, eight scalar comparisons and eight byte stores. The Rust importer of the time represented each lane of a fixed vector as a separate scalar.

An isolated test sent the same operation through two paths to Stogir. One read unoptimized LLVM IR with vector loads, equality, sign extension and a store. The other asked for the existing packed `VCEQ8` operation in Stogir's CIR. The table counts instructions in the entire function, including the return.

| Stogir level | Imported from IR | Direct packed CIR |
| --- | ---: | ---: |
| 0 and 1 | 66 | 5 |
| 2 and 3 | 64 | 22 |

The packed version used one vector comparison at every level. The [optimizing adapter](../../adapter/machine.coil) uses stack slots to move the low eight bytes of a 128-bit vector, which adds instructions at levels 2 and 3. Each version passed 65,536 input checks at each level, covering all 256 equality masks and checking the bytes on either side of the output. This isolates a missed lowering. Its contribution to total bundling time is still unknown. Since then the importer keeps vectors whole ([vectors.translate](../../adapter/rustc/vectors.translate)), and [simd.py](../test/simd.py) tries every such operation.

## Inlining experiment on both graphs

The [extra clean builds and edits](scale-inline-builds.csv) and [program runs](scale-inline-runs.csv) compare two strict Stogir configurations with the same host and target settings. We changed only `DECLARATIVE_SMALL` from 40 to 160. The size modes still cap ordinary inlining at 12 for `s` and 0 for `z`. The default compiler settings remain unchanged. This comparison used four Tokio pairs and two Turbopack pairs, independently of the stock comparisons above.

| Workload | Profile | Clean elapsed, 40 → 160 | Clean CPU, 40 → 160 | Program elapsed, 40 → 160 | Program CPU, 40 → 160 |
| --- | --- | ---: | ---: | ---: | ---: |
| Tokio | Debug | 4.89 → 5.05 s | 8.22 → 8.35 s | 150.16 → 150.53 ms | 289.65 → 289.78 ms |
| Tokio | Release | 4.54 → 4.51 s | 7.63 → 7.75 s | 22.86 → 20.11 ms | 36.18 → 31.10 ms |
| Turbopack | Debug | 90.80 → 84.13 s | 615.67 → 600.43 s | 1,052 → 1,060 ms | 2,525 → 2,529 ms |
| Turbopack | Release, LTO off | 71.37 → 76.61 s | 519.48 → 546.71 s | 203 → 186 ms | 494 → 465 ms |

The larger limit improved Tokio release elapsed time in all four pairs, by 12% at the medians. Both Turbopack release pairs improved on elapsed bundling time, by 8% at the medians. Build CPU rose by 5.2% on Turbopack release, and the binary grew from 133.50 to 139.21 MiB. Clean elapsed time split one win each, so the build CPU and size costs are clearer than the elapsed cost.

Both debug programs have the same file size with either limit and changed less than 1% in runtime. Their target crates use the direct backend. Turbopack does have optimized host tools in debug. The timing variation between debug builds is a useful warning about small samples on a shared machine. The results favor investigating which helpers to inline before increasing the budget for every function.

## What was built

* **Tokio** uses 1.52.1 with the `full` feature set. The [application](../examples/tokio/src/main.rs) transfers 262,144 frames of 256 bytes over 32 bounded in-memory streams with two worker threads. It verifies the sequence, payload and complement of every frame and checks the final sum. This measures task scheduling, coordination, copying and validation together. It does not measure a network or disk.
* **Turbopack** is the real `turbopack-cli` binary from [this Next.js revision](https://github.com/vercel/next.js/commit/2b87c1306e8b275e20b2325361c85e266a23c5a4). The workspace pins the nightly used by the backend. Only this Cargo target and its dependency graph are built. The benchmark generates a balanced tree of 512 TypeScript modules with data records in the leaves, bundles it for Node using four workers and checks the output of every fresh bundle in Node. The expected digest, computed independently in Python, is `3336558468`. This exercises bundling in a fresh process. A full Next.js app, a persistent dev server and hot reload would be different tests.

The graphs contain 20 and 639 distinct packages respectively, including build dependencies and procedural macros. The counts come from `cargo tree -e normal,build` for the target. The Stogir runs use `SG_HOST=1 SG_ONLY=1`. This includes the Rust code for build scripts, procedural macros and their dependencies. A request for LLVM optimization or object fallback fails the run. The prebuilt libraries, native C and assembly tools and the final linker stay the same.

## How to read the measurements

The machine was an Apple M2 Max with 12 cores and 64 GiB of memory running macOS 27.2.1. The Stogir backend was built at `a350bc2`. Both sides used rustc 1.100.0-nightly (`f7d782a3b`), the macOS 26.5 SDK, the Apple silicon target, ten Cargo jobs and the workspace's own Rust flags. Each clean build got an empty target directory. The sources and dependencies were cached locally. The timer excludes downloads, checkout, fixture generation and backend installation. An edit reused that build's directory and the profile's usual incremental settings.

The first edit prints a marker from the application. For Turbopack the marker includes the existing `PROJECT_FILESYSTEM_NAME_STR` from `turbopack-core`. The second edit changes this exported string in the library. Each rebuilt binary must print the expected marker and pass the original workload. Both edits are confined to temporary copies.

Build elapsed time runs from launching Cargo through its exit, including linking. Build CPU is user plus system time for Cargo and its child processes. Work on multiple cores counts separately. Program timings include process startup. They exclude running Node to verify a bundle. Each clean binary gets one warmup. Each reported program time is the median of the per-build medians.

Compiler order alternates between pairs. Each percentage uses the ratio of the two medians. Other jobs on the Mac were left running. Treat small differences cautiously. The raw samples include the one-minute load average at the start of each clean build.

### Profiles and backend coverage

Tokio uses Cargo's standard dev and release profiles with unwinding enabled. Stock rustc can run implicit ThinLTO across codegen units of a crate in release. Stogir disables that pass. A separate `release-off` control passes `CARGO_PROFILE_RELEASE_LTO=off` on both sides to measure the effect.

Turbopack's [dev profile](https://github.com/vercel/next.js/blob/2b87c1306e8b275e20b2325361c85e266a23c5a4/Cargo.toml#L34-L66) uses line tables, optimization level 1 for external dependencies, level 0 for most workspace crates and a level 3 build override. The [Cargo configuration](https://github.com/vercel/next.js/blob/2b87c1306e8b275e20b2325361c85e266a23c5a4/.cargo/config.toml#L32-L52) enables generic sharing, up to eight frontend threads and identical code folding in `rust-lld`. Release explicitly requests ThinLTO and one codegen unit per crate. For the paired release runs, we disabled LTO on **both** compilers and kept the package size settings and codegen units. The stock ThinLTO measurements show the cost of the original workspace release configuration. Stogir has no cross-crate LTO pass.

The Rust compiler still builds in-memory LLVM IR. The Stogir importer consumes the original module before LLVM optimization. Levels 0 and 1 use Stogir's direct backend. Levels 2, 3, `s` and `z` use Stogir's optimizing graph pipeline. Size modes limit ordinary inlining. Single-use and explicit inline requests are still eligible.

The [coverage audits](scale-coverage.csv) reconcile the emitter log with every saved host and target Rust object and corresponding bitcode file. A [bitcode reader](tools/src/replay.coil) counts original, unoptimized instructions and compares them to the module received by the importer. The synthetic allocator shims have no separate unoptimized file and are identified by their exported symbol. The phase trace must contain exactly one Stogir emission per object and zero LLVM optimization, LTO, decline or LLVM object output events. Object and instruction counts describe coverage. Timings come from separate builds without the audit flags.

| Workload | Profile | Host objects | Target objects | Stogir objects | Input IR instructions | LLVM fallbacks |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| Tokio | Debug | 39 | 118 | 157 | 558,468 | 0 |
| Tokio | Release | 37 | 43 | 80 | 494,468 | 0 |
| Tokio | Release, LTO off | 37 | 43 | 80 | 494,898 | 0 |
| Turbopack | Debug | 1,485 | 7,066 | 8,551 | 36,896,455 | 0 |
| Turbopack | Release, LTO off | 1,080 | 524 | 1,604 | 29,027,654 | 0 |
| Turbopack | Release, LTO off, `z` check | 1,080 | 524 | 1,604 | 29,027,675 | 0 |

### Size modes on the same packages

The original workspace requests `s`. The Turbopack timing comparisons keep that setting. A second coverage run, `release-off-z`, used Cargo package overrides to change only those `s` requests to `z`. Both modes compiled the same [54 size-optimized objects](scale-size.csv), covering 5,223,898 input instructions in 20 target objects and 197,244 in 34 host objects. The per-crate table groups the two versions of `browserslist-rs` by name. Both executables produced the expected bundle. The [regression suite](../test/rustc.py) checks both modes against stock rustc, including the [Arm64 tests](../test/arm64.rs) and optimized line tables.

The [file measurements](scale-layout.csv) include the size-optimized objects before linking and the entire linked CLI. Host objects build tools and macros. They do not get linked into the CLI.

| Size in MiB | `s` | `z` |
| --- | ---: | ---: |
| 54 object files, host and target | 57.04 | 65.14 |
| Machine code in the 20 target objects | 18.02 | 17.42 |
| Whole linked CLI | 133.50 | 141.37 |
| Machine code in the CLI | 50.01 | 50.34 |
| Linker data in the CLI | 60.69 | 67.17 |
| Of which, strings | 43.50 | 48.48 |

The smaller inline budget saved 3.3% of the machine code in the target objects. The final executable grew 5.9%. It had 26,334 more symbols, and linker data accounted for 6.48 MiB of the 7.87 MiB increase. The code the linker keeps depends on reachability and folding across the entire program. Lowering the inline limit alone is a poor predictor of final executable size here.

## Reproduction

Start from the repository root. Follow the [compiler setup](../README.md) and build the plugin once. Use Python 3.11 or later, Node.js, LLVM 23 tools and a local Next.js Git repository containing revision `2b87c1306e8b275e20b2325361c85e266a23c5a4`. The runner creates private disposable copies. No edits to the workspaces being compared are required. The output directories for the runner must be new.

```sh
export NEXT=/path/to/next.js
export REV=2b87c1306e8b275e20b2325361c85e266a23c5a4
export CHANNEL=nightly-2026-08-20
export TARGET=aarch64-apple-darwin
export PATH="${LLVM_PREFIX:-$PWD/out/llvm/$(<rustc/nightly)}/bin:$PATH"
cargo +"$CHANNEL" fetch --locked --target "$TARGET" --manifest-path rustc/examples/tokio/Cargo.toml
git clone --local --no-checkout "$NEXT" out/scale-source
git -C out/scale-source sparse-checkout set --cone .cargo crates turbopack scripts/send-trace-to-jaeger
git -C out/scale-source checkout --detach "$REV"
(cd out/scale-source && cargo +"$CHANNEL" fetch --locked --target "$TARGET")

python3 -B rustc/bench/scale.py tokio --profiles debug release release-off --audit --out out/tokio-audit
python3 -B rustc/bench/scale.py tokio --profiles debug release release-off --pairs 10 --runs 7 --out out/tokio-pairs
python3 -B rustc/bench/scale.py turbopack --next out/scale-source --audit \
    --profiles release-off release-off-z debug --out out/turbo-audit
python3 -B rustc/bench/scale.py turbopack --next out/scale-source \
    --profiles debug release-off --pairs 4 --runs 5 --out out/turbo-pairs
python3 -B rustc/bench/scale.py turbopack --next out/scale-source \
    --profiles release --pairs 4 --runs 5 --out out/thin-pairs

python3 -B rustc/bench/scale.py tokio --profiles debug release release-off --phases --pairs 3 --out out/tokio-phases
python3 -B rustc/bench/scale.py turbopack --next out/scale-source --phases \
    --profiles debug release-off --pairs 2 --keep-binaries --out out/turbo-phases
python3 -B rustc/bench/tokio_controls.py --out out/tokio-controls
python3 -B rustc/bench/bundle_controls.py out/turbo-phases --out out/scale-bundles.csv
python3 -B rustc/bench/scale.py tokio --profiles debug release \
    --inline-control 160 --pairs 4 --runs 7 --out out/tokio-inline
python3 -B rustc/bench/scale.py turbopack --next out/scale-source --profiles debug release-off \
    --inline-control 160 --pairs 2 --runs 5 --out out/turbo-inline

python3 -B rustc/bench/scale_report.py out/tokio-audit out/tokio-pairs \
    out/turbo-audit out/turbo-pairs out/thin-pairs \
    out/tokio-phases out/turbo-phases out/tokio-inline out/turbo-inline --out out/scale-results
```

Run the measurements sequentially. All builds after fetching use `--locked --offline`. The [runner](scale.py) stores logs and JSON Lines and removes each temporary target directory after checking the resulting program. The [reporter](scale_report.py) checks for missing pairs, inconsistent timing summaries and mismatched compiler settings. It exports [build samples](scale-builds.csv), [individual program runs](scale-runs.csv), [coverage](scale-coverage.csv), [size-optimized crates](scale-size.csv), [file size breakdowns](scale-layout.csv) and [phase data](scale-phases.csv). The [Tokio control script](tokio_controls.py) also retains its binaries for disassembly.

For the non-LTO Turbopack comparison in an existing checkout at this revision, set `CARGO_PROFILE_RELEASE_LTO=off` for the command only. Keep it on both sides for a fair comparison.

```sh
export ST="$PWD/rustc/cargo-stogir"
cd out/scale-source
CARGO_PROFILE_RELEASE_LTO=off cargo +"$CHANNEL" -Zhost-config -Ztarget-applies-to-host \
    --config target-applies-to-host=false build --locked --offline --release \
    -j10 --target "$TARGET" -p turbopack-cli --bin turbopack-cli
SG_HOST=1 SG_ONLY=1 CARGO_PROFILE_RELEASE_LTO=off "$ST" build --locked --offline --release \
    -j10 --target "$TARGET" -p turbopack-cli --bin turbopack-cli
```

These last commands illustrate how to select the compilers. The runner gives each side a fresh target directory, sets the same SDK, and verifies the binaries and edits.
