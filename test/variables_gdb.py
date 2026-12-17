"""What variables.py tells of a program in LLDB, in GDB: a line for each value ever
shown of a scalar, as function, line it is declared on, path to it, and bytes."""

import os

import gdb

MOST_STOPS = 6000
WHOLE = (gdb.TYPE_CODE_STRUCT, gdb.TYPE_CODE_UNION)


def scalars(value, path, out, depth=0):
    """The numbers in `value`, and in what it refers to; never an address."""
    try:
        kind = value.type.strip_typedefs()
        if kind.code in (gdb.TYPE_CODE_PTR, gdb.TYPE_CODE_REF):
            # One that is no reference may be past the end of something.
            if (kind.name or str(kind)).startswith("&") and depth < 2:
                scalars(value.dereference(), path + ".*", out, depth + 1)
        elif kind.code in WHOLE:
            for k, field in enumerate(kind.fields()[:16]):
                if not field.artificial:
                    scalars(value[field], f"{path}.{field.name or k}", out, depth)
        elif kind.code == gdb.TYPE_CODE_ARRAY:
            low, high = kind.range()
            for k in range(low, min(high + 1, low + 16)):
                scalars(value[k], f"{path}.[{k - low}]", out, depth)
        elif kind.sizeof and not value.is_optimized_out:
            out.add((path, bytes(value.bytes).hex()))
    except (gdb.error, gdb.MemoryError):
        pass


def names_in(frame):
    """Each variable that `frame` has in sight, the innermost first."""
    block = frame.block()
    while block is not None:
        yield from ((s, block) for s in block if s.is_variable or s.is_argument)
        if block.function is not None:
            return
        block = block.superblock


def look():
    source = os.environ["VARIABLES_IN"]
    name = os.path.basename(source)
    for setting in ("pagination off", "confirm off", "breakpoint pending off", "language rust", "max-value-size unlimited"):
        gdb.execute("set " + setting)
    with open(source) as text:
        lines = len(text.read().splitlines())
    for line in range(1, lines + 1):
        try:
            gdb.Breakpoint(f"{name}:{line}", internal=True)
        except gdb.error:
            pass
    seen = {}
    ended = []
    asked = absent = stops = 0
    gdb.events.exited.connect(lambda e: ended.append(getattr(e, "exit_code", "killed")))
    gdb.execute("run", to_string=True)
    while not ended and stops < MOST_STOPS:
        stops += 1
        frame = gdb.newest_frame()
        for _ in range(4):
            if frame is None:
                break
            place = frame.find_sal()
            if place.symtab and os.path.basename(place.symtab.filename) == name and frame.function() is not None:
                for symbol, block in names_in(frame):
                    asked += 1
                    try:
                        value = frame.read_var(symbol, block)
                        missing = value.is_optimized_out
                    except (gdb.error, gdb.MemoryError):
                        missing = True
                    if missing:
                        absent += 1
                        continue
                    found = set()
                    scalars(value, symbol.name, found)
                    for path, raw in found:
                        seen.setdefault((frame.name() or "", symbol.line, path), {}).setdefault(raw, place.line)
            frame = frame.older()
        gdb.execute("continue", to_string=True)
    with open(os.environ["VARIABLES_TO"], "w") as out:
        out.write(f"{stops}\t{asked}\t{absent}\t{ended[0] if ended else False}\n")
        for (function, where, path), values in sorted(seen.items()):
            for raw, at in sorted(values.items()):
                out.write(f"{function}\t{where}\t{path}\t{raw}\t{at}\n")


look()
