use super::*;
use crate::abi::FnAbiLlvmExt;
use crate::llvm::FromGeneric;
use rustc_abi::{Align, BackendRepr, Primitive, Scalar, Signedness, Size, WrappingRange};
use rustc_ast::expand::typetree::FncTree;
use rustc_codegen_ssa::MemFlags;
use rustc_codegen_ssa::common::{
    AtomicRmwBinOp, IntPredicate, RealPredicate, SynchronizationScope,
};
use rustc_codegen_ssa::mir::operand::{OperandRef, OperandValue};
use rustc_codegen_ssa::mir::place::{PlaceRef, PlaceValue};
use rustc_hir::def_id::DefId;
use rustc_middle::middle::codegen_fn_attrs::{CodegenFnAttrFlags, CodegenFnAttrs};
use rustc_middle::ty::layout::TyAndLayout;
use rustc_middle::ty::{AtomicOrdering, Instance};
use rustc_target::callconv::{ArgAbi, FnAbi, PassMode};

macro_rules! binary {
    ($($name:ident => $tag:ident),+ $(,)?) => {
        $(fn $name(&mut self, x:Self::Value, y:Self::Value) -> Self::Value {
            self.value(op::$tag,self.val_ty(x),&[x,y],0,0)
        })+
    }
}

macro_rules! cast {
    ($($name:ident => $tag:ident),+ $(,)?) => {
        $(fn $name(&mut self, x:Self::Value, t:Self::Type) -> Self::Value {
            self.value(op::$tag,t,&[x],0,0)
        })+
    }
}

impl<'ll, 'tcx> Builder<'_, 'll, 'tcx> {
    pub(super) fn function(&self) -> llvm::Value<'ll> {
        self.current.get().unwrap()
    }
    fn truth(&self, t: Type<'ll>) -> Type<'ll> {
        let bit = self.base.type_i1();
        self.vector_length(t)
            .map_or(bit, |n| self.base.type_vector(bit, n))
    }
    /// A scalar as its layout has it: of an address that is never null, that is said.
    fn load_scalar(&mut self, t: Type<'ll>, p: Value<'ll>, s: Scalar) -> Value<'ll> {
        let present = matches!(s.primitive(), Primitive::Pointer(_))
            && !s.valid_range(self.cx()).contains(0);
        self.value(op::LOAD, t, &[p], 0, i64::from(present))
    }
    fn mask_constant(&self, t: Type<'ll>, value: i64) -> Value<'ll> {
        if let Some((ty, n)) = self.vector_element_type_and_length(t) {
            self.const_vector(&vec![self.const_int(ty, value); n as usize])
        } else {
            self.const_int(t, value)
        }
    }
    fn parts(&mut self, pair: Value<'ll>) -> (Value<'ll>, Value<'ll>) {
        (self.extract_value(pair, 0), self.extract_value(pair, 1))
    }
    fn address(&self, stride: Size, p: Value<'ll>, index: Value<'ll>, inside: bool) -> Value<'ll> {
        self.value(
            op::GETELEMENTPTR,
            self.val_ty(p),
            &[p, index],
            stride.bytes() as i64,
            i64::from(inside),
        )
    }
    fn copy(&self, tag: u32, dst: Value<'ll>, src: Value<'ll>, size: Value<'ll>, flags: MemFlags) {
        let volatile = self.const_bool(flags.contains(MemFlags::VOLATILE));
        self.effect(tag, &[dst, src, size, volatile], 0, 0)
    }
}

// The order bits match held::lacks. Zero is sequentially consistent.
fn lacks(order: AtomicOrdering) -> i64 {
    match order {
        AtomicOrdering::Relaxed => 7,
        AtomicOrdering::Acquire => 6,
        AtomicOrdering::Release => 5,
        AtomicOrdering::AcqRel => 4,
        AtomicOrdering::SeqCst => 0,
    }
}

impl<'a, 'll, 'tcx> BuilderMethods<'a, 'tcx> for Builder<'a, 'll, 'tcx> {
    type CodegenCx = Context<'ll, 'tcx>;
    fn build(cx: &'a Self::CodegenCx, block: u32) -> Self {
        Self {
            cx,
            block,
            location: std::ptr::null(),
            span: rustc_span::DUMMY_SP,
        }
    }
    fn cx(&self) -> &Self::CodegenCx {
        self.cx
    }
    fn llbb(&self) -> u32 {
        self.block
    }
    fn set_span(&mut self, span: Span) {
        self.span = span
    }
    fn append_block(cx: &'a Self::CodegenCx, f: Self::Function, _name: &str) -> u32 {
        cx.current.set(Some(f));
        cx.unit.borrow_mut().block(f.stogir_raw())
    }
    fn append_sibling_block(&mut self, name: &str) -> u32 {
        Self::append_block(self.cx, self.function(), name)
    }
    fn switch_to_block(&mut self, block: u32) {
        self.block = block
    }
    fn ret_void(&mut self) {
        self.effect(op::RET, &[], 0, 0)
    }
    fn ret(&mut self, v: Self::Value) {
        self.effect(op::RET, &[v], 0, 0)
    }
    fn br(&mut self, dest: u32) {
        self.effect(op::JUMP, &[], dest.into(), 0)
    }
    fn br_with_phi<const N: usize>(
        &mut self,
        dest: u32,
        inputs: [(&mut Self::PhiBuilder, Self::Value); N],
    ) {
        for (phi, value) in inputs {
            phi.push((self.block, value));
        }
        self.br(dest)
    }
    fn new_phi(&mut self) -> Self::PhiBuilder {
        Vec::new()
    }
    fn phi_output(&mut self, phi: Self::PhiBuilder) -> Self::Value {
        let t = self.val_ty(phi[0].1);
        let merged = self.value(op::MERGE, t, &[], 0, 0);
        let Value::Local(_, id) = merged else {
            unreachable!()
        };
        for (block, value) in phi {
            self.effect(op::INCOMING, &[value], block.into(), id.into());
        }
        merged
    }
    fn cond_br(&mut self, cond: Self::Value, yes: u32, no: u32) {
        self.effect(op::BRANCH, &[cond], yes.into(), no.into())
    }
    fn switch(
        &mut self,
        v: Self::Value,
        otherwise: u32,
        cases: impl ExactSizeIterator<Item = (u128, u32)>,
    ) {
        // Evaluating rustc's lazy cases can create blocks in this unit.
        let cases: Vec<_> = cases.collect();
        let mut unit = self.unit.borrow_mut();
        let start = index(unit.extra.len());
        let count = index(cases.len());
        for (key, block) in cases {
            unit.extra.extend([
                key as u32,
                (key >> 32) as u32,
                (key >> 64) as u32,
                (key >> 96) as u32,
                block,
            ]);
        }
        unit.push(
            self.block,
            self.location,
            op::SWITCH,
            std::ptr::null(),
            &[v],
            pack(start, count),
            otherwise.into(),
        );
    }
    fn unreachable(&mut self) {
        self.effect(op::UNREACHABLE, &[], 0, 0)
    }

    // Stogir can always implement fast or algebraic arithmetic with the
    // stricter IEEE operation. Exact division needs no dynamic check.
    binary! {
        add=>ADD, sub=>SUB, mul=>MUL, sdiv=>SDIV, udiv=>UDIV,
        exactsdiv=>SDIV, exactudiv=>UDIV, urem=>UREM, srem=>SREM,
        shl=>SHL, lshr=>LSHR, ashr=>ASHR, and=>AND, or=>OR, xor=>XOR,
        fadd=>FADD, fadd_fast=>FADD, fadd_algebraic=>FADD,
        fsub=>FSUB, fsub_fast=>FSUB, fsub_algebraic=>FSUB,
        fmul=>FMUL, fmul_fast=>FMUL, fmul_algebraic=>FMUL,
        fdiv=>FDIV, fdiv_fast=>FDIV, fdiv_algebraic=>FDIV,
        frem=>FREM, frem_fast=>FREM, frem_algebraic=>FREM,
    }
    fn neg(&mut self, x: Self::Value) -> Self::Value {
        self.sub(self.const_null(self.val_ty(x)), x)
    }
    fn fneg(&mut self, x: Self::Value) -> Self::Value {
        self.value(op::FNEG, self.val_ty(x), &[x], 0, 0)
    }
    fn not(&mut self, x: Self::Value) -> Self::Value {
        self.xor(x, self.mask_constant(self.val_ty(x), -1))
    }
    fn checked_binop(
        &mut self,
        op: OverflowOp,
        ty: Ty<'tcx>,
        x: Self::Value,
        y: Self::Value,
    ) -> (Self::Value, Self::Value) {
        let tag = match (op, ty.signedness() == Signedness::Signed) {
            (OverflowOp::Add, true) => op::SADD_OVERFLOW,
            (OverflowOp::Add, false) => op::UADD_OVERFLOW,
            (OverflowOp::Sub, true) => op::SSUB_OVERFLOW,
            (OverflowOp::Sub, false) => op::USUB_OVERFLOW,
            (OverflowOp::Mul, true) => op::SMUL_OVERFLOW,
            (OverflowOp::Mul, false) => op::UMUL_OVERFLOW,
        };
        let t = self.val_ty(x);
        let result = self.base.type_struct(&[t, self.truth(t)]);
        self.parts(self.value(tag, result, &[x, y], 0, 0))
    }
    fn from_immediate(&mut self, v: Self::Value) -> Self::Value {
        if self.val_ty(v) == self.base.type_i1() {
            self.zext(v, self.type_i8())
        } else {
            v
        }
    }
    fn to_immediate_scalar(&mut self, v: Self::Value, scalar: Scalar) -> Self::Value {
        if scalar.is_bool() {
            self.trunc(v, self.base.type_i1())
        } else {
            v
        }
    }
    fn alloca(&mut self, size: Size, align: Align) -> Self::Value {
        self.value(
            op::SLOT,
            self.type_ptr(),
            &[],
            size.bytes().max(1) as i64,
            align.bytes() as i64,
        )
    }
    fn alloca_with_ty(&mut self, l: TyAndLayout<'tcx>) -> Self::Value {
        self.alloca(l.size, l.align)
    }
    fn load(&mut self, t: Self::Type, p: Self::Value, _align: Align) -> Self::Value {
        self.value(op::LOAD, t, &[p], 0, 0)
    }
    fn volatile_load(&mut self, t: Self::Type, p: Self::Value, _align: Align) -> Self::Value {
        self.value(op::LOAD, t, &[p], 1, 0)
    }
    fn atomic_load(
        &mut self,
        t: Self::Type,
        p: Self::Value,
        order: AtomicOrdering,
        volatile: bool,
        _size: Size,
    ) -> Self::Value {
        self.value(
            op::LOAD,
            t,
            &[p],
            2 | (lacks(order) << 2) | i64::from(volatile),
            0,
        )
    }
    fn load_operand(&mut self, p: PlaceRef<'tcx, Self::Value>) -> OperandRef<'tcx, Self::Value> {
        let layout = p.layout;
        if layout.is_zst() {
            return OperandRef::zero_sized(layout);
        }
        let val = if p.val.llextra.is_some() {
            OperandValue::Ref(p.val)
        } else if layout.backend_repr.is_scalar_or_simd() {
            let t = self.backend_type(layout);
            OperandValue::Immediate(if let BackendRepr::Scalar(s) = layout.backend_repr {
                let v = self.load_scalar(t, p.val.llval, s);
                self.to_immediate_scalar(v, s)
            } else {
                self.load(t, p.val.llval, p.val.align)
            })
        } else if let BackendRepr::ScalarPair { a, b, b_offset } = layout.backend_repr {
            let t0 = self.scalar_pair_element_backend_type(layout, 0, false);
            let t1 = self.scalar_pair_element_backend_type(layout, 1, false);
            let first = self.load_scalar(t0, p.val.llval, a);
            let second = self.ptradd(p.val.llval, self.const_usize(b_offset.bytes()));
            let second = self.load_scalar(t1, second, b);
            OperandValue::Pair(
                self.to_immediate_scalar(first, a),
                self.to_immediate_scalar(second, b),
            )
        } else {
            OperandValue::Ref(p.val)
        };
        OperandRef {
            val,
            layout,
            move_annotation: None,
        }
    }
    fn write_operand_repeatedly(
        &mut self,
        elem: OperandRef<'tcx, Self::Value>,
        count: u64,
        dest: PlaceRef<'tcx, Self::Value>,
    ) {
        if count == 0 || elem.layout.is_zst() {
            return;
        }
        // Start with one element, then double the initialized prefix. This
        // preserves aggregates and pointer bytes and costs O(log n) copies.
        elem.val.store(self, dest.val.with_type(elem.layout));
        let size = elem.layout.size.bytes();
        let mut done = 1;
        while done < count {
            let n = done.min(count - done);
            let offset = Size::from_bytes(size * done);
            let dst = self.ptradd(dest.val.llval, self.const_usize(offset.bytes()));
            self.memcpy(
                dst,
                dest.val.align.restrict_for_offset(offset),
                dest.val.llval,
                dest.val.align,
                self.const_usize(n * size),
                MemFlags::empty(),
                None,
            );
            done += n;
        }
    }
    fn store_with_flags(&mut self, v: Self::Value, p: Self::Value, _align: Align, flags: MemFlags) {
        self.effect(
            op::STORE,
            &[v, p],
            i64::from(flags.contains(MemFlags::VOLATILE)),
            0,
        )
    }
    fn atomic_store(
        &mut self,
        v: Self::Value,
        p: Self::Value,
        order: AtomicOrdering,
        volatile: bool,
        _size: Size,
    ) {
        self.effect(
            op::STORE,
            &[v, p],
            2 | (lacks(order) << 2) | i64::from(volatile),
            0,
        )
    }
    fn gep(&mut self, stride: Size, ptr: Self::Value, index: Self::Value) -> Self::Value {
        self.address(stride, ptr, index, false)
    }
    fn inbounds_gep(&mut self, stride: Size, ptr: Self::Value, index: Self::Value) -> Self::Value {
        self.address(stride, ptr, index, true)
    }
    fn ptr_mask(&mut self, ptr: Self::Value, mask: Self::Value) -> Self::Value {
        let raw = self.ptrtoint(ptr, self.val_ty(mask));
        let bits = self.and(raw, mask);
        self.inttoptr(bits, self.val_ty(ptr))
    }
    cast! {
        trunc=>TRUNC, zext=>ZEXT, sext=>SEXT, fptoui_sat=>FPTOUI_SAT, fptosi_sat=>FPTOSI_SAT,
        fptoui=>FPTOUI, fptosi=>FPTOSI, uitofp=>UITOFP, sitofp=>SITOFP, fptrunc=>FPTRUNC,
        fpext=>FPEXT, ptrtoint=>PTRTOINT, inttoptr=>INTTOPTR,
    }
    fn bitcast(&mut self, v: Self::Value, t: Self::Type) -> Self::Value {
        if self.val_ty(v) == t {
            v
        } else {
            self.value(op::BITCAST, t, &[v], 0, 0)
        }
    }
    fn intcast(&mut self, v: Self::Value, t: Self::Type, sign: Signedness) -> Self::Value {
        let width = |ty| {
            self.int_width(self.vector_element_type(ty).unwrap_or(ty))
                .unwrap()
        };
        match width(self.val_ty(v)).cmp(&width(t)) {
            std::cmp::Ordering::Equal => v,
            std::cmp::Ordering::Greater => self.trunc(v, t),
            std::cmp::Ordering::Less => {
                if sign == Signedness::Signed {
                    self.sext(v, t)
                } else {
                    self.zext(v, t)
                }
            }
        }
    }
    fn pointercast(&mut self, v: Self::Value, t: Self::Type) -> Self::Value {
        self.bitcast(v, t)
    }
    fn icmp(&mut self, p: IntPredicate, x: Self::Value, y: Self::Value) -> Self::Value {
        self.value(
            op::ICMP,
            self.truth(self.val_ty(x)),
            &[x, y],
            llvm::IntPredicate::from_generic(p) as i64,
            0,
        )
    }
    fn fcmp(&mut self, p: RealPredicate, x: Self::Value, y: Self::Value) -> Self::Value {
        self.value(
            op::FCMP,
            self.truth(self.val_ty(x)),
            &[x, y],
            llvm::RealPredicate::from_generic(p) as i64,
            0,
        )
    }
    fn memcpy(
        &mut self,
        dst: Self::Value,
        _da: Align,
        src: Self::Value,
        _sa: Align,
        size: Self::Value,
        flags: MemFlags,
        _tree: Option<FncTree>,
    ) {
        self.copy(op::MEMCPY, dst, src, size, flags)
    }
    fn memmove(
        &mut self,
        dst: Self::Value,
        _da: Align,
        src: Self::Value,
        _sa: Align,
        size: Self::Value,
        flags: MemFlags,
    ) {
        self.copy(op::MEMMOVE, dst, src, size, flags)
    }
    fn memset(
        &mut self,
        dst: Self::Value,
        byte: Self::Value,
        size: Self::Value,
        _a: Align,
        flags: MemFlags,
    ) {
        self.copy(op::MEMSET, dst, byte, size, flags)
    }
    fn vscale(&mut self, _t: Self::Type) -> Self::Value {
        self.unsupported("scalable vectors")
    }
    fn select(&mut self, cond: Self::Value, x: Self::Value, y: Self::Value) -> Self::Value {
        self.value(op::SELECT, self.val_ty(x), &[cond, x, y], 0, 0)
    }
    fn extract_element(&mut self, v: Self::Value, i: Self::Value) -> Self::Value {
        self.value(
            op::EXTRACTELEMENT,
            self.vector_element_type(self.val_ty(v)).unwrap(),
            &[v, i],
            0,
            0,
        )
    }
    fn vector_splat(&mut self, n: u64, v: Self::Value) -> Self::Value {
        self.value(
            op::SPLAT,
            self.base.type_vector(self.val_ty(v), n),
            &[v],
            0,
            0,
        )
    }
    fn extract_value(&mut self, v: Self::Value, i: u64) -> Self::Value {
        let t = self.val_ty(v);
        let elem = match self.base.type_kind(t) {
            llvm::TypeKind::Array => unsafe { llvm::LLVMGetElementType(t) },
            llvm::TypeKind::Struct => self.base.struct_element_types(t)[i as usize],
            _ => self.unsupported("extracting a field from a scalar"),
        };
        self.value(op::EXTRACTVALUE, elem, &[v], i as i64, 0)
    }
    fn insert_value(&mut self, v: Self::Value, x: Self::Value, i: u64) -> Self::Value {
        self.value(op::INSERTVALUE, self.val_ty(v), &[v, x], i as i64, 0)
    }
    fn set_personality_fn(&mut self, f: Self::Function) {
        self.unit
            .borrow_mut()
            .functions
            .last_mut()
            .unwrap()
            .personality = f.stogir_raw();
    }
    fn cleanup_landing_pad(&mut self, pers: Self::Function) -> (Self::Value, Self::Value) {
        self.set_personality_fn(pers);
        (
            self.value(op::LANDING, self.type_ptr(), &[], 1, 0),
            self.const_i32(0),
        )
    }
    fn filter_landing_pad(&mut self, pers: Self::Function) {
        self.set_personality_fn(pers);
        self.effect(op::LANDING, &[], 2, 0)
    }
    fn resume(&mut self, exn: Self::Value, selector: Self::Value) {
        self.effect(op::RESUME, &[exn, selector], 0, 0)
    }
    // Only the Windows and Wasm EH models have funclets. Neither is a
    // Stogir target. Never approximate these by an Itanium landing pad.
    fn cleanup_pad(
        &mut self,
        _parent: Option<Self::Value>,
        _args: &[Self::Value],
    ) -> Self::Funclet {
        self.unsupported("SEH cleanup pads")
    }
    fn cleanup_ret(&mut self, f: &Self::Funclet, _unwind: Option<u32>) {
        match *f {}
    }
    fn catch_pad(&mut self, _parent: Self::Value, _args: &[Self::Value]) -> Self::Funclet {
        self.unsupported("SEH catch pads")
    }
    fn catch_switch(
        &mut self,
        _parent: Option<Self::Value>,
        _unwind: Option<u32>,
        _handlers: &[u32],
    ) -> Self::Value {
        self.unsupported("SEH catch switches")
    }
    fn get_funclet_cleanuppad(&self, f: &Self::Funclet) -> Self::Value {
        match *f {}
    }
    fn atomic_cmpxchg(
        &mut self,
        dst: Self::Value,
        cmp: Self::Value,
        src: Self::Value,
        success: AtomicOrdering,
        failure: AtomicOrdering,
        _weak: bool,
    ) -> (Self::Value, Self::Value) {
        // A strong operation also satisfies the weak contract.
        let pair = self
            .base
            .type_struct(&[self.val_ty(cmp), self.base.type_i1()]);
        self.parts(self.value(
            op::CMPXCHG,
            pair,
            &[dst, cmp, src],
            lacks(success) & lacks(failure),
            0,
        ))
    }
    fn atomic_rmw(
        &mut self,
        op: AtomicRmwBinOp,
        dst: Self::Value,
        src: Self::Value,
        order: AtomicOrdering,
        ret_ptr: bool,
    ) -> Self::Value {
        let x = self.value(
            op::ATOMICRMW,
            self.val_ty(src),
            &[dst, src],
            llvm::AtomicRmwBinOp::from_generic(op) as i64,
            lacks(order),
        );
        if ret_ptr && self.val_ty(x) != self.type_ptr() {
            self.inttoptr(x, self.type_ptr())
        } else {
            x
        }
    }
    fn atomic_fence(&mut self, order: AtomicOrdering, scope: SynchronizationScope) {
        let mask = match scope {
            SynchronizationScope::SingleThread => 16,
            SynchronizationScope::CrossThread => lacks(order),
        };
        self.effect(op::FENCE, &[], mask, 0)
    }
    // These promises only let an optimizer remove code. The existing
    // importer also keeps the conservative load and call semantics.
    fn set_invariant_load(&mut self, _load: Self::Value) {}
    fn range_metadata(&mut self, _load: Self::Value, _range: WrappingRange) {}
    fn nonnull_metadata(&mut self, _load: Self::Value) {}
    fn apply_attrs_to_cleanup_callsite(&mut self, call: Self::Value) {
        let Value::Local(_, id) = call else {
            unreachable!("cleanup site is a call")
        };
        let mut unit = self.unit.borrow_mut();
        let i = &unit.instructions[(unit.functions.last().unwrap().first + id) as usize];
        assert!(matches!(i.op, op::CALL | op::INVOKE));
        let start = i.imm as usize;
        unit.extra[start + 2] |= COLD;
    }
    fn lifetime_start(&mut self, ptr: Self::Value, size: Size) {
        if size != Size::ZERO {
            self.effect(op::LIFETIME_START, &[ptr], size.bytes() as i64, 0)
        }
    }
    fn lifetime_end(&mut self, ptr: Self::Value, size: Size) {
        if size != Size::ZERO {
            self.effect(op::LIFETIME_END, &[ptr], size.bytes() as i64, 0)
        }
    }
    fn call(
        &mut self,
        ty: Self::FunctionSignature,
        _caller_attrs: Option<&CodegenFnAttrs>,
        abi: Option<&FnAbi<'tcx, Ty<'tcx>>>,
        f: Self::Value,
        ret: ReturnSlot<Self::Value>,
        args: &[Self::Value],
        _funclet: Option<&Self::Funclet>,
        instance: Option<Instance<'tcx>>,
    ) -> Self::Value {
        self.emit_call(ty, instance, abi, f, ret, args, None, false)
    }
    fn invoke(
        &mut self,
        ty: Self::FunctionSignature,
        _caller_attrs: Option<&CodegenFnAttrs>,
        abi: Option<&FnAbi<'tcx, Ty<'tcx>>>,
        f: Self::Value,
        ret: ReturnSlot<Self::Value>,
        args: &[Self::Value],
        then: u32,
        catch: u32,
        _funclet: Option<&Self::Funclet>,
        instance: Option<Instance<'tcx>>,
    ) -> Self::Value {
        self.emit_call(ty, instance, abi, f, ret, args, Some((then, catch)), false)
    }
    fn tail_call(
        &mut self,
        ty: Self::FunctionSignature,
        _caller_attrs: Option<&CodegenFnAttrs>,
        abi: &FnAbi<'tcx, Ty<'tcx>>,
        f: Self::Value,
        ret: ReturnSlot<Self::Value>,
        args: &[Self::Value],
        _funclet: Option<&Self::Funclet>,
        instance: Option<Instance<'tcx>>,
    ) {
        self.emit_call(ty, instance, Some(abi), f, ret, args, None, true);
    }
}

// Third word of the call header consumed by builder.pass.
const MOVES: u32 = 1;
const COLD: u32 = 2;

fn pack(low: u32, high: u32) -> i64 {
    i64::from(low) | (i64::from(high) << 32)
}

impl<'ll, 'tcx> Builder<'_, 'll, 'tcx> {
    // The convention bridge for a call needs a declaration with the ABI
    // attributes at this call site, including for function pointers. It has
    // no body, and is never the target of the call.
    fn bridge_signature(
        &self,
        ty: llvm::FunctionSignature<'ll>,
        abi: &FnAbi<'tcx, Ty<'tcx>>,
        args: &[Value<'ll>],
        result: Type<'ll>,
    ) -> Option<Value<'ll>> {
        let how = abi.llvm_cconv(&self.base);
        let native = matches!(
            how,
            llvm::CCallConv
                | llvm::PreserveMost
                | llvm::PreserveNone
                | llvm::Tail
                | llvm::X86_64_SysV
        );
        let wide = |ty| {
            self.vector_element_type_and_length(ty)
                .is_some_and(|(element, lanes)| {
                    let width = self
                        .int_width(element)
                        .or_else(|| self.float_type(element).map(|x| x.size().bits()))
                        .unwrap_or(64);
                    width * lanes > 128
                })
        };
        if native
            && !(cfg!(target_arch = "x86_64")
                && (wide(result) || args.iter().any(|&v| wide(self.val_ty(v)))))
        {
            return None;
        }
        let name = self.base.generate_local_symbol_name("__stogir_abi");
        let signature = self.base.declare_cfn(&name, llvm::UnnamedAddr::Global, ty);
        llvm::SetFunctionCallConv(signature, how);
        abi.apply_attrs_llfn(&self.base, signature, None);
        Some(Value::External(signature))
    }
    fn emit_call(
        &self,
        ty: llvm::FunctionSignature<'ll>,
        instance: Option<Instance<'tcx>>,
        abi: Option<&FnAbi<'tcx, Ty<'tcx>>>,
        f: Value<'ll>,
        ret: ReturnSlot<Value<'ll>>,
        args: &[Value<'ll>],
        edges: Option<(u32, u32)>,
        tail: bool,
    ) -> Value<'ll> {
        use rustc_target::callconv::{ArgAttributes, IndirectMode};
        let result = unsafe { llvm::LLVMGetReturnType(ty) };
        let fixed = unsafe { llvm::LLVMCountParamTypes(ty) };
        let bridge = abi.and_then(|abi| self.bridge_signature(ty, abi, args, result));
        if tail && bridge.is_some() {
            self.unsupported("a guaranteed tail call across calling conventions")
        }
        let mut unit = self.unit.borrow_mut();
        let start = index(unit.extra.len());
        let action = if tail {
            64
        } else if abi.is_some_and(|a| !a.can_unwind) {
            8
        } else {
            0
        };
        let moves = abi.is_some_and(|a| a.conv == rustc_abi::CanonAbi::RustTail);
        let n = index(args.len()) + u32::from(ret.is_indirect());
        // rustc passes the caller's attributes separately. Only a known
        // cold callee makes this path cold. Cleanup sites add their own bit.
        let cold = instance.is_some_and(|callee| {
            let tcx = self.base.tcx;
            tcx.def_kind(callee.def_id()).has_codegen_attrs()
                && tcx
                    .codegen_instance_attrs(callee.def)
                    .flags
                    .contains(CodegenFnAttrFlags::COLD)
        });
        unit.extra
            .extend([n, action, u32::from(moves) * MOVES | u32::from(cold) * COLD]);
        let mut cursor = 0;
        let mut pass = |arg, flag, bytes, align| {
            let id = unit.operand(arg);
            let how = if cursor >= fixed && bytes == 0 {
                0x200
            } else {
                flag
            };
            unit.extra.extend([id, how, bytes, align]);
            cursor += 1;
        };
        if let ReturnSlot::Indirect(addr) = ret {
            pass(addr, 0x100, 0, 0);
        }
        let mut values = args.iter().copied();
        if let Some(abi) = abi {
            let sign = |a: &ArgAttributes| {
                u32::from(
                    a.arg_ext
                        .is_some_and(|e| e.signedness == Signedness::Signed),
                )
            };
            for arg in &abi.args {
                let mut take = || values.next().expect("missing argument in rustc's ABI");
                match &arg.mode {
                    PassMode::Ignore => {}
                    PassMode::Direct(a) => pass(take(), sign(a), 0, 0),
                    PassMode::Pair(a, b) => {
                        pass(take(), sign(a), 0, 0);
                        pass(take(), sign(b), 0, 0);
                    }
                    PassMode::IndirectUnsized { .. } => {
                        pass(take(), 0, 0, 0);
                        pass(take(), 0, 0, 0);
                    }
                    PassMode::Indirect {
                        attrs,
                        mode: IndirectMode::OnStack,
                        ..
                    } => {
                        let bytes = u32::try_from(arg.layout.size.bytes()).unwrap_or_else(|_| {
                            self.unsupported("stack argument larger than 4 GiB")
                        });
                        let align = attrs.pointee_align.unwrap_or(arg.layout.align).bytes() as u32;
                        pass(take(), 0, bytes, align);
                    }
                    PassMode::Indirect { .. } => pass(take(), 0, 0, 0),
                    PassMode::Cast { pad_i32_count, .. } => {
                        for _ in 0..=*pad_i32_count {
                            pass(take(), 0, 0, 0);
                        }
                    }
                }
            }
            assert!(values.next().is_none(), "extra argument in rustc's ABI");
        } else {
            for value in values {
                pass(value, 0, 0, 0);
            }
        }
        let (tag, targets) = edges.map_or((op::CALL, 0), |(a, b)| (op::INVOKE, pack(a, b)));
        let operands = [f, bridge.unwrap_or(f)];
        let id = unit.push(
            self.block,
            self.location,
            tag,
            result.stogir_raw(),
            &operands[..1 + usize::from(bridge.is_some())],
            start.into(),
            targets,
        );
        Value::Local(result, id)
    }
}

impl AbiBuilderMethods for Builder<'_, '_, '_> {
    fn get_param(&mut self, i: usize) -> Self::Value {
        Value::External(llvm::get_param(self.function(), i.try_into().unwrap()))
    }
}

impl StaticBuilderMethods for Builder<'_, '_, '_> {
    fn get_static(&mut self, id: DefId) -> Self::Value {
        let global = self.base.get_static(id);
        if self.base.tcx.is_thread_local_static(id) {
            self.value(
                op::THREADLOCAL,
                self.type_ptr(),
                &[Value::External(global)],
                0,
                0,
            )
        } else {
            Value::External(self.base.const_pointercast(global, self.type_ptr()))
        }
    }
}

impl<'tcx> ArgAbiBuilderMethods<'tcx> for Builder<'_, '_, 'tcx> {
    fn store_fn_arg(
        &mut self,
        arg: &ArgAbi<'tcx, Ty<'tcx>>,
        idx: &mut usize,
        dst: PlaceRef<'tcx, Self::Value>,
    ) {
        let mut next = || {
            let v = self.get_param(*idx);
            *idx += 1;
            v
        };
        match arg.mode {
            PassMode::Ignore => {}
            PassMode::Pair(..) => OperandValue::Pair(next(), next()).store(self, dst),
            _ => {
                let v = next();
                self.store_arg(arg, v, dst)
            }
        }
    }
    fn store_arg(
        &mut self,
        arg: &ArgAbi<'tcx, Ty<'tcx>>,
        v: Self::Value,
        dst: PlaceRef<'tcx, Self::Value>,
    ) {
        match &arg.mode {
            PassMode::Ignore => {}
            PassMode::Indirect { attrs, .. } => {
                let alignment = attrs.pointee_align.unwrap_or(arg.layout.align);
                OperandValue::Ref(PlaceValue::new_sized(v, alignment)).store(self, dst);
            }
            PassMode::IndirectUnsized { .. } => self.unsupported("a stored unsized ABI argument"),
            PassMode::Cast { cast, .. } => {
                let align = cast.align(self);
                let size = cast.size(self);
                let bytes = arg.layout.size.min(cast.unaligned_size(self));
                let scratch = self.alloca(size, align);
                self.lifetime_start(scratch, size);
                rustc_codegen_ssa::mir::store_cast(self, cast, v, scratch, align);
                self.memcpy(
                    dst.val.llval,
                    dst.val.align,
                    scratch,
                    align,
                    self.const_usize(bytes.bytes()),
                    MemFlags::empty(),
                    None,
                );
                self.lifetime_end(scratch, size);
            }
            PassMode::Pair(..) | PassMode::Direct(_) => {
                OperandRef::from_immediate_or_packed_pair(self, v, arg.layout)
                    .val
                    .store(self, dst)
            }
        }
    }
}
