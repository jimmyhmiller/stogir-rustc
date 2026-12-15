// Read the unoptimized bitcode saved by rustc. Use the compiler's own LLVM.
#include <cstdio>
#include <iostream>
#include <llvm-c/BitReader.h>
#include <llvm-c/Core.h>
#include <llvm/IR/Module.h>
#include <string>

int main() {
  std::string path;
  while (std::getline(std::cin, path)) {
    LLVMContextRef context = LLVMContextCreate();
    LLVMMemoryBufferRef buf = nullptr;
    LLVMModuleRef module = nullptr;
    char *error = nullptr;
    if (LLVMCreateMemoryBufferWithContentsOfFile(path.c_str(), &buf, &error) ||
        LLVMParseBitcodeInContext2(context, buf, &module)) {
      std::cerr << "Could not read " << path << ": "
                << (error ? error : "invalid bitcode") << '\n';
      return 1;
    }
    std::cout << llvm::unwrap(module)->getInstructionCount() << '\n';
    LLVMDisposeModule(module);
    LLVMDisposeMemoryBuffer(buf);
    LLVMContextDispose(context);
  }
  return !std::cin.eof() || !std::cout;
}
