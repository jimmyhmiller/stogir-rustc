"""Compare what debugging information says of a program, entry by entry, with stock
rustc's: every attribute but those of where code and variables are, at level 0, where
both have the same functions and variables. What a debugger does not show is looked at
by nothing else."""

import argparse
import bisect
import collections
import os
import re
import subprocess
import tempfile
from pathlib import Path

import host

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("programs", type=Path, nargs="*")
parser.add_argument("--show", type=int, default=6, help="how many differences of a program to print")
args = parser.parse_args()
folder = Path(__file__).resolve().parent
programs = args.programs or [folder / name for name in ("variables.rs", "types.rs", "locals.rs", "unwinding.rs", "vectors.rs", "references.rs", "descriptions.rs")]
env = host.settings({k: v for k, v in os.environ.items() if not k.startswith(("SG_", "DECLARATIVE_"))})
# Where things are, and what is each compiler's own.
PLACES = {"low_pc", "high_pc", "ranges", "location", "frame_base", "call_return_pc", "call_pc", "stmt_list", "producer", "entry_pc",
          "addr_base", "str_offsets_base", "rnglists_base", "loclists_base", "GNU_addr_base", "GNU_ranges_base", "sibling",
          "APPLE_omit_frame_ptr"}

REFERENCES = {"type", "abstract_origin", "specification", "containing_type", "import", "discr"}


class Entry:
    """One entry: its tag, what it says, and the entry it is in."""

    def __init__(self, tag, above):
        self.tag, self.above, self.said, self.bounds = tag, above, {}, []

    def label(self):
        return " ".join([self.said.get("name") or self.said.get("type") or self.tag, *self.bounds])

    def path(self):
        return (*self.above.path(), self.label()) if self.above else ()

    def called(self):
        return self.said.get("linkage_name", self.said.get("name"))

    def function(self):
        return self if self.tag == "subprogram" else self.above and self.above.function()

    def left_out(self):
        """Whether it is of what was put in place of a call, for which calls those are is each
        compiler's own, or of a block without code, where a debugger never is."""
        mine = (self.tag == "inlined_subroutine" or self.tag == "subprogram" and self.said.keys() & {"inline", "declaration", "specification"}
                or self.tag == "lexical_block" and self.said.get("low_pc", 0) == self.said.get("high_pc"))
        return mine or self.above is not None and self.above.left_out()


def entries(path):
    text = subprocess.run([host.LLVM / "bin/llvm-dwarfdump", "--debug-info", path], capture_output=True, text=True, check=True).stdout
    found, above, now = [], [], None
    for line in text.splitlines():
        if m := re.match(r"0x[0-9a-f]+:( +)(DW_TAG_\w+|NULL)", line):
            del above[(len(m[1]) - 1) // 2:]
            now = None if m[2] == "NULL" else Entry(m[2][7:], above[-1] if above else None)
            if now:
                above.append(now)
                found.append(now)
        elif now and (m := re.match(r"\s+DW_AT_(\w+)\s*\((.*)\)$", line)):
            value = m[2]
            if re.fullmatch(r"0x[0-9a-f]+", value):  # in however many bytes; and what has no name is only referred to
                value = "one without a name" if m[1] in REFERENCES else str(int(value, 16))
            now.said[m[1]] = re.sub(r"^0x[0-9a-f]+ ", "", value)
    # How large an array is belongs to it, and a block says nothing but by what is in it.
    for e in found:
        if e.tag == "subrange_type":
            e.above.bounds.append(str(sorted(e.said.items())))
    return [e for e in found if e.tag not in ("subrange_type", "lexical_block") and not e.left_out()]


def lines(path, found):
    """The lines that each function of `found` has code of, by its name: files' names and numbers."""
    text = subprocess.run([host.LLVM / "bin/llvm-dwarfdump", "--debug-line", path], capture_output=True, text=True, check=True).stdout
    names, rows = {}, []
    for line in text.splitlines():
        if m := re.match(r"file_names\[ *(\d+)\]", line):
            number = m[1]
        elif m := re.match(r'\s+name: "(.*)"', line):
            names[number] = Path(m[1]).name
        elif m := re.match(r"0x([0-9a-f]+) +(\d+) +\d+ +(\d+) ", line):
            rows.append((int(m[1], 16), names[m[3]], m[2]))
    rows.sort()
    of = {}
    for e in found:
        if e.tag == "subprogram" and "low_pc" in e.said:
            low, high = int(e.said["low_pc"]), int(e.said["high_pc"])
            of[e.called()] = {(name, line) for _, name, line in rows[bisect.bisect_left(rows, (low,)):bisect.bisect_left(rows, (high,))]}
    return of


# What can be somewhere by itself, and so be said by one compiler only because of a call
# that it alone put code in place of. Whatever both have that is of such a type names it.
ALONE = {"namespace", "base_type", "array_type", "pointer_type", "structure_type", "union_type", "enumeration_type", "subroutine_type", "subprogram"}


def compared(some, others):
    """What of the first is to be among the others: all but what is in something they do not have,
    and the variables of lines that only one of the two has code of in that function."""
    (some, own), (others, theirs) = some, others
    there = {e.path() for e in others}

    def expected(e):
        f = e.function()
        if f and f.called() not in theirs:
            return False
        if f and (Path(e.said.get("decl_file", '""')[1:-1]).name, e.said.get("decl_line")) in own[f.called()] ^ theirs[f.called()]:
            return False
        return (e.path() if e.tag in ALONE else e.above.path()) in there if e.above else True
    return collections.Counter(
        (e.tag, "/".join(e.path()[:-1]), tuple(e.bounds), tuple(sorted((k, v) for k, v in e.said.items() if k not in PLACES)))
        for e in some if expected(e))


wrong = 0
with tempfile.TemporaryDirectory(prefix="entries-") as name:
    for program in programs:
        said = []
        for native in (False, True):
            out = Path(name) / "out.o"
            subprocess.run(
                ["rustc", host.CHANNEL, "-Awarnings", "--edition=2021", "-g", "-Copt-level=0", "-Ccodegen-units=1", "-Zfunction-sections=no", "--target=" + host.TARGET,
                 "--emit=obj", program, "-o", out, *(["-Zcodegen-backend=" + str(host.plugin(host.build_folder()))] if native else [])],
                env=dict(env, SG_ONLY="1"), check=True)
            found = entries(out)
            said.append((found, lines(out, found)))
        stock, ours = compared(*said), compared(*reversed(said))
        missing, extra = stock - ours, ours - stock
        if not stock or missing or extra:
            wrong += 1
            print(f"{program.name}: {sum(missing.values())} of stock's are not there, and {sum(extra.values())} are not stock's")
            for what, some in ("stock", missing), ("ours", extra):
                for (tag, above, bounds, attributes), n in sorted(some.items(), key=repr)[:args.show]:
                    print(f"    {what}: {n} {tag} in {above[-120:]}: {' '.join(bounds)} {str(attributes)[:400]}")
        else:
            print(f"{program.name}: {sum(stock.values())} entries the same", flush=True)
raise SystemExit(wrong != 0)
