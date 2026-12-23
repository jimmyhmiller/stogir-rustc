# Published crates' own benchmarks, against rustc's LLVM

`run.py build LIB`, `time 1`, `again 1.15 3`, `report`, on x86-64 Linux at opt-level 3.
The crates are copies of their published sources in `src/`, beside `run.py`; `apps` is ours.

`times.json` and `report.txt` are of 2026-12-23: stogir-rustc 65d449e, backend 35d6bd0.
**One round only**, stopped early: 14 of 23 were timed, no ratio was repeated, and no cause
has been looked for. Missing: petgraph, rand, regex-syntax, ryu, semver, sha2, smallvec,
strsim, unicode-width.
