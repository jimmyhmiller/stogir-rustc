"""Exercise LLVM inputs from compiler-rt directly, without relying on rustc to generate them."""

import ctypes as c
import os
import re
import subprocess
import tempfile
from pathlib import Path

import host

# Use the same LLVM as the importer. The importer consumes a live LLVMModuleRef.
lib = c.CDLL(str(host.build_folder() / "night" / ("libstogir_import" + host.SUFFIX)))
ptr, string, flag = c.c_void_p, c.c_char_p, c.c_bool
has_feature = c.CFUNCTYPE(flag, ptr, string)


def function(name, result, *arguments):
    fn = getattr(lib, name)
    fn.argtypes, fn.restype = arguments, result
    return fn


emit = function("sg_rust_emit", c.c_int32, ptr, string, string, ptr, has_feature,
                string, string, ptr, c.c_size_t, c.POINTER(c.c_int64), flag, string,
                flag, flag, string, string, ptr)


def compile_ir(ir, level, obj):
    ctx = function("LLVMContextCreate", ptr)()
    module, error = ptr(), string()
    cpu = function("LLVMGetHostCPUName", ptr)()
    features = function("LLVMGetHostCPUFeatures", ptr)()
    names = set(c.string_at(features).split(b","))
    try:
        data = ir.encode()
        buffer = function("LLVMCreateMemoryBufferWithMemoryRangeCopy", ptr, string, c.c_size_t, string)
        parse = function("LLVMParseIRInContext", c.c_int, ptr, ptr, c.POINTER(ptr), c.POINTER(string))
        if parse(ctx, buffer(data, len(data), b"compiler-rt.ll"), c.byref(module), c.byref(error)):
            raise ValueError(error.value.decode())
        has = has_feature(lambda _, name: b"+" + name in names)
        return emit(module, c.string_at(cpu), c.string_at(features), features, has, os.fsencode(obj),
                    None, None, 0, c.byref(c.c_int64(1)), False, None, False, True, level, None, None)
    finally:
        if module:
            function("LLVMDisposeModule", None, ptr)(module)
        for message in (cpu, features, error):
            if message:
                function("LLVMDisposeMessage", None, ptr)(message)
        function("LLVMContextDispose", None, ptr)(ctx)


# Address zero is unmapped on the test host. Inspect the machine code for the
# defined accesses and for the null test after a store. Never execute them.
header = f'target triple = "{host.HERE}"\n'
source = header + """
define i32 @read_zero() null_pointer_is_valid {
    %v = load i32, ptr null
    ret i32 %v
}
define void @write_zero(i32 %v) null_pointer_is_valid {
    store i32 %v, ptr null
    ret void
}
define i1 @test_zero(ptr %p) null_pointer_is_valid {
    store i8 42, ptr %p
    %iszero = icmp eq ptr %p, null
    ret i1 %iszero
}
define i32 @observe(ptr %p, double %x) skipprofile {
    store i32 41, ptr %p
    call void asm sideeffect "", "rm"(double %x)
    call void asm sideeffect "", "m,~{memory}"(ptr %p)
    %v = load i32, ptr %p
    ret i32 %v
}
declare void @llvm.memcpy.inline.p0.p0.i64(ptr, ptr, i64, i1 immarg)
declare void @llvm.memset.inline.p0.i64(ptr, i8, i64, i1 immarg)
define internal void @helper(ptr %p, i64 %n) alwaysinline {
    call void @llvm.memset.inline.p0.i64(ptr %p, i8 0, i64 %n, i1 false)
    ret void
}
define void @caller(ptr %p, i64 %n) {
    call void @helper(ptr %p, i64 %n)
    ret void
}
"""
sizes = (0, 1, 3, 8, 16, 31, 64, 65, 128, 129, 160, 8196)
for name, length, volatile in [(f"fixed{n}", n, "false") for n in sizes] + [
        ("dynamic", "%n", "false"), ("vol", "%n", "true")]:
    source += f"""
define void @{name}(ptr %to, ptr %from, ptr %filled, i8 %byte, i64 %n) {{
    call void @llvm.memcpy.inline.p0.p0.i64(ptr %to, ptr %from, i64 {length}, i1 {volatile})
    call void @llvm.memset.inline.p0.i64(ptr %filled, i8 %byte, i64 {length}, i1 {volatile})
    ret void
}}
"""


def check_bytes(image, name, n):
    func = getattr(image, name)
    func.argtypes = (ptr, ptr, ptr, c.c_ubyte, c.c_uint64)
    func.restype = None
    if not n:
        func(None, None, None, 255, 0)
    # Deliberately unaligned, with a sentinel on both sides of each range.
    buf = c.c_ubyte * (n + 2)
    src, dst, fill = buf(), buf(), buf()
    src[:] = [(i * 31 + 7) & 255 for i in range(n + 2)]
    func(c.byref(dst, 1), c.byref(src, 1), c.byref(fill, 1), 211, n)
    assert dst[:] == [0, *src[1:-1], 0], (name, n, "copy")
    assert fill[:] == [0] + [211] * n + [0], (name, n, "fill")


def check_object(folder, level):
    obj = folder / ("inline" + level.decode() + ".o")
    status = compile_ir(source, level, obj)
    assert status == 1, status
    undefined = subprocess.check_output([host.LLVM / "bin/llvm-nm", "-u", obj], text=True)
    assert not re.search(r"\b_?(memcpy|memmove|memset|bzero)\b", undefined), undefined
    code = subprocess.check_output([host.LLVM / "bin/llvm-objdump", "-d", "--no-show-raw-insn", obj], text=True)
    checks = {"read_zero": r"\bldr\b", "write_zero": r"\bstr\b",
              "test_zero": r"\b(cmp|cbz|cbnz|tst)\b", "observe": r"\bldr\b"}
    if host.X64:
        checks = {"read_zero": r"\bmov\w*\s+(?:0|\()", "write_zero": r"\bmov\w*\s+[^,]+,\s*(?:0|\()",
                  "test_zero": r"\b(test|cmp|neg)", "observe": r"\bmov\w*\s+\("}
    for symbol, instruction in checks.items():
        body = re.search(rf"<_?{symbol}>:\n(.*?)(?:\n\n|\Z)", code, re.S)
        assert body and re.search(instruction, body[1]), (symbol, body and body[1])
    path = obj.with_suffix(host.SUFFIX)
    subprocess.run(["clang", "-shared", obj, "-o", path], check=True, env=host.settings(os.environ))
    image = c.CDLL(str(path))
    image.caller.argtypes = (ptr, c.c_uint64)
    image.caller.restype = None
    guard = c.create_string_buffer(b"x" * 131)
    image.caller(c.byref(guard, 1), 129)
    assert guard.value == b"x" and guard.raw[1:] == bytes(129) + b"x\0"
    for n in sizes:
        for name in (f"fixed{n}", "dynamic", "vol"):
            check_bytes(image, name, n)


os.environ["SG_ONLY"] = "1"
with tempfile.TemporaryDirectory() as temp:
    for level in (b"0", b"3"):
        check_object(Path(temp), level)
print("Importer preserved null accesses, assembly observations and inline copies and fills.")
