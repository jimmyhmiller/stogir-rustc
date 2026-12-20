//! Keep the nightly's existing type layout, global initializers and ABI
//! declarations. Values returned by those APIs are external to a function.
use super::*;
use rustc_abi::{AddressSpace, Float, HasDataLayout, Reg, TargetDataLayout};
use rustc_ast::{InlineAsmOptions, InlineAsmTemplatePiece};
use rustc_attr_ir::Linkage;
use rustc_hir::def_id::DefId;
use rustc_middle::mir::interpret::{ConstAllocation, Scalar};
use rustc_middle::mono::Visibility;
use rustc_middle::ty::layout::{
    FnAbiError, FnAbiOfHelpers, FnAbiRequest, HasTyCtxt, HasTypingEnv, LayoutError,
    LayoutOfHelpers, TyAndLayout,
};
use rustc_middle::ty::{Instance, Intrinsic, TyCtxt, TypingEnv};
use rustc_session::PointerAuthSchema;
use rustc_target::callconv::{CastTarget, FnAbi};
use rustc_target::spec::{HasTargetSpec, Target};

macro_rules! backend {
    ($t:ty) => {
        impl<'ll, 'tcx> BackendTypes for $t {
            type Function = llvm::Value<'ll>;
            type BasicBlock = u32;
            type Funclet = std::convert::Infallible;
            type PhiBuilder = Vec<(u32, Value<'ll>)>;
            type Value = Value<'ll>;
            type Type = Type<'ll>;
            type FunctionSignature = llvm::FunctionSignature<'ll>;
            type DIScope = &'ll llvm::debuginfo::DIScope;
            type DILocation = &'ll llvm::debuginfo::DILocation;
            type DIVariable = &'ll llvm::debuginfo::DIVariable;
        }
        impl<'ll, 'tcx> HasDataLayout for $t {
            fn data_layout(&self) -> &TargetDataLayout {
                self.base.data_layout()
            }
        }
        impl<'ll, 'tcx> HasTyCtxt<'tcx> for $t {
            fn tcx(&self) -> TyCtxt<'tcx> {
                self.base.tcx
            }
        }
        impl<'ll, 'tcx> HasTypingEnv<'tcx> for $t {
            fn typing_env(&self) -> TypingEnv<'tcx> {
                self.base.typing_env()
            }
        }
        impl<'ll, 'tcx> HasTargetSpec for $t {
            fn target_spec(&self) -> &Target {
                self.base.target_spec()
            }
        }
        impl<'ll, 'tcx> LayoutOfHelpers<'tcx> for $t {
            fn handle_layout_err(&self, err: LayoutError<'tcx>, span: Span, ty: Ty<'tcx>) -> ! {
                self.base.handle_layout_err(err, span, ty)
            }
        }
        impl<'ll, 'tcx> FnAbiOfHelpers<'tcx> for $t {
            fn handle_fn_abi_err(
                &self,
                err: FnAbiError<'tcx>,
                span: Span,
                request: FnAbiRequest<'tcx>,
            ) -> ! {
                self.base.handle_fn_abi_err(err, span, request)
            }
        }
    };
}
backend!(Context<'ll, 'tcx>);
backend!(Builder<'_, 'll, 'tcx>);

macro_rules! forward {
    ($($name:ident($($arg:ident:$ty:ty),*) -> $result:ty;)*) => {
        $(fn $name(&self,$($arg:$ty),*) -> $result { self.base.$name($($arg),*) })*
    }
}

impl<'ll> BaseTypeCodegenMethods for Context<'ll, '_> {
    forward! {
        type_i8() -> Self::Type;
        type_i16() -> Self::Type;
        type_i32() -> Self::Type;
        type_i64() -> Self::Type;
        type_i128() -> Self::Type;
        type_isize() -> Self::Type;
        type_f16() -> Self::Type;
        type_f16b() -> Self::Type;
        type_f32() -> Self::Type;
        type_f64() -> Self::Type;
        type_f128() -> Self::Type;
        type_ppcf128() -> Self::Type;
        type_x87_f80() -> Self::Type;
        type_func(args:&[Self::Type],ret:Self::Type) -> Self::FunctionSignature;
        type_ptr() -> Self::Type;
        type_ptr_ext(space:AddressSpace) -> Self::Type;
        vector_element_type_and_length(t:Self::Type) -> Option<(Self::Type,u64)>;
        float_type(t:Self::Type) -> Option<Float>;
        int_width(t:Self::Type) -> Option<u64>;
    }
    fn val_ty(&self, v: Self::Value) -> Self::Type {
        match v {
            Value::Local(ty, _) => ty,
            Value::External(v) => self.base.val_ty(v),
        }
    }
}

impl<'ll, 'tcx> LayoutTypeCodegenMethods<'tcx> for Context<'ll, 'tcx> {
    forward! {
        backend_type(l:TyAndLayout<'tcx>) -> Self::Type;
        cast_backend_type(t:&CastTarget) -> Self::Type;
        fn_decl_backend_type(abi:&FnAbi<'tcx,Ty<'tcx>>) -> Self::FunctionSignature;
        fn_ptr_backend_type(abi:&FnAbi<'tcx,Ty<'tcx>>) -> Self::Type;
        reg_backend_type(reg:&Reg) -> Self::Type;
        immediate_backend_type(l:TyAndLayout<'tcx>) -> Self::Type;
        scalar_pair_element_backend_type(l:TyAndLayout<'tcx>,idx:usize,imm:bool) -> Self::Type;
    }
}

// CFI and KCFI require the LLVM instrumentation pipeline, selected before lowering.
impl<'tcx> TypeMembershipCodegenMethods<'tcx> for Context<'_, 'tcx> {}

macro_rules! literal {
    ($($name:ident($($arg:ident:$ty:ty),*);)*) => {
        $(fn $name(&self,$($arg:$ty),*) -> Self::Value {
            Value::External(self.base.$name($($arg),*))
        })*
    }
}

impl<'ll> ConstCodegenMethods for Context<'ll, '_> {
    literal! {
        const_null(t:Self::Type);
        const_undef(t:Self::Type);
        const_poison(t:Self::Type);
        const_bool(v:bool);
        const_i8(v:i8);
        const_i16(v:i16);
        const_i32(v:i32);
        const_i64(v:i64);
        const_int(t:Self::Type,v:i64);
        const_u8(v:u8);
        const_u32(v:u32);
        const_u64(v:u64);
        const_u128(v:u128);
        const_usize(v:u64);
        const_uint(t:Self::Type,v:u64);
        const_uint_big(t:Self::Type,v:u128);
        const_real(t:Self::Type,v:f64);
        scalar_to_backend_with_pac(v:Scalar,l:rustc_abi::Scalar,t:Self::Type,schema:Option<&PointerAuthSchema>);
    }
    fn const_str(&self, s: &str) -> (Self::Value, Self::Value) {
        let (p, n) = self.base.const_str(s);
        (Value::External(p), Value::External(n))
    }
    fn const_vector(&self, v: &[Self::Value]) -> Self::Value {
        let v: Vec<_> = v.iter().map(|x| x.external()).collect();
        Value::External(self.base.const_vector(&v))
    }
    fn const_to_opt_uint(&self, v: Self::Value) -> Option<u64> {
        match v {
            Value::Local(..) => None,
            Value::External(v) => self.base.const_to_opt_uint(v),
        }
    }
    fn const_to_opt_u128(&self, v: Self::Value, signed: bool) -> Option<u128> {
        match v {
            Value::Local(..) => None,
            Value::External(v) => self.base.const_to_opt_u128(v, signed),
        }
    }
    fn const_ptr_byte_offset_inbounds(&self, v: Self::Value, n: rustc_abi::Size) -> Self::Value {
        Value::External(self.base.const_ptr_byte_offset_inbounds(v.external(), n))
    }
}

impl<'ll, 'tcx> MiscCodegenMethods<'tcx> for Context<'ll, 'tcx> {
    fn vtables(&self) -> &RefCell<VTables<'ll, 'tcx>> {
        &self.vtables
    }
    forward! {
        get_fn(instance:Instance<'tcx>) -> Self::Function;
        eh_personality() -> Self::Function;
        sess() -> &Session;
        set_frame_pointer_type(f:Self::Function) -> ();
        apply_target_cpu_attr(f:Self::Function) -> ();
        apply_default_optimisation_attrs(f:Self::Function) -> ();
        declare_c_main(t:Self::FunctionSignature) -> Option<Self::Function>;
        intrinsic_call_expects_place_always(name:Intrinsic) -> bool;
    }
    literal! { get_fn_addr(instance:Instance<'tcx>,schema:Option<&PointerAuthSchema>); }
    fn apply_vcall_visibility_metadata(&self, h: &[ty::ExistentialTraitRef<'tcx>], v: Self::Value) {
        self.base.apply_vcall_visibility_metadata(h, v.external())
    }
}

impl<'tcx> PreDefineCodegenMethods<'tcx> for Context<'_, 'tcx> {
    fn predefine_static(&mut self, id: DefId, l: Linkage, v: Visibility, name: &str) {
        self.base.predefine_static(id, l, v, name)
    }
    fn predefine_fn(&mut self, i: Instance<'tcx>, l: Linkage, v: Visibility, name: &str) {
        self.base.predefine_fn(i, l, v, name)
    }
}
impl StaticCodegenMethods for Context<'_, '_> {
    literal! { static_addr_of(alloc:ConstAllocation<'_>,kind:Option<&str>); }
    fn codegen_static(&mut self, id: DefId) {
        self.base.codegen_static(id)
    }
}
impl<'tcx> DebugInfoCodegenMethods<'tcx> for Context<'_, 'tcx> {
    fn create_vtable_debuginfo(
        &self,
        t: Ty<'tcx>,
        r: Option<ty::ExistentialTraitRef<'tcx>>,
        v: Self::Value,
    ) {
        self.base.create_vtable_debuginfo(t, r, v.external())
    }
}
impl<'tcx> AsmCodegenMethods<'tcx> for Context<'_, 'tcx> {
    fn codegen_global_asm(
        &mut self,
        t: &[InlineAsmTemplatePiece],
        args: &[GlobalAsmOperandRef<'tcx>],
        opts: InlineAsmOptions,
        spans: &[Span],
        features: &[String],
    ) {
        self.base.codegen_global_asm(t, args, opts, spans, features);
    }
    forward! { mangled_name(instance:Instance<'tcx>)->String; }
}
