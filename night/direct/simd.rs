//! Reuse the nightly's generic SIMD checks and lowering for both builders.
//! Only these operations are missing from rustc_codegen_ssa's BuilderMethods.
use super::*;
use crate::builder::Builder as LlvmBuilder;
use rustc_abi::Signedness;
use std::borrow::Cow;

macro_rules! reduction {
    ($method:ident, $kind:ident) => {
        fn $method(&mut self, v: Self::Value) -> Self::Value {
            self.reduce(op::$kind, v)
        }
    };
}
macro_rules! forward {
    ($($method:ident($($x:ident:$t:ty),+);)+) => {$(
        fn $method(&mut self,$($x:$t),+)->Self::Value {
            LlvmBuilder::$method(self,$($x),+)
        }
    )+};
}

pub(crate) trait SimdBuilder<'a, 'll, 'tcx>:
    BuilderMethods<'a, 'tcx, Type = Type<'ll>>
{
    fn simd_cx(&self) -> &CodegenCx<'ll, 'tcx>;
    fn call_intrinsic(
        &mut self,
        name: impl Into<Cow<'static, str>>,
        params: &[Type<'ll>],
        args: &[Self::Value],
    ) -> Self::Value;
    fn simd_alignment(&mut self, call: Self::Value, arg: u32, align: u64);
    fn const_get_elt(&self, v: Self::Value, i: u64) -> Self::Value;
    fn insert_element(&mut self, v: Self::Value, x: Self::Value, i: Self::Value) -> Self::Value;
    fn shuffle_vector(&mut self, a: Self::Value, b: Self::Value, mask: Self::Value) -> Self::Value;
    fn minimum_number_nsz(&mut self, x: Self::Value, y: Self::Value) -> Self::Value;
    fn maximum_number_nsz(&mut self, x: Self::Value, y: Self::Value) -> Self::Value;
    fn vector_reduce_add(&mut self, v: Self::Value) -> Self::Value;
    fn vector_reduce_mul(&mut self, v: Self::Value) -> Self::Value;
    fn vector_reduce_and(&mut self, v: Self::Value) -> Self::Value;
    fn vector_reduce_or(&mut self, v: Self::Value) -> Self::Value;
    fn vector_reduce_xor(&mut self, v: Self::Value) -> Self::Value;
    fn vector_reduce_min(&mut self, v: Self::Value, sign: Signedness) -> Self::Value;
    fn vector_reduce_max(&mut self, v: Self::Value, sign: Signedness) -> Self::Value;
    fn vector_reduce_fadd(&mut self, acc: Self::Value, v: Self::Value) -> Self::Value;
    fn vector_reduce_fmul(&mut self, acc: Self::Value, v: Self::Value) -> Self::Value;
    fn vector_reduce_fadd_reassoc(&mut self, acc: Self::Value, v: Self::Value) -> Self::Value;
    fn vector_reduce_fmul_reassoc(&mut self, acc: Self::Value, v: Self::Value) -> Self::Value;
}

impl<'a, 'll, 'tcx> SimdBuilder<'a, 'll, 'tcx> for LlvmBuilder<'a, 'll, 'tcx> {
    fn simd_cx(&self) -> &CodegenCx<'ll, 'tcx> {
        self.cx
    }
    fn call_intrinsic(
        &mut self,
        name: impl Into<Cow<'static, str>>,
        params: &[Type<'ll>],
        args: &[Self::Value],
    ) -> Self::Value {
        LlvmBuilder::call_intrinsic(self, name, params, args)
    }
    fn simd_alignment(&mut self, call: Self::Value, arg: u32, align: u64) {
        crate::attributes::apply_to_callsite(
            call,
            llvm::AttributePlace::Argument(arg),
            &[llvm::CreateAlignmentAttr(self.llcx, align)],
        );
    }
    fn const_get_elt(&self, v: Self::Value, i: u64) -> Self::Value {
        self.cx.const_get_elt(v, i)
    }
    forward! {
        insert_element(v:Self::Value,x:Self::Value,i:Self::Value);
        shuffle_vector(a:Self::Value,b:Self::Value,mask:Self::Value);
        minimum_number_nsz(x:Self::Value,y:Self::Value);
        maximum_number_nsz(x:Self::Value,y:Self::Value);
        vector_reduce_add(v:Self::Value);
        vector_reduce_mul(v:Self::Value);
        vector_reduce_and(v:Self::Value);
        vector_reduce_or(v:Self::Value);
        vector_reduce_xor(v:Self::Value);
        vector_reduce_min(v:Self::Value,sign:Signedness);
        vector_reduce_max(v:Self::Value,sign:Signedness);
        vector_reduce_fadd(acc:Self::Value,v:Self::Value);
        vector_reduce_fmul(acc:Self::Value,v:Self::Value);
        vector_reduce_fadd_reassoc(acc:Self::Value,v:Self::Value);
        vector_reduce_fmul_reassoc(acc:Self::Value,v:Self::Value);
    }
}

impl<'a, 'll, 'tcx> SimdBuilder<'a, 'll, 'tcx> for Builder<'a, 'll, 'tcx> {
    fn simd_cx(&self) -> &CodegenCx<'ll, 'tcx> {
        &self.base
    }
    fn call_intrinsic(
        &mut self,
        name: impl Into<Cow<'static, str>>,
        params: &[Type<'ll>],
        args: &[Self::Value],
    ) -> Self::Value {
        use crate::intrinsic::TargetIntrinsics;
        let (signature, f) = self.base.get_intrinsic(name.into(), params);
        self.emit_target_intrinsic(signature, f, args)
    }
    // Stogir lowers masked memory operations with byte alignment. The
    // stronger alignment promised by the caller isn't required for them.
    fn simd_alignment(&mut self, _call: Self::Value, _arg: u32, align: u64) {
        debug_assert!(align.is_power_of_two())
    }
    fn const_get_elt(&self, v: Self::Value, i: u64) -> Self::Value {
        Value::External(self.base.const_get_elt(v.external(), i))
    }
    fn insert_element(&mut self, v: Self::Value, x: Self::Value, i: Self::Value) -> Self::Value {
        self.value(op::INSERTELEMENT, self.val_ty(v), &[v, x, i], 0, 0)
    }
    fn shuffle_vector(&mut self, a: Self::Value, b: Self::Value, mask: Self::Value) -> Self::Value {
        let lanes = self.vector_length(self.val_ty(mask)).unwrap();
        let t = self
            .base
            .type_vector(self.vector_element_type(self.val_ty(a)).unwrap(), lanes);
        let mut unit = self.unit.borrow_mut();
        let start = index(unit.extra.len());
        for k in 0..lanes {
            let index = self
                .const_to_opt_uint(self.const_get_elt(mask, k))
                .unwrap_or_else(|| self.unsupported("non-constant shuffle mask"));
            unit.extra.push(index as u32);
        }
        drop(unit);
        self.value(op::SHUFFLEVECTOR, t, &[a, b], start.into(), 0)
    }
    fn minimum_number_nsz(&mut self, x: Self::Value, y: Self::Value) -> Self::Value {
        self.value(op::MINIMUMNUM, self.val_ty(x), &[x, y], 0, 0)
    }
    fn maximum_number_nsz(&mut self, x: Self::Value, y: Self::Value) -> Self::Value {
        self.value(op::MAXIMUMNUM, self.val_ty(x), &[x, y], 0, 0)
    }
    reduction!(vector_reduce_add, REDUCE_ADD);
    reduction!(vector_reduce_mul, REDUCE_MUL);
    reduction!(vector_reduce_and, REDUCE_AND);
    reduction!(vector_reduce_or, REDUCE_OR);
    reduction!(vector_reduce_xor, REDUCE_XOR);
    fn vector_reduce_min(&mut self, v: Self::Value, sign: Signedness) -> Self::Value {
        self.reduce(
            if sign.is_signed() {
                op::REDUCE_SMIN
            } else {
                op::REDUCE_UMIN
            },
            v,
        )
    }
    fn vector_reduce_max(&mut self, v: Self::Value, sign: Signedness) -> Self::Value {
        self.reduce(
            if sign.is_signed() {
                op::REDUCE_SMAX
            } else {
                op::REDUCE_UMAX
            },
            v,
        )
    }
    fn vector_reduce_fadd(&mut self, acc: Self::Value, v: Self::Value) -> Self::Value {
        self.value(op::REDUCE_FADD, self.val_ty(acc), &[acc, v], 0, 0)
    }
    fn vector_reduce_fmul(&mut self, acc: Self::Value, v: Self::Value) -> Self::Value {
        self.value(op::REDUCE_FMUL, self.val_ty(acc), &[acc, v], 0, 0)
    }
    // Ordered evaluation is a legal choice when reassociation is permitted.
    fn vector_reduce_fadd_reassoc(&mut self, acc: Self::Value, v: Self::Value) -> Self::Value {
        self.vector_reduce_fadd(acc, v)
    }
    fn vector_reduce_fmul_reassoc(&mut self, acc: Self::Value, v: Self::Value) -> Self::Value {
        self.vector_reduce_fmul(acc, v)
    }
}

impl<'ll> Builder<'_, 'll, '_> {
    fn reduce(&self, op: u32, v: Value<'ll>) -> Value<'ll> {
        let lane = self.vector_element_type(self.val_ty(v)).unwrap();
        self.value(op, lane, &[v], 0, 0)
    }
}
