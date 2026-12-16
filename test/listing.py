#!/usr/bin/env python3
"""Whether `--emit asm` says what `--emit obj` writes.

  rustc/test/listing.py                     the programs here, at levels 0 to 3, with and without -g
  rustc/test/listing.py OBJECT ASSEMBLY …   pairs made elsewhere

The assembly is assembled, and has to be the object again: each section's
bytes, each address that the linker fills in, by what it is of, each symbol,
and the line of each instruction.
"""
import os, pathlib, re, struct, subprocess, sys, tempfile
from concurrent.futures import ThreadPoolExecutor

import host

HERE = pathlib.Path(__file__).resolve().parent
OUT = pathlib.Path(os.environ.get("SG_OUT", HERE.parents[1] / "out/rustc"))
TOOLCHAIN = "+nightly-2026-08-20"
SOURCES = ["assembly.rs", "choices.rs", "corners.rs", "module_assembly.rs", "references.rs", "types.rs", "unwinding.rs", "variables.rs", "vectors.rs"]
PLUS, TABLE, BRANCH, LESS, ADDRESS = 10, 7, 2, 1, 0


class Object:
    def __init__(self, path):
        self.data = data = pathlib.Path(path).read_bytes()
        self.sections, self.symbols, at = [], [], 32
        for _ in range(struct.unpack_from("<I", data, 16)[0]):
            kind, size = struct.unpack_from("<II", data, at)
            if kind == 0x19:
                for k in range(struct.unpack_from("<I", data, at + 64)[0]):
                    self.sections.append(struct.unpack_from("<16s16sQQIIIIIIII", data, at + 72 + 80 * k))
            if kind == 2:
                symbols, count, strings = struct.unpack_from("<III", data, at + 8)
                for k in range(count):
                    name, what, part, more, value = struct.unpack_from("<IBBHQ", data, symbols + 16 * k)
                    end = data.index(b"\0", strings + name)
                    text = data[strings + name:end].decode()
                    if part and not what & 1:  # many may have one name, which assembly cannot: it has numbers
                        text = re.sub(r"\.\.\d+$", "", text)
                    self.symbols.append((text, what, part, more, value))
            at += size

    def name(self, k):
        s = self.sections[k]
        return s[1].rstrip(b"\0").decode() + "," + s[0].rstrip(b"\0").decode()

    def place(self, address):
        for k, s in enumerate(self.sections):
            if s[2] <= address < s[2] + max(s[3], 1):
                return self.name(k), address - s[2]
        for k, s in enumerate(self.sections):
            if address == s[2] + s[3]:
                return self.name(k), address - s[2]
        raise ValueError(f"no section at {address}")

    def of(self, symbol, plus):
        name, what, part, _, value = self.symbols[symbol]
        return self.place(value) + (plus,) if part else (name, plus)

    def told(self):
        """Each section as its flags, bytes and fixes, where those are cleared of what the fixes say."""
        told = {}
        for k, s in enumerate(self.sections):
            size, offset, align, fixes, count, flags = s[3], s[4], s[5], s[6], s[7], s[8]
            zero = flags & 255 in (1, 12, 18)
            data = bytearray() if zero else bytearray(self.data[offset:offset + size])
            found, plus = [], 0
            for r in range(count):
                at, word = struct.unpack_from("<iI", self.data, fixes + 8 * r)
                kind, width, outside, n = word >> 28, 1 << (word >> 25 & 3), word >> 27 & 1, word & 0xFFFFFF
                if kind == PLUS:
                    plus = n - (1 << 24) if n >= 1 << 23 else n
                    continue
                if kind in (ADDRESS, LESS) and width in (4, 8):
                    inside = int.from_bytes(data[at:at + width], "little", signed=True)
                    if kind == LESS:
                        found.append((at, kind, width, self.of(n, 0)))
                    elif outside:
                        base = self.of(n, 0)
                        found.append((at, kind, width, base[:-1] + (base[-1] + inside,)
                                      if not self.symbols[n][2] else (base[0], base[1] + inside)))
                    else:
                        found.append((at, kind, width, self.place(inside)))
                elif kind == BRANCH and self.symbols[n][2] == k + 1:
                    # A call within the section: how far, as an assembler may say it at once.
                    far = self.symbols[n][4] - s[2] - at >> 2 & (1 << 26) - 1
                    data[at:at + 4] = (int.from_bytes(data[at:at + 4], "little") & ~((1 << 26) - 1) | far).to_bytes(4, "little")
                else:
                    base = self.of(n, plus)
                    found.append((at, kind, width, base if len(base) == 2 else (base[0], base[1] + base[2])))
                plus = 0
            for at, kind, width, _ in found:
                if kind in (ADDRESS, LESS, TABLE):  # of the last the linker reads nothing that is there
                    data[at:at + width] = bytes(width)
            if size or zero:
                told[self.name(k)] = (flags & ~0x400, 1 << align, size, bytes(data), sorted(found, key=repr))
        return told

    def named(self):
        """The symbols, but for what is elsewhere and nothing here refers to."""
        used = {struct.unpack_from("<I", self.data, s[6] + 8 * r + 4)[0] & 0xFFFFFF for s in self.sections for r in range(s[7])}
        return sorted((name, what, more & ~0x200 if what & 1 else more & ~0x200, self.place(value) if part else value)
                      for k, (name, what, part, more, value) in enumerate(self.symbols)
                      if not name.startswith(("ltmp", "L")) and (part or k in used))


def lines(path):
    text = subprocess.run(["dwarfdump", "--debug-line", path], capture_output=True, text=True).stdout
    folders, files, rows, before = {0: ""}, {}, [], None
    for line in text.splitlines():
        words = line.split()
        if line.startswith("file_names["):
            number = int(line[11:line.index("]")])
        elif line.startswith("include_directories["):
            folders[int(line[20:line.index("]")])] = line.split('"')[1]
        elif words[:1] == ["name:"]:
            files[number] = line.split('"')[1]
        elif words[:1] == ["dir_index:"]:
            files[number] = os.path.join(folders[int(words[1])], files[number])
        elif line.startswith("0x") and len(words) >= 6:
            # Where a sequence ends is the assembler's to say: it makes one of them all.
            if "end_sequence" in words:
                before = None
                continue
            row = (words[0], words[1], words[2], files.get(int(words[3])), "prologue_end" in words)
            # A row that says nothing new is as good as none.
            if row[1:4] != before or row[4]:
                rows.append(row)
            before = row[1:4]
    return rows


def compare(path, listing, folder):
    again = pathlib.Path(folder) / (pathlib.Path(listing).name + ".again.o")
    done = subprocess.run(["clang", "-c", str(listing), "-o", str(again)], capture_output=True, text=True)
    if done.returncode:
        return [f"does not assemble: {done.stderr.strip().splitlines()[0]}"]
    a, b, wrong = Object(path), Object(again), []
    ours, theirs = a.told(), b.told()
    for part in sorted({*ours, *theirs} - {"__DWARF,__debug_line", "__DWARF,__debug_line_str", "__LLVM,__bitcode", "__LLVM,__cmdline"}):
        if part not in ours or part not in theirs:
            if (ours.get(part) or theirs.get(part))[2]:
                wrong.append(f"{part} is in one only")
            continue
        for what, x, y in zip(("flags", "alignment", "size", "bytes", "addresses"), ours[part], theirs[part]):
            if what == "alignment" and y >= x:
                continue
            if x != y:
                if what == "bytes":
                    at = next((k for k, (m, n) in enumerate(zip(x, y)) if m != n), min(len(x), len(y)))
                    x, y = f"{x[at & ~3:][:8].hex()} at {at:#x}", y[at & ~3:][:8].hex()
                if what == "addresses":
                    x, y = [v for v in x if v not in y][:2], [v for v in y if v not in x][:2]
                wrong.append(f"{part}: {what}: {str(x)[:200]}, and assembled {str(y)[:200]}")
                break
    x, y = a.named(), b.named()
    if x != y:
        wrong.append(f"symbols: {[v for v in x if v not in y][:2]}, and assembled {[v for v in y if v not in x][:2]}")
    if "__DWARF,__debug_line" in ours:
        x, y = lines(path), lines(again)
        if sorted(x) != sorted(y):
            wrong.append(f"lines: {[v for v in x if v not in y][:3]}, and assembled {[v for v in y if v not in x][:3]}")
    again.unlink()
    return wrong


def build(source, level, debug, folder):
    folder = pathlib.Path(folder) / f"{source.stem}-{level}-{debug}"
    folder.mkdir()
    base = folder / source.stem
    command = ["rustc", TOOLCHAIN, "-Awarnings", f"-Copt-level={level}", f"-Cdebuginfo={debug}", "-Ccodegen-units=1",
               "--edition=2024", f"-Zcodegen-backend={host.plugin(OUT)}",
               f"--emit=asm={base}.s,obj={base}.o", str(source)]
    done = subprocess.run(command, capture_output=True, text=True, cwd=folder, env={**os.environ, "SG_ONLY": "1"})
    if done.returncode:
        return [done.stderr[-400:]]
    return compare(f"{base}.o", f"{base}.s", folder)


def main():
    with tempfile.TemporaryDirectory(dir=os.environ.get("TMPDIR")) as folder, ThreadPoolExecutor(6) as pool:
        if len(sys.argv) > 1:
            pairs = list(zip(sys.argv[1::2], sys.argv[2::2]))
            results = list(pool.map(lambda p: (p[1], compare(*p, folder)), pairs))
        else:
            cases = [(HERE / s, level, debug) for s in SOURCES for level in range(4) for debug in (0, 2)]
            results = list(pool.map(lambda c: (f"{c[0].name} -O{c[1]} -g{c[2]}", build(*c, folder)), cases))
    bad = [(name, wrong) for name, wrong in results if wrong]
    for name, wrong in bad[:20]:
        print(name, *wrong, sep="\n  ")
    print(f"{len(results) - len(bad)} of {len(results)} as assembly are the object written")
    return bool(bad)


if __name__ == "__main__":
    sys.exit(main())
