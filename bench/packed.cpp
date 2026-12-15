// Isolate the vector comparison used in hash table probes. Both routes
// compile the same signature with the same Stogir backend.
#include "bridge.h"
#include "ops.h"
#include <fstream>
#include <llvm-c/Core.h>
#include <llvm-c/IRReader.h>
#include <stdexcept>
#include <string>

extern "C" bool sg_try_llvm(LLVMModuleRef, LLVMMemoryBufferRef *, char **, int,
                            int);

static void imported(int level) {
  static const char ir[] = R"(
target datalayout = "e-m:o-p270:32:32-p271:32:32-p272:64:64-i64:64-i128:128-n32:64-S128-Fn32"
target triple = "arm64-apple-macosx11.0.0"
define void @from_ir(ptr %a, ptr %b, ptr %out) {
  %x = load <8 x i8>, ptr %a, align 1
  %y = load <8 x i8>, ptr %b, align 1
  %same = icmp eq <8 x i8> %x, %y
  %mask = sext <8 x i1> %same to <8 x i8>
  store <8 x i8> %mask, ptr %out, align 1
  ret void
}
)";
  auto ctx = LLVMContextCreate();
  auto text =
      LLVMCreateMemoryBufferWithMemoryRangeCopy(ir, sizeof(ir) - 1, "mask");
  LLVMModuleRef m = nullptr;
  LLVMMemoryBufferRef obj = nullptr;
  char *reason = nullptr;
  if (LLVMParseIRInContext(ctx, text, &m, &reason) ||
      !sg_try_llvm(m, &obj, &reason, level, 0))
    throw std::runtime_error(reason ? reason : "mask import failed");
  std::ofstream output("imported.o", std::ios::binary);
  output.exceptions(std::ios::failbit | std::ios::badbit);
  output.write(LLVMGetBufferStart(obj), LLVMGetBufferSize(obj));
  output.close();
  LLVMDisposeMemoryBuffer(obj);
  LLVMDisposeModule(m);
  LLVMContextDispose(ctx);
}

static void packed(int level) {
  uint64_t h = sg_create(level, 0);
  char name[] = "from_cir";
  auto symbol = sg_sym(h, reinterpret_cast<int8_t *>(name), 1, 0);
  sg_begin(h, symbol);
  auto a = sg_arg(h, T_I64, 0);
  auto b = sg_arg(h, T_I64, 0);
  auto out = sg_arg(h, T_I64, 0);
  sg_position(h, sg_block(h));
  // Limit the memory accesses to the eight bytes in the original IR.
  auto x = sg_loadmem(h, T_V128, a, 0, 8, 0);
  auto y = sg_loadmem(h, T_V128, b, 0, 8, 0);
  auto mask = sg_emit(h, OP_VCEQ8, T_V128, x, y, UINT32_MAX, 0, 0);
  sg_storemem(h, out, mask, 0, 8, 0);
  sg_ret(h, UINT32_MAX);
  sg_finish_function(h, symbol, UINT32_MAX, 0, 0, 0, 0);
  sg_finish_module(h);
  auto length = sg_object(h);
  std::ofstream output("packed.o", std::ios::binary);
  output.exceptions(std::ios::failbit | std::ios::badbit);
  output.write(reinterpret_cast<const char *>(sg_bytes(h)), length);
  output.close();
  sg_release(h);
}

int main(int argc, char **argv) {
  if (argc != 2)
    return 2;
  int level = std::stoi(argv[1]);
  if (level < 0 || level > 3)
    return 2;
  imported(level);
  packed(level);
}
