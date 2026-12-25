# Open issues: stogir-rustc

Written 2026-12-24. **[ran]**: tried that evening. **[measured]**: from that day's handoffs in `~/handoffs-2026-12-24/`. **[old]**: from earlier notes, not checked again. Delete an entry when it is fixed.

## Performance

Our time over LLVM's. All crates together: 863 benchmarks, 1.089x on average, 224 above 1.2x, 32 above 2x (one round).

| Program | Ratio | Known |
|---|---|---|
| fixedbitset `insert_range` | 13x or more | a loop with several exits |
| byteorder `slice_u16` | 7x | |
| petgraph neighbors | 3.5x | |
| bytes slice reads | 1.5 to 3.5x | a loop with a barrier isn't unrolled |
| 1brc | 1.51x [old: 23 December] | a vector that stays in memory |
| strsim osa_distance | 1.32 to 1.38x | about 43 instructions a round against 31: a bounds check, three values read back from the stack |
| hashbrown lookups / insert | 1.18 to 1.35x / 1.29x | cause unknown |
| sha2 / unicode-width / strsim jaro / keccak | 1.29x / 1.26x / 1.23x / 1.21x | |
| globset | 1.15 to 1.3x | |
| compress | 1.16x [old: 23 December] | |

- The backend's branch `rust-speed-next` (b065ca97) makes osa_distance 13% faster, but two hashbrown benchmarks 6 to 7% slower. Time it without its change to `thread.pass` first.
- 128-bit reads are slow.
- `-C opt-level=1` is compiled as level 2, by choice, so there is no cheaper level between 0 and 2.
- `-O0` and `-O1` have never been measured in instructions.

## Pin

The backend is pinned at 8c48c63a. bb9738f5 or later has the mend for wrong values in a debugger after a loop. To move: write the commit into `backend`, build, run `test/debug.py` on the Mac and Linux, and a few programs.

## Still needs LLVM (from the README)

- `-Z stack-protector`, `cf-protection`, CFI, KCFI, SafeStack, ShadowCallStack, MemTag
- Profile-guided builds and LLVM plugins
- `-C code-model=medium` and `large`
- `patchable-function-entry`, `instrument-mcount`, `instrument-xray`, `emit-stack-sizes`
- A linker that runs LTO itself (`-C linker-plugin-lto` for more than an rlib)
- Every target but arm64 macOS, arm64 Linux and x86-64 Linux
- `-C llvm-args` has no effect on Stogir's code
