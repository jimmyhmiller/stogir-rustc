//! rustc_codegen_ssa's builder for Stogir. rustc still owns the module's
//! declarations, types and constants. Blocks and instructions have only
//! Stogir IDs. None of them is an LLVM Value.
use crate::context::CodegenCx;
use crate::llvm::{self, Type};
use rustc_codegen_ssa::traits::*;
use rustc_data_structures::fx::FxHashMap;
use rustc_middle::ty::{self, Ty};
use rustc_session::Session;
use rustc_session::config::{FunctionReturn, InstrumentMcount, Lto};
use rustc_session::output::OutputType;
use rustc_span::Span;
use rustc_target::spec::StackProtector;
use std::cell::{Cell, RefCell};
use std::ffi::c_void;
use std::ops::Deref;

pub(crate) mod assembly;
mod builder;
mod context;
mod debug;
mod intrinsic;
#[allow(dead_code)]
mod op;
pub(crate) mod simd;

pub(crate) fn enabled(sess: &Session, bitcode: bool) -> bool {
    let opts = &sess.opts;
    // Decide before MIR codegen. A direct module has no instruction IR
    // that can subsequently be serialized or passed to an LLVM pass.
    let strict = match std::env::var("SG_BUILDER").as_deref() {
        Ok("direct") => true,
        Ok("llvm") => return false,
        Err(std::env::VarError::NotPresent) => false,
        _ => sess.dcx().fatal("SG_BUILDER must be direct or llvm"),
    };
    let unstable = &opts.unstable_opts;
    let entry = &unstable.patchable_function_entry;
    let requires_ir = bitcode
        || sess.verify_llvm_ir()
        || opts.unstable_opts.lint_llvm_ir
        || opts.cg.linker_plugin_lto.enabled()
        || !matches!(sess.lto(), Lto::No)
        || opts.output_types.contains_key(&OutputType::LlvmAssembly)
        || opts.output_types.contains_key(&OutputType::Bitcode)
        || opts.cg.save_temps
        || !opts.cg.passes.is_empty()
        || !sess.sanitizers().is_empty()
        || sess.instrument_coverage()
        || sess.stack_protector() != StackProtector::None
        || sess.branch_protection().is_some()
        || unstable.instrument_mcount != InstrumentMcount::Disabled
        || unstable.instrument_xray.is_some()
        || !matches!(unstable.function_return, FunctionReturn::Keep)
        || entry.entry() != 0
        || entry.prefix() != 0
        || entry.section().is_some()
        || !crate::pipeline::native();
    if strict && requires_ir {
        sess.dcx()
            .fatal("SG_BUILDER=direct cannot serve a request requiring LLVM IR");
    }
    !requires_ir
}

type Raw = *const c_void;
const NONE: u32 = u32::MAX;
const EXTERNAL: u32 = 1 << 31;

/// Matches the read-only tables in importer/builder-wire.coil. Each module owns its
/// tables and its LLVM context together. The addresses are only read by Coil
/// during emission, before the context is disposed.
#[repr(C)]
struct Function {
    symbol: Raw,
    first: u32,
    blocks: u32,
    personality: Raw,
}

#[repr(C)]
struct Instruction {
    ty: Raw,
    op: u32,
    block: u32,
    args: [u32; 4],
    imm: i64,
    imm2: i64,
    location: Raw,
}

#[derive(Default)]
pub(crate) struct Unit {
    functions: Vec<Function>,
    instructions: Vec<Instruction>,
    extra: Vec<u32>,
    external: Vec<Raw>,
}

#[repr(C)]
pub(crate) struct View {
    functions: *const Function,
    count: usize,
    instructions: *const Instruction,
    len: usize,
    extra: *const u32,
    extra_len: usize,
    external: *const Raw,
    external_len: usize,
    diagnostics: *mut c_void,
    report: unsafe extern "C" fn(*mut c_void, &llvm::DiagnosticInfo, i64, usize, usize) -> bool,
    pub(crate) diagnosed: bool,
}

impl Unit {
    pub(crate) fn function_count(&self) -> u64 {
        self.functions.len() as u64
    }

    pub(crate) fn view(&self, diagnostics: &mut assembly::Diagnostics<'_>) -> View {
        View {
            functions: self.functions.as_ptr(),
            count: self.functions.len(),
            instructions: self.instructions.as_ptr(),
            len: self.instructions.len(),
            extra: self.extra.as_ptr(),
            extra_len: self.extra.len(),
            external: self.external.as_ptr(),
            external_len: self.external.len(),
            diagnostics: std::ptr::from_mut(diagnostics).cast(),
            report: assembly::report,
            diagnosed: false,
        }
    }

    /// Allocator forwarding functions are emitted outside the MIR path, where
    /// rustc only has a SimpleCx and every argument is a pointer or a usize.
    pub(crate) fn allocator_wrapper<'ll>(
        &mut self,
        symbol: llvm::Value<'ll>,
        callee: Option<llvm::Value<'ll>>,
        count: usize,
        result: Option<Type<'ll>>,
        never: bool,
    ) {
        let block = self.block(symbol.stogir_raw());
        let none = std::ptr::null();
        let mut returned = None;
        if let Some(callee) = callee {
            let start = index(self.extra.len());
            self.extra.extend([index(count), 0, 0]);
            for n in 0..index(count) {
                let arg = self.operand(Value::External(llvm::get_param(symbol, n)));
                self.extra.extend([arg, 0, 0, 0]);
            }
            let id = self.push(
                block,
                none,
                op::CALL,
                result.map_or(none, |ty| ty.stogir_raw()),
                &[Value::External(callee)],
                start.into(),
                0,
            );
            returned = result.map(|ty| Value::Local(ty, id));
        }
        self.push(
            block,
            none,
            if never { op::UNREACHABLE } else { op::RET },
            none,
            returned.as_slice(),
            0,
            0,
        );
    }

    fn block(&mut self, symbol: Raw) -> u32 {
        if self.functions.last().is_none_or(|f| f.symbol != symbol) {
            self.functions.push(Function {
                symbol,
                blocks: 0,
                first: index(self.instructions.len()),
                personality: std::ptr::null(),
            });
        }
        let f = self.functions.last_mut().unwrap();
        let result = f.blocks;
        f.blocks += 1;
        result
    }

    fn operand(&mut self, value: Value<'_>) -> u32 {
        match value {
            Value::Local(_, id) => id,
            Value::External(v) => {
                let id = index(self.external.len());
                self.external.push(v.stogir_raw());
                EXTERNAL | id
            }
        }
    }

    fn push(
        &mut self,
        block: u32,
        location: Raw,
        op: u32,
        ty: Raw,
        args: &[Value<'_>],
        imm: i64,
        imm2: i64,
    ) -> u32 {
        let id = index(self.instructions.len()) - self.functions.last().unwrap().first;
        let mut inputs = [NONE; 4];
        for (slot, &value) in inputs[..args.len()].iter_mut().zip(args) {
            *slot = self.operand(value);
        }
        self.instructions.push(Instruction {
            ty,
            op,
            block,
            args: inputs,
            imm,
            imm2,
            location,
        });
        id
    }
}

fn index(n: usize) -> u32 {
    assert!(
        n < (EXTERNAL - 1) as usize,
        "Stogir unit exceeds the 31-bit index space"
    );
    n as u32
}

#[derive(Clone, Copy, PartialEq, Debug)]
pub(crate) enum Value<'ll> {
    External(llvm::Value<'ll>),
    Local(Type<'ll>, u32),
}

impl<'ll> Value<'ll> {
    fn external(self) -> llvm::Value<'ll> {
        match self {
            Self::External(v) => v,
            Self::Local(..) => unreachable!("rustc requested a constant in a module initializer"),
        }
    }
}

type VTables<'ll, 'tcx> = FxHashMap<(Ty<'tcx>, Option<ty::ExistentialTraitRef<'tcx>>), Value<'ll>>;

pub(crate) struct Context<'ll, 'tcx> {
    base: CodegenCx<'ll, 'tcx>,
    unit: RefCell<Unit>,
    current: Cell<Option<llvm::Value<'ll>>>,
    thunks: RefCell<Vec<assembly::Thunk<'ll>>>,
    vtables: RefCell<VTables<'ll, 'tcx>>,
}

impl<'ll, 'tcx> Context<'ll, 'tcx> {
    pub(crate) fn new(base: CodegenCx<'ll, 'tcx>) -> Self {
        Self {
            base,
            thunks: RefCell::default(),
            current: Cell::new(None),
            unit: RefCell::default(),
            vtables: RefCell::default(),
        }
    }
    pub(crate) fn finish(self) -> (CodegenCx<'ll, 'tcx>, Unit) {
        let thunks = self.thunks.take();
        for thunk in thunks {
            thunk.emit(&self);
        }
        (self.base, self.unit.into_inner())
    }
}

pub(crate) struct Builder<'a, 'll, 'tcx> {
    cx: &'a Context<'ll, 'tcx>,
    block: u32,
    span: Span,
    location: Raw,
}

impl<'ll, 'tcx> Deref for Builder<'_, 'll, 'tcx> {
    type Target = Context<'ll, 'tcx>;
    fn deref(&self) -> &Self::Target {
        self.cx
    }
}

impl<'ll, 'tcx> Builder<'_, 'll, 'tcx> {
    fn value(&self, op: u32, ty: Type<'ll>, args: &[Value<'ll>], x: i64, y: i64) -> Value<'ll> {
        let id =
            self.unit
                .borrow_mut()
                .push(self.block, self.location, op, ty.stogir_raw(), args, x, y);
        Value::Local(ty, id)
    }
    fn effect(&self, op: u32, args: &[Value<'ll>], x: i64, y: i64) {
        self.unit
            .borrow_mut()
            .push(self.block, self.location, op, std::ptr::null(), args, x, y);
    }
    fn unsupported(&self, what: impl std::fmt::Display) -> ! {
        self.sess().dcx().span_fatal(
            self.span,
            format!("Stogir direct builder cannot lower {what}"),
        )
    }
}
