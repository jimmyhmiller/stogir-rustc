"""Where a program spends its time, by function: prof.py BINARY [args...]
PROF_ITER runs (default 40), PROF_TOP rows, PROF_FN=substring annotates code."""

import bisect
import collections
import gzip
import json
import os
import re
import subprocess
import sys
import tempfile

ITER = os.environ.get("PROF_ITER", "40")
TOP = int(os.environ.get("PROF_TOP", "25"))
cmd = sys.argv[1:]
binary = os.path.realpath(cmd[0])
with tempfile.TemporaryDirectory() as tmp:
    path = tmp + "/p.json"
    subprocess.run(["samply", "record", "-s", "-n", "-r", "4000", "--iteration-count", ITER, "-o", path, "--", *cmd],
                   check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    raw = open(path, "rb").read()
    p = json.loads(gzip.decompress(raw) if raw[:2] == b"\x1f\x8b" else raw)
syms = []
for line in subprocess.check_output(["llvm-nm", "-n", "--defined-only", binary], text=True).splitlines():
    a, t, n = line.split(" ", 2)
    if t in "tT":
        syms.append((int(a, 16) - 0x100000000, n))
syms.sort()
addrs = [a for a, _ in syms]
self_fn, self_addr, total = collections.Counter(), collections.Counter(), 0
for t in p["threads"]:
    st, ft, fn, rt = t["stackTable"], t["frameTable"], t["funcTable"], t["resourceTable"]
    samples = t["samples"]
    cpu = samples.get("threadCPUDelta")
    for i, s in enumerate(samples["stack"]):
        if s is None:
            continue
        w = cpu[i] if cpu else 1
        if not w:
            continue
        f = st["frame"][s]
        total += w
        res = fn["resource"][ft["func"][f]]
        lib = p["libs"][rt["lib"][res]] if res is not None and res >= 0 else None
        a = ft["address"][f]
        if lib and os.path.realpath(lib["path"]) == binary:
            k = bisect.bisect(addrs, a) - 1
            self_fn[syms[k][1]] += w
            self_addr[a & ~3] += w
        else:
            name = lib["name"] if lib else "?"
            self_fn["[" + name + "]"] += w
names = list(self_fn)
dem = subprocess.run(["rustfilt"], input="\n".join(n[1:] if n.startswith("_") else n for n in names), text=True, capture_output=True) \
    if subprocess.run(["which", "rustfilt"], capture_output=True).returncode == 0 else \
    subprocess.run(["llvm-cxxfilt", "-_"], input="\n".join(names), text=True, capture_output=True)
nice = dict(zip(names, dem.stdout.splitlines()))
print(f"{total} us CPU sampled")
for n, c in self_fn.most_common(TOP):
    print(f"{100 * c / total:6.2f}%  {nice[n][:170]}")
want = os.environ.get("PROF_FN")
if want:
    hits = [n for n, _ in self_fn.most_common() if want in nice[n] or want in n][:1]
    for n in hits:
        dis = subprocess.check_output(["llvm-objdump", "-d", "--no-show-raw-insn", f"--disassemble-symbols={n}", binary], text=True)
        print(nice[n])
        for line in dis.splitlines():
            m = re.match(r"([0-9a-f]+):", line.strip())
            if m:
                c = self_addr[int(m[1], 16) - 0x100000000]
                print(f"{100 * c / total:6.2f} " if c else "       ", re.sub(r"<[^>]{60,}>", "<>", line))
