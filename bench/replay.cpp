// Replay saved, unoptimized rustc bitcode through the Stogir importer or
// through rustc's LLVM, one module at a time on one thread, and report the
// CPU instructions and time of code generation alone.
//   replay LEVEL sg|llvm OUT-DIR FILES...
#include <chrono>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <libproc.h>
#include <llvm-c/BitReader.h>
#include <llvm-c/Core.h>
#include <llvm-c/Target.h>
#include <llvm-c/TargetMachine.h>
#include <llvm-c/Transforms/PassBuilder.h>
#include <string>
#include <sys/resource.h>
#include <unistd.h>
extern "C" bool sg_try_llvm(LLVMModuleRef, LLVMMemoryBufferRef *, char **, int,
                            int);
static void usage(uint64_t &insts, uint64_t &cpu) {
  rusage_info_v4 r{};
  proc_pid_rusage(getpid(), RUSAGE_INFO_V4, (rusage_info_t *)&r);
  insts = r.ri_instructions;
  struct rusage u;
  getrusage(RUSAGE_SELF, &u);
  cpu = (u.ru_utime.tv_sec + u.ru_stime.tv_sec) * 1000000ull +
        u.ru_utime.tv_usec + u.ru_stime.tv_usec;
}
int main(int argc, char **argv) {
  if (argc < 5)
    return 2;
  int size = argv[1][0] == 's' ? 1 : argv[1][0] == 'z' ? 2 : 0;
  int level = size ? 2 : atoi(argv[1]);
  bool llvm = !strcmp(argv[2], "llvm");
  if (llvm) {
    LLVMInitializeAArch64TargetInfo();
    LLVMInitializeAArch64Target();
    LLVMInitializeAArch64TargetMC();
    LLVMInitializeAArch64AsmPrinter();
    LLVMInitializeAArch64AsmParser();
  }
  uint64_t ti = 0, tc = 0;
  int bad = 0;
  for (int k = 4; k < argc; ++k) {
    auto ctx = LLVMContextCreate();
    LLVMMemoryBufferRef buf = nullptr, obj = nullptr;
    LLVMModuleRef m = nullptr;
    char *reason = nullptr;
    if (LLVMCreateMemoryBufferWithContentsOfFile(argv[k], &buf, &reason) ||
        LLVMParseBitcodeInContext2(ctx, buf, &m)) {
      fprintf(stderr, "cannot read %s\n", argv[k]);
      return 3;
    }
    uint64_t i0, c0, i1, c1;
    usage(i0, c0);
    bool ok;
    if (llvm) {
      LLVMTargetRef t;
      auto triple = LLVMGetTarget(m);
      if (LLVMGetTargetFromTriple(triple, &t, &reason))
        return 4;
      auto tm = LLVMCreateTargetMachine(
          t, triple, "apple-m1", "",
          level == 0   ? LLVMCodeGenLevelNone
          : level == 1 ? LLVMCodeGenLevelLess
          : level == 2 ? LLVMCodeGenLevelDefault
                       : LLVMCodeGenLevelAggressive,
          LLVMRelocPIC, LLVMCodeModelDefault);
      auto opts = LLVMCreatePassBuilderOptions();
      LLVMPassBuilderOptionsSetLoopVectorization(opts, level >= 2);
      LLVMPassBuilderOptionsSetSLPVectorization(opts, level >= 2);
      LLVMPassBuilderOptionsSetMergeFunctions(opts, true);
      std::string passes = std::string("default<O") + (size ? argv[1] : argv[1]) + ">";
      if (auto e = LLVMRunPasses(m, passes.c_str(), tm, opts)) {
        fprintf(stderr, "%s\n", LLVMGetErrorMessage(e));
        return 5;
      }
      LLVMDisposePassBuilderOptions(opts);
      ok = !LLVMTargetMachineEmitToMemoryBuffer(tm, m, LLVMObjectFile, &reason,
                                                &obj);
      LLVMDisposeTargetMachine(tm);
    } else
      ok = sg_try_llvm(m, &obj, &reason, level, size);
    usage(i1, c1);
    ti += i1 - i0;
    tc += c1 - c0;
    const char *base = strrchr(argv[k], '/');
    base = base ? base + 1 : argv[k];
    if (getenv("REPLAY_EACH"))
      printf("%.1f Mi\t%.2f ms\t%s\n", (i1 - i0) / 1e6, (c1 - c0) / 1e3, base);
    if (!ok) {
      printf("FAILED %s: %.300s\n", base, reason ? reason : "");
      bad++;
    }
    if (obj && strcmp(argv[3], "-")) {
      std::string out = std::string(argv[3]) + "/" + base + ".o";
      FILE *f = fopen(out.c_str(), "wb");
      if (!f)
        return 6;
      fwrite(LLVMGetBufferStart(obj), 1, LLVMGetBufferSize(obj), f);
      fclose(f);
    }
    if (obj)
      LLVMDisposeMemoryBuffer(obj);
    LLVMDisposeModule(m);
    LLVMDisposeMemoryBuffer(buf);
    LLVMContextDispose(ctx);
  }
  printf("total %s O%s: %d modules, %.1f M instructions, %.1f ms CPU, %d failed\n",
         argv[2], argv[1], argc - 4, ti / 1e6, tc / 1e3, bad);
  return bad != 0;
}
