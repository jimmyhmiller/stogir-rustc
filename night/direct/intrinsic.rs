use super::*;
use crate::intrinsic::TargetIntrinsics;
use rustc_abi::{Align, BackendRepr, Signedness};
use rustc_codegen_ssa::RetagInfo;
use rustc_codegen_ssa::common::IntPredicate;
use rustc_codegen_ssa::mir::IntrinsicResult;
use rustc_codegen_ssa::mir::operand::{OperandRef, OperandValue};
use rustc_codegen_ssa::mir::place::{PlaceRef, PlaceValue};
use rustc_middle::ty::layout::{HasTyCtxt, TyAndLayout};
use rustc_middle::ty::{Instance, Intrinsic};
use rustc_span::sym;

impl<'ll> Builder<'_, 'll, '_> {
    // -Zcodegen-emit-retag calls a runtime supplied by the user. The
    // register hook returns the new pointer. The memory hook instead
    // receives the address of its slot, which may be read-only.
    fn retag(
        &mut self,
        name: &'static str,
        ptr: Value<'ll>,
        info: &RetagInfo<Value<'ll>>,
    ) -> Value<'ll> {
        let size = self.const_usize(info.size.bytes());
        let flags = self.const_u8(info.flags.bits());
        let p = self.type_ptr();
        let (ty, callee) = self
            .base
            .get_intrinsic(name.into(), &[p, self.val_ty(size), self.type_i8(), p, p]);
        self.call(
            ty,
            None,
            None,
            Value::External(callee),
            ReturnSlot::Direct,
            &[ptr, size, flags, info.im_layout, info.pin_layout],
            None,
            None,
        )
    }

    /// The native targets use rust_eh_personality for both cleanup and catch
    /// pads. We can put the catch-all in the caller and join its two exits.
    fn catch_unwind(
        &mut self,
        attempt: Value<'ll>,
        data: Value<'ll>,
        caught: Value<'ll>,
    ) -> Value<'ll> {
        let ty = self.type_func(&[self.type_ptr()], self.base.type_void());
        if !self.sess().panic_strategy().unwinds() {
            self.call(
                ty,
                None,
                None,
                attempt,
                ReturnSlot::Direct,
                &[data],
                None,
                None,
            );
            return self.const_bool(false);
        }
        self.set_personality_fn(self.eh_personality());
        let normal = self.append_sibling_block("normal");
        let handler = self.append_sibling_block("catch");
        let join = self.append_sibling_block("join");
        self.invoke(
            ty,
            None,
            None,
            attempt,
            ReturnSlot::Direct,
            &[data],
            normal,
            handler,
            None,
            None,
        );
        let mut result = self.new_phi();
        self.switch_to_block(normal);
        self.br_with_phi(join, [(&mut result, self.const_bool(false))]);
        self.switch_to_block(handler);
        let exception = self.value(op::LANDING, self.type_ptr(), &[], 3, 0);
        let ty = self.type_func(&[self.type_ptr(), self.type_ptr()], self.base.type_void());
        self.call(
            ty,
            None,
            None,
            caught,
            ReturnSlot::Direct,
            &[data, exception],
            None,
            None,
        );
        self.br_with_phi(join, [(&mut result, self.const_bool(true))]);
        self.switch_to_block(join);
        self.phi_output(result)
    }
}

impl<'tcx> IntrinsicCallBuilderMethods<'tcx> for Builder<'_, '_, 'tcx> {
    fn codegen_intrinsic_call(
        &mut self,
        instance: Instance<'tcx>,
        args: &[OperandRef<'tcx, Self::Value>],
        layout: TyAndLayout<'tcx>,
        place: Option<PlaceValue<Self::Value>>,
        span: Span,
    ) -> IntrinsicResult<'tcx, Self::Value> {
        self.span = span;
        let def = self.tcx().intrinsic(instance.def_id()).unwrap();
        let name = match def.name {
            Intrinsic::Rustc(name) => name,
            Intrinsic::Backend { llvm } => {
                return self
                    .codegen_llvm_intrinsic_call_impl(instance, llvm.as_str(), args, place)
                    .0;
            }
        };
        let signed = || args[0].layout.ty.signedness() == Signedness::Signed;
        let tag = match name {
            _ if name.as_str().starts_with("simd_") => {
                return match crate::intrinsic::generic_simd_intrinsic(
                    self,
                    name,
                    instance.args,
                    args,
                    layout,
                    span,
                ) {
                    Ok(v)
                        if matches!(layout.backend_repr, rustc_abi::BackendRepr::Memory { .. }) =>
                    {
                        if !layout.is_zst() {
                            self.store_to_place(v, place.unwrap());
                        }
                        IntrinsicResult::WroteIntoPlace
                    }
                    Ok(v) => IntrinsicResult::Operand(
                        OperandRef::from_immediate_or_packed_pair(self, v, layout).val,
                    ),
                    Err(e) => IntrinsicResult::Err(e),
                };
            }
            sym::catch_unwind => {
                let value = self.catch_unwind(
                    args[0].immediate(),
                    args[1].immediate(),
                    args[2].immediate(),
                );
                return IntrinsicResult::Operand(OperandValue::Immediate(value));
            }
            sym::volatile_load | sym::unaligned_volatile_load => {
                if layout.is_zst() {
                    return IntrinsicResult::Operand(OperandValue::ZeroSized);
                }
                let align = if name == sym::volatile_load {
                    layout.align
                } else {
                    Align::ONE
                };
                let addr = args[0].immediate();
                if let BackendRepr::Scalar(s) = layout.backend_repr {
                    let val = self.volatile_load(self.backend_type(layout), addr, align);
                    return IntrinsicResult::Operand(OperandValue::Immediate(
                        self.to_immediate_scalar(val, s),
                    ));
                }
                let tmp = place.map_or_else(
                    || PlaceRef::alloca(self, layout),
                    |val| PlaceRef { val, layout },
                );
                let bits = self.volatile_load(self.base.type_ix(layout.size.bits()), addr, align);
                self.store(bits, tmp.val.llval, tmp.val.align);
                return if place.is_some() {
                    IntrinsicResult::WroteIntoPlace
                } else {
                    IntrinsicResult::Operand(self.load_operand(tmp).val)
                };
            }
            sym::select_unpredictable => {
                let cond = args[0].immediate();
                let value = match (args[1].val, args[2].val) {
                    (OperandValue::ZeroSized, OperandValue::ZeroSized) => OperandValue::ZeroSized,
                    (OperandValue::Immediate(a), OperandValue::Immediate(b)) => {
                        OperandValue::Immediate(self.select(cond, a, b))
                    }
                    (OperandValue::Pair(a, b), OperandValue::Pair(c, d)) => {
                        OperandValue::Pair(self.select(cond, a, c), self.select(cond, b, d))
                    }
                    (OperandValue::Ref(a), OperandValue::Ref(b)) => {
                        let addr = self.select(cond, a.llval, b.llval);
                        OperandValue::Ref(PlaceValue::new_sized(addr, a.align.min(b.align))).store(
                            self,
                            PlaceRef {
                                val: place.unwrap(),
                                layout,
                            },
                        );
                        return IntrinsicResult::WroteIntoPlace;
                    }
                    _ => unreachable!("inputs to select have different representations"),
                };
                return IntrinsicResult::Operand(value);
            }
            sym::is_val_statically_known => {
                let v = match args[0].val {
                    OperandValue::Immediate(v) => {
                        self.value(op::IS_CONSTANT, self.base.type_i1(), &[v], 0, 0)
                    }
                    _ => self.const_bool(false),
                };
                return IntrinsicResult::Operand(OperandValue::Immediate(v));
            }
            sym::prefetch_read_data
            | sym::prefetch_read_instruction
            | sym::prefetch_write_data
            | sym::prefetch_write_instruction => {
                let rw = matches!(
                    name,
                    sym::prefetch_write_data | sym::prefetch_write_instruction
                );
                let data = matches!(name, sym::prefetch_read_data | sym::prefetch_write_data);
                let locality = instance.args.const_at(1).to_leaf().to_i32();
                self.effect(
                    op::PREFETCH,
                    &[
                        args[0].immediate(),
                        self.const_i32(rw.into()),
                        self.const_i32(locality),
                        self.const_i32(data.into()),
                    ],
                    0,
                    0,
                );
                return IntrinsicResult::Operand(OperandValue::ZeroSized);
            }
            sym::breakpoint | sym::resumable_breakpoint => {
                self.effect(op::DEBUGTRAP, &[], 0, 0);
                return IntrinsicResult::Operand(OperandValue::ZeroSized);
            }
            sym::return_address => {
                let v = self.value(
                    op::RETURN_ADDRESS,
                    self.type_ptr(),
                    &[self.const_i32(0)],
                    0,
                    0,
                );
                return IntrinsicResult::Operand(OperandValue::Immediate(v));
            }
            sym::raw_eq | sym::compare_bytes => {
                use rustc_middle::ty::layout::LayoutOf;
                let size = if name == sym::raw_eq {
                    let size = self.layout_of(instance.args.type_at(0)).size.bytes();
                    if size == 0 {
                        return IntrinsicResult::Operand(OperandValue::Immediate(
                            self.const_bool(true),
                        ));
                    }
                    self.const_usize(size)
                } else {
                    args[2].immediate()
                };
                let (ty, f) = self.base.get_intrinsic("memcmp".into(), &[]);
                let cmp = self.call(
                    ty,
                    None,
                    None,
                    Value::External(f),
                    ReturnSlot::Direct,
                    &[args[0].immediate(), args[1].immediate(), size],
                    None,
                    None,
                );
                let value = if name == sym::raw_eq {
                    self.icmp(IntPredicate::IntEQ, cmp, self.const_i32(0))
                } else {
                    cmp
                };
                return IntrinsicResult::Operand(OperandValue::Immediate(value));
            }
            sym::black_box => {
                let result = PlaceRef {
                    val: place.unwrap(),
                    layout,
                };
                args[0].val.store(self, result);
                // Observe the address and order memory, like rustc's empty
                // asm. A ZST needs only the memory clobber.
                let address = (!layout.is_zst()).then_some(result.val.llval);
                self.effect(op::BLACK_BOX, address.as_slice(), 0, 0);
                return IntrinsicResult::WroteIntoPlace;
            }
            sym::carrying_mul_add => {
                // The high word has the signedness of the inputs. Arithmetic
                // in twice the input width covers the full product and both
                // addends, including the u128 and i128 implementations.
                let bits = args[0].layout.size.bits();
                let signedness = args[0].layout.ty.signedness();
                let wide = self.base.type_ix(2 * bits);
                let narrow = self.base.type_ix(bits);
                let [a, b, c, d] = args
                    .as_array()
                    .unwrap()
                    .map(|arg| self.intcast(arg.immediate(), wide, signedness));
                let product = self.mul(a, b);
                let sum = self.add(product, c);
                let sum = self.add(sum, d);
                let low = self.trunc(sum, narrow);
                let high = self.lshr(sum, self.const_uint(wide, bits));
                let high = self.trunc(high, narrow);
                if matches!(layout.backend_repr, BackendRepr::ScalarPair { .. }) {
                    return IntrinsicResult::Operand(OperandValue::Pair(low, high));
                }
                let pair = self.const_poison(self.backend_type(layout));
                let pair = self.insert_value(pair, low, 0);
                let pair = self.insert_value(pair, high, 1);
                self.store_to_place(pair, place.unwrap());
                return IntrinsicResult::WroteIntoPlace;
            }
            sym::scalbn => op::LDEXP,
            sym::ctlz | sym::ctlz_nonzero => op::CTLZ,
            sym::cttz | sym::cttz_nonzero => op::CTTZ,
            sym::carryless_mul => op::CLMUL,
            sym::bswap if args[0].layout.size.bytes() == 1 => {
                return IntrinsicResult::Operand(args[0].val);
            }
            sym::exp => op::EXP,
            sym::exp2 => op::EXP2,
            sym::sin => op::SIN,
            sym::cos => op::COS,
            sym::log => op::LOG,
            sym::log2 => op::LOG2,
            sym::log10 => op::LOG10,
            sym::powf => op::POW,
            sym::powi => op::POWI,
            sym::maximum_number_nsz => op::MAXIMUMNUM,
            sym::minimum_number_nsz => op::MINIMUMNUM,
            sym::ctpop => op::CTPOP,
            sym::bswap => op::BSWAP,
            sym::bitreverse => op::BITREVERSE,
            sym::integer_min => {
                if signed() {
                    op::SMIN
                } else {
                    op::UMIN
                }
            }
            sym::integer_max => {
                if signed() {
                    op::SMAX
                } else {
                    op::UMAX
                }
            }
            sym::saturating_sub => {
                if signed() {
                    op::SSUB_SAT
                } else {
                    op::USUB_SAT
                }
            }
            sym::saturating_add => {
                if signed() {
                    op::SADD_SAT
                } else {
                    op::UADD_SAT
                }
            }
            sym::unchecked_funnel_shl => op::FSHL,
            sym::unchecked_funnel_shr => op::FSHR,
            sym::copysign => op::COPYSIGN,
            sym::fabs => op::FABS,
            sym::sqrt => op::SQRT,
            sym::fma => op::FMA,
            sym::fmuladd => op::FMULADD,
            sym::floor => op::FLOOR,
            sym::ceil => op::CEIL,
            sym::trunc => op::FTRUNC,
            sym::round => op::ROUND,
            sym::round_ties_even => op::ROUNDEVEN,
            sym::minimum => op::MINIMUM,
            sym::maximum => op::MAXIMUM,
            _ if !def.must_be_overridden => {
                return IntrinsicResult::Fallback(Instance::new_raw(
                    instance.def_id(),
                    instance.args,
                ));
            }
            _ => self.unsupported(format!("intrinsic {name}")),
        };
        let result = self.immediate_backend_type(layout);
        let first = args[0].immediate();
        let value = match tag {
            op::CTLZ | op::CTTZ | op::CTPOP => {
                let raw = if tag == op::CTPOP {
                    self.value(tag, self.val_ty(first), &[first], 0, 0)
                } else {
                    let nz = self.const_bool(matches!(name, sym::ctlz_nonzero | sym::cttz_nonzero));
                    self.value(tag, self.val_ty(first), &[first, nz], 0, 0)
                };
                self.intcast(raw, result, Signedness::Unsigned)
            }
            _ => {
                let mut values = [first; 4];
                for (v, arg) in values[..args.len()].iter_mut().zip(args) {
                    *v = arg.immediate();
                }
                self.value(tag, result, &values[..args.len()], 0, 0)
            }
        };
        IntrinsicResult::Operand(OperandValue::Immediate(value))
    }
    fn codegen_llvm_intrinsic_call(
        &mut self,
        i: Instance<'tcx>,
        args: &[OperandRef<'tcx, Self::Value>],
        place: Option<PlaceValue<Self::Value>>,
        _cleanup: bool,
    ) -> Self::Value {
        let (result, layout) =
            self.codegen_llvm_intrinsic_call_impl(i, self.tcx().symbol_name(i).name, args, place);
        match result {
            IntrinsicResult::Operand(val) => OperandRef {
                val,
                layout,
                move_annotation: None,
            }
            .immediate_or_packed_pair(self),
            IntrinsicResult::WroteIntoPlace => {
                assert!(layout.is_zst() || place.is_some());
                self.const_u8(0)
            }
            _ => unreachable!("unexpected result from a named target intrinsic"),
        }
    }
    fn abort_immediate(&mut self) {
        self.effect(op::TRAP, &[], 0, 0)
    }
    fn assume(&mut self, v: Self::Value) {
        self.effect(op::ASSUME, &[v], 0, 0)
    }
    fn expect(&mut self, v: Self::Value, expected: bool) -> Self::Value {
        self.value(
            op::EXPECT,
            self.val_ty(v),
            &[v, self.const_bool(expected)],
            0,
            0,
        )
    }
    fn ctpop(&mut self, v: Self::Value) -> Self::Value {
        let x = self.value(op::CTPOP, self.val_ty(v), &[v], 0, 0);
        self.intcast(x, self.type_i32(), Signedness::Unsigned)
    }
    fn type_checked_load(&mut self, vt: Self::Value, offset: u64, _typeid: &[u8]) -> Self::Value {
        // Only the non-CFI form is selectable. It reads the method slot.
        let p = self.ptradd(vt, self.const_usize(offset));
        self.load(self.type_ptr(), p, rustc_abi::Align::ONE)
    }
    fn va_start(&mut self, v: Self::Value) {
        self.effect(op::VA_START, &[v], 0, 0)
    }
    fn retag_mem(&mut self, place: Self::Value, info: &RetagInfo<Self::Value>) {
        self.retag("__rust_retag_mem", place, info);
    }
    fn retag_reg(&mut self, ptr: Self::Value, info: &RetagInfo<Self::Value>) -> Self::Value {
        self.retag("__rust_retag_reg", ptr, info)
    }
}
impl<'tcx> CoverageInfoBuilderMethods<'tcx> for Builder<'_, '_, 'tcx> {
    fn add_coverage(
        &mut self,
        _i: Instance<'tcx>,
        _kind: &rustc_middle::mir::coverage::CoverageKind,
    ) {
        self.unsupported("LLVM coverage instrumentation")
    }
}

impl<'a, 'll, 'tcx> TargetIntrinsics<'a, 'll, 'tcx> for Builder<'a, 'll, 'tcx> {
    fn emit_target_intrinsic(
        &mut self,
        ty: llvm::FunctionSignature<'ll>,
        f: llvm::Value<'ll>,
        args: &[Self::Value],
    ) -> Self::Value {
        // Most intrinsics fit in the instruction. Keep the trailing
        // operands of table lookups and interleaved stores in the side table.
        let mut unit = self.unit.borrow_mut();
        let callee = unit.operand(Value::External(f));
        let (head, tail) = args.split_at(args.len().min(4));
        let extra = if tail.is_empty() {
            0
        } else {
            let start = index(unit.extra.len());
            for &x in tail {
                let operand = unit.operand(x);
                unit.extra.push(operand);
            }
            (i64::from(index(tail.len())) << 32) | i64::from(start)
        };
        drop(unit);
        self.value(
            op::INTRINSIC,
            unsafe { llvm::LLVMGetReturnType(ty) },
            head,
            callee.into(),
            extra,
        )
    }
}
