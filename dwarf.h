#pragma once
#include <llvm/ADT/DenseMap.h>
#include <memory>

namespace llvm {
class Function;
class GlobalValue;
class Module;
class Value;
} // namespace llvm

namespace stogir {
// Read Rust's source metadata while the LLVM module still owns it. Code
// addresses and variable locations come exclusively from Stogir.
class DebugWriter {
  struct Unit;
  std::unique_ptr<Unit> unit;

public:
  DebugWriter(llvm::Module &, uint64_t);
  ~DebugWriter();
  void prepare(llvm::Function &,
               const llvm::DenseMap<const llvm::Value *, uint32_t> &);
  void finish(llvm::Function &, uint32_t);
  void publish(const llvm::DenseMap<const llvm::GlobalValue *, uint32_t> &);
};
} // namespace stogir
