# Building and running Rust with Stogir

On this Apple M2 Max, **a clean Brotli build took 8% less elapsed time in
debug and 55% less in release** with two Cargo jobs. Running the generated
decoder on the same data used **13% less CPU in debug
and 37% more in release**. Rebuilding an edited decoder saved 61%
in release. The same edit in debug took about 380 ms with either compiler.

The stock column uses the unmodified nightly. Stogir uses that nightly
with the [backend](../README.md) in strict mode. Rustc still lowers Rust
to LLVM IR in memory, including Rust's ABI and exception edges. Stogir
receives that IR **before LLVM optimization**. On every target codegen unit
measured here, Stogir handled the rest, including machine code and object
generation. Prebuilt `std`, host tools and the system linker stay in use.

Jump to [program timings](#time-spent-running), [the cause of the
slowdown](#checking-the-cause-of-the-slowdown), [one unit per
crate](#one-codegen-unit-per-crate), [the build breakdown](#where-the-brotli-build-time-goes)
or [reproduction commands](#checks-and-reproduction).

## Time spent building

Times below are medians in milliseconds for a fresh Cargo target directory. Each elapsed
column measures from launching Cargo through completion. CPU adds up
user and system time across the process tree. A change is relative to
the stock median. The count shows how often the Stogir build finished
sooner within a matched pair.

| Program | Profile | Stock ms | Stogir ms | Elapsed change | Stogir lower | Stock CPU ms | Stogir CPU ms |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Brotli | Debug | 1,029.6 | 947.2 | −8.0% | 8/11 | 1,129.3 | 995.8 |
| Brotli | Release | 2,183.3 | 982.0 | −55.0% | 11/11 | 3,065.9 | 1,037.4 |
| Brotli | Release -O2 | 2,106.9 | 954.8 | −54.7% | 7/7 | 2,883.0 | 1,024.8 |
| Brotli, 12 jobs | Debug | 889.8 | 862.1 | −3.1% | 9/9 | 1,058.2 | 940.1 |
| Brotli, 12 jobs | Release | 2,001.5 | 901.0 | −55.0% | 9/9 | 2,913.3 | 975.1 |
| Two crates | Debug | 497.6 | 521.2 | +4.8% | 2/9 | 432.5 | 431.2 |
| Two crates | Release | 565.5 | 500.4 | −11.5% | 5/9 | 430.2 | 425.9 |
| Regex parser | Debug | 1,429.2 | 1,344.6 | −5.9% | 6/7 | 1,815.6 | 1,512.8 |
| Regex parser | Release | 3,119.5 | 1,396.6 | −55.2% | 7/7 | 4,978.8 | 1,550.0 |
| JSON + zlib | Debug | 2,508.2 | 2,309.1 | −7.9% | 7/7 | 3,995.1 | 3,540.3 |
| JSON + zlib | Release | 3,341.4 | 2,369.7 | −29.1% | 7/7 | 6,045.5 | 3,642.0 |
| Local Brotli | Debug | 1,120.1 | 1,033.1 | −7.8% | 7/7 | 1,305.3 | 1,108.8 |
| Local Brotli | Release | 2,154.8 | 979.2 | −54.6% | 7/7 | 3,067.9 | 1,053.5 |

The ordinary release profile uses `-O3`. The separate `-O2` comparison
changes only the release level. The 12-job rows use all logical cores
available to Cargo. All other rows use two jobs. The small project has
one library and one executable. It spends about 430 ms of CPU building
with either compiler in both profiles. The machine was busy during
these trials and the elapsed times on that project varied widely.

### Rebuilding after an edit

| Program | Profile | Stock ms | Stogir ms | Elapsed change | Stogir lower | Stock CPU ms | Stogir CPU ms |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Brotli | Debug | 182.5 | 181.8 | −0.4% | 5/11 | 210.0 | 215.2 |
| Brotli | Release | 175.7 | 162.7 | −7.4% | 8/11 | 212.4 | 198.5 |
| Brotli | Release -O2 | 170.3 | 167.3 | −1.8% | 5/7 | 215.7 | 199.9 |
| Brotli, 12 jobs | Debug | 138.4 | 148.0 | +6.9% | 3/9 | 238.4 | 241.9 |
| Brotli, 12 jobs | Release | 155.6 | 148.8 | −4.4% | 6/9 | 198.2 | 192.7 |
| Two crates | Debug | 242.0 | 258.0 | +6.6% | 4/9 | 207.0 | 214.2 |
| Two crates | Release | 248.3 | 244.7 | −1.4% | 3/9 | 199.6 | 202.7 |
| Regex parser | Debug | 174.3 | 180.8 | +3.7% | 2/7 | 243.6 | 244.4 |
| Regex parser | Release | 218.7 | 171.7 | −21.5% | 7/7 | 267.2 | 216.5 |
| JSON + zlib | Debug | 252.3 | 265.7 | +5.3% | 3/7 | 331.1 | 335.6 |
| JSON + zlib | Release | 431.6 | 231.0 | −46.5% | 6/7 | 681.1 | 277.5 |
| Local Brotli | Debug | 381.2 | 382.8 | +0.4% | 4/7 | 456.5 | 445.9 |
| Local Brotli | Release | 1,955.5 | 754.9 | −61.4% | 7/7 | 2,797.8 | 818.6 |

Every row except Local Brotli changes the caller to print an extra line.
Cargo can reuse the dependency objects. In the Local Brotli rows the
decoder is a private copy of the locked dependency. The edit changes
its status message. Both compilers had to produce the new message and
the original checksum. Those clean runs also print the status. As a
path dependency, the decoder uses incremental compilation in debug
and produces more codegen units.
Those measurements are kept separate from the unmodified package.

## Time spent running

The decoder is the Rust library `brotli-decompressor 5.0.0`. It expands a
3,918-byte stream into 2,048 records. [The isolated test](../examples/brotli/examples/decode.rs)
takes thread CPU time for 256 decompressions of the same stream into a
reused 620,544-byte buffer. Each iteration checks status and length.
It verifies every output byte before and after the timer. Startup,
buffer allocation by the caller, the full byte comparisons and the
application checksum are outside this measurement.

| Profile | Stock ms | Stogir ms | Time change | Stogir lower |
| --- | ---: | ---: | ---: | ---: |
| Debug | 210.113 | 182.611 | −13.1% | 100/102 |
| Release | 25.215 | 34.493 | +36.8% | 1/102 |
| Release -O2 | 27.016 | 37.609 | +39.2% | 1/41 |

These are the pooled medians of two independent builds of each
default profile, with 51 pairs per build. The two debug batches changed
by −13.2% and −12.8%, and the two release batches by +37.3% and +35.2%.
The `-O2` comparison has 41 pairs. Each batch alternates execution order
after two warm-up pairs.

### Whole programs

| Program | Profile | Stock CPU ms | Stogir CPU ms | CPU change | Stogir lower | Stock elapsed ms | Stogir elapsed ms |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Brotli | Debug | 100.327 | 81.427 | −18.8% | 11/11 | 106.32 | 83.14 |
| Brotli | Release | 9.170 | 13.245 | +44.4% | 0/11 | 10.73 | 14.83 |
| Brotli | Release -O2 | 9.259 | 13.045 | +40.9% | 0/7 | 10.89 | 14.84 |
| Brotli, 12 jobs | Debug | 95.090 | 78.103 | −17.9% | 9/9 | 96.60 | 79.93 |
| Brotli, 12 jobs | Release | 8.340 | 12.850 | +54.1% | 0/9 | 9.60 | 14.32 |
| Two crates | Debug | 3.634 | 3.154 | −13.2% | 7/9 | 8.19 | 5.96 |
| Two crates | Release | 2.893 | 3.527 | +21.9% | 2/9 | 6.54 | 8.27 |
| Regex parser | Debug | 82.462 | 71.404 | −13.4% | 6/7 | 84.41 | 73.04 |
| Regex parser | Release | 15.186 | 19.758 | +30.1% | 0/7 | 16.86 | 21.49 |
| JSON + zlib | Debug | 239.192 | 205.668 | −14.0% | 7/7 | 242.71 | 208.87 |
| JSON + zlib | Release | 26.747 | 42.778 | +59.9% | 0/7 | 28.83 | 44.09 |
| Local Brotli | Debug | 98.336 | 80.638 | −18.0% | 7/7 | 101.05 | 82.27 |
| Local Brotli | Release | 8.783 | 13.197 | +50.3% | 0/7 | 10.12 | 14.74 |

Whole-program CPU includes startup, allocation, all validation and
printing. Elapsed time also includes waiting to be scheduled. The
[Brotli app](../examples/brotli/src/main.rs) runs **16** decodes,
checking every byte and updating a rolling checksum on each pass.
It prints `2048 records, 620544 bytes, 31fffffffffffffb`. These times
measure different work from the 256-decode test above.

The [regex parser](../examples/regex/src/main.rs) parses 1,024 patterns,
extracts prefixes and rejects invalid input. The [JSON program](../examples/corpus/src/main.rs)
creates 5,000 records, serializes them and runs three zlib compression
levels with round-trip checks. The [two-crate program](../examples/cargo-demo/src/main.rs)
computes two results on six inputs. Its runtime mostly measures launch
and exit, so small differences there tell us little about generated code.

### Size and coverage

| Program | Profile | Stock KiB | Stogir KiB | Size change | Native objects |
| --- | ---: | ---: | ---: | ---: | ---: |
| Brotli | Debug | 869.1 | 882.5 | +1.5% | 25 |
| Brotli | Release | 609.8 | 648.8 | +6.4% | 7 |
| Brotli | Release -O2 | 609.9 | 648.7 | +6.4% | 7 |
| Two crates | Debug | 466.4 | 467.4 | +0.2% | 10 |
| Two crates | Release | 425.2 | 425.2 | +0.0% | 3 |
| Regex parser | Debug | 2,138.5 | 2,358.9 | +10.3% | 47 |
| Regex parser | Release | 1,347.7 | 1,391.8 | +3.3% | 18 |
| JSON + zlib | Debug | 1,374.2 | 1,530.9 | +11.4% | 81 |
| JSON + zlib | Release | 579.4 | 710.7 | +22.6% | 21 |
| Local Brotli | Debug | 897.2 | 931.0 | +3.8% | 79 |
| Local Brotli | Release | 610.4 | 649.5 | +6.4% | 7 |

Sizes are medians of the linked executable alone. A separate audit
compares all fresh target objects to the emitter log. All objects used
Stogir, including the synthetic allocator when present. The isolated
decoder example produced 26 in debug and seven in each release profile.

## What changed in the compiler

1. The [old comparison](RESULTS.md) timed the final object writer after
   LLVM had already optimized the IR. The 1,023 ms versus 53 ms result
   covered just that part of a release build. The new [handoff](../night/pipeline.rs)
   runs before LLVM's per-unit passes and disables implicit ThinLTO on
   the native path. Strict mode aborts if any unit needs LLVM optimization
   or emission.
2. The Rust bridge used to send release functions to Stogir one at a
   time. The C compiler's performance branch (`stogir-c` using backend
   commit `6856ef3`) collects functions in a module and compiles
   the reachable ones after inlining. The [Rust bridge](../importer/bridge.coil)
   now does the same for each codegen unit at levels 2 and 3. It honors
   inlining hints, retains functions whose addresses are taken, and
   preserves Rust cleanup edges. On the Brotli app, Stogir emitted 142
   of 331 imported function bodies in release. The debug path emitted
   all 523.
3. The [importer](../importer/) now handles fixed-size copies and
   recognizes a complete, read-only copy of an immutable table into a
   private stack slot. The original code for `ReadCommandInternal`
   copied all 704 entries of `prefix::kCmdLut`, 5,632 bytes, before
   reading one 8-byte command. A sample of the early release binary
   found 9,807 of 20,381 samples at the corresponding memory-copy
   call. The importer can use the original storage if it proves the
   initialization reaches every read, the size and alignment match,
   and the address cannot escape or be written through.
4. A Rust `invoke` can transfer control to a cleanup during a panic.
   The importer proves when a local call cannot unwind. It can also
   expand a small helper with no live handlers of its own and route
   its potentially unwinding calls to the caller's cleanup. This
   lets the optimizer see ordinary iterator and rotation operations
   inside the application loop without disabling panic unwinding.

Debug uses Stogir's direct compiler with [DWARF](../importer/debug.pass) for source
lines, scopes and variable locations. Release uses the [optimizing plan](https://github.com/jimmyhmiller/coil-stogir-declarative/blob/main/backend/plans.pipeline),
including stack promotion, simplification, memory forwarding, range facts,
loop transforms, instruction selection and register allocation. It can
inline within a unit. The C performance branch and this Rust branch have
different optimization passes, and they run different workloads.

### Checking the cause of the slowdown

I rebuilt the importer three ways, changing just one decision at a time in
temporary copies. This table shows median program CPU in ms across
15 rounds with all five binaries. The isolated decoder performs 256
decodes. The app performs 16 decodes with byte checks and a checksum.

| Profile | Program | Stock | Stogir | Keep table copy | No module inlining | No invoke optimization |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| Debug | Decoder | 206.82 | 186.62 | 188.42 | 187.47 | 189.95 |
| Debug | App | 96.39 | 79.15 | 78.80 | 78.92 | 81.00 |
| Release | Decoder | 23.81 | 32.94 | 89.93 | 41.30 | 40.21 |
| Release | App | 8.89 | 13.20 | 16.99 | 29.03 | 24.14 |

* **Keep table copy** bypasses `constantStorage`. The release binary
  once again passes `0x1600` (5,632 bytes) to the copy routine. The
  89.93 ms result is 3.78× the 23.81 ms stock time. Eliminating the
  copy cuts 57 ms in this comparison.
* **No module inlining** sets every function's `never` flag and clears
  `always` when passing it to `sg_finish_function`. The Rust-specific
  handling of calls with cleanup edges stays on.
* **No invoke optimization** keeps the ordinary module inliner and
  disables both the no-unwind proof used to simplify `invoke` and
  `expandInvoke`. The largest effect is in the app's verification loop.

The standard backend enables all three optimizations in release. The
decoder and app each had identical disassembly across all four Stogir
configurations in debug. The small differences in debug timings give
an idea of measurement noise. The effects can interact, so adding them
would overstate the improvement. The [control samples](native-controls.csv)
label the three variants `skip-copy`, `skip-calls` and `skip-invoke`
after the optimization disabled in each case.

### What remains in the generated code

In a separate sampling run with longer loops, roughly 80% of release
app samples in **both** binaries fell in the caller. The inner loop over
payload bytes executes 23 AArch64 instructions in Stogir and 12 in
stock on a successful iteration. Both now use a rotate instruction.
Stogir still tests the iterator pointer twice and reloads and stores
the checksum on every byte. Stock keeps the checksum in a register.
Both debug binaries spend much of the same work in separate iterator
helpers. That explains why the full program is a poor proxy for the
decoder alone.

The isolated decoder shows a second issue. Stogir's module inliner can
see only one codegen unit. To test this, I built the decoder and app
together with either the normal partition or one unit per crate, then
rotated execution order across all four builds for 15 rounds. Each
entry is median program CPU in ms. [Samples](native-units.csv)

| Profile | Program | Stock default | Stogir default | Stock, one unit | Stogir, one unit |
| --- | --- | ---: | ---: | ---: | ---: |
| Debug | Decoder | 201.30 | 186.70 | 206.48 | 193.20 |
| Debug | App | 94.98 | 78.31 | 94.46 | 79.27 |
| Release | Decoder | 22.67 | 31.91 | 23.27 | 26.84 |
| Release | App | 8.66 | 12.86 | 8.61 | 12.53 |

In this experiment, giving Stogir one unit per crate reduced release
decoder CPU by 16% and increased debug decoder CPU by 3.5%. The
default Stogir release build had
32 direct call sites to `core::slice::copy_from_slice_impl::<u8>`
for the Brotli crate. With a single unit, all 32 disappeared. This
is a count of call sites in disassembly, excluding the separate
length-mismatch error path. There are still calls to
`BrotliFillBitWindow` in both Stogir release binaries. Stock had
none. The counts identify optimization opportunities. They do not
establish how much time each call costs.

### One codegen unit per crate

These additional comparisons set `CARGO_PROFILE_DEV_CODEGEN_UNITS=1`
and `CARGO_PROFILE_RELEASE_CODEGEN_UNITS=1` on **both** compilers.
Cargo still has two jobs. This setting changes opportunities for
inlining and parallel work. The launcher keeps Cargo's defaults.

| Program | Profile | Stock build ms | Stogir build ms | Elapsed change | Stogir lower | Stock run CPU ms | Stogir run CPU ms | CPU change | Stogir lower |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Brotli | Debug | 1,192.1 | 993.0 | −16.7% | 8/9 | 100.15 | 83.53 | −16.6% | 9/9 |
| Brotli | Release | 3,051.0 | 1,168.7 | −61.7% | 9/9 | 9.68 | 13.60 | +40.5% | 0/9 |
| Regex parser | Debug | 2,232.2 | 1,754.4 | −21.4% | 7/7 | 87.75 | 80.53 | −8.2% | 7/7 |
| Regex parser | Release | 4,609.9 | 1,950.1 | −57.7% | 7/7 | 16.26 | 21.51 | +32.3% | 1/7 |
| JSON + zlib | Debug | 4,154.0 | 3,658.1 | −11.9% | 5/7 | 257.07 | 227.22 | −11.6% | 7/7 |
| JSON + zlib | Release | 5,670.8 | 3,828.3 | −32.5% | 7/7 | 29.93 | 47.10 | +57.4% | 0/7 |

Here are the isolated decoder results with this setting, using a
fresh build and another 51 alternating pairs per profile.

| Profile | Stock ms | Stogir ms | Time change | Stogir lower |
| --- | ---: | ---: | ---: | ---: |
| Debug | 224.903 | 208.837 | −7.1% | 46/51 |
| Release | 28.777 | 34.400 | +19.5% | 1/51 |

The single-unit tests and the default runs took place at different
times on a shared machine. Use the four-way experiment for comparing
partitions directly, and each matched pair of columns for comparing
compilers.


## Where the Brotli build time goes

A separate instrumented run sent the **same backend plugin** down
either the original LLVM path (`SG_FORCE_LLVM=1`) or the Stogir path
(`SG_ONLY=1`). Each column is the mean of nine builds after one
warm-up. These data explain the work in a build. Use the uninstrumented
stock comparisons above for actual build speed.

### CPU by phase, in ms

| Phase | Debug LLVM | Debug Stogir | Release LLVM | Release Stogir |
| --- | ---: | ---: | ---: | ---: |
| Cargo, probes and launcher | 228.5 | 226.7 | 224.9 | 220.6 |
| Compiler startup | 138.7 | 137.2 | 136.4 | 135.2 |
| Expansion to analysis | 77.5 | 77.1 | 74.8 | 77.4 |
| Type checking | 64.2 | 66.3 | 61.4 | 63.4 |
| MIR borrow checking | 256.9 | 253.2 | 258.4 | 264.4 |
| Other analysis | 125.2 | 124.4 | 119.9 | 120.3 |
| Metadata and preparation | 21.9 | 19.6 | 72.5 | 71.7 |
| Monomorphization | 22.9 | 22.3 | 18.8 | 18.2 |
| Rust to LLVM IR | 57.9 | 51.3 | 25.5 | 25.3 |
| LLVM per-unit passes | 17.8 | 0.0 | 732.7 | 0.0 |
| ThinLTO save, index, import | 0.0 | 0.0 | 36.3 | 0.0 |
| LLVM after ThinLTO | 0.0 | 0.0 | 522.5 | 0.0 |
| LLVM object generation | 172.0 | 0.0 | 1,017.6 | 0.0 |
| Stogir import through object | 0.0 | 40.4 | 0.0 | 72.2 |
| Archives and link | 108.1 | 103.7 | 120.5 | 119.7 |
| Other rustc work | 49.0 | 43.3 | 35.2 | 24.8 |
| **Total** | 1,340.8 | 1,165.4 | 3,457.5 | 1,213.1 |

The LLVM rows from per-unit passes through object generation sum to
189.8 ms in debug and 2,309.2 ms in release. Stogir spent 40.4 ms and
72.2 ms respectively on import, optimization, machine code, unwind and
debug information as needed, and writing the objects. The Stogir runs
had **zero** events in all four LLVM rows. The shared IR builder is
accounted for in “Rust to LLVM IR”.

Most CPU left on the Stogir path goes to the Rust front end, Cargo
and the linker. Type and borrow checking count the outermost of those
queries on each thread during analysis. The remainder of analysis
includes the other queries. “Other rustc work” is the balance after
measured work, including coordination and shutdown. “Cargo, probes and
launcher” is the process-tree balance outside the four target rustc
invocations.

### CPU by crate, in ms

| Process | Debug LLVM | Debug Stogir | Release LLVM | Release Stogir |
| --- | ---: | ---: | ---: | ---: |
| alloc_no_stdlib | 64.8 | 63.5 | 67.7 | 64.7 |
| alloc_stdlib | 59.2 | 55.7 | 65.0 | 61.7 |
| brotli_decompressor | 762.8 | 620.5 | 2,893.3 | 685.8 |
| check_brotli | 225.4 | 199.0 | 206.6 | 180.3 |
| Cargo, probes and launcher | 228.5 | 226.7 | 224.9 | 220.6 |

The library that does decompression accounts for most of the savings.
In that crate alone, LLVM used 14.6 ms on per-unit passes and 135.0 ms
on writing objects in debug. In release it used 720.0 ms on per-unit
passes, 516.8 ms on post-ThinLTO passes and 1,005.0 ms on writing
objects. The corresponding Stogir work took 24.2 ms in debug and
66.8 ms in release. These numbers are already included in the tables.

### Elapsed time by phase, in ms

| Phase | Debug LLVM | Debug Stogir | Release LLVM | Release Stogir |
| --- | ---: | ---: | ---: | ---: |
| Cargo, probes and launcher | 259.8 | 262.4 | 263.9 | 254.4 |
| Compiler startup | 130.8 | 136.2 | 125.0 | 131.3 |
| Expansion to analysis | 79.6 | 85.6 | 78.2 | 79.1 |
| Analysis | 458.4 | 459.5 | 476.1 | 462.4 |
| Metadata and preparation | 22.8 | 20.3 | 81.4 | 73.9 |
| Monomorphization | 23.7 | 22.5 | 19.8 | 18.4 |
| Rust to LLVM IR | 28.8 | 37.5 | 14.9 | 14.3 |
| LLVM per-unit passes | 3.7 | 0.0 | 496.4 | 0.0 |
| ThinLTO save, index, import | 0.0 | 0.0 | 17.5 | 0.0 |
| LLVM after ThinLTO | 0.0 | 0.0 | 199.6 | 0.0 |
| LLVM object generation | 95.3 | 0.0 | 607.7 | 0.0 |
| Stogir import through object | 0.0 | 19.7 | 0.0 | 41.1 |
| Archives and link | 77.3 | 78.7 | 101.8 | 95.9 |
| Other rustc work | 7.5 | 9.0 | 14.0 | 8.3 |
| Gaps between codegen workers | 27.2 | 28.9 | 26.9 | 15.2 |
| Different phases overlapping | 60.7 | 28.5 | 218.3 | 22.9 |
| **Total** | 1,275.6 | 1,188.9 | 2,741.4 | 1,217.3 |

Each instant belongs to exactly one row. Two concurrent workers in
the same phase count once. Overlap between different phases goes in
the last row. Gaps cover the time spent in the codegen and join region
when no measured worker is active. The rows sum to the elapsed time
of the instrumented builds, up to rounding. Concurrent CPU savings
cannot be subtracted directly from elapsed time.

## Checks and reproduction

Measured the backend at `3be1699` on macOS 27.2.1 with the Command
Line Tools 26.5 SDK, Apple M2 Max, `aarch64-apple-darwin`, Coil
`f3fc6ce614c7`, rustc nightly `2026-08-20` (`f7d782a3b`) and its LLVM
23.1.0. A full rebuild with the matching Coil standard library produced
byte-identical copies of both plugin libraries used for these runs.

These are local measurements on a shared machine with no CPU pinning. They include
all measured pairs. For example, in the two-job debug Brotli comparison
one pair favored stock by 602 ms and another favored Stogir by 1,222 ms.
Small differences in elapsed time are sensitive to scheduling. The
median one-minute load average was 26 during the main Brotli builds
and 9 during the 12-job builds. The machine was particularly busy
during the single-unit JSON comparison. The difference between batches
cannot be attributed to the compiler flags alone.

Follow [the setup](../README.md) to build the plugin and fetch the locked
crates. The timed Cargo comparisons run offline and alternate profile
and compiler order, with one warm-up pair per profile. Each starts with
a fresh copy of the application and an empty target directory. Each
program runs five times per clean build for the standard Brotli and
two-crate comparisons, and three for regex, JSON and Local Brotli. The
tables take the median within a build, then across builds. The separate
coverage audit uses saved temporaries. Timed Cargo builds use neither
saved temporaries nor tracing. The isolated test builds both compilers'
executables with saved temporaries to audit the target objects.

```sh
bench=bench
out=out/rustc/comparison
mkdir -p "$out"
run_builds() {
    name=$1
    shift
    python3 "$bench/cargo.py" "$@" --strict --phase-pairs 0 --out "$out/$name.json"
}
run_builds brotli brotli --pairs 11
run_builds brotli2 brotli --profile release --level 2 --pairs 7
run_builds allcores brotli -j 12 --pairs 9
run_builds edit brotli --edit-decoder --pairs 7 --runs 3
run_builds demo cargo-demo --pairs 9
run_builds regex regex --pairs 7 --runs 3
run_builds corpus corpus --pairs 7 --runs 3
python3 "$bench/decode.py" --pairs 51 --out "$out/decode.csv"
python3 "$bench/decode.py" --pairs 51 --out "$out/decodeB.csv"
python3 "$bench/decode.py" --profile release --level 2 --pairs 41 --out "$out/decode2.csv"
python3 "$bench/breakdown.py" --pairs 9 --out "$out/breakdown.json"
run_builds brotli1 brotli --codegen-units 1 --pairs 9
run_builds regex1 regex --codegen-units 1 --pairs 7 --runs 3
run_builds corpus1 corpus --codegen-units 1 --pairs 7 --runs 3
python3 "$bench/decode.py" --codegen-units 1 --pairs 51 --out "$out/decode1.csv"
```

The [native build samples](native-builds.csv) include the one-minute
system load, both clocks for each command, executable size, object
count and the individual program runs. The [decoder samples](native-decode.csv)
use thread nanoseconds. The [phase samples](native-phases.csv) are
in nanoseconds, one row per measurement scope and clock. The `build`
scope includes all crates. The individual crate rows break down that
same CPU. [The trace reader](breakdown.py) checks object counts, levels,
the sequence of events, and CPU and elapsed time balances.

The [strict suite](../test/rustc.py) built five packages with 214/214
native target objects in debug and 52/52 at each release level. It also
checks stock-to-Stogir calls, panic cleanup and saved IR. [Differential
checks](../test/differential.py) matched stock for 28 Brotli cases,
50,006 numeric cases and 3,077 regex cases at all three levels.
[Debug checks](../test/debug.py) verified DWARF and used LLDB to read
an argument, a struct, a local variable and the caller. The [launcher
tests](../test/launcher.py) exercise fallback and strict rejection on
unsupported input. These results apply to the measured target crates.
[Other configurations](../README.md#what-gets-compiled) can still
require LLVM.
