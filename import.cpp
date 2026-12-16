#include "bridge.h"
#include "dwarf.h"
#include "ops.h"
#include <algorithm>
#include <chrono>
#include <cstdio>
#include <cstdlib>
#include <deque>
#include <llvm-c/Core.h>
#include <llvm/ADT/DenseMap.h>
#include <llvm/ADT/PostOrderIterator.h>
#include <llvm/ADT/SmallPtrSet.h>
#include <llvm/ADT/SmallVector.h>
#include <llvm/ADT/StringMap.h>
#include <llvm/Analysis/MemoryBuiltins.h>
#include <llvm/Analysis/VectorUtils.h>
#include <llvm/BinaryFormat/MachO.h>
#include <llvm/IR/Constants.h>
#include <llvm/IR/DebugInfoMetadata.h>
#include <llvm/IR/Function.h>
#include <llvm/IR/InlineAsm.h>
#include <llvm/IR/Instructions.h>
#include <llvm/IR/IntrinsicInst.h>
#include <llvm/IR/Intrinsics.h>
#include <llvm/IR/IntrinsicsAArch64.h>
#include <llvm/IR/Module.h>
#include <llvm/IR/Operator.h>
#include <llvm/Support/MathExtras.h>
#include <llvm/Support/raw_ostream.h>
#include <map>
#include <optional>
#include <stdexcept>
#include <string>
#include <vector>
using namespace llvm;
namespace {
using Clock = std::chrono::steady_clock;
using Id = uint32_t;
static constexpr Id none = UINT32_MAX;
[[noreturn]] void reject(const Twine &why) {
  throw std::runtime_error(why.str());
}
[[noreturn]] void unsupported(const Twine &why, const Value *v) {
  std::string desc;
  raw_string_ostream os(desc);
  os << why << ": ";
  v->print(os);
  reject(desc);
}
struct UnsupportedType : std::runtime_error {
  using std::runtime_error::runtime_error;
};
unsigned bits(Type *t) {
  if (t->isPointerTy() && t->getPointerAddressSpace() == 0)
    return 64;
  if (t->isIntegerTy() && t->getIntegerBitWidth() <= 64)
    return t->getIntegerBitWidth();
  if (t->isFloatTy())
    return 32;
  if (t->isDoubleTy())
    return 64;
  std::string desc;
  raw_string_ostream os(desc);
  t->print(os);
  throw UnsupportedType("type " + desc);
}
unsigned ty(Type *t) {
  if (t->isVoidTy())
    return T_VOID;
  if (t->isFloatTy())
    return T_F32;
  if (t->isDoubleTy())
    return T_F64;
  if (t->isIntegerTy(128))
    return T_I128;
  bits(t);
  return T_I64;
}
bool pairTy(Type *t) {
  return t->isArrayTy() && t->getArrayNumElements() == 2 &&
         t->getArrayElementType()->isIntegerTy(64);
}
// Rust compares small fixed arrays by loading their exact byte length.
// Keep padding out of these values. The remaining scalar operations still
// require supported widths, including when a value crosses the ABI.
bool partialPair(Type *t) {
  if (!t->isIntegerTy())
    return false;
  auto w = t->getIntegerBitWidth();
  return w > 64 && w < 128 && w % 8 == 0;
}
Type *pairElement(Type *t, unsigned n) {
  return t->isArrayTy() ? t->getArrayElementType() : t->getStructElementType(n);
}
bool resultPair(Type *t) {
  if (pairTy(t))
    return true;
  if (auto *s = dyn_cast<StructType>(t); s && s->getNumElements() == 2) {
    auto word = [](Type *e) {
      return (e->isPointerTy() && e->getPointerAddressSpace() == 0) ||
             (e->isIntegerTy() && e->getIntegerBitWidth() <= 64) ||
             e->isFloatTy() || e->isDoubleTy();
    };
    return word(s->getElementType(0)) && word(s->getElementType(1));
  }
  return false;
}
// The elements of a type that goes to and from functions as that many floating
// registers, all together: a vector, or up to four reals or vectors as C
// passes a record of them. None of any other type.
SmallVector<Type *, 4> grouped(Type *t) {
  unsigned n = 1;
  auto *e = t;
  if (auto *array = dyn_cast<ArrayType>(t)) {
    n = array->getNumElements();
    e = array->getElementType();
  } else if (!t->isVectorTy())
    return {};
  bool fits = e->isFloatTy() || e->isDoubleTy();
  if (auto *v = dyn_cast<FixedVectorType>(e)) {
    auto size = v->getPrimitiveSizeInBits().getFixedValue();
    fits = size == 64 || size == 128;
  }
  if (!fits || n < 1 || n > 4)
    return {};
  return SmallVector<Type *, 4>(n, e);
}
unsigned abi(Type *t, bool sx) {
  if (t->isPointerTy() || t->isFloatingPointTy() || t->isVoidTy() ||
      t->isIntegerTy(128))
    return 0;
  unsigned w = bits(t);
  // The Darwin PCS promotes byte-sized aggregates carried as i40, i48
  // or i56 to one integer word. Mask off the padding at the use site.
  if (w == 64 || w == 56 || w == 48 || w == 40)
    return 0;
  if (w == 24)
    return 3 << 24;
  if (w != 32 && w != 16 && w != 8 && w != 1)
    reject("unusual integer ABI");
  return ((w == 32 ? 3 : w == 16 ? 2 : 1) << 24) | (sx ? 0x8000 : 0);
}
void checkABI(AttributeList attrs, unsigned n) {
  for (unsigned i = 0; i < n; i++)
    for (auto k :
         {Attribute::ByVal, Attribute::ByRef, Attribute::InAlloca,
          Attribute::Preallocated, Attribute::Nest, Attribute::SwiftSelf,
          Attribute::SwiftError, Attribute::SwiftAsync, Attribute::InReg})
      if (attrs.hasParamAttr(i, k))
        reject("special parameter ABI");
  if (attrs.hasFnAttr(Attribute::ReturnsTwice))
    reject("returns_twice");
}
// An AArch64 instruction among those that do an operation on vectors: its code
// without registers, which operand or earlier result it changes, if any, which
// it reads, and what a constant adds to the code (tools/neon.py).
struct Step {
  uint32_t code;
  int8_t changed, n, m, a;
  int32_t by;
};
struct Packed {
  const char *name;
  uint8_t args, low, high, count;
  Step steps[4];
};
const Packed packs[] = {
#include "neon.inc"
};
const Packed *pack(StringRef name) {
  auto *at = llvm::lower_bound(
      packs, name, [](auto &p, StringRef n) { return StringRef(p.name) < n; });
  return at != std::end(packs) && at->name == name ? at : nullptr;
}
struct Fixup {
  size_t off;
  Id target;
  int64_t add;
};
// What a call's action says to the optimizer besides its landing pad's
// (cir/cir.ops): it cannot throw; it throws on from a cleanup.
constexpr unsigned CallQuiet = 8, CallResumes = 16;
struct Import {
  // What else is missing from a module that has been declined, for the survey
  // (SG_SURVEY): each fault is noted, zero stands in for what it should have
  // made, and nothing is compiled.
  std::vector<std::string> *faults = nullptr;
  template <class F> void attempt(F &&work) {
    if (!faults)
      return work();
    try {
      work();
    } catch (const std::exception &e) {
      faults->push_back(e.what());
    }
  }
  // Fixed-size vectors are lists of scalar CIR values. Integer and pointer
  // lanes use canonical I64. Floating lanes retain their F32/F64 types,
  // including the bit patterns of NaNs, subnormals and negative zero.
  using Lanes = SmallVector<Id, 16>;
  const DataLayout &dl;
  // Whether this is for AArch64, whose vector instructions are in `packs`.
  bool arm;
  uint64_t h;
  int level;
  std::deque<std::string> names;
  DenseMap<const GlobalValue *, Id> globals;
  StringMap<Id> libCalls;
  std::map<std::pair<std::string, std::string>, std::pair<unsigned, int64_t>>
      sections;
  SmallVector<std::pair<Id, Id>> threadVariables;
  // What stays though nothing here refers to it, and what the linker is to
  // keep as well.
  SmallPtrSet<const GlobalValue *, 32> kept, retained;
  SmallPtrSet<const GlobalValue *, 2> lists;
  std::unique_ptr<stogir::DebugWriter> debug;
  DenseMap<const BasicBlock *, Id> blocks;
  DenseMap<const Value *, Id> vals, high;
  Id va = none;
  Id resume = none;
  DenseMap<const BasicBlock *, Id> exceptionVars;
  SmallPtrSet<const MemCpyInst *, 8> directCopies;
  SmallPtrSet<const InvokeInst *, 8> plainInvokes;
  SmallPtrSet<const BasicBlock *, 8> trapped;
  DenseMap<const Function *, bool> noUnwind;
  uint64_t nfun = 0, ninst = 0;
  double gen = 0;
  Import(Module &m, int l, int size)
      : dl(m.getDataLayout()), arm(m.getTargetTriple().isAArch64()),
        h(sg_create(l, size)), level(l) {}
  ~Import() { sg_release(h); }

  // Rust often attaches a personality even to a leaf with no exception
  // edges. Prove no-throw through local wrappers as well as their leaves.
  // An external definition, recursive cycle or unknown operation keeps
  // the invoke and its original cleanup edge.
  bool cannotUnwind(const CallBase &call, unsigned depth = 0) {
    if (call.doesNotThrow())
      return true;
    auto *fn = call.getCalledFunction();
    if (!fn || !fn->hasLocalLinkage() || fn->isDeclaration() || depth >= 64)
      return false;
    auto [it, inserted] = noUnwind.try_emplace(fn, false);
    if (!inserted)
      return it->second;
    for (const auto &block : *fn)
      for (const auto &inst : block) {
        if (auto *other = dyn_cast<CallBase>(&inst)) {
          if (!cannotUnwind(*other, depth + 1))
            return false;
        } else if (inst.mayThrow())
          return false;
      }
    noUnwind[fn] = true;
    return true;
  }

  // Rust materializes value-typed constant arrays on the stack before
  // indexing them. If the copy completely initializes a private slot and
  // only its contents are observed, use the original immutable address
  // when lowering to CIR. Never change the LLVM module used for fallback.
  const GlobalVariable *constantStorage(AllocaInst &slot, uint64_t bytes) {
    const MemCpyInst *init = nullptr;
    SmallVector<const Value *> addresses{&slot};
    SmallVector<const LoadInst *> reads;
    while (!addresses.empty()) {
      const Value *address = addresses.pop_back_val();
      for (const User *use : address->users()) {
        if (isa<LifetimeIntrinsic>(use))
          continue;
        if (auto *gep = dyn_cast<GetElementPtrInst>(use);
            gep && gep->isInBounds() && gep->getPointerOperand() == address) {
          addresses.push_back(gep);
        } else if (auto *load = dyn_cast<LoadInst>(use);
                   load && load->isSimple()) {
          reads.push_back(load);
        } else if (auto *copy = dyn_cast<MemCpyInst>(use);
                   copy && !init && address == &slot && !copy->isVolatile() &&
                   copy->getRawDest() == &slot &&
                   isa<ConstantInt>(copy->getLength()) &&
                   cast<ConstantInt>(copy->getLength())->equalsInt(bytes)) {
          init = copy;
        } else {
          return nullptr;
        }
      }
    }
    if (!init || reads.empty())
      return nullptr;
    auto *source = dyn_cast<GlobalVariable>(init->getRawSource());
    if (!source || !source->isConstant() || !source->hasLocalLinkage() ||
        !source->hasInitializer() || source->isExternallyInitialized() ||
        source->getAlign().value_or(
            dl.getABITypeAlign(source->getValueType())) < slot.getAlign() ||
        dl.getTypeAllocSize(source->getValueType()) != bytes)
      return nullptr;
    // Prove dominance on straight-line paths, including through bounds
    // checks. A merge or loop outside this proof keeps the original copy.
    for (const LoadInst *read : reads) {
      const BasicBlock *block = read->getParent();
      unsigned left = slot.getFunction()->size();
      while (block != init->getParent()) {
        block = block->getSinglePredecessor();
        if (!block || !left--)
          return nullptr;
      }
      if (block == read->getParent() && !init->comesBefore(read))
        return nullptr;
    }
    directCopies.insert(init);
    return source;
  }
  unsigned privateID = 0;
  int8_t *saveName(StringRef name) {
    names.push_back(name.str());
    return reinterpret_cast<int8_t *>(names.back().data());
  }
  std::string privateName(const Module &m) {
    std::string name;
    do {
      name = ".sg.local." + std::to_string(privateID++);
    } while (m.getNamedValue(name));
    return name;
  }
  int64_t section(StringRef segment, StringRef name, unsigned flags) {
    auto [it, added] = sections.try_emplace({segment.str(), name.str()});
    if (added)
      it->second = {flags,
                    sg_section(h, saveName(segment), saveName(name), flags)};
    if (it->second.first != flags)
      reject("conflicting section attributes");
    return it->second.second;
  }
  // llvm.used is linker retention metadata. It is not a data table in
  // the output file. Preserve its elements even with -dead_strip.
  // llvm.compiler.used asks only the compiler to keep what it names.
  void collectUsed(Module &m, StringRef name) {
    auto *used = m.getGlobalVariable(name, true);
    if (!used)
      return;
    lists.insert(used);
    if (!used->hasAppendingLinkage() || used->getSection() != "llvm.metadata" ||
        !used->hasInitializer() || !used->use_empty())
      reject("unexpected " + name);
    auto *list = dyn_cast<ConstantArray>(used->getInitializer());
    if (!list)
      reject("unexpected " + name + " list");
    for (const auto &item : list->operands()) {
      auto *g = dyn_cast<GlobalValue>(item.get());
      if (!g || g->isDeclarationForLinker())
        reject("unexpected " + name + " element");
      kept.insert(g);
      if (name == "llvm.used")
        retained.insert(g);
    }
  }
  int64_t dataSection(const GlobalVariable &g) {
    if (g.getSection() == "__DATA,__mod_init_func,mod_init_funcs" &&
        !g.isThreadLocal() && g.getValueType()->isPointerTy() &&
        g.getAlign().value_or(dl.getABITypeAlign(g.getValueType())).value() >=
            8)
      return section("__DATA", "__mod_init_func",
                     MachO::S_MOD_INIT_FUNC_POINTERS);
    SmallVector<StringRef, 4> spec;
    g.getSection().split(spec, ',');
    if (spec.size() < 2 || spec.size() > 4 || spec[0] != "__DATA" ||
        spec[1].empty() || spec[1].size() > 16 || spec[1].contains('\0') ||
        spec[1].starts_with("__") || g.isThreadLocal() ||
        !dl.getTypeAllocSize(g.getValueType()))
      reject(Twine("data section: ") + g.getSection());
    unsigned flags = MachO::S_REGULAR;
    if (spec.size() >= 3 && spec[2] != "regular")
      reject(Twine("section type: ") + g.getSection());
    if (spec.size() == 4) {
      if (spec[3] != "no_dead_strip")
        reject(Twine("section attribute: ") + g.getSection());
      flags |= MachO::S_ATTR_NO_DEAD_STRIP;
    }
    return section(spec[0], spec[1], flags);
  }
  void declare(GlobalValue &g) {
    if (lists.contains(&g))
      return;
    bool startup =
        isa<Function>(g) &&
        g.getSection() == "__TEXT,__text_startup,regular,pure_instructions";
    // Of a weak definition the linker keeps one, not always this.
    bool weak = g.isWeakForLinker() && !g.hasCommonLinkage();
    if ((!g.hasLocalLinkage() && !g.hasExternalLinkage() && !weak) ||
        g.getAddressSpace() ||
        (g.hasSection() &&
         (g.isDeclaration() || (!isa<GlobalVariable>(g) && !startup))) ||
        g.hasComdat() || (!g.hasName() && !g.hasLocalLinkage()) ||
        g.hasProtectedVisibility())
      reject(Twine("linkage/section: ") + g.getName());
    StringRef name = g.getName();
    std::string generated;
    if (!g.hasName()) {
      generated = privateName(*g.getParent());
      name = generated;
    }
    // Linker-synthesized Mach-O section boundary names are literal and
    // have no leading underscore. Rust uses them for distributed slices.
    bool literal = name.starts_with("\1section$start$") ||
                   name.starts_with("\1section$end$");
    if (literal && g.isDeclaration() && isa<GlobalVariable>(g))
      name = name.drop_front();
    else if (name.starts_with("\1_"))
      name = name.drop_front(2);
    if (name.empty() || name.contains('\0') || name.starts_with("\1") ||
        name.starts_with("llvm."))
      reject(Twine("symbol: ") + name);
    // Keep LLVM private definitions distinct from internal linkage. Only
    // the latter should survive as local names in the final symbol table.
    uint8_t visibility = g.hasPrivateLinkage()     ? 3
                         : g.hasHiddenVisibility() ? 2
                                                   : 0;
    if (literal)
      visibility |= 8;
    if (retained.contains(&g))
      visibility |= 16;
    if (g.isThreadLocal()) {
      if (!isa<GlobalVariable>(g))
        reject("TLS alias");
      for (auto *user : g.users()) {
        auto *call = dyn_cast<IntrinsicInst>(user);
        if (!call || call->getIntrinsicID() != Intrinsic::threadlocal_address ||
            call->getArgOperand(0) != &g)
          unsupported("direct use of TLS descriptor", user);
      }
      visibility |= 4;
    }
    globals[&g] = sg_sym(h, saveName(name),
                         g.hasLocalLinkage() ? 0
                         : weak              ? 2
                                             : 1,
                         visibility);
  }
  // What rustc promises of a function's pointer parameters. A reference is the
  // only way to its memory while the function runs, if anything changes that
  // (noalias); a shared one to what has no cell in it is never written through
  // either, so nothing changes it at all. And a callee may be known to keep
  // nothing that can be written through once it has returned.
  void promises(const Function &fn) {
    uint64_t sole = 0, unwritten = 0, letsGo = 0;
    unsigned at = 0;
    for (auto &a : fn.args()) {
      if (at >= 64)
        break;
      uint64_t bit = uint64_t(1) << at;
      auto parts = grouped(a.getType()).size();
      at += pairTy(a.getType()) ? 2 : parts ? parts : 1;
      if (!a.getType()->isPointerTy())
        continue;
      if (a.hasNoAliasAttr()) {
        sole |= bit;
        if (a.onlyReadsMemory())
          unwritten |= bit;
      }
      auto info =
          fn.getAttributes().getParamAttrs(a.getArgNo()).getCaptureInfo();
      if (!capturesFullProvenance(info.getOtherComponents()) &&
          !capturesFullProvenance(info.getRetComponents()))
        letsGo |= bit;
    }
    if (sole || letsGo)
      sg_promises(h, sym(&fn), sole, unwritten, letsGo);
  }
  Id sym(const GlobalValue *g) {
    auto it = globals.find(g);
    if (it == globals.end() && faults)
      return globals[g] =
                 sg_sym(h, saveName(privateName(*g->getParent())), 1, 0);
    if (it == globals.end())
      unsupported("unknown global", g);
    return it->second;
  }
  std::pair<Id, uint64_t> address(const Constant *c) {
    if (!c->getType()->isPointerTy() || c->getType()->getPointerAddressSpace())
      unsupported("non-default pointer", c);
    APInt offs(64, 0);
    auto *base = c->stripAndAccumulateConstantOffsets(dl, offs, true);
    if (auto *g = dyn_cast<GlobalValue>(base))
      return {sym(g), offs.getZExtValue()};
    if (isa<ConstantPointerNull>(base))
      return {none, offs.getZExtValue()};
    if (auto *e = dyn_cast<ConstantExpr>(base);
        e && e->getOpcode() == Instruction::IntToPtr)
      if (auto *i = dyn_cast<ConstantInt>(e->getOperand(0)))
        return {none, i->getValue().zextOrTrunc(64).getZExtValue() +
                          offs.getZExtValue()};
    unsupported("constant pointer", c);
  }
  void init(Constant *c, size_t off, std::vector<uint8_t> &bytes,
            std::vector<Fixup> &rels) {
    Type *t = c->getType();
    // LLVM permits a concrete refinement of undef and poison. The destination
    // has been zero-initialized, including unspecified layout padding.
    if (c->isNullValue() || isa<UndefValue>(c))
      return;
    if (t->isPointerTy()) {
      auto [s, a] = address(c);
      if (s != none)
        rels.push_back({off, s, int64_t(a)});
      else
        memcpy(bytes.data() + off, &a, 8);
    } else if (auto *cd = dyn_cast<ConstantDataSequential>(c)) {
      auto raw = cd->getRawDataValues();
      if (raw.size() != dl.getTypeStoreSize(t))
        unsupported("packed data", c);
      memcpy(bytes.data() + off, raw.data(), raw.size());
    } else if (auto *s = dyn_cast<StructType>(t)) {
      auto *layout = dl.getStructLayout(s);
      for (unsigned i = 0; i < s->getNumElements(); ++i)
        init(c->getAggregateElement(i), off + layout->getElementOffset(i),
             bytes, rels);
    } else if (auto *a = dyn_cast<ArrayType>(t)) {
      size_t stride = dl.getTypeAllocSize(a->getElementType());
      for (size_t i = 0; i < a->getNumElements(); ++i)
        init(c->getAggregateElement(unsigned(i)), off + i * stride, bytes,
             rels);
    } else if (auto *ci = dyn_cast<ConstantInt>(c)) {
      if (t->isIntegerTy(128))
        memcpy(bytes.data() + off, ci->getValue().getRawData(), 16);
      else {
        bits(t);
        auto x = ci->getZExtValue();
        memcpy(bytes.data() + off, &x, dl.getTypeStoreSize(t));
      }
    } else if (auto *cf = dyn_cast<ConstantFP>(c)) {
      bits(t);
      auto x = cf->getValueAPF().bitcastToAPInt().getZExtValue();
      memcpy(bytes.data() + off, &x, dl.getTypeStoreSize(t));
    } else
      unsupported("initializer", c);
  }
  void global(GlobalVariable &g) {
    if (lists.contains(&g))
      return;
    if (g.isExternallyInitialized())
      reject("externally initialized data");
    if (!g.hasInitializer())
      return;
    auto *t = g.getValueType();
    if (!t->isSized() || t->isScalableTy())
      reject("non-static global size");
    // Even a zero-sized static needs a defined, correctly aligned address.
    size_t size = std::max<size_t>(1, dl.getTypeAllocSize(t));
    size_t align = g.getAlign().value_or(dl.getABITypeAlign(t)).value();
    auto *c = g.getInitializer();
    if (!g.hasSection() && !g.isThreadLocal() && !g.isConstant() &&
        c->isNullValue()) {
      sg_data(h, sym(&g), 5, nullptr, size, align);
      return;
    }
    std::vector<uint8_t> bytes(size);
    std::vector<Fixup> rels;
    init(c, 0, bytes, rels);
    int64_t sect = g.isConstant() ? (rels.empty() ? 1 : 4) : 3;
    if (g.hasSection())
      sect = dataSection(g);
    Id storage = sym(&g);
    if (g.isThreadLocal()) {
      sect = section("__DATA", "__thread_data", MachO::S_THREAD_LOCAL_REGULAR);
      storage = sg_sym(h, saveName(privateName(*g.getParent())), 0, 3);
      threadVariables.emplace_back(sym(&g), storage);
    }
    auto base = sg_data(h, storage, sect, bytes.data(), size, align);
    if (g.isConstant() && !g.isThreadLocal() && g.hasDefinitiveInitializer()) {
      llvm::sort(rels, [](auto &a, auto &b) { return a.off < b.off; });
      SmallVector<int64_t> addresses, targets, plus;
      for (auto &r : rels) {
        addresses.push_back(r.off);
        targets.push_back(r.target);
        plus.push_back(r.add);
      }
      sg_constant(h, storage, bytes.data(), size, addresses.data(),
                  targets.data(), plus.data(), addresses.size(),
                  g.hasLocalLinkage() && !g.hasAtLeastLocalUnnamedAddr());
    }
    for (auto &r : rels)
      sg_reloc(h, sect, base + r.off, r.target, r.add);
  }
  void defineThreadVariables(Module &m) {
    if (threadVariables.empty())
      return;
    auto sect =
        section("__DATA", "__thread_vars", MachO::S_THREAD_LOCAL_VARIABLES);
    auto *fn = m.getNamedValue("_tlv_bootstrap");
    if (fn && (!fn->isDeclaration() || !fn->hasExternalLinkage()))
      reject("conflicting thread bootstrap");
    Id bootstrap = fn ? sym(fn) : sg_sym(h, saveName("_tlv_bootstrap"), 1, 0);
    // Keep descriptors undefined during selection so both code generators
    // issue indirect page loads, even for module-local definitions. The
    // writer uses TLVP relocations for those loads. Dyld supplies the key.
    for (auto [descriptor, storage] : threadVariables) {
      uint8_t fields[24] = {};
      auto off = sg_data(h, descriptor, sect, fields, sizeof fields, 8);
      sg_reloc(h, sect, off, bootstrap, 0);
      sg_reloc(h, sect, off + 16, storage, 0);
    }
  }
  Id emit(int op, unsigned type, Id x = none, Id y = none, Id z = none,
          int64_t imm = 0, int64_t imm2 = 0) {
    return sg_emit(h, op, type, x, y, z, imm, imm2);
  }
  Id icon(uint64_t x) { return sg_literal(h, T_I64, x); }
  Id asSigned(Id x, unsigned w) {
    return w == 64 ? x : emit(OP_SEXT, T_I64, x, none, none, w);
  }
  Id norm(Id x, unsigned w) {
    return w == 64 ? x : emit(OP_ZEXT, T_I64, x, none, none, w);
  }
  // LLVM may leave differences of addresses as constant expressions
  // even when the linker symbol cancels out. Evaluate only linear i64
  // expressions. Unsigned coefficients implement wrapping arithmetic.
  uint64_t linear(const Constant *c, uint64_t factor,
                  DenseMap<Id, uint64_t> &terms) {
    if (!c->getType()->isIntegerTy(64))
      unsupported("constant width", c);
    if (auto *i = dyn_cast<ConstantInt>(c))
      return i->getZExtValue() * factor;
    if (auto *e = dyn_cast<ConstantExpr>(c)) {
      switch (e->getOpcode()) {
      case Instruction::PtrToInt: {
        auto [sym, off] = address(e->getOperand(0));
        if (sym != none)
          terms[sym] += factor;
        return off * factor;
      }
      case Instruction::Add:
      case Instruction::Sub: {
        auto lhs = linear(e->getOperand(0), factor, terms);
        return lhs +
               linear(e->getOperand(1),
                      e->getOpcode() == Instruction::Add ? factor : -factor,
                      terms);
      }
      }
    }
    unsupported("integer constant expression", c);
  }
  Id standIn(const Value *v) {
    auto *t = v->getType()->getScalarType();
    return high[v] = sg_literal(h,
                                t->isFloatTy()        ? T_F32
                                : t->isDoubleTy()     ? T_F64
                                : t->isIntegerTy(128) ? T_I128
                                                      : T_I64,
                                0);
  }
  Id val(const Value *v) {
    auto it = vals.find(v);
    if (it != vals.end())
      return it->second;
    auto *c = dyn_cast<Constant>(v);
    if (!c && faults)
      return standIn(v);
    if (!c)
      unsupported("unmapped value", v);
    auto *t = c->getType();
    Id x;
    if (resultPair(t)) {
      auto lo = val(c->getAggregateElement(0u));
      auto hi = val(c->getAggregateElement(1u));
      x = lo;
      high[v] = hi;
    } else if (isa<UndefValue>(c))
      x = sg_literal(h, ty(t), 0);
    else if (auto *ci = dyn_cast<ConstantInt>(c);
             ci && (t->isIntegerTy(128) || partialPair(t))) {
      const auto *words = ci->getValue().getRawData();
      x = sg_wide_literal(h, words[0], words[1]);
    } else if (auto *ci = dyn_cast<ConstantInt>(c)) {
      bits(t);
      x = icon(ci->getZExtValue());
    } else if (auto *cf = dyn_cast<ConstantFP>(c))
      x = sg_literal(h, ty(t),
                     cf->getValueAPF().bitcastToAPInt().getZExtValue());
    else if (t->isPointerTy()) {
      auto [s, a] = address(c);
      x = s == none ? icon(a) : sg_addr(h, s, int64_t(a));
    } else if (isa<ConstantExpr>(c) && t->isIntegerTy(64)) {
      DenseMap<Id, uint64_t> terms;
      uint64_t off = linear(c, 1, terms);
      Id base = none, subtract = none;
      for (auto [sym, coeff] : terms) {
        if (!coeff)
          continue;
        if (coeff == UINT64_MAX && subtract == none) {
          subtract = sym;
          continue;
        }
        if (coeff != 1 || base != none)
          unsupported("non-relocatable integer", c);
        base = sym;
      }
      x = base == none ? icon(off) : sg_addr(h, base, int64_t(off));
      // The linker can synthesize section boundaries in different atoms.
      // Their difference is a computation, not an address constant. Never
      // share its instruction across blocks without a dominance proof.
      if (subtract != none)
        return emit(OP_SUB, T_I64, x, sg_addr(h, subtract, 0));
    } else
      unsupported("constant", c);
    vals[v] = x;
    return x;
  }
  Id upper(const Value *v) {
    if (isa<Constant>(v))
      val(v);
    auto it = high.find(v);
    if (it == high.end() && faults)
      return standIn(v);
    if (it == high.end())
      unsupported("pair missing second half", v);
    return it->second;
  }
  void returns(SmallVector<Id, 4> parts) {
    sg_returns(h, parts.size(), parts.data());
  }
  Id signedVal(Value *v) { return asSigned(val(v), bits(v->getType())); }
  Id integer(BinaryOperator &b) {
    static const int table[] = {OP_ADD,  0,       OP_SUB,  0,       OP_MUL,
                                0,       OP_UDIV, OP_SDIV, 0,       OP_UREM,
                                OP_SREM, 0,       OP_SHL,  OP_LSHR, OP_ASHR,
                                OP_AND,  OP_OR,   OP_XOR};
    static_assert(Instruction::Xor - Instruction::Add + 1 == std::size(table));
    auto op = b.getOpcode();
    if (op < Instruction::Add || op > Instruction::Xor ||
        !table[op - Instruction::Add])
      unsupported("integer op", &b);
    auto x = val(b.getOperand(0));
    auto *rhs = b.getOperand(1);
    // The low w bits of a sum or difference are independent of the high
    // bits of the operands. Preserve negative immediates so i32 addition
    // by -1 can select a subtract even when a store removes the final mask.
    auto *constant = dyn_cast<ConstantInt>(rhs);
    Id y = constant && constant->getBitWidth() < 64 &&
                   (op == Instruction::Add || op == Instruction::Sub)
               ? icon(constant->getSExtValue())
               : val(rhs);
    if (b.getType()->isIntegerTy(128)) {
      if (b.isShift())
        y = emit(OP_LO, T_I64, y);
      return emit(table[op - Instruction::Add], T_I128, x, y);
    }
    unsigned w = bits(b.getType());
    if (op == Instruction::AShr || op == Instruction::SDiv ||
        op == Instruction::SRem)
      x = asSigned(x, w);
    if (op == Instruction::SDiv || op == Instruction::SRem)
      y = asSigned(y, w);
    Id z = emit(table[op - Instruction::Add], T_I64, x, y);
    return op == Instruction::And || op == Instruction::Or ||
                   op == Instruction::Xor || op == Instruction::LShr ||
                   op == Instruction::UDiv || op == Instruction::URem
               ? z
               : norm(z, w);
  }
  // A full 128 x 128 unsigned product overflows if any non-negative term
  // above bit 127 is nonzero, or if a carry escapes the middle word.
  Id checkedMul128(CallBase &c, Id x, Id y) {
    Id xl = emit(OP_LO, T_I64, x), xh = emit(OP_HI, T_I64, x);
    Id yl = emit(OP_LO, T_I64, y), yh = emit(OP_HI, T_I64, y);
    auto op = [&](int k, Id a, Id b) { return emit(k, T_I64, a, b); };
    auto ne = [&](Id a) { return emit(OP_ICMP, T_I64, a, icon(0), none, 1); };
    auto ult = [&](Id a, Id b) { return emit(OP_ICMP, T_I64, a, b, none, 6); };
    Id top = op(OP_AND, ne(xh), ne(yh));
    Id cross = ne(op(OP_OR, op(OP_UMULH, xl, yh), op(OP_UMULH, xh, yl)));
    Id mid = op(OP_UMULH, xl, yl);
    Id s1 = op(OP_ADD, mid, op(OP_MUL, xl, yh));
    Id s2 = op(OP_ADD, s1, op(OP_MUL, xh, yl));
    high[&c] =
        op(OP_OR, op(OP_OR, top, cross), op(OP_OR, ult(s1, mid), ult(s2, s1)));
    return emit(OP_PAIR, T_I128, op(OP_MUL, xl, yl), s2);
  }
  Id checkedScalar(CallBase &c, Id x, Id y, unsigned w, bool mul, bool sub,
                   bool sign, bool sat) {
    if (mul && w > 32 && w != 64)
      unsupported("multiply overflow width", &c);
    if (sign) {
      x = asSigned(x, w);
      y = asSigned(y, w);
    }
    Id r = norm(emit(mul ? OP_MUL : sub ? OP_SUB : OP_ADD, T_I64, x, y), w);
    Id carry = emit(mul   ? OP_MULO
                    : sub ? OP_SUBO
                          : OP_ADDO,
                    T_I64, x, y, none, w, sign);
    if (!sat) {
      high[&c] = carry;
      return r;
    }
    Id lim;
    if (sign) {
      uint64_t top = uint64_t(1) << (w - 1);
      Id neg = emit(OP_ICMP, T_I64, x, icon(0), none, 2);
      lim = emit(OP_SELECT, T_I64, neg, icon(top), icon(top - 1));
    } else
      lim = icon(sub ? 0 : UINT64_MAX >> (64 - w));
    return emit(OP_SELECT, T_I64, carry, lim, r);
  }
  Id checkedWide(CallBase &c, Id x, Id y, bool mul, bool sub, bool sign,
                 bool sat) {
    const Id zero = sg_wide_literal(h, 0, 0);
    auto negative = [&](Id v) {
      return emit(OP_ICMP, T_I64, v, zero, none, 2);
    };
    auto choose = [&](Id flag, Id a, Id b) {
      return emit(OP_SELECT, T_I128, flag, a, b);
    };
    const Id min = sg_wide_literal(h, 0, uint64_t(1) << 63);
    const Id max = sg_wide_literal(h, UINT64_MAX, INT64_MAX);
    if (mul) {
      if (!sign)
        return checkedMul128(c, x, y);
      // Multiply magnitudes as unsigned words, including |i128::MIN|.
      // Negative products have one extra representable magnitude.
      Id sx = negative(x), sy = negative(y), neg = emit(OP_XOR, T_I64, sx, sy);
      Id ax = choose(sx, emit(OP_NEG, T_I128, x), x);
      Id ay = choose(sy, emit(OP_NEG, T_I128, y), y);
      Id mag = checkedMul128(c, ax, ay);
      Id large = emit(OP_ICMP, T_I64, mag, choose(neg, min, max), none, 8);
      high[&c] = emit(OP_OR, T_I64, high.at(&c), large);
      return choose(neg, emit(OP_NEG, T_I128, mag), mag);
    }
    Id r = emit(sub ? OP_SUB : OP_ADD, T_I128, x, y);
    Id overflow, limit = none;
    if (sign) {
      Id sx = negative(x), sy = negative(y);
      Id different = emit(OP_XOR, T_I64, sx, sy);
      Id changed = emit(OP_XOR, T_I64, sx, negative(r));
      overflow =
          emit(OP_AND, T_I64, changed,
               sub ? different : emit(OP_XOR, T_I64, different, icon(1)));
      if (sat)
        limit = choose(sx, min, max);
    } else {
      overflow = sub ? emit(OP_ICMP, T_I64, x, y, none, 6)
                     : emit(OP_ICMP, T_I64, r, x, none, 6);
      if (sat)
        limit = sub ? zero : sg_wide_literal(h, UINT64_MAX, UINT64_MAX);
    }
    if (sat)
      return choose(overflow, limit, r);
    high[&c] = overflow;
    return r;
  }
  // ThinLTO sometimes deduplicates identical drop glue with a hidden
  // alias. This does not cause a function pointer to escape as long as
  // the alias itself is used only as the callee of direct fastcc calls.
  static bool directFastUses(const GlobalValue &g) {
    for (const Use &use : g.uses()) {
      if (auto *call = dyn_cast<CallBase>(use.getUser())) {
        if (!call->isCallee(&use) ||
            call->getCallingConv() != CallingConv::Fast ||
            call->getFunctionType() != g.getValueType())
          return false;
        continue;
      }
      auto *alias = dyn_cast<GlobalAlias>(use.getUser());
      if (!isa<Function>(g) || !alias || alias->getAliasee() != &g ||
          alias->getValueType() != g.getValueType() ||
          !(alias->hasLocalLinkage() || alias->hasHiddenVisibility()) ||
          !directFastUses(*alias))
        return false;
    }
    return true;
  }

  // AArch64ISelLowering::CCAssignFnForCall uses DarwinPCS for both
  // fastcc and C. rustc's default target machine does not guarantee tail
  // calls. ThinLTO promotes helpers to hidden symbols between CGUs.
  static bool darwinFast(const Function *fn) {
    return fn && fn->getCallingConv() == CallingConv::Fast &&
           (fn->hasLocalLinkage() || fn->hasHiddenVisibility()) &&
           !fn->isVarArg() && (!fn->hasAddressTaken() || directFastUses(*fn));
  }

  // The pinned Rust personality implements a cleanup, a negative filter
  // (panic while unwinding), or a catch-all. It always installs a null
  // selector. Other clauses must be passed to LLVM without modification.
  static unsigned ehAction(const LandingPadInst &pad) {
    auto *t = pad.getType();
    if (!resultPair(t) || !pairElement(t, 0)->isPointerTy() ||
        !pairElement(t, 1)->isIntegerTy(32))
      unsupported("landing pad result", &pad);
    if (pad.isCleanup() && pad.getNumClauses() == 0)
      return 1;
    // When a cleanup and a catch-all share a landing pad, the catch
    // action still terminates the search phase. Both use this same pad.
    if (pad.getNumClauses() == 1) {
      auto *clause = pad.getClause(0);
      if (pad.isFilter(0) && clause->getType()->getArrayNumElements() == 0)
        return 2;
      if (pad.isCatch(0) && isa<ConstantPointerNull>(clause))
        return 3;
    }
    unsupported("landing pad clauses", &pad);
  }

  // A tied input/output register in an assembly template consisting
  // solely of a comment preserves the input bits. Preserve the compiler
  // memory barrier too. Reject any executable text or extra operands.
  Id current = none;
  void position(Id block) {
    current = block;
    sg_position(h, block);
  }
  void wideSwitch(SwitchInst &sw) {
    // Partition by the high word. The low-word switches all have one
    // predecessor, so outgoing PHI operands come from the original block.
    struct Group {
      SmallVector<uint64_t, 4> keys;
      SmallVector<Id, 4> targets;
    };
    std::map<uint64_t, Group> groups;
    for (auto c : sw.cases()) {
      const auto *words = c.getCaseValue()->getValue().getRawData();
      auto &g = groups[words[1]];
      g.keys.push_back(words[0]);
      g.targets.push_back(blocks.at(c.getCaseSuccessor()));
    }
    Id entry = current, other = blocks.at(sw.getDefaultDest());
    if (groups.empty()) {
      sg_branch(h, other);
      return;
    }
    Id x = val(sw.getCondition());
    Id hi = emit(OP_HI, T_I64, x), lo = emit(OP_LO, T_I64, x);
    SmallVector<uint64_t> keys;
    SmallVector<Id> targets;
    for (auto &g : groups) {
      keys.push_back(g.first);
      targets.push_back(sg_block(h));
    }
    sg_switchbr(h, hi, other, keys.size(), keys.data(), targets.data());
    for (size_t i = 0; i < keys.size(); ++i) {
      position(targets[i]);
      auto &g = groups.at(keys[i]);
      sg_switchbr(h, lo, other, g.keys.size(), g.keys.data(), g.targets.data());
    }
    // Only the PHI predecessor changes back. Reopening the terminated
    // entry in the builder would discard its instruction range.
    current = entry;
  }
  Id librarySymbol(Module &m, StringRef name) {
    if (auto *fn = m.getNamedValue(name)) {
      if (!isa<Function>(fn) || !fn->isDeclaration() ||
          !fn->hasExternalLinkage())
        reject(Twine("conflicting runtime symbol: ") + name);
      return sym(fn);
    }
    auto [it, added] = libCalls.try_emplace(name);
    if (added)
      it->second = sg_sym(h, saveName(name), 1, 0);
    return it->second;
  }
  // A float as 128 bits, by the runtime's routine, which truncates.
  Id convertWide(Module &m, Id x, Type *from, bool sign) {
    bool single = from->isFloatTy();
    Id target =
        librarySymbol(m, sign ? (single ? "__fixsfti" : "__fixdfti")
                              : (single ? "__fixunssfti" : "__fixunsdfti"));
    Id flags = 0;
    uint8_t rt = T_I128;
    return sg_result(h, sg_call(h, target, none, 0, 1, &rt, 1, &x, &flags), 0);
  }
  Id saturatingCast(CallBase &c) {
    bool sign = c.getIntrinsicID() == Intrinsic::fptosi_sat;
    auto *v = c.getArgOperand(0);
    if (ty(v->getType()) != T_F64 && ty(v->getType()) != T_F32)
      unsupported("saturating conversion source", &c);
    if (c.getType()->isIntegerTy(128)) {
      Id x = val(v);
      auto number = [&](double d) {
        return val(ConstantFP::get(v->getType(), d));
      };
      // The runtime routine truncates. Only pass finite in-range inputs
      // to it. +/- 2^127 are exact. 2^128 rounds to infinity for f32.
      Id low = emit(OP_FCMP, T_I64, x, number(sign ? -0x1p127 : 0.0), none, 2);
      Id high =
          emit(OP_FCMP, T_I64, x, number(sign ? 0x1p127 : 0x1p128), none, 5);
      Id nan = emit(OP_FCMP, T_I64, x, x, none, 9);
      Id outside = emit(OP_OR, T_I64, emit(OP_OR, T_I64, low, high), nan);
      Id safe = emit(OP_SELECT, ty(v->getType()), outside, number(0), x);
      Id r = convertWide(*c.getModule(), safe, v->getType(), sign);
      Id min = sg_wide_literal(h, 0, sign ? uint64_t(1) << 63 : 0);
      Id max = sg_wide_literal(h, UINT64_MAX, sign ? INT64_MAX : UINT64_MAX);
      return emit(OP_SELECT, T_I128, high, max,
                  emit(OP_SELECT, T_I128, low, min, r));
    }
    auto w = bits(c.getType());
    // CIR and Arm's FCVTZS/U already saturate and return zero for NaNs.
    // For narrower results clamp before discarding any high bits.
    unsigned carrier = w <= 32 ? 32 : 64;
    Id x =
        emit(sign ? OP_FPTOSI : OP_FPTOUI, T_I64, val(v), none, none, carrier);
    if (w < carrier) {
      Id max = icon((uint64_t(1) << (w - sign)) - 1);
      if (sign) {
        Id min = icon(0 - (uint64_t(1) << (w - 1)));
        x = emit(OP_SELECT, T_I64, emit(OP_ICMP, T_I64, x, min, none, 2), min,
                 x);
      }
      x = emit(OP_SELECT, T_I64,
               emit(OP_ICMP, T_I64, x, max, none, sign ? 4 : 8), max, x);
    }
    return norm(x, w);
  }
  // Whether an assembly template comes to no code: it is blank but for
  // comments, as Darwin's assembler knows them.
  static bool onlyComments(StringRef text) {
    while (!(text = text.ltrim()).empty()) {
      size_t stop;
      if (text.consume_front("/*")) {
        stop = text.find("*/");
        if (stop == StringRef::npos)
          return false;
        stop += 2;
      } else if (text.starts_with("//") || text.starts_with(";") ||
                 text.starts_with("#"))
        stop = text.find('\n');
      else
        return false;
      text = text.substr(std::min(stop, text.size()));
    }
    return true;
  }
  // Assembly without code is still all that the program says it may be: it
  // reads its inputs, and what comes out in their registers is not known to be
  // what went in. An output that no input is tied to can be anything.
  Id emptyAssembly(CallBase &c, InlineAsm &ia) {
    SmallVector<Lanes> made;
    SmallVector<Type *> types;
    if (auto *s = dyn_cast<StructType>(c.getType()))
      types.append(s->element_begin(), s->element_end());
    else if (!c.getType()->isVoidTy())
      types.push_back(c.getType());
    unsigned at = 0;
    bool memory = false;
    for (auto &info : ia.ParseConstraints()) {
      if (info.Type == InlineAsm::isClobber)
        memory |= info.Codes.front() == "{memory}";
      else if (info.Type == InlineAsm::isLabel || info.isIndirect)
        unsupported("assembly operand", &c);
      else if (info.Type == InlineAsm::isOutput) {
        auto *t = types[made.size()];
        made.push_back(lanes(UndefValue::get(t)));
      } else {
        Lanes seen;
        auto *t = c.getArgOperand(at)->getType();
        for (Id x : lanes(c.getArgOperand(at++)))
          seen.push_back(emit(OP_OBSERVE, ty(t->getScalarType()), x));
        // A number in place of a register is that of the output it shares.
        unsigned with;
        if (!StringRef(info.Codes.front()).getAsInteger(10, with))
          made[with] = std::move(seen);
      }
    }
    if (memory)
      emit(OP_ORDER, T_VOID);
    return results(c, std::move(made));
  }
  // What an instruction with several results, or one, has made.
  Id results(Instruction &i, SmallVector<Lanes> made) {
    if (made.empty())
      return none;
    if (i.getType()->isStructTy()) {
      Id first = made.front().front();
      fields[&i] = std::move(made);
      return first;
    }
    Id first = made.front().front();
    if (i.getType()->isVectorTy())
      keep(i, std::move(made.front()));
    return first;
  }
  // Accept only the operand constraints and instruction forms we can
  // actually lower. Preserve the distinction between pure tied registers,
  // memory barriers, and assembly that changes the machine state.
  Id armAssembly(CallBase &c, InlineAsm &ia) {
    if (c.hasOperandBundles() || ia.canThrow())
      unsupported("assembly bundle or unwind", &c);
    StringRef text = ia.getAsmString(), constraints = ia.getConstraintString();
    auto *t = c.getType();
    auto type = [&](unsigned i) { return c.getArgOperand(i)->getType(); };
    auto arg = [&](unsigned i) { return val(c.getArgOperand(i)); };
    auto pair = [&](Type *a, Type *b) {
      auto *s = dyn_cast<StructType>(t);
      return s && !s->isOpaque() && s->getNumElements() == 2 &&
             s->getElementType(0) == a && s->getElementType(1) == b;
    };
    if (ia.hasSideEffects()) {
      if (text == "mov ${0}, sp" && constraints == "=&r,~{cc}" &&
          c.arg_empty() && t->isIntegerTy(64))
        return sg_stack_pointer(h);
      if (text == "mov sp, x2\nmov fp, x3\nbr x4" &&
          constraints == "{x0},{x1},{x2},{x3},{x4},~{cc}" &&
          c.arg_size() == 5 && t->isVoidTy() &&
          isa_and_nonnull<UnreachableInst>(c.getNextNode())) {
        Id args[5];
        for (unsigned i = 0; i < 5; ++i) {
          if (!type(i)->isIntegerTy(64))
            unsupported("resume frame operand", &c);
          args[i] = arg(i);
        }
        sg_resume_frame(h, args);
        return none;
      }
      unsupported("assembly", &c);
    }
    if (text == "mov lr, ${0}\nxpaclri\nmov ${0}, lr" &&
        constraints == "=&r,=&{w30},0" && c.arg_size() == 1 &&
        type(0)->isIntegerTy(64) &&
        pair(type(0), Type::getInt32Ty(c.getContext()))) {
      Id stripped = sg_strip_return_address(h, arg(0));
      high[&c] = norm(stripped, 32);
      return stripped;
    }
    bool single = t->isFloatTy();
    if ((single || t->isDoubleTy()) && c.arg_size() && type(0) == t) {
      if (c.arg_size() == 1 && constraints == "=&w,0,~{cc}") {
        if (text == (single ? "fsqrt ${0:s}, ${0:s}" : "fsqrt ${0:d}, ${0:d}"))
          return emit(OP_FSQRT, ty(t), arg(0));
        if (text ==
            (single ? "frintn ${0:s}, ${0:s}" : "frintn ${0:d}, ${0:d}"))
          return emit(OP_FRINT, ty(t), arg(0), none, none, 0);
      }
      if (c.arg_size() == 3 && type(1) == t && type(2) == t &&
          constraints == "=&w,0,w,w,~{cc}" &&
          text == (single ? "fmadd ${0:s}, ${0:s}, ${2:s}, ${3:s}"
                          : "fmadd ${0:d}, ${0:d}, ${2:d}, ${3:d}"))
        return emit(OP_FMA, ty(t), arg(0), arg(1), arg(2));
    }
    unsupported("assembly", &c);
  }
  Id call(CallBase &c) {
    auto *invoke = dyn_cast<InvokeInst>(&c);
    if (invoke &&
        (c.isInlineAsm() || c.getIntrinsicID() != Intrinsic::not_intrinsic ||
         !invoke->getLandingPadInst()))
      unsupported("invoke target", &c);
    auto *plain = invoke && plainInvokes.contains(invoke) ? invoke : nullptr;
    if (plain)
      invoke = nullptr;
    auto *fn = dyn_cast<Function>(c.getCalledOperand());
    if (c.isInlineAsm()) {
      auto *ia = cast<InlineAsm>(c.getCalledOperand());
      if (!c.hasOperandBundles() && onlyComments(ia->getAsmString()))
        return emptyAssembly(c, *ia);
      return armAssembly(c, *ia);
    }
    // Assumptions and scope declarations communicate facts to optimizers.
    // We do not use these facts to reorder any memory operations.
    if (isa<AssumeInst>(c) || isa<NoAliasScopeDeclInst>(c))
      return none;
    auto *target = fn;
    if (auto *alias = dyn_cast<GlobalAlias>(c.getCalledOperand()))
      target = dyn_cast<Function>(alias->getAliasee());
    if ((c.getCallingConv() != CallingConv::C &&
         !(c.getCallingConv() == CallingConv::Fast && darwinFast(target) &&
           c.getFunctionType() == target->getFunctionType())) ||
        c.isMustTailCall() || c.hasOperandBundles())
      unsupported("call ABI", &c);
    checkABI(c.getAttributes(), c.arg_size());
    auto arg = [&](int i) { return val(c.getArgOperand(i)); };
    if (fn && fn->isIntrinsic()) {
      switch (fn->getIntrinsicID()) {
      case Intrinsic::threadlocal_address: {
        auto *g = dyn_cast<GlobalVariable>(c.getArgOperand(0));
        if (!g || !g->isThreadLocal())
          unsupported("TLS address operand", &c);
        Id descriptor = sg_addr(h, sym(g), 0);
        Id thunk = sg_loadmem(h, T_I64, descriptor, 0, 8, 0);
        Id flags = 0;
        uint8_t result = T_I64;
        return sg_result(
            h, sg_call(h, none, thunk, 0, 1, &result, 1, &descriptor, &flags),
            0);
      }
      case Intrinsic::aarch64_isb:
        if (!isa<ConstantInt>(c.getArgOperand(0)) ||
            !cast<ConstantInt>(c.getArgOperand(0))->equalsInt(15))
          unsupported("ISB domain", &c);
        return emit(OP_ISB, T_VOID);
      case Intrinsic::aarch64_crc32b:
      case Intrinsic::aarch64_crc32h:
      case Intrinsic::aarch64_crc32w:
      case Intrinsic::aarch64_crc32x:
      case Intrinsic::aarch64_crc32cb:
      case Intrinsic::aarch64_crc32ch:
      case Intrinsic::aarch64_crc32cw:
      case Intrinsic::aarch64_crc32cx: {
        auto id = c.getIntrinsicID();
        bool castagnoli = id == Intrinsic::aarch64_crc32cb ||
                          id == Intrinsic::aarch64_crc32ch ||
                          id == Intrinsic::aarch64_crc32cw ||
                          id == Intrinsic::aarch64_crc32cx;
        auto width =
            id == Intrinsic::aarch64_crc32b || id == Intrinsic::aarch64_crc32cb
                ? 0
            : id == Intrinsic::aarch64_crc32h ||
                    id == Intrinsic::aarch64_crc32ch
                ? 1
            : id == Intrinsic::aarch64_crc32w ||
                    id == Intrinsic::aarch64_crc32cw
                ? 2
                : 3;
        return emit(OP_CRC32, T_I64, arg(0), arg(1), none,
                    width + (castagnoli ? 4 : 0));
      }
      case Intrinsic::ptrmask:
        if (c.getType()->getPointerAddressSpace() ||
            !c.getArgOperand(1)->getType()->isIntegerTy(64))
          unsupported("pointer mask", &c);
        return emit(OP_AND, T_I64, arg(0), arg(1));
      case Intrinsic::expect:
      case Intrinsic::expect_with_probability:
        // Branch probability metadata leaves the actual value unchanged.
        return arg(0);
      case Intrinsic::abs: {
        auto *t = c.getType();
        if (t->isIntegerTy(128)) {
          auto x = arg(0);
          auto negative =
              emit(OP_ICMP, T_I64, x, sg_wide_literal(h, 0, 0), none, 2);
          return emit(OP_SELECT, T_I128, negative, emit(OP_NEG, T_I128, x), x);
        }
        auto w = bits(t);
        auto x = asSigned(arg(0), w);
        auto negative = emit(OP_ICMP, T_I64, x, icon(0), none, 2);
        return norm(emit(OP_SELECT, T_I64, negative, emit(OP_NEG, T_I64, x), x),
                    w);
      }
      case Intrinsic::fshr:
      case Intrinsic::fshl: {
        if (c.getType()->isIntegerTy(128)) {
          bool left = c.getIntrinsicID() == Intrinsic::fshl;
          Id n = emit(OP_AND, T_I64, emit(OP_LO, T_I64, arg(2)), icon(127));
          Id m = emit(OP_SUB, T_I64, icon(127), n);
          int first = left ? OP_SHL : OP_LSHR;
          int other = left ? OP_LSHR : OP_SHL;
          Id a = emit(first, T_I128, arg(left ? 0 : 1), n);
          Id b = emit(other, T_I128, arg(left ? 1 : 0), icon(1));
          return emit(OP_OR, T_I128, a, emit(other, T_I128, b, m));
        }
        auto w = bits(c.getType());
        if (w != 8 && w != 16 && w != 32 && w != 64)
          unsupported("funnel shift width", &c);
        Id n = emit(OP_AND, T_I64, arg(2), icon(w - 1));
        // Split the complementary shift to avoid a shift by 64 for n == 0.
        Id m = emit(OP_SUB, T_I64, icon(w - 1), n);
        if (fn->getIntrinsicID() == Intrinsic::fshr) {
          Id left =
              emit(OP_SHL, T_I64, emit(OP_SHL, T_I64, arg(0), icon(1)), m);
          return norm(emit(OP_OR, T_I64, left, emit(OP_LSHR, T_I64, arg(1), n)),
                      w);
        }
        Id left = emit(OP_SHL, T_I64, arg(0), n);
        Id right =
            emit(OP_LSHR, T_I64, emit(OP_LSHR, T_I64, arg(1), icon(1)), m);
        return norm(emit(OP_OR, T_I64, left, right), w);
      }
      case Intrinsic::experimental_memset_pattern: {
        auto *count = dyn_cast<ConstantInt>(c.getArgOperand(2));
        auto *vol = dyn_cast<ConstantInt>(c.getArgOperand(3));
        if (!vol || !vol->isZero() || !count ||
            count->getValue().ugt(1u << 20) ||
            !c.getArgOperand(1)->getType()->isIntegerTy(16) ||
            c.getArgOperand(0)->getType()->getPointerAddressSpace())
          unsupported("pattern fill", &c);
        uint64_t n = count->getZExtValue();
        // Write one two-byte pattern, then repeatedly double the initialized
        // prefix. Each copy is disjoint and expressed in bytes.
        if (!n)
          return none;
        Id dst = arg(0);
        sg_storemem(h, dst, arg(1), 0, 2, 0);
        for (uint64_t used = 1; used < n; used *= 2)
          emit(OP_MEMCPYV, T_VOID, sg_offset(h, dst, 2 * used), dst,
               icon(2 * std::min(used, n - used)));
        return none;
      }
      case Intrinsic::uadd_with_overflow:
      case Intrinsic::sadd_with_overflow:
      case Intrinsic::usub_with_overflow:
      case Intrinsic::ssub_with_overflow:
      case Intrinsic::umul_with_overflow:
      case Intrinsic::smul_with_overflow:
      case Intrinsic::uadd_sat:
      case Intrinsic::sadd_sat:
      case Intrinsic::usub_sat:
      case Intrinsic::ssub_sat: {
        auto id = fn->getIntrinsicID();
        bool sat = id == Intrinsic::uadd_sat || id == Intrinsic::sadd_sat ||
                   id == Intrinsic::usub_sat || id == Intrinsic::ssub_sat;
        bool sign = id == Intrinsic::sadd_with_overflow ||
                    id == Intrinsic::ssub_with_overflow ||
                    id == Intrinsic::smul_with_overflow ||
                    id == Intrinsic::ssub_sat || id == Intrinsic::sadd_sat;
        bool mul = id == Intrinsic::umul_with_overflow ||
                   id == Intrinsic::smul_with_overflow;
        bool sub = id == Intrinsic::usub_with_overflow ||
                   id == Intrinsic::ssub_with_overflow ||
                   id == Intrinsic::ssub_sat || id == Intrinsic::usub_sat;
        if (c.getArgOperand(0)->getType()->isIntegerTy(128))
          return checkedWide(c, arg(0), arg(1), mul, sub, sign, sat);
        return checkedScalar(c, arg(0), arg(1),
                             bits(c.getArgOperand(0)->getType()), mul, sub,
                             sign, sat);
      }
      case Intrinsic::ctlz:
      case Intrinsic::cttz:
      case Intrinsic::ctpop:
      case Intrinsic::bitreverse:
      case Intrinsic::bswap: {
        auto id = fn->getIntrinsicID();
        int op = id == Intrinsic::ctlz         ? OP_CLZ
                 : id == Intrinsic::cttz       ? OP_CTZ
                 : id == Intrinsic::ctpop      ? OP_POPCNT
                 : id == Intrinsic::bitreverse ? OP_BITREV
                                               : OP_BSWAP;
        if (c.getType()->isIntegerTy(128)) {
          Id lo = emit(OP_LO, T_I64, arg(0)), hi = emit(OP_HI, T_I64, arg(0));
          Id l = emit(op, T_I64, lo, none, none, 64);
          Id h = emit(op, T_I64, hi, none, none, 64);
          if (op == OP_BSWAP || op == OP_BITREV)
            return emit(OP_PAIR, T_I128, h, l);
          if (op == OP_CLZ)
            l = emit(OP_SELECT, T_I64, hi, icon(0), l);
          if (op == OP_CTZ)
            h = emit(OP_SELECT, T_I64, lo, icon(0), h);
          return emit(OP_PAIR, T_I128, emit(OP_ADD, T_I64, l, h), icon(0));
        }
        unsigned w = bits(c.getType());
        if (w > 32 && w != 64)
          unsupported("bit count width", &c);
        return emit(op, T_I64, arg(0), none, none, w);
      }
      case Intrinsic::umin:
      case Intrinsic::umax:
      case Intrinsic::smin:
      case Intrinsic::smax: {
        auto id = fn->getIntrinsicID();
        bool sign = id == Intrinsic::smin || id == Intrinsic::smax;
        bool min = id == Intrinsic::smin || id == Intrinsic::umin;
        unsigned w = bits(c.getType());
        Id x = arg(0), y = arg(1);
        Id cmp = emit(OP_ICMP, T_I64, sign ? asSigned(x, w) : x,
                      sign ? asSigned(y, w) : y, none, sign ? 2 : 6);
        return emit(OP_SELECT, T_I64, cmp, min ? x : y, min ? y : x);
      }
      case Intrinsic::scmp:
      case Intrinsic::ucmp: {
        bool sign = fn->getIntrinsicID() == Intrinsic::scmp;
        auto *input = c.getArgOperand(0)->getType();
        unsigned w = input->isIntegerTy(128) ? 128 : bits(input);
        Id x = arg(0), y = arg(1);
        if (sign && w < 128) {
          x = asSigned(x, w);
          y = asSigned(y, w);
        }
        Id less = emit(OP_ICMP, T_I64, x, y, none, sign ? 2 : 6),
           greater = emit(OP_ICMP, T_I64, y, x, none, sign ? 2 : 6);
        return norm(emit(OP_SUB, T_I64, greater, less), bits(c.getType()));
      }
      case Intrinsic::is_constant:
        return icon(isa<ConstantInt>(c.getArgOperand(0)) ||
                    isa<ConstantFP>(c.getArgOperand(0)));
      case Intrinsic::memcpy:
      case Intrinsic::memset:
      case Intrinsic::memmove: {
        if (!cast<ConstantInt>(c.getArgOperand(3))->isZero())
          unsupported("volatile memory intrinsic", &c);
        auto id = fn->getIntrinsicID();
        if (auto *copy = dyn_cast<MemCpyInst>(&c);
            copy && directCopies.contains(copy))
          return none;
        if (auto *size = dyn_cast<ConstantInt>(c.getArgOperand(2));
            size && size->getValue().ule(INT32_MAX)) {
          if (size->isZero())
            return none;
          if (id == Intrinsic::memcpy)
            return emit(OP_MEMCPY, T_VOID, arg(0), arg(1), none,
                        size->getZExtValue());
          if (id == Intrinsic::memset && isa<ConstantInt>(c.getArgOperand(1)) &&
              cast<ConstantInt>(c.getArgOperand(1))->isZero())
            return emit(OP_MEMZERO, T_VOID, arg(0), none, none,
                        size->getZExtValue());
        }
        int op = id == Intrinsic::memcpy   ? OP_MEMCPYV
                 : id == Intrinsic::memset ? OP_MEMSETV
                                           : OP_MEMMOVEV;
        // A variable-length copy already calls libc. A trailing
        // intrinsic is also a candidate. CIR checks frame escapes before
        // turning a candidate into a sibling branch.
        if ((c.isTailCall() || isa_and_nonnull<ReturnInst>(c.getNextNode())) &&
            !cast<CallInst>(c).isNoTailCall() &&
            !isa<ConstantInt>(c.getArgOperand(2)) &&
            c.getArgOperand(2)->getType()->isIntegerTy(64)) {
          Id values[] = {arg(0), arg(1), arg(2)};
          Id flags[] = {0, 0, 0};
          sg_call(h, sg_memory_routine(h, op), none, 0, 0, nullptr, 3, values,
                  flags);
          return none;
        }
        return emit(op, T_VOID, arg(0), arg(1), arg(2));
      }
      case Intrinsic::objectsize: {
        if (!cast<ConstantInt>(c.getArgOperand(3))->isZero() ||
            !c.getType()->isIntegerTy(64))
          unsupported("dynamic objectsize", &c);
        ObjectSizeOpts opts;
        bool minimum = cast<ConstantInt>(c.getArgOperand(1))->isOne();
        opts.NullIsUnknownSize = cast<ConstantInt>(c.getArgOperand(2))->isOne();
        opts.EvalMode =
            minimum ? ObjectSizeOpts::Mode::Min : ObjectSizeOpts::Mode::Max;
        uint64_t n = 0;
        return icon(getObjectSize(c.getArgOperand(0), n, dl, nullptr, opts)
                        ? n
                        : (minimum ? 0 : UINT64_MAX));
      }
      case Intrinsic::vastart:
        if (va == none)
          reject("va_start outside variadic function");
        sg_storemem(h, arg(0), va, 0, 8, 0);
        return none;
      case Intrinsic::vaend:
        return none; // Darwin va_list has no resource to release.
      case Intrinsic::vacopy:
        sg_storemem(h, arg(0), sg_loadmem(h, T_I64, arg(1), 0, 8, 0), 0, 8, 0);
        return none;
      case Intrinsic::fmuladd:
      case Intrinsic::fma:
        return emit(OP_FMA, ty(c.getType()), arg(0), arg(1), arg(2));
      case Intrinsic::fabs:
        return emit(OP_FABS, ty(c.getType()), arg(0));
      case Intrinsic::sqrt:
        return emit(OP_FSQRT, ty(c.getType()), arg(0));
      case Intrinsic::copysign: {
        Id sign = icon(uint64_t(1) << (bits(c.getType()) - 1));
        Id x = emit(OP_BITCAST, T_I64, arg(0));
        Id y = emit(OP_BITCAST, T_I64, arg(1));
        Id changed = emit(OP_AND, T_I64, emit(OP_XOR, T_I64, x, y), sign);
        return emit(OP_BITCAST, ty(c.getType()),
                    emit(OP_XOR, T_I64, x, changed));
      }
      case Intrinsic::minimum:
      case Intrinsic::maximum:
        return emit(c.getIntrinsicID() == Intrinsic::minimum ? OP_FMIN
                                                             : OP_FMAX,
                    ty(c.getType()), arg(0), arg(1));
      case Intrinsic::minimumnum:
      case Intrinsic::maximumnum:
      case Intrinsic::minnum:
      case Intrinsic::maxnum: {
        auto id = c.getIntrinsicID();
        unsigned kind = ty(c.getType());
        bool min = id == Intrinsic::minimumnum || id == Intrinsic::minnum;
        // FMINNM and FMAXNM propagate a signaling NaN. The number
        // variants here select the numeric operand for either kind of NaN.
        Id x = arg(0), y = arg(1);
        Id result = emit(min ? OP_FMINNM : OP_FMAXNM, kind, x, y);
        Id xnan = emit(OP_FCMP, T_I64, x, x, none, 9);
        Id ynan = emit(OP_FCMP, T_I64, y, y, none, 9);
        Id number = emit(OP_SELECT, kind, xnan, y, x);
        return emit(OP_SELECT, kind, emit(OP_XOR, T_I64, xnan, ynan), number,
                    result);
      }
      case Intrinsic::log:
      case Intrinsic::log2:
      case Intrinsic::log10:
      case Intrinsic::exp:
      case Intrinsic::exp2:
      case Intrinsic::sin:
      case Intrinsic::cos:
      case Intrinsic::tan:
      case Intrinsic::nearbyint:
      case Intrinsic::rint: {
        auto name = fn->getName().drop_front(5).split('.').first.str();
        if (c.getType()->isFloatTy())
          name += "f";
        Id target = librarySymbol(*c.getModule(), name);
        Id x = arg(0), flags = 0;
        uint8_t rt = ty(c.getType());
        return sg_result(h, sg_call(h, target, none, 0, 1, &rt, 1, &x, &flags),
                         0);
      }
      case Intrinsic::roundeven:
      case Intrinsic::ceil:
      case Intrinsic::floor:
      case Intrinsic::trunc:
      case Intrinsic::round: {
        auto id = c.getIntrinsicID();
        unsigned mode = id == Intrinsic::roundeven ? 0
                        : id == Intrinsic::ceil    ? 1
                        : id == Intrinsic::floor   ? 2
                        : id == Intrinsic::trunc   ? 3
                                                   : 4;
        return emit(OP_FRINT, ty(c.getType()), arg(0), none, none, mode);
      }
      case Intrinsic::fptosi_sat:
      case Intrinsic::fptoui_sat:
        return saturatingCast(c);
      case Intrinsic::pow:
      case Intrinsic::powi: {
        bool single = c.getType()->isFloatTy();
        bool integer = c.getIntrinsicID() == Intrinsic::powi;
        if (integer && !c.getArgOperand(1)->getType()->isIntegerTy(32))
          unsupported("power exponent width", &c);
        auto name = integer ? (single ? "__powisf2" : "__powidf2")
                            : (single ? "powf" : "pow");
        Id target = librarySymbol(*c.getModule(), name);
        Id args[] = {arg(0), arg(1)};
        Id flags[] = {0,
                      integer ? abi(c.getArgOperand(1)->getType(), true) : 0};
        uint8_t rt = ty(c.getType());
        return sg_result(h, sg_call(h, target, none, 0, 1, &rt, 2, args, flags),
                         0);
      }
      case Intrinsic::lifetime_start:
      case Intrinsic::lifetime_end:
        // Keep fixed entry-block slots alive for the full function.
        return none;
      default:
        unsupported("intrinsic", &c);
      }
    }
    auto *pad = invoke ? invoke->getUnwindDest() : nullptr;
    unsigned nr = c.getFunctionType()->getNumParams();
    SmallVector<Id, 12> values, flags;
    for (unsigned i = 0; i < c.arg_size(); i++) {
      auto *v = c.getArgOperand(i);
      auto *t = v->getType();
      bool sx = c.paramHasAttr(i, Attribute::SExt);
      unsigned variadic = i >= nr ? 0x200 : 0;
      if (pairTy(t)) {
        values.push_back(val(v));
        flags.push_back(variadic ? variadic : 1u << 16);
        values.push_back(upper(v));
        flags.push_back(variadic);
      } else if (auto parts = grouped(t); !parts.empty()) {
        if (variadic)
          unsupported("variadic aggregate", &c);
        for (auto [k, x] : enumerate(groupOf(v))) {
          values.push_back(x);
          flags.push_back(k ? 0 : (parts.size() - 1) << 16);
        }
      } else {
        ty(t);
        values.push_back(sx ? signedVal(v) : val(v));
        flags.push_back(
            variadic ? variadic
                     : abi(t, sx) |
                           (c.paramHasAttr(i, Attribute::StructRet) ? 256 : 0));
      }
    }
    auto *rt = c.getType();
    bool pair = resultPair(rt);
    SmallVector<uint8_t, 4> results;
    unsigned action = 0;
    if (pad) {
      action = ehAction(*invoke->getLandingPadInst());
      // x0 carries the normal result or the exception, x1 distinguishes
      // the two edges. A normal second integer word is moved to x2.
      results.append({T_I64, T_I64});
    }
    unsigned ints = 0;
    auto addResult = [&](Type *t) -> unsigned {
      unsigned kind = ty(t);
      if (pad && kind == T_I64) {
        if (ints++ == 0)
          return 0;
        action |= 4;
      }
      results.push_back(kind);
      return results.size() - 1;
    };
    unsigned lo = 0, hi = 0;
    auto group = grouped(rt);
    if (!group.empty()) {
      lo = results.size();
      for (auto *t : group)
        results.push_back(groupKind(t));
    } else if (pair) {
      lo = addResult(pairElement(rt, 0));
      hi = addResult(pairElement(rt, 1));
    } else if (pad && rt->isIntegerTy(128)) {
      action |= 4;
      hi = results.size();
      results.push_back(T_I64);
    } else if (!rt->isVoidTy())
      lo = addResult(rt);
    if (!pad && level >= 2 && cannotUnwind(c))
      action = CallQuiet;
    Id raw =
        sg_call(h, fn ? sym(fn) : none, fn ? none : val(c.getCalledOperand()),
                action, results.size(), results.data(), values.size(),
                values.data(), flags.data());
    auto get = [&](unsigned i) { return sg_result(h, raw, i); };
    Id result = raw;
    if (!group.empty()) {
      SmallVector<Id, 4> parts;
      for (unsigned k = 0; k < group.size(); k++)
        parts.push_back(get(lo + k));
      bindGroup(&c, parts);
    } else if (pair) {
      auto word = [&](unsigned n, unsigned index) {
        auto *t = pairElement(rt, n);
        return t->isIntegerTy() ? norm(get(index), bits(t)) : get(index);
      };
      result = word(0, lo);
      high[&c] = word(1, hi);
    } else if (pad && rt->isIntegerTy(128))
      result = emit(OP_PAIR, T_I128, raw, get(hi));
    else if (!rt->isVoidTy())
      result = rt->isIntegerTy() && !rt->isIntegerTy(128)
                   ? norm(get(lo), bits(rt))
                   : get(lo);
    if (pad) {
      // Above O1 the optimizer may replace the call by what it calls, and
      // the exception then is not where the result is.
      sg_varwrite(h, exceptionVars.at(pad), current,
                  level >= 2 ? emit(OP_CAUGHT, T_I64, raw) : raw);
      sg_ifbr(h, get(1), blocks.at(invoke->getNormalDest()), blocks.at(pad));
    } else if (plain)
      sg_branch(h, blocks.at(plain->getNormalDest()));
    return result;
  }
  // A scalar or a vector lane may occupy exactly 3, 5, 6 or 7 bytes.
  // Split simple accesses into disjoint power-of-two pieces on little
  // endian. This also handles unaligned data at the end of an allocation.
  Id simpleLoad(Id p, unsigned offset, unsigned kind, unsigned bytes) {
    if (isPowerOf2_32(bytes))
      return sg_loadmem(h, kind, p, offset, bytes, 0);
    Id x = none;
    for (unsigned at = 0, size = 4; size; size >>= 1) {
      if (!(bytes & size))
        continue;
      Id chunk = sg_loadmem(h, T_I64, p, offset + at, size, 0);
      x = at ? emit(OP_OR, T_I64, x, emit(OP_SHL, T_I64, chunk, icon(at * 8)))
             : chunk;
      at += size;
    }
    return x;
  }
  void simpleStore(Id p, unsigned offset, Id x, unsigned bytes) {
    if (isPowerOf2_32(bytes)) {
      sg_storemem(h, p, x, offset, bytes, 0);
      return;
    }
    for (unsigned at = 0, size = 4; size; size >>= 1) {
      if (!(bytes & size))
        continue;
      auto chunk = at ? emit(OP_LSHR, T_I64, x, icon(at * 8)) : x;
      sg_storemem(h, p, chunk, offset + at, size, 0);
      at += size;
    }
  }
  // A vector of numbers kept whole: up to 64 bits as one word, the lowest
  // lane lowest and nothing above the highest; more as V128 values. Every lane
  // of one that stands for booleans is all ones or zero, `lane` bits wide as
  // in what was compared.
  struct Whole {
    SmallVector<Id, 4> parts;
    unsigned n, lane;
    bool mask = false;
    unsigned size() const { return n * lane; }
    bool word() const { return size() <= 64; }
    Whole withMask(bool m) const {
      Whole r = *this;
      r.mask = m;
      return r;
    }
  };
  DenseMap<const Value *, Lanes> vectors;
  // Of a value with several fields, what each is made of.
  DenseMap<const Value *, SmallVector<Lanes>> fields;
  DenseMap<const Value *, SmallVector<Whole, 4>> wholeFields;
  std::pair<unsigned, unsigned> shape(Type *t) {
    auto *v = dyn_cast<FixedVectorType>(t);
    if (!v ||
        (!v->getElementType()->isIntegerTy() &&
         !v->getElementType()->isPointerTy() &&
         !v->getElementType()->isFloatTy() &&
         !v->getElementType()->isDoubleTy()) ||
        v->getNumElements() > 64)
      reject("unsupported vector shape");
    unsigned w = bits(v->getElementType());
    if (w != 1 && w % 8 != 0)
      reject("unsupported vector width");
    return {v->getNumElements(), w};
  }
  DenseMap<const Value *, Whole> wholes;
  static uint64_t ones(unsigned w) { return w >= 64 ? ~0ull : (1ull << w) - 1; }
  // `x` in each lane of `w` bits of a word's low `size`.
  static uint64_t repeat(uint64_t x, unsigned w, unsigned size) {
    uint64_t r = 0;
    for (unsigned at = 0; at < std::min(size, 64u); at += w)
      r |= (x & ones(w)) << at;
    return r;
  }
  static bool fits(unsigned n, unsigned w) {
    unsigned size = n * w;
    return (w == 8 || w == 16 || w == 32 || w == 64) &&
           (size <= 64 || (size % 128 == 0 && size <= 512));
  }
  Id packed(int op, Id x, Id y = none, int64_t imm = 0) {
    return emit(op, T_V128, x, y, none, imm);
  }
  Id asDouble(Id word) { return emit(OP_BITCAST, T_F64, word); }
  Id both(uint64_t word) {
    return word ? packed(OP_VSPLAT64, sg_literal(h, T_F64, word))
                : sg_literal(h, T_V128, 0);
  }
  // A word as a vector, and the low bits of one.
  Id widen(Id word) {
    return packed(OP_VPACK64, asDouble(word), sg_literal(h, T_F64, 0));
  }
  // A word as both halves.
  Id twice(Id word) { return packed(OP_VSPLAT64, asDouble(word)); }
  Id narrow(Id v, unsigned size) {
    return norm(emit(OP_VLOW64, T_I64, v), size);
  }
  // Two words as one vector, and one from two that are known.
  Id paired(Id low, Id high) {
    return packed(OP_VPACK64, asDouble(low), asDouble(high));
  }
  Id paired(uint64_t low, uint64_t high) {
    return low == high ? both(low)
                       : packed(OP_VPACK64, sg_literal(h, T_F64, low),
                                sg_literal(h, T_F64, high));
  }
  // The result of `p`, its constant `n`, on what is in vector registers.
  Id run(const Packed &p, ArrayRef<Id> args, int64_t n = 0) {
    SmallVector<Id, 8> at(args);
    for (auto &s : ArrayRef(p.steps, p.count)) {
      Id read[3] = {none, none, none};
      unsigned count = 0;
      for (int k : {s.changed, s.n, s.m, s.a})
        if (k >= 0)
          read[count++] = at[k];
      static const int fresh[] = {OP_SIMD0, OP_SIMD1, OP_SIMD2, OP_SIMD3},
                       onto[] = {0, 0, OP_SIMD_ON1, OP_SIMD_ON2};
      at.push_back(emit((s.changed >= 0 ? onto : fresh)[count], T_V128, read[0],
                        read[1], read[2], uint32_t(s.code + s.by * n)));
    }
    return at.back();
  }
  // How `packs` names the type of as many lanes of `w` bits as a register,
  // or the low half of one, has.
  static std::string laneName(unsigned size, unsigned w, bool real = false) {
    return (Twine(".v") + Twine((size <= 64 ? 64 : 128) / w) +
            (real ? "f" : "i") + Twine(w))
        .str();
  }
  static const Packed &wanted(const Twine &name) {
    auto *p = pack(name.str());
    if (!p)
      reject("no vector instruction for " + name);
    return *p;
  }
  Whole constantWhole(uint64_t x, unsigned n, unsigned w, bool mask = false) {
    Whole r{{}, n, w, mask};
    uint64_t word = repeat(x, w, r.size());
    if (r.word())
      r.parts.push_back(icon(word));
    else
      r.parts.assign(r.size() / 128, both(word));
    return r;
  }
  // A constant, whose booleans are as wide as `lane` says.
  std::optional<Whole> constantWhole(Constant *c, unsigned lane) {
    auto *t = dyn_cast<FixedVectorType>(c->getType());
    if (!t || t->getElementType()->isPointerTy())
      return std::nullopt;
    unsigned n = t->getNumElements(), w = bits(t->getElementType());
    bool mask = w == 1;
    if (mask)
      w = lane;
    if (!fits(n, w))
      return std::nullopt;
    SmallVector<uint64_t, 8> words((n * w + 63) / 64);
    for (unsigned k = 0; k < n; k++) {
      auto *e = c->getAggregateElement(k);
      uint64_t x = 0;
      if (auto *i = dyn_cast_or_null<ConstantInt>(e))
        x = i->getZExtValue();
      else if (auto *f = dyn_cast_or_null<ConstantFP>(e))
        x = f->getValueAPF().bitcastToAPInt().getZExtValue();
      else if (!e || !isa<UndefValue>(e))
        return std::nullopt;
      words[k * w / 64] |= (mask && x ? ones(w) : x) << (k * w % 64);
    }
    Whole r{{}, n, w, mask};
    if (r.word())
      r.parts.push_back(icon(words[0]));
    else
      for (unsigned k = 0; k < words.size(); k += 2)
        r.parts.push_back(paired(words[k], words[k + 1]));
    return r;
  }
  std::optional<Whole> whole(Value *v, unsigned lane = 8) {
    if (auto it = wholes.find(v); it != wholes.end())
      return it->second;
    if (auto *c = dyn_cast<Constant>(v))
      return constantWhole(c, lane);
    return std::nullopt;
  }
  // All the words of `v`, the lowest first.
  SmallVector<Id, 8> words(const Whole &v) {
    if (v.word())
      return {v.parts[0]};
    SmallVector<Id, 8> r;
    for (Id part : v.parts)
      r.append({emit(OP_VLOW64, T_I64, part), emit(OP_VHIGH64, T_I64, part)});
    return r;
  }
  // The bits of a lane of type `t` as that, and back.
  Id typed(Id x, Type *t) {
    return t->isFloatingPointTy() ? emit(OP_BITCAST, ty(t), x) : x;
  }
  Id untyped(Id x, Type *t) {
    return t->isFloatingPointTy() ? emit(OP_BITCAST, T_I64, x) : x;
  }
  // The lanes of `v`, here, each a `t`.
  Lanes split(const Whole &v, Type *t) {
    Lanes r;
    auto from = words(v);
    for (unsigned k = 0; k < v.n; k++) {
      unsigned at = k * v.lane % 64;
      Id x = from[k * v.lane / 64];
      if (at)
        x = emit(OP_LSHR, T_I64, x, icon(at));
      r.push_back(typed(norm(x, v.mask ? 1 : v.lane), t));
    }
    return r;
  }
  // The same value in all `n` lanes of `w` bits.
  Whole spread(Id x, unsigned n, unsigned w) {
    Whole r{{}, n, w};
    uint64_t times = repeat(1, w, r.size());
    Id word = times == 1 ? x : emit(OP_MUL, T_I64, x, icon(times));
    if (r.word())
      r.parts.push_back(word);
    else
      r.parts.assign(r.size() / 128, twice(word));
    return r;
  }
  // Lanes of type `t` put together, booleans as `lane` bits each.
  Whole join(ArrayRef<Id> from, Type *t, unsigned lane) {
    unsigned n = from.size(), w = bits(t);
    bool mask = w == 1;
    if (mask)
      w = lane;
    auto bitsOf = [&](Id x) {
      x = untyped(x, t);
      return mask ? norm(emit(OP_SUB, T_I64, icon(0), x), w) : x;
    };
    if (n > 1 && all_equal(from))
      return spread(bitsOf(from[0]), n, w).withMask(mask);
    Whole r{{}, n, w, mask};
    SmallVector<Id, 8> made;
    for (unsigned k = 0; k < n; k++) {
      unsigned at = k * w % 64;
      Id x = bitsOf(from[k]);
      if (!at)
        made.push_back(x);
      else
        made.back() =
            emit(OP_OR, T_I64, made.back(), emit(OP_SHL, T_I64, x, icon(at)));
    }
    if (r.word())
      r.parts.push_back(made[0]);
    else
      for (unsigned k = 0; k < made.size(); k += 2)
        r.parts.push_back(paired(made[k], made[k + 1]));
    return r;
  }
  // `v` whole, put together here if it is in lanes, and booleans as `lane`
  // bits each; none if it can't be.
  std::optional<Whole> gather(Value *v, unsigned lane = 8) {
    auto *t = dyn_cast<FixedVectorType>(v->getType());
    if (!t)
      return std::nullopt;
    unsigned w = bits(t->getElementType());
    if (!fits(t->getNumElements(), w == 1 ? lane : w))
      return std::nullopt;
    auto r = whole(v, lane);
    if (!r)
      r = join(lanes(v), t->getElementType(), lane);
    return w == 1 && r->lane != lane ? resized(*r, lane, true) : r;
  }
  // Part `k` of `v` in a vector register.
  Id wide(const Whole &v, unsigned k) {
    return v.word() ? widen(v.parts[0]) : v.parts[k];
  }
  // `name` done on each part of `xs`, if there is an instruction for it.
  std::optional<Whole> machine(const Twine &name, ArrayRef<Whole> xs, bool real,
                               int64_t n = 0) {
    auto &x = xs.front();
    auto *p =
        arm ? pack((name + laneName(x.size(), x.lane, real)).str()) : nullptr;
    if (!p)
      return std::nullopt;
    Whole r{{}, x.n, x.lane};
    for (unsigned k = 0; k < x.parts.size(); k++) {
      SmallVector<Id, 3> args;
      for (auto &y : xs)
        args.push_back(wide(y, k));
      Id v = run(*p, args, n);
      r.parts.push_back(x.word() ? narrow(v, x.size()) : v);
    }
    return r;
  }
  // The lanes of `x` as `w` bits each: extended with zeros or the sign, or
  // only the low bits.
  std::optional<Whole> resized(Whole x, unsigned w, bool sign) {
    if (!arm || !fits(x.n, w))
      return std::nullopt;
    while (x.lane < w) {
      auto &p = wanted((sign ? "sext" : "zext") + laneName(64, x.lane));
      Whole r{{}, x.n, 2 * x.lane, x.mask};
      for (unsigned k = 0; k < x.parts.size(); k++) {
        Id from = wide(x, k), low = run(p, {from});
        if (r.word())
          r.parts.push_back(narrow(low, r.size()));
        else
          r.parts.push_back(low);
        if (!x.word())
          r.parts.push_back(run(p, {upperHalf(from)}));
      }
      x = std::move(r);
    }
    while (x.lane > w) {
      Whole r{{}, x.n, x.lane / 2, x.mask};
      auto &p = wanted("uzp1" + laneName(128, x.lane / 2));
      for (unsigned k = 0; k < x.parts.size(); k += 2) {
        Id from = wide(x, k);
        Id v = run(p, {from, k + 1 < x.parts.size() ? x.parts[k + 1] : from});
        r.parts.push_back(r.word() ? narrow(v, r.size()) : v);
      }
      x = std::move(r);
    }
    return x;
  }
  // Real lanes as wider ones, or narrower.
  std::optional<Whole> resizedReal(const Whole &x, unsigned w) {
    if (x.lane == w)
      return x;
    // Through the width between, a narrower one would be rounded twice.
    if (!arm || !fits(x.n, w) || x.lane > 2 * w)
      return std::nullopt;
    if (x.lane < w) {
      auto &p = wanted("fpext" + laneName(64, x.lane, true));
      Whole r{{}, x.n, 2 * x.lane};
      for (unsigned k = 0; k < x.parts.size(); k++) {
        Id from = wide(x, k), low = run(p, {from});
        r.parts.push_back(r.word() ? narrow(low, r.size()) : low);
        if (!x.word())
          r.parts.push_back(run(p, {upperHalf(from)}));
      }
      return resizedReal(r, w);
    }
    auto &p = wanted("fptrunc" + laneName(128, x.lane, true));
    Whole r{{}, x.n, w};
    for (unsigned k = 0; k < x.parts.size(); k += 2) {
      Id low = run(p, {wide(x, k)});
      r.parts.push_back(r.word() ? narrow(low, r.size())
                                 : run(wanted("zip1.v2i64"),
                                       {low, run(p, {x.parts[k + 1]})}));
    }
    return r;
  }
  // Where the two-vector orders of lanes take lane `j` of `n` from: the first
  // vector's are below n.
  static unsigned laneFrom(unsigned order, unsigned j, unsigned n) {
    switch (order) {
    case 0:
    case 1: // zip1, zip2
      return j / 2 + (order ? n / 2 : 0) + j % 2 * n;
    case 2:
    case 3: // uzp1, uzp2
      return 2 * j + order - 2;
    default: // trn1, trn2
      return j / 2 * 2 + order - 4 + j % 2 * n;
    }
  }
  // The bytes `order` names, in one vector: 16 times a vector of `from` and
  // which byte of it, or below zero for any at all.
  Id arrange(ArrayRef<Id> from, ArrayRef<int> order) {
    unsigned size = order.size();
    SmallVector<unsigned, 4> used;
    for (int k : order)
      if (k >= 0 && !is_contained(used, unsigned(k / 16)))
        used.push_back(k / 16);
    if (used.empty())
      return both(0);
    // Whether byte k of a result whose byte k is byte f(k) of x, then y, is it.
    auto is = [&](unsigned x, unsigned y, auto f) {
      for (unsigned k = 0; k < size; k++) {
        if (order[k] < 0)
          continue;
        unsigned at = f(k);
        if (order[k] != int(16 * (at < 16 ? x : y) + at % 16))
          return false;
      }
      return true;
    };
    unsigned x = used[0], y = used.back();
    if (used.size() == 1) {
      if (is(x, x, [](unsigned k) { return k; }))
        return from[x];
      for (unsigned b : {8, 4, 2, 1}) {
        auto known = llvm::find_if(order, [](int k) { return k >= 0; });
        unsigned lane = (*known % 16) / b;
        if (is(x, x, [&](unsigned k) { return lane * b + k % b; }))
          return run(wanted("dup" + laneName(128, 8 * b)), {from[x]}, lane);
        for (unsigned all : {2, 4, 8})
          if (b < all && is(
                             x, x,
                             [&](unsigned k) {
                               return k / all * all +
                                      (all - b - k % all / b * b) + k % b;
                             }))
            return run(wanted("rev" + Twine(8 * all) + laneName(128, 8 * b)),
                       {from[x]});
      }
    }
    if (used.size() <= 2)
      for (auto [p, q] : {std::pair(x, y), std::pair(y, x), std::pair(x, x)}) {
        static const char *const names[] = {"zip1", "zip2", "uzp1",
                                            "uzp2", "trn1", "trn2"};
        for (unsigned bytes = size; bytes <= 16; bytes += 8)
          for (unsigned b : {8, 4, 2, 1})
            for (unsigned o = 0; b < bytes && o < 6; o++)
              if (is(p, q, [&](unsigned k) {
                    unsigned n = bytes / b, j = laneFrom(o, k / b, n);
                    return j % n * b + k % b + (j < n ? 0 : 16);
                  }))
                return run(wanted(names[o] + laneName(8 * bytes, 8 * b)),
                           {from[p], from[q]});
        for (unsigned bytes = size; bytes <= 16; bytes += 8)
          for (unsigned by = 1; by < bytes; by++)
            if (is(p, q, [&](unsigned k) {
                  return k + by < bytes ? k + by : k + by - bytes + 16;
                }))
              return run(wanted("ext" + laneName(8 * bytes, 8)),
                         {from[p], from[q]}, by);
        // All of one but for a lane of the other.
        for (unsigned b : {8, 4, 2, 1})
          for (unsigned at = 0; p != q && at < size; at += b) {
            int lane = order[at];
            if (lane < 0 || lane / 16 != int(q) || lane % b ||
                !is(
                    p, q,
                    [&](unsigned k) {
                      return k / b * b == at ? lane % 16 + k - at + 16 : k;
                    }))
              continue;
            Id only = run(wanted("dup" + laneName(128, 8 * b)), {from[q]},
                          lane % 16 / b);
            return put(from[p], only, b, at / b);
          }
      }
    // From tables, where a byte past the end is zero.
    Id r = none;
    for (unsigned t : used) {
      uint64_t at[2] = {~0ull, ~0ull};
      for (unsigned k = 0; k < size; k++)
        if (order[k] >= 0 && order[k] / 16 == int(t))
          at[k / 8] ^= (0xffull ^ (order[k] % 16)) << (k % 8 * 8);
      Id bytes = run(wanted("llvm.aarch64.neon.tbl1.v16i8"),
                     {from[t], paired(at[0], at[1])});
      r = r == none ? bytes : packed(OP_VOR, r, bytes);
    }
    return r;
  }
  // `v` with its lane `at`, of `b` bytes, the first of `x`.
  Id put(Id v, Id x, unsigned b, unsigned at) {
    if (b == 8)
      return at ? run(wanted("zip1.v2i64"), {v, x})
                : run(wanted("trn1.v2i64"), {x, upperHalf(v)});
    return run(wanted("ins" + laneName(128, 8 * b)), {v, x}, at);
  }
  // The lanes `order` names of all those of `from` in a row, which are alike;
  // any at all for one below zero.
  std::optional<Whole> ordered(ArrayRef<Whole> from, ArrayRef<int> order) {
    unsigned w = from[0].lane, b = w / 8, per = from[0].n, n = order.size();
    if (!arm || !fits(n, w))
      return std::nullopt;
    SmallVector<Id, 8> parts;
    for (auto &x : from)
      for (unsigned k = 0; k < x.parts.size(); k++)
        parts.push_back(wide(x, k));
    Whole r{{}, n, w, from[0].mask};
    unsigned each = from[0].parts.size(), size = r.word() ? 8 : 16;
    for (unsigned first = 0; first < n * b; first += size) {
      SmallVector<int, 16> bytes(size, -1);
      for (unsigned k = 0; k < size && first + k < n * b; k++) {
        int lane = order[(first + k) / b];
        if (lane < 0)
          continue;
        unsigned at = lane % per * b + k % b;
        bytes[k] = 16 * (lane / per * each + at / 16) + at % 16;
      }
      Id v = arrange(parts, bytes);
      r.parts.push_back(r.word() ? narrow(v, r.size()) : v);
    }
    return r;
  }
  // The high half of a vector in both.
  Id upperHalf(Id v) { return run(wanted("dup.v2i64"), {v}, 1); }
  // What `f` gives for each part of x, and of y.
  template <class F> Whole each(const Whole &x, const Whole &y, F f) {
    Whole r{{}, x.n, x.lane, x.mask && y.mask};
    for (unsigned k = 0; k < x.parts.size(); k++)
      r.parts.push_back(f(x.parts[k], y.parts[k]));
    return r;
  }
  // The same by operation `op` on V128 values, words made such and back.
  Whole lanewise(const Whole &x, const Whole &y, int op) {
    return each(x, y, [&](Id a, Id b) {
      return x.word() ? narrow(packed(op, widen(a), widen(b)), x.size())
                      : packed(op, a, b);
    });
  }
  Whole bitwise(const Whole &x, const Whole &y, int op, int wide) {
    return each(x, y, [&](Id a, Id b) {
      return x.word() ? emit(op, T_I64, a, b) : packed(wide, a, b);
    });
  }
  Whole flipped(const Whole &x) {
    return bitwise(x, constantWhole(~0ull, x.n, x.lane, x.mask), OP_XOR,
                   OP_VXOR);
  }
  // Each lane moved down or up by `count`, zeros coming in.
  std::optional<Whole> shifted(const Whole &x, bool up, unsigned count) {
    if (count >= x.lane || (!x.word() && x.lane == 64))
      return std::nullopt;
    uint64_t stay = up ? ones(x.lane) << count : ones(x.lane) >> count;
    auto kept = constantWhole(stay, x.n, x.lane);
    return each(x, kept, [&](Id a, Id m) {
      if (x.word())
        return emit(OP_AND, T_I64,
                    emit(up ? OP_SHL : OP_LSHR, T_I64, a, icon(count)), m);
      Id r = packed(up ? OP_VSHL32 : OP_VLSHR32, a, none, count);
      return x.lane == 32 ? r : packed(OP_VAND, r, m);
    });
  }
  // Which lanes are below zero, as signed. In a word, each lane's top bit is
  // brought down and multiplied into all of the lane.
  std::optional<Whole> negative(const Whole &x) {
    if (x.lane == 64)
      return std::nullopt;
    Whole r;
    if (x.word()) {
      r = x;
      Id top = emit(OP_AND, T_I64, x.parts[0],
                    icon(repeat(1ull << (x.lane - 1), x.lane, x.size())));
      r.parts[0] =
          emit(OP_MUL, T_I64, emit(OP_LSHR, T_I64, top, icon(x.lane - 1)),
               icon(ones(x.lane)));
    } else
      r = lanewise(constantWhole(0, x.n, x.lane), x,
                   x.lane == 8    ? OP_VCGT8
                   : x.lane == 16 ? OP_VCGT16
                                  : OP_VCGT32);
    r.mask = true;
    return r;
  }
  std::optional<Whole> compared(CmpInst::Predicate p, Whole x, Whole y,
                                Value *with) {
    if (x.lane == 64 || x.mask)
      return std::nullopt;
    auto *zero = dyn_cast<Constant>(with);
    if (zero && zero->isNullValue()) {
      if (p == CmpInst::ICMP_SLT)
        return negative(x);
      if (p == CmpInst::ICMP_SGE)
        return flipped(*negative(x));
    }
    bool equal = p == CmpInst::ICMP_EQ || p == CmpInst::ICMP_NE;
    unsigned at = x.lane == 8 ? 0 : x.lane == 16 ? 1 : 2;
    static const int eq[] = {OP_VCEQ8, OP_VCEQ16, OP_VCEQ32},
                     gt[] = {OP_VCGT8, OP_VCGT16, OP_VCGT32};
    if (CmpInst::isUnsigned(p)) {
      auto sign = constantWhole(1ull << (x.lane - 1), x.n, x.lane);
      x = bitwise(x, sign, OP_XOR, OP_VXOR);
      y = bitwise(y, sign, OP_XOR, OP_VXOR);
      p = ICmpInst::getSignedPredicate(p);
    }
    if (p == CmpInst::ICMP_SLT || p == CmpInst::ICMP_SGE)
      std::swap(x, y);
    auto r = lanewise(x, y, equal ? eq[at] : gt[at]);
    r.mask = true;
    bool not_ = p == CmpInst::ICMP_NE || p == CmpInst::ICMP_SLE ||
                p == CmpInst::ICMP_SGE;
    return not_ ? flipped(r) : r;
  }
  std::optional<Whole> verdict(CmpInst &c, const Twine &kind, const Whole &x,
                               const Whole &y, bool real) {
    auto name = (kind + CmpInst::getPredicateName(c.getPredicate())).str();
    auto *with = dyn_cast<Constant>(c.getOperand(1));
    auto r = !real && with && with->isNullValue()
                 ? machine(name + ".zero", {x}, real)
                 : machine(name, {x, y}, real);
    if (r)
      r->mask = true;
    return r;
  }
  // A product of two that were made wider for it.
  std::optional<Whole> longProduct(Instruction &i, unsigned n, unsigned w) {
    auto *a = dyn_cast<CastInst>(i.getOperand(0)),
         *b = dyn_cast<CastInst>(i.getOperand(1));
    if (!arm || !a || !b || a->getOpcode() != b->getOpcode() ||
        (a->getOpcode() != Instruction::SExt &&
         a->getOpcode() != Instruction::ZExt) ||
        a->getSrcTy() != b->getSrcTy() ||
        bits(a->getSrcTy()->getScalarType()) != w / 2)
      return std::nullopt;
    auto x = whole(a->getOperand(0)), y = whole(b->getOperand(0));
    auto *p =
        pack(("mul." + Twine(a->getOpcodeName()) + laneName(64, w / 2)).str());
    if (!x || !y || !p)
      return std::nullopt;
    Whole r{{}, n, w};
    for (unsigned k = 0; k < x->parts.size(); k++) {
      Id u = wide(*x, k), v = wide(*y, k), low = run(*p, {u, v});
      r.parts.push_back(r.word() ? narrow(low, r.size()) : low);
      if (!x->word())
        r.parts.push_back(run(*p, {upperHalf(u), upperHalf(v)}));
    }
    return r;
  }
  // An intrinsic that is the same on every lane.
  std::optional<Whole> wholeCall(CallInst &c, unsigned w) {
    auto id = c.getIntrinsicID();
    if (id == Intrinsic::not_intrinsic || c.hasOperandBundles())
      return std::nullopt;
    SmallVector<Whole, 3> args;
    for (Value *v : c.args()) {
      if (!v->getType()->isVectorTy()) {
        // Whether zero, or the least number, need give no certain result.
        if (!v->getType()->isIntegerTy(1))
          return std::nullopt;
        continue;
      }
      auto x = gather(v);
      if (!x || x->mask)
        return std::nullopt;
      args.push_back(*x);
    }
    if (id == Intrinsic::vector_partial_reduce_add) {
      auto r = args[0];
      if (r.word() || args[1].lane != r.lane)
        return std::nullopt;
      for (unsigned k = 0; k < args[1].parts.size(); k++) {
        Id &part = r.parts[k % r.parts.size()];
        part = run(wanted("add" + laneName(128, r.lane)),
                   {part, args[1].parts[k]});
      }
      return r;
    }
    if (id == Intrinsic::fshl || id == Intrinsic::fshr) {
      auto by = sameConstant(c.getArgOperand(2));
      if (!by || c.getArgOperand(0) != c.getArgOperand(1))
        return std::nullopt;
      unsigned up = id == Intrinsic::fshl ? *by % w : (w - *by % w) % w;
      if (!up)
        return args[0];
      auto high = machine("shl.n", {args[0]}, false, up),
           low = machine("lshr.n", {args[0]}, false, w - up);
      return high && low ? std::optional(bitwise(*high, *low, OP_OR, OP_VOR))
                         : std::nullopt;
    }
    if (!isTriviallyVectorizable(id))
      return std::nullopt;
    bool real =
        c.getArgOperand(0)->getType()->getScalarType()->isFloatingPointTy();
    auto r = machine(Intrinsic::getBaseName(id).drop_front(5), args, real);
    return r && r->lane == w ? r : std::nullopt;
  }
  // The value every lane of shuffle `s` has, if it is made to spread one.
  static Value *spread(ShuffleVectorInst &s) {
    auto *one = dyn_cast<InsertElementInst>(s.getOperand(0));
    auto *at = one ? dyn_cast<ConstantInt>(one->getOperand(2)) : nullptr;
    if (!at || !at->isZero() ||
        !all_of(s.getShuffleMask(), [](int k) { return k <= 0; }))
      return nullptr;
    return one->getOperand(1);
  }
  static std::optional<uint64_t> sameConstant(Value *v) {
    auto *c = dyn_cast<Constant>(v);
    auto *one = c ? dyn_cast_or_null<ConstantInt>(c->getSplatValue()) : nullptr;
    if (!one || one->getBitWidth() > 64)
      return std::nullopt;
    return one->getZExtValue();
  }
  // Vector instruction `i` done on whole vectors, or none where there is no
  // way but lane by lane. With one operand whole, others are put together.
  std::optional<Whole> wholeOp(Instruction &i) {
    auto *t = dyn_cast<FixedVectorType>(i.getType());
    if (!t || t->getElementType()->isPointerTy())
      return std::nullopt;
    unsigned n = t->getNumElements(), w = bits(t->getElementType());
    bool mask = w == 1;
    if (!mask && !fits(n, w))
      return std::nullopt;
    auto op = i.getOpcode();
    // Booleans are as wide as those that are whole already.
    unsigned lane = mask ? 8 : w;
    bool some = false;
    for (Value *v : i.operands())
      if (auto it = wholes.find(v); it != wholes.end() && !some) {
        some = true;
        if (mask)
          lane = it->second.lane;
      }
    auto take = [&](unsigned k) {
      Value *v = i.getOperand(k);
      return some ? gather(v, lane) : whole(v, lane);
    };
    switch (op) {
    case Instruction::Load: {
      auto &ld = cast<LoadInst>(i);
      if (mask || !ld.isSimple() || ld.getPointerAddressSpace())
        return std::nullopt;
      Whole r{{}, n, w};
      Id p = val(ld.getPointerOperand());
      // What will be compared lane by lane is read to where that is done.
      if (r.size() == 64 && any_of(i.users(), [](User *u) {
            auto *cmp = dyn_cast<ICmpInst>(u);
            return cmp &&
                   !(cmp->isSigned() && isa<Constant>(cmp->getOperand(1)));
          }))
        r.parts.push_back(emit(OP_BITCAST, T_I64, simpleLoad(p, 0, T_F64, 8)));
      else if (r.word())
        r.parts.push_back(simpleLoad(p, 0, T_I64, r.size() / 8));
      else
        for (unsigned at = 0; at < r.size() / 8; at += 16)
          r.parts.push_back(sg_loadmem(h, T_V128, p, at, 16, 0));
      return r;
    }
    case Instruction::Freeze:
      return whole(i.getOperand(0));
    case Instruction::BitCast: {
      auto *from = i.getOperand(0);
      if (mask)
        return std::nullopt;
      if (!from->getType()->isVectorTy()) {
        if (from->getType()->isIntegerTy(128)) {
          Id x = val(from);
          return Whole{
              {paired(emit(OP_LO, T_I64, x), emit(OP_HI, T_I64, x))}, n, w};
        }
        if (n * w <= 64)
          return Whole{{untyped(val(from), from->getType())}, n, w};
        return std::nullopt;
      }
      auto x = whole(from);
      if (!x || x->mask)
        return std::nullopt;
      return Whole{x->parts, n, w};
    }
    case Instruction::ShuffleVector: {
      auto &s = cast<ShuffleVectorInst>(i);
      if (auto *x = spread(s); x && !mask)
        return spread(untyped(val(x), x->getType()), n, w);
      auto x = take(0);
      if (!some || !x)
        return std::nullopt;
      if (isa<UndefValue>(i.getOperand(1)))
        return ordered({*x}, s.getShuffleMask());
      auto y = take(1);
      return y && x->lane == y->lane ? ordered({*x, *y}, s.getShuffleMask())
                                     : std::nullopt;
    }
    case Instruction::InsertElement: {
      auto *at = dyn_cast<ConstantInt>(i.getOperand(2));
      if (!arm || mask || n * w < 128 || !at || at->getValue().uge(n) ||
          !wholes.contains(i.getOperand(0)))
        return std::nullopt;
      auto r = *whole(i.getOperand(0));
      unsigned per = 128 / w, k = at->getZExtValue();
      auto *x = i.getOperand(1);
      Id &part = r.parts[k / per];
      part = put(part, widen(untyped(val(x), x->getType())), w / 8, k % per);
      return r;
    }
    case Instruction::ICmp: {
      auto &cmp = cast<ICmpInst>(i);
      auto x = take(0), y = take(1);
      if (!x || !y)
        return std::nullopt;
      if (auto r = compared(cmp.getPredicate(), *x, *y, cmp.getOperand(1)))
        return r;
      return x->mask ? std::nullopt : verdict(cmp, "icmp.", *x, *y, false);
    }
    case Instruction::FCmp: {
      auto x = take(0), y = take(1);
      if (!x || !y)
        return std::nullopt;
      return verdict(cast<FCmpInst>(i), "fcmp.", *x, *y, true);
    }
    case Instruction::Trunc: {
      if (!mask) {
        auto x = some ? gather(i.getOperand(0)) : std::nullopt;
        return x ? resized(*x, w, false) : std::nullopt;
      }
      // Each lane's lowest bit: its top one, if that was just brought down.
      if (auto *down = dyn_cast<BinaryOperator>(i.getOperand(0));
          down && down->getOpcode() == Instruction::LShr)
        if (auto x = whole(down->getOperand(0)); x && !x->mask)
          if (auto by = sameConstant(down->getOperand(1));
              by && *by == x->lane - 1)
            return negative(*x);
      auto x = whole(i.getOperand(0));
      if (!x || x->mask)
        return std::nullopt;
      auto up = shifted(*x, true, x->lane - 1);
      return up ? negative(*up) : std::nullopt;
    }
    case Instruction::SExt:
    case Instruction::ZExt: {
      auto x = take(0);
      if (some && x && !x->mask)
        return resized(*x, w, op == Instruction::SExt);
      if (!x || !x->mask || x->lane != w)
        return std::nullopt;
      x->mask = false;
      return op == Instruction::SExt
                 ? *x
                 : bitwise(*x, constantWhole(1, n, w), OP_AND, OP_VAND);
    }
    case Instruction::Select: {
      auto x = take(1), y = take(2);
      auto *test = i.getOperand(0);
      if (!x || !y || x->lane != y->lane || x->mask != y->mask)
        return std::nullopt;
      std::optional<Whole> m;
      if (test->getType()->isVectorTy())
        m = take(0);
      else {
        Id all = emit(OP_SUB, T_I64, icon(0), val(test));
        m = Whole{{}, n, x->lane, true};
        if (m->word())
          m->parts.push_back(norm(all, m->size()));
        else
          m->parts.assign(x->parts.size(), twice(all));
      }
      if (!m || !m->mask || m->lane != x->lane)
        return std::nullopt;
      // What differs, where the mask is, changes y to x.
      auto apart = bitwise(*x, *y, OP_XOR, OP_VXOR);
      return bitwise(*y,
                     each(apart, *m,
                          [&](Id a, Id b) {
                            return m->word() ? emit(OP_AND, T_I64, a, b)
                                             : packed(OP_VAND, a, b);
                          }),
                     OP_XOR, OP_VXOR)
          .withMask(x->mask);
    }
    case Instruction::And:
    case Instruction::Or:
    case Instruction::Xor: {
      auto x = take(0), y = take(1);
      if (!x || !y || x->lane != y->lane)
        return std::nullopt;
      return op == Instruction::And  ? bitwise(*x, *y, OP_AND, OP_VAND)
             : op == Instruction::Or ? bitwise(*x, *y, OP_OR, OP_VOR)
                                     : bitwise(*x, *y, OP_XOR, OP_VXOR);
    }
    case Instruction::LShr:
    case Instruction::Shl:
    case Instruction::AShr: {
      auto x = take(0);
      auto by = sameConstant(i.getOperand(1));
      if (!x || mask)
        return std::nullopt;
      if (by && !*by)
        return x;
      if (by && *by < w) {
        auto r = op == Instruction::AShr
                     ? std::nullopt
                     : shifted(*x, op == Instruction::Shl, *by);
        return r ? r
                 : machine(Twine(i.getOpcodeName()) + ".n", {*x}, false, *by);
      }
      auto y = take(1);
      return y ? machine(i.getOpcodeName(), {*x, *y}, false) : std::nullopt;
    }
    case Instruction::Mul: {
      if (mask)
        return std::nullopt;
      if (auto r = longProduct(i, n, w))
        return r;
      auto x = take(0), y = take(1);
      return x && y ? machine("mul", {*x, *y}, false) : std::nullopt;
    }
    case Instruction::FNeg: {
      auto x = take(0);
      return x ? machine("fneg", {*x}, true) : std::nullopt;
    }
    case Instruction::FAdd:
    case Instruction::FSub:
    case Instruction::FMul:
    case Instruction::FDiv: {
      auto x = take(0), y = take(1);
      return x && y ? machine(i.getOpcodeName(), {*x, *y}, true) : std::nullopt;
    }
    case Instruction::FPExt:
    case Instruction::FPTrunc: {
      auto x = some ? gather(i.getOperand(0)) : std::nullopt;
      return x ? resizedReal(*x, w) : std::nullopt;
    }
    case Instruction::SIToFP:
    case Instruction::UIToFP: {
      // A narrower integer is exactly one as wide as the result.
      bool sign = op == Instruction::SIToFP;
      auto x = take(0);
      if (x && x->mask && !sign)
        x = bitwise(*x, constantWhole(1, n, w), OP_AND, OP_VAND);
      if (x && x->lane < w)
        x = resized(*x, w, sign);
      return x && x->lane == w ? machine(i.getOpcodeName(), {*x}, true)
                               : std::nullopt;
    }
    case Instruction::FPToSI:
    case Instruction::FPToUI: {
      auto x = some && !mask ? gather(i.getOperand(0)) : std::nullopt;
      if (x && x->lane < w)
        x = resizedReal(*x, w);
      if (x)
        x = machine(i.getOpcodeName(), {*x}, true);
      return x ? resized(*x, w, false) : std::nullopt;
    }
    case Instruction::Call:
      return some && !mask ? wholeCall(cast<CallInst>(i), w) : std::nullopt;
    case Instruction::Add:
    case Instruction::Sub: {
      auto x = take(0), y = take(1);
      if (!x || !y || mask)
        return std::nullopt;
      static const int add[] = {OP_VADD8, OP_VADD16, OP_VADD32, OP_VADD64},
                       sub[] = {OP_VSUB8, OP_VSUB16, OP_VSUB32, OP_VSUB64};
      return lanewise(*x, *y,
                      (op == Instruction::Add ? add : sub)[Log2_32(w) - 3]);
    }
    default:
      return std::nullopt;
    }
  }
  // The values of a vector's lanes, or the one value of anything else.
  Lanes lanes(Value *v) {
    if (!v->getType()->isVectorTy())
      return {val(v)};
    auto it = vectors.find(v);
    if (it != vectors.end())
      return it->second;
    if (auto kept = wholes.find(v); kept != wholes.end())
      return split(kept->second, v->getType()->getScalarType());
    auto *c = dyn_cast<Constant>(v);
    auto [n, w] = shape(v->getType());
    if (!c && faults)
      return Lanes(n, standIn(v));
    if (!c)
      unsupported("vector source", v);
    Lanes r;
    for (unsigned i = 0; i < n; ++i) {
      auto *e = c->getAggregateElement(i);
      if (!e)
        unsupported("constant vector", v);
      r.push_back(val(e));
    }
    return r;
  }
  static bool reduction(Intrinsic::ID op) {
    switch (op) {
    case Intrinsic::vector_reduce_add:
    case Intrinsic::vector_reduce_mul:
    case Intrinsic::vector_reduce_xor:
    case Intrinsic::vector_reduce_fadd:
    case Intrinsic::vector_reduce_fmul:
    case Intrinsic::vector_reduce_fmax:
    case Intrinsic::vector_reduce_fmin:
    case Intrinsic::vector_reduce_fmaximum:
    case Intrinsic::vector_reduce_fminimum:
    case Intrinsic::vector_reduce_and:
    case Intrinsic::vector_reduce_or:
    case Intrinsic::vector_reduce_smax:
    case Intrinsic::vector_reduce_umax:
    case Intrinsic::vector_reduce_smin:
    case Intrinsic::vector_reduce_umin:
      return true;
    default:
      return false;
    }
  }
  Id minmax(Id x, Id y, unsigned w, bool sign, bool minimum) {
    auto cmp = emit(OP_ICMP, T_I64, sign ? asSigned(x, w) : x,
                    sign ? asSigned(y, w) : y, none, sign ? 2 : 6);
    return emit(OP_SELECT, T_I64, cmp, minimum ? x : y, minimum ? y : x);
  }
  // Vectors that are whole wherever a PHI brings them from.
  static bool wholePhi(Type *t) {
    auto *v = dyn_cast<FixedVectorType>(t);
    if (!v || v->getElementType()->isPointerTy())
      return false;
    unsigned w = bits(v->getElementType());
    return w > 1 && fits(v->getNumElements(), w);
  }
  // Vector `i`, made. A PHI reads its operands at the end of each way in, when
  // nothing more can be computed there.
  Id keep(const Instruction &i, Whole v) {
    auto *t = i.getType();
    if (!wholePhi(t) &&
        any_of(i.users(), [](auto *u) { return isa<PHINode>(u); }))
      vectors[&i] = split(v, t->getScalarType());
    wholes.insert({&i, std::move(v)});
    return none;
  }
  Id keep(const Instruction &i, Lanes v) {
    auto *t = i.getType();
    if (wholePhi(t) &&
        any_of(i.users(), [](auto *u) { return isa<PHINode>(u); }))
      wholes.insert({&i, join(v, t->getScalarType(), 8)});
    vectors[&i] = std::move(v);
    return none;
  }
  // Of an array that `grouped` knows, what its elements are in registers.
  DenseMap<const Value *, SmallVector<Id, 4>> groups;
  static unsigned groupKind(Type *t) {
    return !t->isVectorTy()                                    ? ty(t)
           : t->getPrimitiveSizeInBits().getFixedValue() == 64 ? T_F64
                                                               : T_V128;
  }
  SmallVector<Id, 4> groupOf(Value *v) {
    auto *t = v->getType();
    if (t->isVectorTy()) {
      auto x = gather(v);
      if (!x)
        unsupported("vector in a call", v);
      return {x->word() ? asDouble(x->parts[0]) : x->parts[0]};
    }
    if (auto it = groups.find(v); it != groups.end())
      return it->second;
    auto *c = dyn_cast<Constant>(v);
    if (!c)
      unsupported("unmapped group", v);
    SmallVector<Id, 4> r;
    for (unsigned k = 0; k < t->getArrayNumElements(); k++) {
      auto *e = c->getAggregateElement(k);
      r.push_back(e->getType()->isVectorTy() ? groupOf(e)[0] : val(e));
    }
    return r;
  }
  void bindGroup(const Value *v, ArrayRef<Id> parts) {
    auto *t = v->getType();
    if (!t->isVectorTy()) {
      groups[v].assign(parts.begin(), parts.end());
      return;
    }
    auto [n, w] = shape(t);
    Whole x{{}, n, w};
    x.parts.push_back(x.word() ? emit(OP_BITCAST, T_I64, parts[0]) : parts[0]);
    if (auto *i = dyn_cast<Instruction>(v))
      keep(*i, std::move(x));
    else
      wholes.insert({v, std::move(x)});
  }
  // What moves such an array to or from memory, or takes it apart.
  bool groupOp(Instruction &i) {
    auto array = [](Type *t) { return t->isArrayTy() && !grouped(t).empty(); };
    auto each = [&](Type *t, auto does) {
      auto types = grouped(t);
      for (auto [k, e] : enumerate(types))
        does(k, groupKind(e),
             unsigned(k * dl.getTypeAllocSize(e).getFixedValue()),
             unsigned(dl.getTypeStoreSize(e).getFixedValue()));
    };
    if (auto *l = dyn_cast<LoadInst>(&i);
        l && l->isSimple() && array(l->getType())) {
      Id p = val(l->getPointerOperand());
      SmallVector<Id, 4> r;
      each(l->getType(), [&](unsigned, unsigned kind, unsigned at, unsigned n) {
        r.push_back(sg_loadmem(h, kind, p, at, n, 0));
      });
      bindGroup(l, r);
      return true;
    }
    if (auto *s = dyn_cast<StoreInst>(&i);
        s && s->isSimple() && array(s->getValueOperand()->getType())) {
      Id p = val(s->getPointerOperand());
      auto x = groupOf(s->getValueOperand());
      each(s->getValueOperand()->getType(),
           [&](unsigned k, unsigned, unsigned at, unsigned n) {
             sg_storemem(h, p, x[k], at, n, 0);
           });
      return true;
    }
    if (auto *get = dyn_cast<ExtractValueInst>(&i);
        get && get->getNumIndices() == 1 &&
        array(get->getAggregateOperand()->getType())) {
      Id x = groupOf(get->getAggregateOperand())[get->getIndices()[0]];
      if (i.getType()->isVectorTy())
        bindGroup(&i, x);
      else
        vals[&i] = x;
      return true;
    }
    if (auto *put = dyn_cast<InsertValueInst>(&i);
        put && put->getNumIndices() == 1 && array(i.getType())) {
      auto x = groupOf(put->getAggregateOperand());
      auto *e = put->getInsertedValueOperand();
      x[put->getIndices()[0]] =
          e->getType()->isVectorTy() ? groupOf(e)[0] : val(e);
      bindGroup(&i, x);
      return true;
    }
    return false;
  }
  // A value between general registers and the low bits of a vector one.
  Id inVector(Value *v) { return widen(untyped(val(v), v->getType())); }
  Id fromVector(Id v, Type *t) { return typed(narrow(v, bits(t)), t); }
  // Instruction `i` a lane at a time: what the same does to scalars.
  std::unique_ptr<Module> alone;
  Lanes scalarized(Instruction &i) {
    auto [n, w] = shape(i.getType());
    auto *call = dyn_cast<CallInst>(&i);
    if (!alone) {
      alone = std::make_unique<Module>("lanes", i.getContext());
      alone->setDataLayout(dl);
      alone->setTargetTriple(i.getModule()->getTargetTriple());
    }
    Function *scalar = nullptr;
    if (call) {
      auto id = call->getIntrinsicID();
      SmallVector<Type *, 4> types;
      if (id == Intrinsic::not_intrinsic || !isTriviallyVectorizable(id) ||
          call->hasOperandBundles() ||
          !Intrinsic::isSignatureValid(id, call->getFunctionType(), types))
        unsupported("vector call", &i);
      for (auto &t : types)
        t = t->getScalarType();
      scalar = Intrinsic::getOrInsertDeclaration(alone.get(), id, types);
    } else if (!isa<BinaryOperator, UnaryOperator, CastInst, CmpInst,
                    SelectInst, FreezeInst>(i))
      unsupported("vector operation", &i);
    SmallVector<Value *, 4> operands;
    if (call)
      operands.append(call->arg_begin(), call->arg_end());
    else
      operands.append(i.op_begin(), i.op_end());
    SmallVector<Lanes, 4> from;
    for (Value *v : operands) {
      bool varies = v->getType()->isVectorTy() && !isa<Constant>(v);
      from.push_back(varies ? lanes(v) : Lanes());
      if (varies && from.back().size() != n)
        unsupported("vector operand shape", &i);
    }
    auto *block = BasicBlock::Create(
        i.getContext(), "",
        Function::Create(FunctionType::get(Type::getVoidTy(i.getContext()), {}),
                         Function::InternalLinkage, "", *alone));
    Lanes r;
    for (unsigned k = 0; k < n; k++) {
      SmallVector<std::unique_ptr<Argument>, 4> standing;
      SmallVector<Value *, 4> with;
      for (auto [v, lanes] : zip(operands, from))
        if (!lanes.empty()) {
          standing.push_back(
              std::make_unique<Argument>(v->getType()->getScalarType()));
          with.push_back(standing.back().get());
          vals[with.back()] = lanes[k];
        } else if (auto *c = dyn_cast<Constant>(v);
                   c && v->getType()->isVectorTy()) {
          with.push_back(c->getAggregateElement(k));
          if (!with.back())
            unsupported("constant vector", v);
        } else
          with.push_back(v);
      Instruction *one;
      if (call)
        one = CallInst::Create(scalar, with, "", block);
      else {
        one = i.clone();
        one->mutateType(i.getType()->getScalarType());
        for (auto [at, v] : enumerate(with))
          one->setOperand(at, v);
        one->insertInto(block, block->end());
      }
      r.push_back(inst(*one));
      high.erase(one);
      one->eraseFromParent();
      for (auto &v : standing)
        vals.erase(v.get());
    }
    block->getParent()->eraseFromParent();
    return r;
  }
  // Memory at p as vectors of `n` lanes of `w` bits, one after another.
  SmallVector<Whole, 4> readWhole(Id p, unsigned count, unsigned n,
                                  unsigned w) {
    SmallVector<Whole, 4> r;
    unsigned size = n * w / 8;
    for (unsigned k = 0; k < count; k++)
      r.push_back({{size == 16 ? sg_loadmem(h, T_V128, p, k * size, 16, 0)
                               : simpleLoad(p, k * size, T_I64, size)},
                   n,
                   w});
    return r;
  }
  void writeWhole(Id p, unsigned offset, const Whole &v) {
    if (v.word())
      simpleStore(p, offset, v.parts[0], v.size() / 8);
    else
      for (unsigned k = 0; k < v.parts.size(); k++)
        sg_storemem(h, p, v.parts[k], offset + 16 * k, 16, 0);
  }
  Whole reordered(ArrayRef<Whole> from, ArrayRef<int> order) {
    auto r = ordered(from, order);
    if (!r)
      reject("order of vector lanes");
    return *r;
  }
  // A read or write of several vectors by AArch64's ld2 to ld4, st2 to st4 and
  // their like: lanes of each in turn (`op` as "ld3"), the same in all lanes
  // ("ld3r"), only lane `at` of each ("ld3lane"), or one vector after another
  // ("st1x3").
  Id structured(CallInst &c, StringRef op) {
    bool load = op.consume_front("ld");
    if (!load)
      op = op.drop_front(2);
    unsigned count = op[0] - '0';
    StringRef how = op.drop_front();
    if (how.consume_front("x")) {
      count = how[0] - '0';
      how = "x";
    }
    Value *where = c.getArgOperand(c.arg_size() - 1);
    Type *t = load ? c.getType()->getStructElementType(0)
                   : c.getArgOperand(0)->getType();
    auto [n, w] = shape(t);
    if (!fits(n, w) || where->getType()->getPointerAddressSpace())
      unsupported("several vectors in memory", &c);
    Id p = val(where);
    SmallVector<Whole, 4> r;
    auto given = [&](unsigned k) {
      auto v = gather(c.getArgOperand(k));
      if (!v)
        unsupported("several vectors in memory", &c);
      return *v;
    };
    auto lane = [&] {
      auto *at = dyn_cast<ConstantInt>(c.getArgOperand(count));
      if (!at || at->getValue().uge(n))
        unsupported("lane in memory", &c);
      return unsigned(at->getZExtValue());
    };
    SmallVector<int, 64> order;
    if (how == "x")
      for (unsigned k = 0; k < count; k++)
        if (load)
          r.push_back(readWhole(p, count, n, w)[k]);
        else
          writeWhole(p, k * n * w / 8, given(k));
    else if (how == "r")
      for (unsigned k = 0; k < count; k++)
        r.push_back(spread(simpleLoad(p, k * w / 8, T_I64, w / 8), n, w));
    else if (how == "lane" && load) {
      unsigned at = lane();
      for (unsigned j = 0; j < n; j++)
        order.push_back(j == at ? n : j);
      for (unsigned k = 0; k < count; k++) {
        Whole one = spread(simpleLoad(p, k * w / 8, T_I64, w / 8), n, w);
        r.push_back(reordered({given(k), one}, order));
      }
    } else if (how == "lane") {
      unsigned at = lane();
      for (unsigned k = 0; k < count; k++) {
        auto v = given(k);
        Id x = words(v)[at * w / 64];
        if (at * w % 64)
          x = emit(OP_LSHR, T_I64, x, icon(at * w % 64));
        simpleStore(p, k * w / 8, x, w / 8);
      }
    } else if (load) {
      auto from = readWhole(p, count, n, w);
      for (unsigned k = 0; k < count; k++) {
        order.clear();
        for (unsigned j = 0; j < n; j++)
          order.push_back(j * count + k);
        r.push_back(reordered(from, order));
      }
    } else {
      SmallVector<Whole, 4> from;
      for (unsigned k = 0; k < count; k++)
        from.push_back(given(k));
      for (unsigned k = 0; k < count; k++) {
        order.clear();
        for (unsigned j = k * n; j < (k + 1) * n; j++)
          order.push_back(j % count * n + j / count);
        writeWhole(p, k * n * w / 8, reordered(from, order));
      }
    }
    if (load)
      wholeFields[&c] = std::move(r);
    return none;
  }
  // An intrinsic that is an instruction on AArch64's vector registers.
  Id neon(CallInst &c) {
    StringRef name = c.getCalledFunction()->getName(), op = name;
    op.consume_front("llvm.aarch64.neon.");
    op = op.split('.').first;
    if (c.hasOperandBundles())
      unsupported("vector call bundle", &c);
    if (op.starts_with("ld") || op.starts_with("st"))
      return structured(c, op);
    auto *t = c.getType();
    auto operand = [&](unsigned k) {
      Value *v = c.getArgOperand(k);
      if (!v->getType()->isVectorTy())
        return inVector(v);
      auto x = gather(v);
      if (!x || x->parts.size() != 1)
        unsupported("vector operand", &c);
      return wide(*x, 0);
    };
    Id v;
    if (bool onto = op.starts_with("tbx");
        (onto || op.starts_with("tbl")) && op[3] > '1') {
      // A table in several registers is a table in each, with indexes less by
      // what is in those before: one past the end gives zero, or for tbx
      // changes nothing.
      unsigned tables = op[3] - '0', size = shape(t).first;
      Id index = operand(onto + tables);
      auto &p = wanted("llvm.aarch64.neon.tb" + Twine(onto ? "x1" : "l1") +
                       laneName(8 * size, 8));
      v = onto ? operand(0) : none;
      for (unsigned k = 0; k < tables; k++) {
        Id at =
            k ? packed(OP_VSUB8, index, both(repeat(16 * k, 8, 64))) : index;
        Id table = operand(onto + k);
        if (onto)
          v = run(p, {v, table, at});
        else {
          Id found = run(p, {table, at});
          v = v == none ? found : packed(OP_VOR, v, found);
        }
      }
    } else {
      auto *p = arm ? pack(name) : nullptr;
      if (!p || (c.arg_size() != p->args && c.arg_size() != p->args + 1u))
        unsupported("vector call", &c);
      SmallVector<Id, 4> args;
      for (unsigned k = 0; k < p->args; k++)
        args.push_back(operand(k));
      int64_t n = 0;
      if (c.arg_size() > p->args) {
        Value *last = c.getArgOperand(p->args);
        auto *one = dyn_cast<ConstantInt>(last);
        auto same =
            one ? std::optional(one->getZExtValue()) : sameConstant(last);
        if (!same || *same < p->low || *same > p->high)
          unsupported("vector constant", &c);
        n = *same;
      }
      v = run(*p, args, n);
    }
    if (!t->isVectorTy())
      return fromVector(v, t);
    auto [n, w] = shape(t);
    Whole r{{}, n, w};
    r.parts.push_back(r.word() ? narrow(v, r.size()) : v);
    return keep(c, std::move(r));
  }
  // What of memory a mask lets through, a lane at a time. Where it lets
  // nothing, a place of our own is read or written.
  Id masked(CallInst &c) {
    auto id = c.getIntrinsicID();
    bool load = id == Intrinsic::masked_load || id == Intrinsic::masked_gather;
    Type *t = load ? c.getType() : c.getArgOperand(0)->getType();
    auto [n, w] = shape(t);
    if (w < 8)
      unsupported("masked memory", &c);
    auto *e = t->getScalarType();
    Value *where = c.getArgOperand(load ? 0 : 1);
    auto which = lanes(c.getArgOperand(load ? 1 : 2));
    auto with = lanes(c.getArgOperand(load ? 2 : 0));
    auto at = lanes(where);
    Id nowhere = sg_slot(h, 8, 8);
    Lanes r;
    for (unsigned k = 0; k < n; k++) {
      Id p = where->getType()->isVectorTy()
                 ? at[k]
                 : emit(OP_ADD, T_I64, at[0], icon(k * w / 8));
      p = emit(OP_SELECT, T_I64, which[k], p, nowhere);
      if (load)
        r.push_back(emit(OP_SELECT, ty(e), which[k],
                         simpleLoad(p, 0, ty(e), w / 8), with[k]));
      else
        simpleStore(p, 0, with[k], w / 8);
    }
    return load ? keep(c, std::move(r)) : none;
  }
  // All the lanes of a vector put together as one.
  Id reduced(CallInst &c) {
    if (c.hasOperandBundles())
      unsupported("reduction bundle", &c);
    auto kind = c.getIntrinsicID();
    auto *t = c.getType();
    unsigned w = bits(t);
    // Those of real numbers in order start from a number.
    bool starts = kind == Intrinsic::vector_reduce_fadd ||
                  kind == Intrinsic::vector_reduce_fmul;
    Value *v = c.getArgOperand(starts);
    // Whether all of the lanes are true, or any.
    if (auto x = whole(v); x && x->mask &&
                           (kind == Intrinsic::vector_reduce_and ||
                            kind == Intrinsic::vector_reduce_or)) {
      bool every = kind == Intrinsic::vector_reduce_and;
      Id all = x->parts[0];
      for (unsigned k = 1; k < x->parts.size(); k++)
        all = packed(every ? OP_VAND : OP_VOR, all, x->parts[k]);
      if (!x->word())
        all = emit(every ? OP_AND : OP_OR, T_I64, emit(OP_VLOW64, T_I64, all),
                   emit(OP_VHIGH64, T_I64, all));
      return emit(OP_ICMP, T_I64, all, icon(every ? ones(x->size()) : 0), none,
                  every ? 0 : 1);
    }
    static const std::pair<unsigned, const char *> names[] = {
        {Intrinsic::vector_reduce_add, "add"},
        {Intrinsic::vector_reduce_mul, "mul"},
        {Intrinsic::vector_reduce_and, "and"},
        {Intrinsic::vector_reduce_or, "or"},
        {Intrinsic::vector_reduce_xor, "xor"},
        {Intrinsic::vector_reduce_umax, "umax"},
        {Intrinsic::vector_reduce_smax, "smax"},
        {Intrinsic::vector_reduce_umin, "umin"},
        {Intrinsic::vector_reduce_smin, "smin"},
        {Intrinsic::vector_reduce_fmax, "fmax"},
        {Intrinsic::vector_reduce_fmin, "fmin"},
        {Intrinsic::vector_reduce_fmaximum, "fmaximum"},
        {Intrinsic::vector_reduce_fminimum, "fminimum"}};
    auto *name = llvm::find_if(names, [&](auto &n) { return n.first == kind; });
    if (wholes.contains(v) && name != std::end(names)) {
      auto x = *whole(v);
      bool real = t->isFloatingPointTy();
      auto suffix = laneName(x.size(), x.lane, real);
      // LLVM's names for the same on two.
      StringRef two = name->second;
      if (real)
        two = two == "fmax"   ? "maxnum"
              : two == "fmin" ? "minnum"
                              : two.drop_front();
      auto *last = pack(("reduce." + Twine(name->second) + suffix).str()),
           *step = pack((two + suffix).str());
      if (arm && !x.mask && last && step && x.size() >= 64) {
        Id all = wide(x, 0);
        for (unsigned k = 1; k < x.parts.size(); k++)
          all = run(*step, {all, x.parts[k]});
        return fromVector(run(*last, {all}), t);
      }
    }
    auto l = lanes(v);
    Id x = starts ? val(c.getArgOperand(0)) : l.front();
    for (Id y : ArrayRef(l).drop_front(starts ? 0 : 1))
      switch (kind) {
      case Intrinsic::vector_reduce_umax:
      case Intrinsic::vector_reduce_smax:
      case Intrinsic::vector_reduce_umin:
      case Intrinsic::vector_reduce_smin:
        x = minmax(x, y, w,
                   kind == Intrinsic::vector_reduce_smin ||
                       kind == Intrinsic::vector_reduce_smax,
                   kind == Intrinsic::vector_reduce_umin ||
                       kind == Intrinsic::vector_reduce_smin);
        break;
      default: {
        int code = kind == Intrinsic::vector_reduce_and        ? OP_AND
                   : kind == Intrinsic::vector_reduce_or       ? OP_OR
                   : kind == Intrinsic::vector_reduce_xor      ? OP_XOR
                   : kind == Intrinsic::vector_reduce_add      ? OP_ADD
                   : kind == Intrinsic::vector_reduce_mul      ? OP_MUL
                   : kind == Intrinsic::vector_reduce_fadd     ? OP_FADD
                   : kind == Intrinsic::vector_reduce_fmul     ? OP_FMUL
                   : kind == Intrinsic::vector_reduce_fmax     ? OP_FMAXNM
                   : kind == Intrinsic::vector_reduce_fmin     ? OP_FMINNM
                   : kind == Intrinsic::vector_reduce_fmaximum ? OP_FMAX
                                                               : OP_FMIN;
        x = emit(code, ty(t), x, y);
      }
      }
    return t->isFloatingPointTy() ? x : norm(x, w);
  }
  Id vectorOp(Instruction &i) {
    auto op = i.getOpcode();
    auto *t = i.getType();
    if (auto r = wholeOp(i))
      return keep(i, std::move(*r));
    if (op == Instruction::Store) {
      auto &st = cast<StoreInst>(i);
      auto [n, w] = shape(st.getValueOperand()->getType());
      if (!st.isSimple() || st.getPointerAddressSpace() || w < 8)
        unsupported("vector store", &i);
      if (auto v = whole(st.getValueOperand())) {
        Id p = val(st.getPointerOperand());
        if (v->mask)
          unsupported("vector store", &i);
        writeWhole(p, 0, *v);
        return none;
      }
      auto l = lanes(st.getValueOperand());
      Id p = val(st.getPointerOperand());
      for (unsigned k = 0; k < n; k++)
        simpleStore(p, k * (w / 8), l[k], w / 8);
      return none;
    }
    if (op == Instruction::ExtractElement) {
      auto idx = dyn_cast<ConstantInt>(i.getOperand(1));
      auto it = wholes.find(i.getOperand(0));
      if (it != wholes.end() && (!idx || !vectors.contains(i.getOperand(0))) &&
          (!idx || idx->getValue().ult(it->second.n))) {
        auto &v = it->second;
        Id x, at;
        if (idx) {
          unsigned bit = idx->getZExtValue() * v.lane;
          x = v.word() ? v.parts[0]
                       : emit(bit % 128 < 64 ? OP_VLOW64 : OP_VHIGH64, T_I64,
                              v.parts[bit / 128]);
          at = bit % 64 ? icon(bit % 64) : none;
        } else {
          // Which word, and from which of its bits.
          Id bit = emit(OP_MUL, T_I64, val(i.getOperand(1)), icon(v.lane));
          Id word = emit(OP_LSHR, T_I64, bit, icon(6));
          auto all = words(v);
          x = all[0];
          for (unsigned k = 1; k < all.size(); k++)
            x = emit(OP_SELECT, T_I64,
                     emit(OP_ICMP, T_I64, word, icon(k), none, 0), all[k], x);
          at = emit(OP_AND, T_I64, bit, icon(63));
        }
        if (at != none)
          x = emit(OP_LSHR, T_I64, x, at);
        return typed(norm(x, v.mask ? 1 : v.lane), t);
      }
      auto l = lanes(i.getOperand(0));
      if (idx && idx->getValue().uge(l.size()))
        unsupported("vector index", &i);
      if (idx)
        return l[idx->getZExtValue()];
      Id x = l[0];
      for (unsigned k = 1; k < l.size(); k++)
        x = emit(OP_SELECT, ty(t),
                 emit(OP_ICMP, T_I64, val(i.getOperand(1)), icon(k), none, 0),
                 l[k], x);
      return x;
    }
    if (op == Instruction::BitCast && !t->isVectorTy()) {
      auto *from = i.getOperand(0);
      auto [n, w] = shape(from->getType());
      if (n * w == 128 && t->isIntegerTy(128))
        if (auto v = gather(from); v && !v->mask) {
          auto all = words(*v);
          return emit(OP_PAIR, T_I128, all[0], all[1]);
        }
      if (n * w <= 64 && w > 1 && n * w == bits(t))
        if (auto v = gather(from))
          return typed(v->parts[0], t);
      if (!t->isIntegerTy() ||
          !i.getOperand(0)->getType()->getScalarType()->isIntegerTy() ||
          n * w != bits(t))
        unsupported("vector bitcast", &i);
      auto l = lanes(i.getOperand(0));
      Id x = l.front();
      for (unsigned k = 1; k < n; k++)
        x = emit(OP_OR, T_I64, x, emit(OP_SHL, T_I64, l[k], icon(k * w)));
      return x;
    }
    if (auto *c = dyn_cast<CallInst>(&i); c && reduction(c->getIntrinsicID()))
      return reduced(*c);
    auto [n, w] = shape(t);
    auto laneTy = ty(t->getScalarType());
    Lanes r;
    switch (op) {
    case Instruction::IntToPtr:
    case Instruction::PtrToInt:
      // These are bit-preserving only for the native address space and
      // full-width integer lanes. shape() validates both vector types.
      if (w != 64 || shape(i.getOperand(0)->getType()).second != 64)
        unsupported("narrow vector pointer conversion", &i);
      r = lanes(i.getOperand(0));
      break;
    case Instruction::GetElementPtr: {
      auto &g = cast<GetElementPtrInst>(i);
      if (g.getPointerAddressSpace() || g.getNumIndices() != 1 ||
          !g.getSourceElementType()->isSized() ||
          g.getSourceElementType()->isScalableTy())
        unsupported("vector GEP", &i);
      auto stride =
          dl.getTypeAllocSize(g.getSourceElementType()).getFixedValue();
      Value *ptr = g.getPointerOperand();
      Value *idx = i.getOperand(1);
      auto bases =
          ptr->getType()->isVectorTy() ? lanes(ptr) : Lanes(n, val(ptr));
      auto offsets =
          idx->getType()->isVectorTy() ? lanes(idx) : Lanes(n, val(idx));
      auto width = bits(idx->getType()->getScalarType());
      for (unsigned k = 0; k < n; k++)
        r.push_back(emit(OP_PTRADD, T_I64, bases[k],
                         asSigned(offsets[k], width), none, stride));
      break;
    }
    case Instruction::BitCast: {
      auto *v = i.getOperand(0);
      if (!v->getType()->getScalarType()->isIntegerTy() ||
          !t->getScalarType()->isIntegerTy())
        unsupported("vector bitcast type", &i);
      unsigned sw = bits(v->getType()->getScalarType());
      auto a = v->getType()->isVectorTy() ? lanes(v) : Lanes(1, val(v));
      if (n * w != a.size() * sw || (w % sw != 0 && sw % w != 0))
        unsupported("bitcast width", &i);
      // Little-endian lanes, with one width a multiple of the other.
      for (unsigned k = 0; k < n; ++k) {
        unsigned first = k * w / sw;
        Id part = a[first];
        if (w < sw)
          part = norm(emit(OP_LSHR, T_I64, part, icon(k * w % sw)), w);
        else
          for (unsigned j = 1; j < w / sw; j++)
            part = emit(OP_OR, T_I64, part,
                        emit(OP_SHL, T_I64, a[first + j], icon(j * sw)));
        r.push_back(part);
      }
      break;
    }
    case Instruction::Load: {
      auto &ld = cast<LoadInst>(i);
      if (!ld.isSimple() || ld.getPointerAddressSpace() || w < 8)
        unsupported("vector load", &i);
      Id p = val(ld.getPointerOperand());
      for (unsigned k = 0; k < n; k++)
        r.push_back(simpleLoad(p, k * (w / 8), laneTy, w / 8));
      break;
    }
    case Instruction::InsertElement: {
      auto idx = dyn_cast<ConstantInt>(i.getOperand(2));
      if (idx && idx->getValue().uge(n))
        unsupported("vector index", &i);
      r = lanes(i.getOperand(0));
      Id x = val(i.getOperand(1));
      if (idx)
        r[idx->getZExtValue()] = x;
      else
        for (unsigned k = 0; k < n; k++)
          r[k] =
              emit(OP_SELECT, laneTy,
                   emit(OP_ICMP, T_I64, val(i.getOperand(2)), icon(k), none, 0),
                   x, r[k]);
      break;
    }
    case Instruction::ShuffleVector: {
      auto a = lanes(i.getOperand(0)), b = lanes(i.getOperand(1));
      a.append(b.begin(), b.end());
      for (int k : cast<ShuffleVectorInst>(i).getShuffleMask())
        r.push_back(k < 0 ? sg_literal(h, laneTy, 0) : a[k]);
      break;
    }
    case Instruction::Call: {
      auto &call = cast<CallInst>(i);
      auto id = call.getIntrinsicID();
      if (id == Intrinsic::masked_load || id == Intrinsic::masked_gather)
        return masked(call);
      if (id == Intrinsic::vector_partial_reduce_add) {
        auto a = lanes(call.getArgOperand(0)), b = lanes(call.getArgOperand(1));
        if (b.size() % n)
          unsupported("partial reduction shape", &i);
        for (unsigned k = 0; k < n; k++) {
          Id sum = a[k];
          for (unsigned j = k; j < b.size(); j += n)
            sum = emit(OP_ADD, T_I64, sum, b[j]);
          r.push_back(norm(sum, w));
        }
        break;
      }
      r = scalarized(i);
      break;
    }
    default:
      r = scalarized(i);
    }
    if (r.size() != n)
      unsupported("vector result shape", &i);
    return keep(i, std::move(r));
  }

  // Both Arm64 selectors use acquire/release LSE updates, including for
  // relaxed Rust operations. A successful strong CAS also satisfies weak CAS.
  // What an operation of this ordering does not promise: 1 acquiring, 2
  // releasing, 4 the single order of sequentially consistent operations.
  static unsigned lacks(AtomicOrdering o) {
    return (isAcquireOrStronger(o) ? 0 : 1) | (isReleaseOrStronger(o) ? 0 : 2) |
           (o == AtomicOrdering::SequentiallyConsistent ? 0 : 4);
  }
  // Relaxed: one access that happens as written, in no order with others.
  static bool unordered(AtomicOrdering o) {
    return !isAcquireOrStronger(o) && !isReleaseOrStronger(o);
  }
  template <class T> unsigned atomicWidth(T &inst, Type *t) {
    auto w = bits(t);
    if (inst.getPointerAddressSpace() || ty(t) != T_I64 ||
        (w != 8 && w != 16 && w != 32 && w != 64) ||
        inst.getAlign().value() < w / 8 ||
        (inst.getSyncScopeID() != SyncScope::System &&
         inst.getSyncScopeID() != SyncScope::SingleThread))
      unsupported("atomic shape", &inst);
    return w / 8;
  }
  Id inst(Instruction &i) {
    auto *t = i.getType();
    auto a = [&]() { return val(i.getOperand(0)); };
    auto b = [&]() { return val(i.getOperand(1)); };
    auto source = [&]() { return i.getOperand(0)->getType(); };
    if (auto *call = dyn_cast<CallInst>(&i); call && call->isInlineAsm())
      return this->call(*call);
    if (auto *get = dyn_cast<ExtractValueInst>(&i);
        get && get->getNumIndices() == 1) {
      if (auto it = fields.find(i.getOperand(0)); it != fields.end()) {
        auto &field = it->second[get->getIndices()[0]];
        return t->isVectorTy() ? keep(i, field) : field.front();
      } else if (auto it = wholeFields.find(i.getOperand(0));
                 it != wholeFields.end())
        return keep(i, it->second[get->getIndices()[0]]);
    }
    if (auto *st = dyn_cast<StoreInst>(&i); st && st->isSimple())
      if (auto it = wholeFields.find(st->getValueOperand());
          it != wholeFields.end()) {
        auto *layout = dl.getStructLayout(
            cast<StructType>(st->getValueOperand()->getType()));
        Id p = val(st->getPointerOperand());
        for (auto [k, v] : enumerate(it->second))
          writeWhole(p, layout->getElementOffset(k), v);
        return none;
      }
    if (auto *call = dyn_cast<CallInst>(&i);
        call && call->getCalledFunction()) {
      auto name = call->getCalledFunction()->getName();
      if (name.starts_with("llvm.aarch64.") &&
          (name.contains(".neon.") || pack(name)))
        return neon(*call);
      auto id = call->getIntrinsicID();
      if (id == Intrinsic::masked_store || id == Intrinsic::masked_scatter)
        return masked(*call);
    }
    if (groupOp(i))
      return t->isVoidTy() || t->isVectorTy() || t->isArrayTy() ? none
                                                                : vals.at(&i);
    // Vectors cross a call, and leave this function, in registers.
    bool crosses = isa<ReturnInst, InvokeInst>(i) ||
                   (isa<CallInst>(i) && !isa<IntrinsicInst>(i));
    if (crosses)
      ;
    else if (t->isVectorTy() ||
             (i.getNumOperands() && source()->isVectorTy() &&
              !isa<CallInst>(i)) ||
             (isa<CallInst>(i) &&
              reduction(cast<CallInst>(i).getIntrinsicID())))
      return vectorOp(i);
    switch (i.getOpcode()) {
    case Instruction::Freeze: {
      // Our representation has concrete register bits, including for undef,
      // and each SSA definition is evaluated once.
      ty(t);
      return a();
    }
    case Instruction::Alloca: {
      auto &ai = cast<AllocaInst>(i);
      if (!ai.isStaticAlloca() || ai.getAddressSpace() ||
          ai.getAlign().value() > 4096)
        unsupported("nonstatic or over-aligned alloca", &ai);
      auto n = ai.getAllocationSize(dl);
      if (!n || n->isScalable() || n->getFixedValue() > INT32_MAX)
        unsupported("alloca size", &ai);
      uint64_t bytes = std::max<uint64_t>(n->getFixedValue(), 1);
      uint64_t alignment = ai.getAlign().value();
      if (level >= 2 && n->getFixedValue())
        if (auto *source = constantStorage(ai, bytes))
          return val(source);
      if (alignment <= 16)
        return sg_slot(h, bytes, alignment);
      // Round up within a fixed-size frame slot, keeping its full extent live.
      Id base = sg_slot(h, bytes + alignment - 1, 16);
      return emit(OP_AND, T_I64, sg_offset(h, base, alignment - 1),
                  icon(~(alignment - 1)));
    }
    case Instruction::GetElementPtr: {
      auto &g = cast<GetElementPtrInst>(i);
      if (g.getPointerAddressSpace() || !t->isPointerTy())
        unsupported("GEP type", &i);
      SmallMapVector<Value *, APInt, 4> vars;
      APInt k(64, 0);
      if (!g.collectOffset(dl, 64, vars, k))
        unsupported("GEP", &i);
      auto base = a();
      for (auto &[v, scale] : vars)
        base = emit(OP_PTRADD, T_I64, base, signedVal(v), none,
                    scale.getSExtValue());
      return sg_offset(h, base, k.getSExtValue());
    }
    case Instruction::Load: {
      auto &l = cast<LoadInst>(i);
      if (l.getPointerAddressSpace())
        unsupported("load address space", &i);
      auto p = a();
      if (pairTy(t) && l.isSimple()) {
        auto lo = sg_loadmem(h, T_I64, p, 0, 8, 0);
        high[&i] = sg_loadmem(h, T_I64, p, 8, 8, 0);
        return lo;
      }
      if (t->isIntegerTy(128) && l.isSimple())
        return sg_loadmem(h, T_I128, p, 0, 16, 0);
      if (t->isIntegerTy(128) && l.isVolatile() && !l.isAtomic()) {
        // An integer pair normally becomes two loads. Use a vector
        // register for a single observable 16-byte memory access.
        Id vec = sg_loadmem(h, T_V128, p, 0, 16, 1);
        return emit(OP_PAIR, T_I128, emit(OP_VLOW64, T_I64, vec),
                    emit(OP_VHIGH64, T_I64, vec));
      }
      if (partialPair(t) && l.isSimple()) {
        Id lo = simpleLoad(p, 0, T_I64, 8);
        Id hi = simpleLoad(p, 8, T_I64, t->getIntegerBitWidth() / 8 - 8);
        return emit(OP_PAIR, T_I128, lo, hi);
      }
      auto w = bits(t);
      if (l.isSimple() && w % 8 == 0)
        return simpleLoad(p, 0, ty(t), w / 8);
      if (w != 8 && w != 16 && w != 32 && w != 64)
        unsupported("load width", &i);
      if (l.isAtomic()) {
        auto bytes = atomicWidth(l, t);
        return unordered(l.getOrdering())
                   ? sg_loadmem(h, T_I64, p, 0, bytes, 1)
                   : emit(OP_ATOMIC_LOAD, T_I64, p, none, none,
                          lacks(l.getOrdering()), bytes);
      }
      return sg_loadmem(h, ty(t), p, 0, w / 8, l.isVolatile());
    }
    case Instruction::Store: {
      auto &st = cast<StoreInst>(i);
      if (st.getPointerAddressSpace())
        unsupported("store address space", &i);
      auto p = b(), x = a();
      if (pairTy(source()) && st.isSimple()) {
        sg_storemem(h, p, x, 0, 8, 0);
        sg_storemem(h, p, upper(i.getOperand(0)), 8, 8, 0);
        return none;
      }
      if (source()->isIntegerTy(128) && st.isSimple()) {
        sg_storemem(h, p, x, 0, 16, 0);
        return none;
      }
      if (source()->isIntegerTy(128) && st.isVolatile() && !st.isAtomic()) {
        Id slot = sg_slot(h, 16, 16);
        sg_storemem(h, slot, x, 0, 16, 0);
        sg_storemem(h, p, sg_loadmem(h, T_V128, slot, 0, 16, 0), 0, 16, 1);
        return none;
      }
      if (partialPair(source()) && st.isSimple()) {
        simpleStore(p, 0, emit(OP_LO, T_I64, x), 8);
        simpleStore(p, 8, emit(OP_HI, T_I64, x),
                    source()->getIntegerBitWidth() / 8 - 8);
        return none;
      }
      auto w = bits(source());
      if (st.isSimple() && w % 8 == 0) {
        simpleStore(p, 0, x, w / 8);
        return none;
      }
      if (w != 8 && w != 16 && w != 32 && w != 64)
        unsupported("store width", &i);
      if (st.isAtomic()) {
        auto bytes = atomicWidth(st, source());
        if (!unordered(st.getOrdering()))
          return emit(OP_ATOMIC_STORE, T_VOID, p, x, none,
                      lacks(st.getOrdering()), bytes);
        sg_storemem(h, p, x, 0, bytes, 1);
        return none;
      }
      sg_storemem(h, p, x, 0, w / 8, st.isVolatile());
      return none;
    }
    case Instruction::VAArg: {
      // Darwin AAPCS64 uses eight-byte slots for these unnamed arguments.
      if (!t->isIntegerTy(32) && !t->isIntegerTy(64) && !t->isPointerTy() &&
          !t->isDoubleTy())
        unsupported("va_arg type", &i);
      auto ap = a(), ptr = sg_loadmem(h, T_I64, ap, 0, 8, 0);
      auto v = sg_loadmem(h, ty(t), ptr, 0, bits(t) / 8, 0);
      sg_storemem(h, ap, sg_offset(h, ptr, 8), 0, 8, 0);
      return v;
    }
    case Instruction::AtomicRMW: {
      auto &op = cast<AtomicRMWInst>(i);
      unsigned how;
      switch (op.getOperation()) {
      case AtomicRMWInst::Add:
        how = 0;
        break;
      case AtomicRMWInst::Sub:
        how = 1;
        break;
      case AtomicRMWInst::And:
        how = 2;
        break;
      case AtomicRMWInst::Or:
        how = 3;
        break;
      case AtomicRMWInst::Xor:
        how = 4;
        break;
      case AtomicRMWInst::Xchg:
        how = 5;
        break;
      case AtomicRMWInst::Max:
        how = 6;
        break;
      case AtomicRMWInst::Min:
        how = 7;
        break;
      case AtomicRMWInst::UMax:
        how = 8;
        break;
      case AtomicRMWInst::UMin:
        how = 9;
        break;
      default:
        unsupported("atomic operation", &i);
      }
      return emit(OP_ATOMIC_RMW, T_I64, a(), b(), none,
                  how + 16 * lacks(op.getOrdering()), atomicWidth(op, t));
    }
    case Instruction::AtomicCmpXchg: {
      auto &op = cast<AtomicCmpXchgInst>(i);
      auto bytes = atomicWidth(op, op.getCompareOperand()->getType());
      Id expected = b();
      Id old =
          emit(OP_CMPXCHG, T_I64, a(), expected, val(op.getNewValOperand()),
               lacks(op.getMergedOrdering()), bytes);
      high[&i] = emit(OP_ICMP, T_I64, old, expected, none, 0);
      return old;
    }
    case Instruction::Fence: {
      auto &fence = cast<FenceInst>(i);
      // Between a thread and its own signal handlers the compiler's order is
      // enough.
      if (fence.getSyncScopeID() == SyncScope::SingleThread)
        return emit(OP_ORDER, T_VOID);
      return emit(OP_FENCE, T_VOID, none, none, none,
                  lacks(fence.getOrdering()));
    }
    case Instruction::ICmp: {
      static const unsigned pred[] = {0, 1, 8, 9, 6, 7, 4, 5, 2, 3};
      auto &cmp = cast<ICmpInst>(i);
      if (source()->isIntegerTy(128) ||
          (partialPair(source()) && !cmp.isSigned()))
        return emit(OP_ICMP, T_I64, a(), b(), none,
                    pred[cmp.getPredicate() - CmpInst::ICMP_EQ]);
      bits(source());
      auto x = a(), y = b();
      if (cmp.isSigned()) {
        x = asSigned(x, bits(source()));
        y = asSigned(y, bits(source()));
      }
      return emit(OP_ICMP, T_I64, x, y, none,
                  pred[cmp.getPredicate() - CmpInst::ICMP_EQ]);
    }
    case Instruction::FCmp: {
      static const unsigned pred[] = {0, 0, 4,  5,  2,  3,  1, 8,
                                      9, 7, 12, 13, 10, 11, 6, 0};
      auto p = cast<FCmpInst>(i).getPredicate();
      ty(source());
      if (p == CmpInst::FCMP_FALSE || p == CmpInst::FCMP_TRUE)
        return icon(p == CmpInst::FCMP_TRUE);
      return emit(OP_FCMP, T_I64, a(), b(), none, pred[p]);
    }
    case Instruction::FAdd:
      return emit(OP_FADD, ty(t), a(), b());
    case Instruction::FSub:
      return emit(OP_FSUB, ty(t), a(), b());
    case Instruction::FMul:
      return emit(OP_FMUL, ty(t), a(), b());
    case Instruction::FDiv:
      return emit(OP_FDIV, ty(t), a(), b());
    case Instruction::FRem: {
      Id target =
          librarySymbol(*i.getModule(), t->isFloatTy() ? "fmodf" : "fmod");
      Id args[] = {a(), b()}, flags[] = {0, 0};
      uint8_t rt = ty(t);
      return sg_result(h, sg_call(h, target, none, 0, 1, &rt, 2, args, flags),
                       0);
    }
    case Instruction::FNeg:
      return emit(OP_FNEG, ty(t), a());
    case Instruction::FPToSI:
    case Instruction::FPToUI: {
      // What does not fit in the result can be anything, so a narrow one is
      // the low end of a wider one.
      bool sign = i.getOpcode() == Instruction::FPToSI;
      if (t->isIntegerTy(128))
        return convertWide(*i.getModule(), a(), source(), sign);
      auto w = bits(t);
      auto r = emit(sign ? OP_FPTOSI : OP_FPTOUI, T_I64, a(), none, none,
                    w <= 32 ? 32 : 64);
      return norm(r, w);
    }
    case Instruction::SIToFP:
    case Instruction::UIToFP: {
      bool sign = i.getOpcode() == Instruction::SIToFP;
      if (source()->isIntegerTy(128)) {
        // Converting the halves independently would round twice. Use
        // compiler-rt's single-rounding integer conversion for the full pair.
        auto name = sign ? (t->isFloatTy() ? "__floattisf" : "__floattidf")
                         : (t->isFloatTy() ? "__floatuntisf" : "__floatuntidf");
        Id target = librarySymbol(*i.getModule(), name);
        Id x = a(), flags = 0;
        uint8_t rt = ty(t);
        return sg_result(h, sg_call(h, target, none, 0, 1, &rt, 1, &x, &flags),
                         0);
      }
      if (sign)
        return emit(OP_SITOFP, ty(t), signedVal(i.getOperand(0)));
      bits(source());
      return emit(OP_UITOFP, ty(t), a());
    }
    case Instruction::FPExt:
      return emit(OP_FPEXT, ty(t), a());
    case Instruction::FPTrunc:
      return emit(OP_FPTRUNC, ty(t), a());
    case Instruction::BitCast:
      bits(source());
      bits(t);
      return emit(OP_BITCAST, ty(t), a());
    case Instruction::SExt: {
      auto x = asSigned(a(), bits(source()));
      if (t->isIntegerTy(128))
        return emit(OP_SEXT, T_I128, x, none, none, 64);
      return norm(x, bits(t));
    }
    case Instruction::ZExt:
    case Instruction::IntToPtr:
    case Instruction::Trunc:
    // On integral AS0 here, pointer width and address width are both 64.
    case Instruction::PtrToAddr:
    case Instruction::PtrToInt: {
      if (t->isIntegerTy(128)) {
        bits(source());
        return emit(OP_ZEXT, T_I128, a(), none, none, 64);
      }
      Id x = a();
      if (source()->isIntegerTy(128))
        x = emit(OP_LO, T_I64, x);
      else if (bits(source()) <= bits(t))
        return x;
      return norm(x, bits(t));
    }
    case Instruction::Select:
      return emit(OP_SELECT, ty(t), a(), b(), val(i.getOperand(2)));
    case Instruction::InsertValue: {
      auto &put = cast<InsertValueInst>(i);
      if (!resultPair(t) || put.getNumIndices() != 1)
        unsupported("aggregate insertion", &i);
      bool empty = isa<UndefValue>(i.getOperand(0));
      Id lo = empty ? sg_literal(h, ty(pairElement(t, 0)), 0) : a(),
         hi = empty ? sg_literal(h, ty(pairElement(t, 1)), 0)
                    : upper(i.getOperand(0));
      if (put.getIndices()[0] == 0)
        lo = b();
      else
        hi = b();
      high[&i] = hi;
      return lo;
    }
    case Instruction::ExtractValue: {
      auto &get = cast<ExtractValueInst>(i);
      // Checked wide multiplication yields an internal i128 + overflow pair.
      if ((!resultPair(source()) && !high.contains(i.getOperand(0))) ||
          get.getNumIndices() != 1)
        unsupported("aggregate extraction", &i);
      return get.getIndices()[0] == 0 ? a() : upper(i.getOperand(0));
    }
    case Instruction::Invoke:
    case Instruction::Call:
      return call(cast<CallBase>(i));
    case Instruction::LandingPad:
      high[&i] =
          icon(0); // rust_eh_personality's selector on every exceptional edge
      return sg_varread(h, exceptionVars.at(i.getParent()));
    case Instruction::Resume: {
      if (!resultPair(source()) || !pairElement(source(), 0)->isPointerTy() ||
          !pairElement(source(), 1)->isIntegerTy(32))
        unsupported("resume type", &i);
      if (resume == none) {
        if (auto *g = i.getModule()->getNamedValue("_Unwind_Resume"))
          resume = sym(g);
        else {
          names.emplace_back("_Unwind_Resume");
          resume =
              sg_sym(h, reinterpret_cast<int8_t *>(names.back().data()), 1, 0);
        }
      }
      Id exception = a(), flag = 0;
      sg_call(h, resume, none, level >= 2 ? CallResumes : 0, 0, nullptr, 1,
              &exception, &flag);
      sg_trap(h);
      return none;
    }
    case Instruction::Ret: {
      if (i.getNumOperands() == 0)
        sg_ret(h, none);
      else if (resultPair(source()))
        returns({a(), upper(i.getOperand(0))});
      else if (!grouped(source()).empty())
        returns(groupOf(i.getOperand(0)));
      else
        sg_ret(h, i.getFunction()->hasRetAttribute(Attribute::SExt)
                      ? signedVal(i.getOperand(0))
                      : a());
      return none;
    }
    case Instruction::UncondBr:
      sg_branch(h, blocks.at(i.getSuccessor(0)));
      return none;
    case Instruction::CondBr: {
      auto &br = cast<CondBrInst>(i);
      sg_ifbr(h, val(br.getCondition()), blocks.at(br.getSuccessor(0)),
              blocks.at(br.getSuccessor(1)));
      return none;
    }
    case Instruction::Switch: {
      auto &sw = cast<SwitchInst>(i);
      if (sw.getCondition()->getType()->isIntegerTy(128)) {
        wideSwitch(sw);
        return none;
      }
      bits(sw.getCondition()->getType());
      SmallVector<uint64_t> vs;
      SmallVector<Id> tgts;
      for (auto c : sw.cases()) {
        vs.push_back(c.getCaseValue()->getZExtValue());
        tgts.push_back(blocks.at(c.getCaseSuccessor()));
      }
      sg_switchbr(h, val(sw.getCondition()), blocks.at(sw.getDefaultDest()),
                  vs.size(), vs.data(), tgts.data());
      return none;
    }
    case Instruction::Unreachable:
      sg_trap(h);
      return none;
    default:
      if (auto *op = dyn_cast<BinaryOperator>(&i); op && t->isIntegerTy())
        return integer(*op);
      unsupported("opcode", &i);
    }
  }
  void body(Function &fn, Id personalityId) {
    ReversePostOrderTraversal<Function *> rpo(&fn);
    SmallPtrSet<const BasicBlock *, 32> live;
    SmallVector<BasicBlock *> pending;
    const bool simplify =
        (level >= 2 && fn.hasPersonalityFn()) || !trapped.empty();
    if (simplify)
      pending.push_back(&fn.getEntryBlock());
    while (!pending.empty()) {
      auto *block = pending.pop_back_val();
      if (!live.insert(block).second)
        continue;
      if (trapped.contains(block))
        continue;
      if (auto *call = dyn_cast<InvokeInst>(block->getTerminator());
          level >= 2 && call && cannotUnwind(*call)) {
        plainInvokes.insert(call);
        pending.push_back(call->getNormalDest());
      } else
        for (auto *succ : successors(block))
          pending.push_back(succ);
    }
    SmallVector<BasicBlock *> order;
    for (auto *b : rpo) {
      if (simplify && !live.contains(b))
        continue;
      order.push_back(b);
      blocks[b] = sg_block(h);
      if (b->isEHPad()) {
        auto *pad = b->getLandingPadInst();
        attempt([&] {
          if (!pad || personalityId == none)
            unsupported("EH pad", b);
          ehAction(*pad);
        });
        exceptionVars[b] = sg_variable(h, T_I64);
      }
    }
    // The blocks that go on to their successors, as PHIs know them.
    DenseMap<const BasicBlock *, Id> exits;
    SmallVector<std::pair<PHINode *, Lanes>> phis;
    // Constant vectors that come by PHIs.
    DenseMap<const Value *, Whole> known;
    for (auto *b : order) {
      position(blocks.at(b));
      if (b == &fn.getEntryBlock()) {
        for (auto &a : fn.args())
          if (a.getType()->isIntegerTy() && !a.getType()->isIntegerTy(128))
            vals[&a] = norm(vals.at(&a), bits(a.getType()));
          else if (a.getType()->isVectorTy())
            if (auto it = groups.find(&a); it != groups.end())
              bindGroup(&a, SmallVector<Id, 4>(it->second));
        // PHI inputs are attached after all blocks have terminated. A
        // difference of addresses can require a real instruction, so
        // materialize such inputs here, where they dominate every edge.
        for (auto *block : order)
          for (auto &phi : block->phis())
            for (auto &input : phi.incoming_values())
              if (auto *e = dyn_cast<ConstantExpr>(input.get());
                  e && e->getType()->isIntegerTy(64))
                vals[e] = val(e);
              else if (auto *c = dyn_cast<Constant>(input.get());
                       c && wholePhi(c->getType()))
                attempt([&] {
                  auto v = constantWhole(c, 8);
                  if (!v)
                    unsupported("constant vector", c);
                  known.insert({c, std::move(*v)});
                });
      }
      for (auto &i : *b) {
        ++ninst;
        if (debug)
          sg_set_location(h,
                          reinterpret_cast<uintptr_t>(i.getDebugLoc().get()));
        if (auto *call = dyn_cast<IntrinsicInst>(&i);
            call && call->getIntrinsicID() == Intrinsic::trap) {
          // Rust can leave ordinary code after a noreturn intrinsic. The
          // hardware trap ends this block, with no successors or PHI inputs.
          sg_trap(h);
          break;
        }
        if (auto *p = dyn_cast<PHINode>(&i))
          attempt([&] {
            auto *t = p->getType();
            Lanes vars;
            auto readVar = [&](unsigned type) {
              Id var = sg_variable(h, type);
              vars.push_back(var);
              return sg_varread(h, var);
            };
            if (wholePhi(t)) {
              auto [n, w] = shape(t);
              Whole v{{}, n, w};
              for (unsigned j = 0; j < (v.size() + 127) / 128; j++)
                v.parts.push_back(readVar(v.word() ? T_I64 : T_V128));
              wholes.insert({p, std::move(v)});
            } else if (t->isVectorTy()) {
              auto [count, width] = shape(t);
              auto &v = vectors[p];
              for (unsigned j = 0; j < count; j++)
                v.push_back(readVar(ty(t->getScalarType())));
            } else if (resultPair(t)) {
              vals[p] = readVar(ty(pairElement(t, 0)));
              high[p] = readVar(ty(pairElement(t, 1)));
            } else
              vals[p] = readVar(ty(t));
            phis.emplace_back(p, std::move(vars));
          });
        else {
          attempt([&] {
            try {
              auto result = inst(i);
              if (!i.getType()->isVoidTy() && !i.getType()->isVectorTy() &&
                  !groups.contains(&i))
                vals[&i] = result;
            } catch (const UnsupportedType &e) {
              unsupported(e.what(), &i);
            }
          });
        }
      }
      if (!trapped.contains(b))
        exits[b] = current;
    }
    for (auto &[p, var] : phis)
      for (unsigned k = 0; k < p->getNumIncomingValues(); k++) {
        auto found = exits.find(p->getIncomingBlock(k));
        if (found == exits.end())
          continue;
        auto *value = p->getIncomingValue(k);
        attempt([&] {
          if (wholePhi(p->getType())) {
            auto it = known.find(value), end = known.end();
            if (it == end)
              it = wholes.find(value), end = wholes.end();
            if (it == end)
              unsupported("vector source", value);
            auto &v = it->second;
            for (unsigned j = 0; j < var.size(); j++)
              sg_varwrite(h, var[j], found->second, v.parts[j]);
          } else if (p->getType()->isVectorTy()) {
            auto a = lanes(value);
            for (unsigned j = 0; j < var.size(); j++)
              sg_varwrite(h, var[j], found->second, a[j]);
          } else {
            sg_varwrite(h, var[0], found->second, val(value));
            if (var.size() == 2)
              sg_varwrite(h, var[1], found->second, upper(value));
          }
        });
      }
  }
  // Whether we do what an attribute of a function asks, or it only says what
  // may be relied on. Any other is a promise to its author that we would break
  // without a word.
  static bool understood(Attribute a) {
    if (a.isStringAttribute()) {
      StringRef name = a.getKindAsString(), value = a.getValueAsString();
      if (name == "probe-stack")
        return value == "inline-asm";
      if (name == "frame-pointer")
        return value == "none" || value == "non-leaf" || value == "all";
      return name == "target-cpu" || name == "tune-cpu" ||
             name == "target-features" || name == "no-builtins" ||
             name == "alloc-family" || name == "alloc-variant-zeroed";
    }
    switch (a.getKindAsEnum()) {
    case Attribute::AllocKind:
    case Attribute::AllocSize:
    case Attribute::AlwaysInline:
    case Attribute::Cold:
    case Attribute::Convergent:
    case Attribute::Hot:
    case Attribute::InlineHint:
    case Attribute::Memory:
    case Attribute::MinSize:
    case Attribute::MustProgress:
    case Attribute::NoCallback:
    case Attribute::NoCreateUndefOrPoison:
    case Attribute::NoFree:
    case Attribute::NoInline:
    case Attribute::NoRecurse:
    case Attribute::NoRedZone: // nothing is kept below the stack pointer
    case Attribute::NoReturn:
    case Attribute::NoSync:
    case Attribute::NoUnwind:
    case Attribute::NonLazyBind:
    case Attribute::OptimizeForSize:
    case Attribute::OptimizeNone:
    case Attribute::Speculatable:
    case Attribute::UWTable:
    case Attribute::WillReturn:
      return true;
    default:
      return false;
    }
  }
  // The function's personality, if it has all that we can keep to.
  Id accept(Function &fn) {
    if (fn.getCallingConv() != CallingConv::C && !darwinFast(&fn))
      reject(Twine("function ABI calling convention: ") + fn.getName());
    Id personalityId = none;
    if (fn.hasPersonalityFn()) {
      auto *personality =
          dyn_cast<Function>(fn.getPersonalityFn()->stripPointerCasts());
      if (!personality || personality->getName() != "rust_eh_personality")
        reject(Twine("unknown unwind personality: ") + fn.getName());
      personalityId = sym(personality);
    }
    if (fn.hasPrefixData() || fn.hasPrologueData())
      reject(Twine("function prefix or prologue data: ") + fn.getName());
    if (fn.hasGC())
      reject(Twine("function garbage collection: ") + fn.getName());
    if (!debug && fn.getSubprogram())
      reject(Twine("missing DWARF compile unit: ") + fn.getName());
    if (fn.getAlign().valueOrOne().value() > 4)
      reject(Twine("function alignment: ") + fn.getName());
    for (auto attribute : fn.getAttributes().getFnAttrs())
      if (!understood(attribute))
        reject(Twine("function attribute ") + attribute.getAsString());
    checkABI(fn.getAttributes(), fn.arg_size());
    if (!resultPair(fn.getReturnType()) && grouped(fn.getReturnType()).empty())
      ty(fn.getReturnType());
    return personalityId;
  }
  void function(Function &fn) {
    Id personalityId = none;
    attempt([&] { personalityId = accept(fn); });
    Id s = sym(&fn);
    sg_begin(h, s);
    if (fn.hasFnAttribute("no-builtins"))
      sg_no_routines(h);
    if (fn.getFnAttribute("frame-pointer").getValueAsString() == "all")
      sg_keep_frames(h);
    vals.clear();
    directCopies.clear();
    high.clear();
    vectors.clear();
    fields.clear();
    wholeFields.clear();
    groups.clear();
    wholes.clear();
    blocks.clear();
    va = none;
    for (auto &a : fn.args())
      attempt([&] {
        auto *t = a.getType();
        if (pairTy(t)) {
          vals[&a] = sg_arg(h, T_I64, 1 << 16);
          high[&a] = sg_arg(h, T_I64, 0);
        } else if (auto parts = grouped(t); !parts.empty()) {
          SmallVector<Id, 4> from;
          for (auto [k, e] : enumerate(parts))
            from.push_back(
                sg_arg(h, groupKind(e), k ? 0 : (parts.size() - 1) << 16));
          groups[&a] = std::move(from);
        } else {
          bool sx = a.hasAttribute(Attribute::SExt);
          unsigned flags = abi(t, sx) | (a.hasStructRetAttr() ? 256 : 0);
          vals[&a] = sg_arg(h, ty(t), flags);
        }
      });
    if (fn.isVarArg())
      va = sg_vaarea(h);
    exceptionVars.clear();
    plainInvokes.clear();
    body(fn, personalityId);
    if (faults)
      return;
    ++nfun;
    bool never = fn.isVarArg() || fn.hasFnAttribute(Attribute::NoInline) ||
                 fn.hasFnAttribute(Attribute::OptimizeNone);
    for (auto *user : fn.users())
      if (auto *call = dyn_cast<CallBase>(user);
          call && call->getCalledOperand() == &fn &&
          (call->getFunctionType() != fn.getFunctionType() ||
           call->hasFnAttr(Attribute::NoInline))) {
        never = true;
        break;
      }
    bool always = fn.hasFnAttribute(Attribute::AlwaysInline);
    bool local =
        fn.hasLocalLinkage() && !fn.hasAddressTaken() && !kept.contains(&fn);
    if (debug && level < 2)
      debug->prepare(fn, vals);
    auto now = Clock::now();
    int64_t text = fn.hasSection()
                       ? section("__TEXT", "__text_startup",
                                 MachO::S_ATTR_PURE_INSTRUCTIONS |
                                     MachO::S_ATTR_SOME_INSTRUCTIONS)
                       : 0;
    sg_finish_function(h, s, personalityId, never, always, local, text);
    if (debug && level < 2)
      debug->finish(fn, s);
    gen +=
        std::chrono::duration<double, std::milli>(Clock::now() - now).count();
  }
  // Everything the module asks for, up to compiling it.
  void import(Module &m) {
    if (!m.getTargetTriple().isMacOSX() ||
        m.getTargetTriple().getArch() != Triple::aarch64 ||
        m.getTargetTriple().getArchName() == "arm64e" ||
        dl.getPointerSize() != 8 || !dl.isLittleEndian() ||
        dl.getIndexSizeInBits(0) != 64 || dl.isDefault())
      reject("expected arm64 macOS data layout");
    attempt([&] { describe(m); });
    if (!m.ifunc_empty())
      attempt([] { reject("indirect functions"); });
    if (!m.getModuleInlineAsm().empty())
      attempt([] { reject("module assembly"); });
    attempt([&] { collectUsed(m, "llvm.used"); });
    attempt([&] { collectUsed(m, "llvm.compiler.used"); });
    for (auto &fn : m)
      if (fn.getIntrinsicID() == Intrinsic::trap) {
        for (auto *u : fn.users())
          if (auto *call = dyn_cast<IntrinsicInst>(u))
            trapped.insert(call->getParent());
      } else if (!fn.isIntrinsic())
        attempt([&] {
          declare(fn);
          promises(fn);
        });
    for (auto &g : m.globals())
      attempt([&] { declare(g); });
    for (auto &alias : m.aliases())
      attempt([&] {
        auto *target = dyn_cast<GlobalObject>(alias.getAliasee());
        if (!target || target->isDeclarationForLinker() ||
            target->getAddressSpace() != 0)
          reject("nonlocal or offset alias");
        declare(alias);
      });
    for (auto &g : m.globals())
      attempt([&] { global(g); });
    for (auto &fn : m)
      if (!fn.isDeclaration())
        attempt([&] { function(fn); });
  }
  void describe(Module &m) {
    if (auto *units = m.getNamedMetadata("llvm.dbg.cu")) {
      if (level >= 2 &&
          (units->getNumOperands() != 1 ||
           !isa<DICompileUnit>(units->getOperand(0)) ||
           cast<DICompileUnit>(units->getOperand(0))->getEmissionKind() !=
               DICompileUnit::LineTablesOnly))
        reject("optimized DWARF debug info");
      debug = std::make_unique<stogir::DebugWriter>(m, h);
    }
  }
  LLVMMemoryBufferRef compile(Module &m) {
    auto start = Clock::now();
    import(m);
    auto lowering = Clock::now();
    auto compiled = sg_finish_module(h);
    // Only surviving definitions have addresses after module inlining.
    // Publish their rows in the same order as the assembler placed them.
    if (debug && level >= 2)
      for (auto &fn : m)
        if (!fn.isDeclaration() && sg_symbol_size(h, sym(&fn)) > 0)
          debug->finish(fn, sym(&fn));
    defineThreadVariables(m);
    gen += std::chrono::duration<double, std::milli>(Clock::now() - lowering)
               .count();
    for (auto &alias : m.aliases())
      if (!sg_define_alias(h, sym(&alias),
                           sym(cast<GlobalObject>(alias.getAliasee()))))
        reject("undefined alias target");
    if (debug)
      debug->publish(globals);
    auto ready = Clock::now();
    auto size = sg_object(h);
    auto obj = LLVMCreateMemoryBufferWithMemoryRangeCopy(
        (const char *)sg_bytes(h), size, "sg.o");
    auto done = Clock::now();
    if (getenv("SG_REPORT")) {
      double total =
          std::chrono::duration<double, std::milli>(done - start).count();
      double write =
          std::chrono::duration<double, std::milli>(done - ready).count();
      fprintf(stderr,
              "Stogir functions=%llu compiled=%llu instructions=%llu "
              "import=%.3f gen=%.3f "
              "object=%.3f total=%.3f\n",
              (unsigned long long)nfun,
              (unsigned long long)(level < 2 ? nfun : compiled),
              (unsigned long long)ninst, total - gen - write, gen, write,
              total);
    }
    return obj;
  }
};
} // namespace
extern "C" bool sg_try_llvm(LLVMModuleRef m, LLVMMemoryBufferRef *out,
                            char **reason, int level, int size) {
  *out = nullptr;
  *reason = nullptr;
  try {
    auto &module = *unwrap(m);
    Import job(module, level, size);
    *out = job.compile(module);
    return true;
  } catch (const std::exception &e) {
    *reason = LLVMCreateMessage(e.what());
    return false;
  }
}
// Everything in a declined module that has no translation, one to a line.
extern "C" char *sg_survey(LLVMModuleRef m, int level, int size) {
  std::vector<std::string> faults;
  std::string all;
  {
    auto &module = *unwrap(m);
    Import job(module, level, size);
    job.faults = &faults;
    job.import(module);
  }
  for (auto &fault : faults) {
    llvm::replace(fault, '\n', ' ');
    all += fault + "\n";
  }
  return LLVMCreateMessage(all.c_str());
}
