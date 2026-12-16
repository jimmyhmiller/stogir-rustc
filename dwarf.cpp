// DWARF 4 for the direct AArch64 backend. This is a consumer of rustc's
// metadata, independent of LLVM's optimizer, instruction selection and MC.
#include "dwarf.h"
#include "bridge.h"
#include <algorithm>
#include <deque>
#include <llvm/ADT/SmallString.h>
#include <llvm/ADT/StringExtras.h>
#include <llvm/ADT/StringMap.h>
#include <llvm/BinaryFormat/Dwarf.h>
#include <llvm/IR/Constants.h>
#include <llvm/IR/DebugInfoMetadata.h>
#include <llvm/IR/DebugProgramInstruction.h>
#include <llvm/IR/Instructions.h>
#include <llvm/IR/Module.h>
#include <llvm/Support/Allocator.h>
#include <llvm/Support/Path.h>
#include <map>
#include <stdexcept>
#include <vector>

using namespace llvm;
using namespace llvm::dwarf;
namespace stogir {
namespace {
struct Reloc {
  uint32_t at, symbol;
  bool text;
};

// What writes the encodings DWARF is made of, onto the end of a buffer.
template <unsigned Here> struct Writer : SmallVector<uint8_t, Here> {
  void byte(uint8_t n) { this->push_back(n); }
  void append(ArrayRef<uint8_t> b) {
    SmallVector<uint8_t, Here>::append(b.begin(), b.end());
  }
  void put(uint64_t n, unsigned width) {
    uint8_t b[16] = {};
    for (unsigned i = 0; i < 8; ++i)
      b[i] = n >> (8 * i);
    append({b, width});
  }
  void patch(unsigned pos, uint32_t n) {
    for (unsigned i = 0; i < 4; ++i)
      (*this)[pos + i] = n >> (8 * i);
  }
  void uleb(uint64_t n) {
    while (n > 127) {
      byte(n | 128);
      n >>= 7;
    }
    byte(n);
  }
  void sleb(int64_t n) {
    while (true) {
      uint8_t b = n & 127;
      n >>= 7;
      if ((n == 0 && !(b & 64)) || (n == -1 && (b & 64))) {
        byte(b);
        break;
      }
      byte(b | 128);
    }
  }
  void string(StringRef s) {
    append(arrayRefFromStringRef(s));
    byte(0);
  }
};
using Bytes = Writer<0>;
// An expression is a few bytes, made and measured before it has a place.
using Expression = Writer<32>;
using Arena = BumpPtrAllocatorImpl<MallocAllocator, 65536>;

struct Section : Bytes {
  std::vector<Reloc> relocs;
  void address(uint32_t symbol, uint64_t offset) {
    relocs.push_back({uint32_t(size()), symbol, true});
    put(offset, 8);
  }
  void selectBase(uint32_t symbol, uint64_t offset) {
    // DWARF 4 range and location lists use this pair to switch the base
    // address. Separate text sections can move independently at link time.
    put(UINT64_MAX, 8);
    address(symbol, offset);
  }
  // Names are string literals. The assembler borrows them until publication.
  void write(uint64_t h, const char *name) {
    if (empty())
      return;
    auto section = sg_debug_section(h, (int8_t *)name, data(), size());
    for (auto &r : relocs) {
      if (r.text)
        sg_debug_reloc(h, section, r.at, r.symbol);
      else
        sg_reloc(h, section, r.at, r.symbol, 0);
    }
  }
};

struct Entry;
struct Located {
  ArrayRef<uint8_t> bytes;
  uint32_t symbol;
};
struct AttributeValue {
  uint16_t name, form;
  uint32_t symbol = UINT32_MAX; // of DW_FORM_addr
  union {
    uint64_t value;
    Entry *ref;          // of DW_FORM_ref4
    Located *expression; // of DW_FORM_exprloc
  };
  AttributeValue *next = nullptr;
};
// A DIE. It, its attributes and its children are chained in the order they
// were added, and all of it lives in the tree's arena until the unit is done.
struct Entry {
  Arena &arena;
  unsigned tag, offset = 0;
  AttributeValue *attrs = nullptr, *lastAttr = nullptr;
  Entry *children = nullptr, *lastChild = nullptr, *next = nullptr;
  Entry(Arena &arena, unsigned tag) : arena(arena), tag(tag) {}
  AttributeValue &attr(unsigned name, unsigned form, uint64_t n = 0) {
    auto *a = new (arena) AttributeValue{uint16_t(name), uint16_t(form)};
    a->value = n;
    (lastAttr ? lastAttr->next : attrs) = a;
    return *(lastAttr = a);
  }
  void number(unsigned name, uint64_t value) {
    attr(name, DW_FORM_udata, value);
  }
  void flag(unsigned name) { attr(name, DW_FORM_flag_present); }
  void ref(unsigned name, Entry *to) {
    if (to)
      attr(name, DW_FORM_ref4).ref = to;
  }
  void text(uint32_t symbol, uint64_t low, uint64_t high) {
    attr(DW_AT_low_pc, DW_FORM_addr, low).symbol = symbol;
    attr(DW_AT_high_pc, DW_FORM_data4, high - low);
  }
  void block(unsigned name, ArrayRef<uint8_t> b) {
    attr(name, DW_FORM_block).expression =
        new (arena) Located{b.copy(arena), UINT32_MAX};
  }
  void expr(unsigned name, ArrayRef<uint8_t> b, uint32_t symbol = UINT32_MAX) {
    attr(name, DW_FORM_exprloc).expression =
        new (arena) Located{b.copy(arena), symbol};
  }
};

// All references are local to one compilation unit. Allocate DIEs before
// walking their children so mutually recursive types can refer forward.
struct Tree {
  Arena arena;
  Entry *root = new (arena) Entry(arena, DW_TAG_compile_unit);
  Section info, abbrev, strings;
  // The module's strings are each there once, so that one is its address.
  DenseMap<const MDString *, uint32_t> offsets;
  // By what an abbreviation says: the tag, whether there are children, and
  // each attribute's name and form.
  StringMap<unsigned> codes;
  std::vector<std::pair<unsigned, Entry *>> refs;
  Entry *child(Entry *parent, unsigned tag) {
    auto *e = new (arena) Entry(arena, tag);
    (parent->lastChild ? parent->lastChild->next : parent->children) = e;
    return parent->lastChild = e;
  }
  void string(Entry *e, unsigned name, const MDString *s) {
    if (!s || s->getString().empty())
      return;
    auto [it, added] = offsets.try_emplace(s, strings.size());
    if (added)
      strings.string(s->getString());
    e->attr(name, DW_FORM_strp, it->second);
  }
  unsigned code(const Entry *e) {
    SmallVector<uint16_t, 48> key{uint16_t(e->tag), e->children != nullptr};
    for (auto *a = e->attrs; a; a = a->next) {
      key.push_back(a->name);
      key.push_back(a->form);
    }
    StringRef text(reinterpret_cast<const char *>(key.data()),
                   key.size() * sizeof(key[0]));
    auto [it, added] = codes.try_emplace(text, codes.size() + 1);
    if (added) {
      abbrev.uleb(it->second);
      for (auto x : key)
        abbrev.uleb(x);
      abbrev.put(0, 2);
    }
    return it->second;
  }
  void emit(Entry *e) {
    e->offset = info.size();
    info.uleb(code(e));
    for (auto *a = e->attrs; a; a = a->next) {
      switch (a->form) {
      case DW_FORM_flag_present:
        break;
      case DW_FORM_addr:
        info.address(a->symbol, a->value);
        break;
      case DW_FORM_ref4:
        refs.emplace_back(info.size(), a->ref);
        info.put(0, 4);
        break;
      case DW_FORM_strp:
      case DW_FORM_sec_offset:
      case DW_FORM_data4:
        info.put(a->value, 4);
        break;
      case DW_FORM_data2:
        info.put(a->value, 2);
        break;
      case DW_FORM_sdata:
        info.sleb(a->value);
        break;
      case DW_FORM_udata:
        info.uleb(a->value);
        break;
      case DW_FORM_block:
      case DW_FORM_exprloc: {
        auto [bytes, symbol] = *a->expression;
        info.uleb(bytes.size());
        if (symbol != UINT32_MAX)
          info.relocs.push_back({uint32_t(info.size() + 1), symbol, false});
        info.append(bytes);
        break;
      }
      default:
        throw std::logic_error("unknown DWARF attribute form");
      }
    }
    for (auto *c = e->children; c; c = c->next)
      emit(c);
    if (e->children)
      info.byte(0);
  }
  void publish(uint64_t h) {
    info.put(0, 4);
    info.put(4, 2);
    info.put(0, 4);
    info.byte(8);
    emit(root);
    for (auto [at, target] : refs) {
      if (!target->offset)
        throw std::logic_error("unresolved DWARF type");
      info.patch(at, target->offset);
    }
    info.patch(0, info.size() - 4);
    abbrev.byte(0);
    info.write(h, "__debug_info");
    abbrev.write(h, "__debug_abbrev");
    strings.write(h, "__debug_str");
  }
};

struct FileTable {
  std::vector<std::string> files;
  StringMap<unsigned> indices;
  DenseMap<const DIFile *, unsigned> known;
  unsigned index(const DIFile *file) {
    if (!file)
      return 0;
    auto [it, added] = known.try_emplace(file);
    if (added)
      it->second = find(file);
    return it->second;
  }
  // Two files of the module may be one path.
  unsigned find(const DIFile *file) {
    if (file->getFilename().empty())
      return 0;
    SmallString<128> path;
    if (!sys::path::is_absolute(file->getFilename()))
      path = file->getDirectory();
    sys::path::append(path, file->getFilename());
    auto [it, added] = indices.try_emplace(path, files.size() + 1);
    if (added)
      files.emplace_back(path.str());
    return it->second;
  }
  void decl(Entry *e, const DIFile *file, unsigned line) {
    if (auto id = index(file))
      e->number(DW_AT_decl_file, id);
    if (line)
      e->number(DW_AT_decl_line, line);
  }
};

struct Lines : FileTable {
  Section body;
  unsigned pc = 0, file = 1, column = 0;
  int64_t line = 1;
  bool prologue = false;
  void begin(uint32_t symbol, unsigned base) {
    pc = 0;
    file = 1;
    line = 1;
    column = 0;
    prologue = true;
    body.byte(0);
    body.uleb(9);
    body.byte(DW_LNE_set_address);
    body.address(symbol, base);
  }
  void advance(unsigned to) {
    if (to < pc)
      throw std::logic_error("non-monotonic source location");
    if (to != pc) {
      body.byte(DW_LNS_advance_pc);
      body.uleb(to - pc);
      pc = to;
    }
  }
  void row(unsigned at, const DIFile *f, int64_t l, unsigned c, bool code) {
    unsigned id = index(f);
    if (!id)
      return;
    advance(at);
    if (id != file) {
      body.byte(DW_LNS_set_file);
      body.uleb(id);
      file = id;
    }
    if (line != l) {
      body.byte(DW_LNS_advance_line);
      body.sleb(l - line);
      line = l;
    }
    if (column != c) {
      body.byte(DW_LNS_set_column);
      body.uleb(c);
      column = c;
    }
    if (code && prologue && l) {
      body.byte(DW_LNS_set_prologue_end);
      prologue = false;
    }
    body.byte(DW_LNS_copy);
  }
  void end(unsigned size) {
    advance(size);
    body.byte(0);
    body.uleb(1);
    body.byte(DW_LNE_end_sequence);
  }
  void publish(uint64_t h) {
    Section out;
    out.put(0, 4);
    out.put(4, 2);
    out.put(0, 4);
    // Minimum instruction length, maximum operations, default is_stmt,
    // line base, line range, opcode base and standard operand counts.
    out.append({1, 1, 1, 251, 14, 13, 0, 1, 1, 1, 1, 0, 0, 0, 1, 0, 0, 1});
    out.byte(0);
    for (const auto &path : files) {
      out.string(path);
      out.put(0, 3);
    }
    out.byte(0);
    out.patch(6, out.size() - 10);
    for (auto r : body.relocs) {
      r.at += out.size();
      out.relocs.push_back(r);
    }
    out.append(body);
    out.patch(0, out.size() - 4);
    out.write(h, "__debug_line");
  }
};

struct Types : Tree {
  Lines lines;
  DenseMap<const Metadata *, Entry *> entries;
  Entry *space(const DIScope *s) {
    if (!s || isa<DIFile, DICompileUnit>(s))
      return root;
    if (auto *e = entries.lookup(s))
      return e;
    if (auto *ns = dyn_cast<DINamespace>(s)) {
      auto *e = child(space(ns->getScope()), DW_TAG_namespace);
      entries[ns] = e;
      string(e, DW_AT_name, ns->getRawName());
      return e;
    }
    if (auto *t = dyn_cast<DIType>(s))
      return type(t);
    return root;
  }

  void templates(Entry *e, DITemplateParameterArray params) {
    for (auto *p : params) {
      if (!p)
        continue;
      auto *a = child(e, p->getTag());
      string(a, DW_AT_name, p->getRawName());
      a->ref(DW_AT_type, type(p->getType()));
      if (auto *v = dyn_cast<DITemplateValueParameter>(p))
        if (auto *c = mdconst::dyn_extract_or_null<ConstantInt>(v->getValue()))
          constant(a, DW_AT_const_value, c->getValue(), true);
    }
  }

  static void constant(Entry *e, unsigned field, const APInt &bits,
                       bool isUnsigned) {
    if (isUnsigned && bits.isIntN(64))
      e->number(field, bits.getZExtValue());
    else if (!isUnsigned && bits.isSignedIntN(64))
      e->attr(field, DW_FORM_sdata, bits.getSExtValue());
    else {
      SmallVector<uint8_t, 16> bytes;
      for (unsigned at = 0; at < bits.getBitWidth(); at += 8)
        bytes.push_back(bits.extractBitsAsZExtValue(
            std::min(8u, bits.getBitWidth() - at), at));
      e->block(field, bytes);
    }
  }

  Entry *member(Entry *p, const DIDerivedType *m) {
    auto *e = child(p, DW_TAG_member);
    string(e, DW_AT_name, m->getRawName());
    lines.decl(e, m->getFile(), m->getLine());
    if (m->isArtificial())
      e->flag(DW_AT_artificial);
    if (m->getOffsetInBits() % 8)
      throw std::runtime_error("DWARF bit field");
    e->number(DW_AT_data_member_location, m->getOffsetInBits() / 8);
    e->ref(DW_AT_type, type(m->getBaseType()));
    return e;
  }

  void composite(Entry *e, const DICompositeType *c) {
    e->ref(DW_AT_type, type(c->getBaseType()));
    if (auto *d = c->getDiscriminator())
      e->ref(DW_AT_discr, member(e, d));
    for (auto *element : c->getElements()) {
      if (auto *m = dyn_cast<DIDerivedType>(element);
          m && m->getTag() == DW_TAG_member) {
        Entry *p = e;
        if (c->getTag() == DW_TAG_variant_part) {
          p = child(e, DW_TAG_variant);
          if (auto *v =
                  mdconst::dyn_extract_or_null<ConstantInt>(m->getExtraData()))
            constant(p, DW_AT_discr_value, v->getValue(), true);
        }
        member(p, m);
      } else if (auto *v = dyn_cast<DIEnumerator>(element)) {
        auto *a = child(e, DW_TAG_enumerator);
        string(a, DW_AT_name, v->getRawName());
        constant(a, DW_AT_const_value, v->getValue(), v->isUnsigned());
      } else if (auto *r = dyn_cast<DISubrange>(element)) {
        auto *a = child(e, DW_TAG_subrange_type);
        if (auto *n =
                mdconst::dyn_extract_or_null<ConstantInt>(r->getRawCountNode());
            n && !n->isNegative())
          a->number(DW_AT_count, n->getZExtValue());
        if (auto *n = mdconst::dyn_extract_or_null<ConstantInt>(
                r->getRawLowerBound()))
          a->attr(DW_AT_lower_bound, DW_FORM_sdata, n->getSExtValue());
      } else if (auto *t = dyn_cast<DIType>(element)) {
        type(t);
      } else
        throw std::runtime_error("unsupported DWARF composite member");
    }
    templates(e, c->getTemplateParams());
  }

  Entry *type(const DIType *t) {
    if (!t)
      return nullptr;
    if (auto *known = entries.lookup(t))
      return known;
    // Resolve the scope first. A container may itself discover this type.
    auto *parent = space(t->getScope());
    if (auto *known = entries.lookup(t))
      return known;
    auto *e = child(parent, t->getTag());
    entries[t] = e;
    string(e, DW_AT_name, t->getRawName());
    lines.decl(e, t->getFile(), t->getLine());
    if (t->isForwardDecl())
      e->flag(DW_AT_declaration);
    if (t->getTag() != DW_TAG_variant_part && !isa<DISubroutineType>(t) &&
        !t->isForwardDecl())
      e->number(DW_AT_byte_size, (t->getSizeInBits() + 7) / 8);
    if (auto *b = dyn_cast<DIBasicType>(t)) {
      if (b->getEncoding())
        e->number(DW_AT_encoding, b->getEncoding());
    } else if (auto *d = dyn_cast<DIDerivedType>(t)) {
      e->ref(DW_AT_type, type(d->getBaseType()));
    } else if (auto *c = dyn_cast<DICompositeType>(t)) {
      composite(e, c);
    } else if (auto *s = dyn_cast<DISubroutineType>(t)) {
      unsigned i = 0;
      for (auto *arg : s->getTypeArray()) {
        if (!i++)
          e->ref(DW_AT_type, type(arg));
        else if (!arg)
          child(e, DW_TAG_unspecified_parameters);
        else
          child(e, DW_TAG_formal_parameter)->ref(DW_AT_type, type(arg));
      }
    } else
      throw std::runtime_error("unsupported DWARF type");
    return e;
  }

  Entry *subprogram(const DISubprogram *sp, bool abstract) {
    if (abstract)
      if (auto *prior = entries.lookup(sp))
        return prior;
    auto *e = child(space(sp->getScope()), DW_TAG_subprogram);
    if (abstract) {
      e->number(DW_AT_inline, DW_INL_inlined);
      entries[sp] = e;
    }
    string(e, DW_AT_name, sp->getRawName());
    string(e, DW_AT_linkage_name, sp->getRawLinkageName());
    lines.decl(e, sp->getFile(), sp->getLine());
    if (!sp->isLocalToUnit())
      e->flag(DW_AT_external);
    if (sp->isArtificial())
      e->flag(DW_AT_artificial);
    if (auto *t = sp->getType(); t && t->getTypeArray().size())
      e->ref(DW_AT_type, type(t->getTypeArray()[0]));
    templates(e, sp->getTemplateParams());
    return e;
  }
};

struct Place {
  const DbgVariableRecord *record;
  const Value *value;
  uint32_t cir;
  int64_t displacement;
};
struct Range {
  uint32_t start, end;
};
struct Block {
  Entry *entry;
  Block *parent;
  SmallVector<Range, 2> ranges;
  void include(uint32_t start, uint32_t end) {
    if (start >= end)
      return;
    if (!ranges.empty() && ranges.back().end == start)
      ranges.back().end = end;
    else
      ranges.push_back({start, end});
    if (parent)
      parent->include(start, end);
  }
};

using Scope = std::pair<const DILocalScope *, const DILocation *>;
struct Scopes {
  Types &types;
  DenseMap<Scope, Block *> byScope;
  std::deque<Block> blocks;
  static Scope key(const DILocalScope *s, const DILocation *inlined) {
    while (auto *f = dyn_cast<DILexicalBlockFile>(s))
      s = f->getScope();
    return {s, inlined};
  }
  Scopes(Types &types, const DISubprogram *sp, Entry *e) : types(types) {
    byScope[key(sp, nullptr)] = &blocks.emplace_back(e, nullptr);
  }
  Block *get(Scope k) {
    if (auto *b = byScope.lookup(k))
      return b;
    auto [s, at] = k;
    Block *parent;
    Entry *e;
    if (auto *lex = dyn_cast<DILexicalBlock>(s)) {
      parent = get(key(lex->getScope(), at));
      e = types.child(parent->entry, DW_TAG_lexical_block);
    } else if (auto *sp = dyn_cast<DISubprogram>(s); sp && at) {
      parent = get(key(at->getScope(), at->getInlinedAt()));
      e = types.child(parent->entry, DW_TAG_inlined_subroutine);
      e->ref(DW_AT_abstract_origin, types.subprogram(sp, true));
      if (auto id = types.lines.index(at->getFile()))
        e->number(DW_AT_call_file, id);
      if (at->getLine())
        e->number(DW_AT_call_line, at->getLine());
      if (at->getColumn())
        e->number(DW_AT_call_column, at->getColumn());
    } else
      throw std::runtime_error("unrelated DWARF scope");
    auto *b = &blocks.emplace_back(e, parent);
    byScope[k] = b;
    return b;
  }
};
} // namespace

struct DebugWriter::Unit : Types {
  Module &module;
  uint64_t h;
  DICompileUnit *cu;
  uint32_t first = UINT32_MAX, base = 0, end = 0;
  bool splitText = false;
  struct CodeRange {
    uint32_t symbol, offset, size;
  };
  SmallVector<CodeRange, 4> code;
  Section ranges, locations;
  std::vector<Place> variables;
  DenseMap<uint32_t, unsigned> tracked;
  // Changes to each tracked value, indexed by the function's code offset.
  using Changes = SmallVector<std::pair<uint32_t, uint64_t>, 4>;
  std::vector<Changes> changes;

  Unit(Module &m, uint64_t h) : module(m), h(h) {
    for (auto &fn : m)
      if (fn.hasSection() && !fn.isDeclaration()) {
        splitText = true;
        break;
      }
    auto *units = m.getNamedMetadata("llvm.dbg.cu");
    if (!units || units->getNumOperands() != 1)
      throw std::runtime_error("expected one Rust DWARF compile unit");
    cu = cast<DICompileUnit>(units->getOperand(0));
    if (cu->isNoDebug() || cu->isDebugDirectivesOnly() || !cu->getFile())
      throw std::runtime_error("unsupported DWARF emission kind");
    sg_enable_debug(h);
    string(root, DW_AT_producer, cu->getRawProducer());
    root->attr(DW_AT_language, DW_FORM_data2, DW_LANG_Rust);
    string(root, DW_AT_name, cu->getFile()->getRawFilename());
    string(root, DW_AT_comp_dir, cu->getFile()->getRawDirectory());
    lines.index(cu->getFile());
    root->attr(DW_AT_stmt_list, DW_FORM_sec_offset, 0);
    for (auto *t : cu->getEnumTypes())
      type(t);
    for (auto *s : cu->getRetainedTypes())
      if (auto *t = dyn_cast<DIType>(s))
        type(t);
  }

  void prepare(Function &fn, const DenseMap<const Value *, uint32_t> &ids) {
    variables.clear();
    tracked.clear();
    changes.clear();
    for (auto &b : fn)
      for (auto &i : b)
        for (auto &record : i.getDbgRecordRange()) {
          auto *r = dyn_cast<DbgVariableRecord>(&record);
          if (!r)
            continue;
          if ((!r->isDbgDeclare() && !r->isDbgValue()) ||
              r->getNumVariableLocationOps() != 1)
            throw std::runtime_error("unsupported Rust debug record");
          if (r->isKillLocation())
            continue;
          auto *v = r->getVariableLocationOp(0);
          APInt displacement(64, 0);
          if (v->getType()->isPointerTy())
            v = v->stripAndAccumulateConstantOffsets(module.getDataLayout(),
                                                     displacement, false);
          auto id = ids.find(v);
          auto cir = id == ids.end() ? UINT32_MAX : id->second;
          variables.push_back({r, v, cir, displacement.getSExtValue()});
          if (cir == UINT32_MAX)
            continue;
          if (auto *a = dyn_cast<AllocaInst>(v);
              a && a->getAlign().value() <= 16)
            continue;
          if (tracked.try_emplace(cir, tracked.size()).second)
            sg_track(h, cir);
        }
  }

  static void fbreg(Expression &b, int64_t offset) {
    b.byte(DW_OP_fbreg);
    b.sleb(offset);
  }
  // A declare record describes an address. A value record describes
  // the value itself, which may in turn be a pointer to a frame object.
  Expression expression(const Place &p, uint64_t where = 0) {
    Expression b;
    bool value = p.record->isDbgValue();
    auto ops = p.record->getExpression()->getElements();
    if (!ops.empty() && ops.front() == DW_OP_LLVM_fragment)
      ops = {};
    if (auto *n = dyn_cast<ConstantInt>(p.value);
        n && value && n->getBitWidth() <= 64) {
      b.byte(DW_OP_constu);
      b.uleb(n->getZExtValue());
    } else if (isa<ConstantPointerNull>(p.value) && value)
      b.byte(DW_OP_lit0);
    else if (p.cir == UINT32_MAX)
      return b;
    else if (!tracked.contains(p.cir)) {
      int64_t offset = sg_stack_offset(h, p.cir);
      if (!offset)
        return b;
      fbreg(b, offset + p.displacement);
    } else if (!where)
      return b;
    else if ((where >> 56) == 1) {
      unsigned reg = uint32_t(where);
      if (reg >= 32)
        return b;
      if (value && !p.displacement && ops.empty()) {
        b.byte(DW_OP_reg0 + reg);
        return b;
      }
      b.byte(DW_OP_breg0 + reg);
      b.sleb(p.displacement);
    } else {
      fbreg(b, int32_t(where));
      if (value && !p.displacement && ops.empty())
        return b;
      b.byte(DW_OP_deref);
      if (p.displacement) {
        b.byte(DW_OP_consts);
        b.sleb(p.displacement);
        b.byte(DW_OP_plus);
      }
    }
    while (!ops.empty()) {
      auto code = ops.front();
      ops = ops.drop_front();
      if (code == DW_OP_LLVM_fragment)
        break;
      if (code == DW_OP_plus_uconst && !ops.empty()) {
        b.byte(code);
        b.uleb(ops.front());
        ops = ops.drop_front();
      } else if (code == DW_OP_deref) {
        if (value && ops.empty()) {
          value = false;
          break;
        }
        b.byte(code);
      } else if (code == DW_OP_stack_value)
        value = true;
      else
        throw std::runtime_error("unsupported Rust debug expression");
    }
    if (value)
      b.byte(DW_OP_stack_value);
    return b;
  }

  // Stitch together a composite location over all code intervals where
  // its pieces stay put. Unavailable pieces use an empty DW_OP_piece.
  void locate(Entry *e, SmallVectorImpl<Place *> &pieces, uint32_t offset,
              uint32_t size) {
    auto fragment = [](Place *p) {
      return p->record->getExpression()->getFragmentInfo();
    };
    // A variable that is whole in more than one place is, as LLVM has it
    // too, where it was first said to be.
    if (pieces.size() > 1 && !fragment(pieces.front()))
      pieces.truncate(1);
    if (pieces.size() > 1) {
      for (auto *piece : pieces)
        if (!fragment(piece))
          throw std::runtime_error("a Rust variable whole and in pieces");
      llvm::sort(pieces, [&](Place *a, Place *b) {
        return fragment(a)->OffsetInBits < fragment(b)->OffsetInBits;
      });
    }
    SmallVector<uint32_t> points{0, size};
    for (auto *p : pieces)
      if (auto it = tracked.find(p->cir); it != tracked.end())
        for (auto [at, _] : changes[it->second])
          points.push_back(at);
    llvm::sort(points);
    points.erase(std::unique(points.begin(), points.end()), points.end());
    auto locStart = locations.size();
    for (size_t i = 0; i + 1 < points.size(); ++i) {
      uint32_t start = points[i], stop = points[i + 1];
      Expression b;
      bool available = false;
      uint64_t pos = 0;
      for (auto *p : pieces) {
        uint64_t where = 0;
        if (auto it = tracked.find(p->cir); it != tracked.end()) {
          for (auto [at, w] : changes[it->second]) {
            if (at > start)
              break;
            where = w;
          }
        }
        auto part = expression(*p, where);
        available |= !part.empty();
        if (auto frag = fragment(p)) {
          auto bit = frag->OffsetInBits, n = frag->SizeInBits;
          if (bit < pos || bit % 8 || n % 8)
            throw std::runtime_error(
                "overlapping or unaligned Rust debug fragments");
          if (bit > pos) {
            b.byte(DW_OP_piece);
            b.uleb((bit - pos) / 8);
          }
          b.append(part);
          b.byte(DW_OP_piece);
          b.uleb(n / 8);
          pos = bit + n;
        } else
          b.append(part);
      }
      if (!available)
        continue;
      if (points.size() == 2) {
        e->expr(DW_AT_location, b);
        return;
      }
      if (splitText && locations.size() == locStart)
        locations.selectBase(first, base);
      locations.put(offset - base + start, 8);
      locations.put(offset - base + stop, 8);
      locations.put(b.size(), 2);
      locations.append(b);
    }
    if (locations.size() != locStart) {
      locations.put(0, 16);
      e->attr(DW_AT_location, DW_FORM_sec_offset, locStart);
    }
  }

  void locals(Scopes &scopes, uint32_t symbol, uint32_t offset, uint32_t size) {
    changes.resize(tracked.size());
    int64_t count;
    auto *data = sg_debug_data(h, symbol, 1, &count);
    for (int64_t i = 0; i < count; i += 3)
      changes.at(data[i]).emplace_back(data[i + 1], data[i + 2]);
    using Key = std::pair<const DILocalVariable *, const DILocation *>;
    DenseMap<Key, unsigned> index;
    std::vector<SmallVector<Place *, 2>> groups;
    for (auto &p : variables) {
      auto *at = p.record->getDebugLoc().get();
      Key k{p.record->getVariable(), at ? at->getInlinedAt() : nullptr};
      auto [it, added] = index.try_emplace(k, groups.size());
      if (added)
        groups.emplace_back();
      // Rust repeats the same binding on separate paths through inlined
      // code. It still describes a single location, not a second piece.
      auto &group = groups[it->second];
      if (!llvm::any_of(group, [&](const Place *q) {
            return p.value == q->value && p.displacement == q->displacement &&
                   p.record->isDbgValue() == q->record->isDbgValue() &&
                   p.record->getExpression() == q->record->getExpression();
          }))
        group.push_back(&p);
    }
    for (auto &group : groups) {
      auto *r = group.front()->record;
      auto *v = r->getVariable();
      auto *at = r->getDebugLoc().get();
      auto key = Scopes::key(v->getScope(), at ? at->getInlinedAt() : nullptr);
      auto *b = scopes.byScope.lookup(key);
      // Scopes that produced no instructions have no live location.
      if (!b)
        continue;
      auto *e = child(b->entry,
                      v->getArg() ? DW_TAG_formal_parameter : DW_TAG_variable);
      string(e, DW_AT_name, v->getRawName());
      lines.decl(e, v->getFile(), v->getLine());
      if (v->isArtificial())
        e->flag(DW_AT_artificial);
      e->ref(DW_AT_type, type(v->getType()));
      locate(e, group, offset, size);
    }
  }

  void finish(Function &fn, uint32_t symbol) {
    uint32_t offset = sg_symbol_offset(h, symbol),
             size = sg_symbol_size(h, symbol);
    if (splitText)
      code.push_back({symbol, offset, size});
    if (first == UINT32_MAX || splitText) {
      first = symbol;
      base = offset;
    }
    end = offset + size;
    auto *sp = fn.getSubprogram();
    if (!sp)
      return;
    auto *e = subprogram(sp, false);
    e->text(symbol, offset, end);
    e->expr(DW_AT_frame_base, uint8_t(DW_OP_reg29));
    Scopes scopes(*this, sp, e);
    lines.begin(symbol, offset);
    int64_t count;
    auto *rows = sg_debug_data(h, symbol, 0, &count);
    // What the optimizer put in place of a call is a place and the call's
    // own place: LLVM's location inlined at the call's.
    int64_t pairCount;
    auto *pairs = sg_inlined_places(h, symbol, &pairCount);
    constexpr uint64_t Inlined = uint64_t(1) << 63;
    DenseMap<uint64_t, const DILocation *> made;
    // What a place there was inlined at already, per call it is now under.
    std::map<const DILocation *, DenseMap<const MDNode *, MDNode *>> chains;
    auto location = [&](auto &self, uint64_t place) -> const DILocation * {
      if (!(place & Inlined))
        return reinterpret_cast<const DILocation *>(place);
      uint64_t index = place & ~Inlined;
      if (index >= uint64_t(pairCount))
        report_fatal_error("stogir: a line row names no inlined place");
      if (auto found = made.find(place); found != made.end())
        return found->second;
      auto *there = reinterpret_cast<const DILocation *>(pairs[2 * index]);
      auto *call = self(self, pairs[2 * index + 1]);
      const DILocation *result = there ? there : call;
      if (there && call) {
        auto &ctx = fn.getContext();
        DebugLoc at = DebugLoc::appendInlinedAt(
            DebugLoc(there), const_cast<DILocation *>(call), ctx, chains[call]);
        result = DILocation::get(ctx, there->getLine(), there->getColumn(),
                                 there->getScope(), at.get());
      }
      return made[place] = result;
    };
    if (!count || rows[0])
      lines.row(0, sp->getFile(), sp->getLine(), 0, false);
    for (int64_t i = 0; i < count; i += 2) {
      uint32_t start = rows[i], stop = i + 2 < count ? rows[i + 2] : size;
      if (start == stop)
        continue;
      auto *loc = location(location, rows[i + 1]);
      if (!loc)
        continue;
      lines.row(start, loc->getFile(), loc->getLine(), loc->getColumn(), true);
      auto *b = scopes.get(Scopes::key(loc->getScope(), loc->getInlinedAt()));
      b->include(offset + start, offset + stop);
    }
    lines.end(size);
    for (auto &b : scopes.blocks) {
      if (!b.parent)
        continue;
      if (b.ranges.size() == 1) {
        auto r = b.ranges.front();
        b.entry->text(symbol, r.start, r.end);
      } else {
        b.entry->attr(DW_AT_ranges, DW_FORM_sec_offset, ranges.size());
        if (splitText)
          ranges.selectBase(first, base);
        for (auto r : b.ranges) {
          ranges.put(r.start - base, 8);
          ranges.put(r.end - base, 8);
        }
        ranges.put(0, 16);
      }
    }
    if (cu->getEmissionKind() != DICompileUnit::LineTablesOnly)
      locals(scopes, symbol, offset, size);
  }

  void publish(const DenseMap<const GlobalValue *, uint32_t> &globals) {
    if (!code.empty()) {
      root->attr(DW_AT_ranges, DW_FORM_sec_offset, ranges.size());
      for (auto &r : code) {
        ranges.selectBase(r.symbol, r.offset);
        ranges.put(0, 8);
        ranges.put(r.size, 8);
      }
      ranges.put(0, 16);
    } else if (first != UINT32_MAX)
      root->text(first, base, end);
    for (auto &global : module.globals()) {
      if (global.isDeclaration())
        continue;
      SmallVector<DIGlobalVariableExpression *> exprs;
      global.getDebugInfo(exprs);
      for (auto *expr : exprs) {
        if (!expr->getExpression()->getElements().empty())
          throw std::runtime_error("nontrivial Rust global debug expression");
        auto *v = expr->getVariable();
        auto *e = child(space(v->getScope()), DW_TAG_variable);
        string(e, DW_AT_name, v->getRawName());
        string(e, DW_AT_linkage_name, v->getRawLinkageName());
        lines.decl(e, v->getFile(), v->getLine());
        if (!v->isLocalToUnit())
          e->flag(DW_AT_external);
        e->ref(DW_AT_type, type(v->getType()));
        Expression addr;
        addr.byte(global.isThreadLocal() ? DW_OP_const8u : DW_OP_addr);
        addr.put(0, 8);
        if (global.isThreadLocal())
          addr.byte(DW_OP_form_tls_address);
        e->expr(DW_AT_location, addr, globals.at(&global));
      }
    }
    Tree::publish(h);
    lines.publish(h);
    ranges.write(h, "__debug_ranges");
    locations.write(h, "__debug_loc");
  }
};

DebugWriter::DebugWriter(Module &module, uint64_t h)
    : unit(std::make_unique<Unit>(module, h)) {}
DebugWriter::~DebugWriter() = default;
void DebugWriter::prepare(Function &fn,
                          const DenseMap<const Value *, uint32_t> &values) {
  unit->prepare(fn, values);
}
void DebugWriter::finish(Function &fn, uint32_t symbol) {
  unit->finish(fn, symbol);
}
void DebugWriter::publish(
    const DenseMap<const GlobalValue *, uint32_t> &globals) {
  unit->publish(globals);
}
} // namespace stogir
