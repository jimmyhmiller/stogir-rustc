"""What LLDB shows of a program's variables, stopped at each of its lines.

Imported by lldb itself, with VARIABLES_OF the program, VARIABLES_IN its source and
VARIABLES_TO where to write them: a line for each value ever shown of a scalar, as
function, line it is declared on, path to it, and bytes."""

import os

import lldb

MOST_STOPS = 6000


def scalars(value, path, out, depth=0):
    """The numbers in `value`, and in what it refers to; never an address."""
    if value.GetError().Fail() and value.GetNumChildren() == 0:
        return
    kind = value.GetType().GetCanonicalType()
    if kind.IsPointerType() or kind.IsReferenceType():
        # One that is no reference may be past the end of something.
        if not kind.GetName().startswith("&") or depth >= 2:
            return
        pointee = value.Dereference()
        if kind.GetPointeeType().GetBasicType() != lldb.eBasicTypeInvalid and not pointee.GetError().Fail():
            scalars(pointee, path + ".*", out, depth + 1)
        return
    count = value.GetNumChildren()
    if count:
        for k in range(min(count, 16)):
            child = value.GetChildAtIndex(k)
            scalars(child, f"{path}.{child.GetName() or k}", out, depth)
        return
    if kind.GetBasicType() == lldb.eBasicTypeInvalid:
        return
    error = lldb.SBError()
    data = value.GetData()
    size = kind.GetByteSize()
    raw = data.ReadRawData(error, 0, size) if 0 < size <= data.GetByteSize() else b""
    if error.Success() and raw:
        out.add((path, raw.hex()))


def __lldb_init_module(debugger, _names):
    debugger.SetAsync(False)
    target = debugger.CreateTarget(os.environ["VARIABLES_OF"])
    source = os.environ["VARIABLES_IN"]
    name = os.path.basename(source)
    with open(source) as text:
        lines = len(text.read().splitlines())
    for line in range(1, lines + 1):
        target.BreakpointCreateByLocation(name, line)
    seen = {}
    asked = absent = stops = 0
    process = target.LaunchSimple(None, None, os.getcwd())
    while process.GetState() == lldb.eStateStopped and stops < MOST_STOPS:
        stops += 1
        thread = next((t for t in process if t.GetStopReason() == lldb.eStopReasonBreakpoint), None)
        if thread is None:
            break
        for k in range(min(thread.GetNumFrames(), 4)):
            frame = thread.GetFrameAtIndex(k)
            if frame.GetLineEntry().GetFileSpec().GetFilename() != name:
                continue
            for value in frame.GetVariables(True, True, False, True):
                asked += 1
                if value.GetError().Fail():
                    absent += 1
                    continue
                found = set()
                scalars(value, value.GetName(), found)
                where = value.GetDeclaration().GetLine()
                for path, raw in found:
                    seen.setdefault((frame.GetFunctionName() or "", where, path), {}).setdefault(raw, frame.GetLineEntry().GetLine())
        process.Continue()
    with open(os.environ["VARIABLES_TO"], "w") as out:
        out.write(f"{stops}\t{asked}\t{absent}\t{process.GetState() == lldb.eStateExited and process.GetExitStatus()}\n")
        for (function, where, path), values in sorted(seen.items()):
            for raw, at in sorted(values.items()):
                out.write(f"{function}\t{where}\t{path}\t{raw}\t{at}\n")
