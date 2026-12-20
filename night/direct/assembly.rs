//! The nightly checks constraints and fixes up register types for both
//! builders. The result of that work is a template constant, not a call.
use super::*;
use crate::asm::{self, InlineAssembly};
use rustc_abi::Align;
use rustc_ast::{InlineAsmOptions, InlineAsmTemplatePiece};
use rustc_codegen_ssa::back::write::{CodegenContext, SharedEmitter};
use rustc_middle::ty::Instance;
use rustc_span::Pos;

impl<'tcx> AsmBuilderMethods<'tcx> for Builder<'_, '_, 'tcx> {
    fn codegen_inline_asm(
        &mut self,
        template: &[InlineAsmTemplatePiece],
        operands: &[InlineAsmOperandRef<'tcx, Self>],
        options: InlineAsmOptions,
        spans: &[Span],
        instance: Instance<'_>,
        dest: Option<Self::BasicBlock>,
        catch: Option<(Self::BasicBlock, Option<&Self::Funclet>)>,
    ) {
        self.lower_assembly(template, operands, options, spans, instance, dest, catch);
    }
}

impl<'a, 'll, 'tcx> InlineAssembly<'a, 'll, 'tcx> for Builder<'a, 'll, 'tcx> {
    fn asm_symbol(&self, value: llvm::Value<'ll>) -> Self::Value {
        Value::External(value)
    }
    fn emit_assembly(
        &mut self,
        template: &str,
        constraints: &str,
        inputs: &[Self::Value],
        output: Type<'ll>,
        used: &[bool],
        labels: &[u32],
        options: InlineAsmOptions,
        dialect: llvm::AsmDialect,
        spans: &[Span],
        dest: Option<u32>,
        catch: Option<(u32, Option<&Self::Funclet>)>,
    ) -> Self::Value {
        let types = inputs.iter().map(|&x| self.val_ty(x)).collect::<Vec<_>>();
        let ty = self.type_func(&types, output);
        let unwind = options.contains(InlineAsmOptions::MAY_UNWIND);
        let code = asm::assembly_template(
            ty,
            template,
            constraints,
            !options.contains(InlineAsmOptions::PURE),
            !options.contains(InlineAsmOptions::NOSTACK),
            dialect,
            unwind,
        )
        .unwrap_or_else(|| {
            self.sess()
                .dcx()
                .span_fatal(spans[0], "invalid inline assembly constraints")
        });
        // Byte positions can be read on the codegen worker. A Span cannot.
        // Save them once, including the dialect that determines how rustc
        // displays the assembly. A throwing site reuses this map in its thunk.
        let lines = {
            let mut unit = self.unit.borrow_mut();
            let at = index(unit.extra.len());
            unit.extra.extend([
                u32::from(dialect == llvm::AsmDialect::Intel),
                index(spans.len()),
            ]);
            for span in spans {
                unit.extra.extend([span.lo().to_u32(), span.hi().to_u32()]);
            }
            at
        };
        if let Some((cleanup, _)) = catch {
            assert!(labels.is_empty());
            self.assembly_invoke(code, inputs, output, used, lines, dest.unwrap(), cleanup)
        } else {
            self.assembly_op(
                code,
                self.function(),
                inputs,
                output,
                used,
                lines,
                labels,
                dest,
            )
        }
    }
}

// CIR's cleanup edges originate at calls. Put throwing assembly that
// needs such an edge in a local function and return its outputs in memory.
// Keep symbolic inputs in the assembly itself for the assembler's fixups.
pub(super) struct Thunk<'ll> {
    symbol: llvm::Value<'ll>,
    origin: llvm::Value<'ll>,
    code: llvm::Value<'ll>,
    params: Vec<Option<llvm::Value<'ll>>>,
    output: Type<'ll>,
    used: Vec<bool>,
    lines: u32,
}
impl<'ll> Builder<'_, 'll, '_> {
    fn assembly_op(
        &self,
        code: llvm::Value<'ll>,
        origin: llvm::Value<'ll>,
        inputs: &[Value<'ll>],
        output: Type<'ll>,
        used: &[bool],
        lines: u32,
        labels: &[u32],
        dest: Option<u32>,
    ) -> Value<'ll> {
        let mut unit = self.unit.borrow_mut();
        let start = index(unit.extra.len());
        unit.extra
            .extend([index(inputs.len()), index(used.len()), index(labels.len())]);
        unit.extra.extend_from_slice(labels);
        for &x in inputs {
            let id = unit.operand(x);
            unit.extra.push(id);
        }
        unit.extra.extend(used.iter().map(|&b| u32::from(b)));
        unit.extra.push(lines);
        drop(unit);
        self.value(
            op::ASSEMBLY,
            output,
            &[Value::External(code), Value::External(origin)],
            start.into(),
            dest.map_or(-1, i64::from),
        )
    }

    fn assembly_invoke(
        &mut self,
        code: llvm::Value<'ll>,
        inputs: &[Value<'ll>],
        output: Type<'ll>,
        used: &[bool],
        lines: u32,
        dest: u32,
        cleanup: u32,
    ) -> Value<'ll> {
        let mut args = Vec::new();
        let result = used.iter().any(|&b| b).then(|| {
            // The type here describes the whole register result, including
            // discarded register outputs. Coil computes the target layout.
            let id = self.unit.borrow_mut().push(
                self.block,
                self.location,
                op::RESULT_SLOT,
                output.stogir_raw(),
                &[],
                0,
                0,
            );
            let slot = Value::Local(self.type_ptr(), id);
            args.push(slot);
            slot
        });
        let params = inputs
            .iter()
            .map(|&v| match v {
                Value::External(c) if unsafe { llvm::LLVMIsAArgument(c) }.is_none() => Some(c),
                _ => {
                    args.push(v);
                    None
                }
            })
            .collect();
        let types = args.iter().map(|&x| self.val_ty(x)).collect::<Vec<_>>();
        let ty = self.type_func(&types, self.base.type_void());
        let name = self.base.generate_local_symbol_name("__stogir_asm");
        let symbol = self.base.declare_cfn(&name, llvm::UnnamedAddr::Global, ty);
        llvm::set_linkage(symbol, llvm::Linkage::InternalLinkage);
        crate::attributes::apply_to_llfn(
            symbol,
            llvm::AttributePlace::Function,
            &[llvm::AttributeKind::NoInline.create_attr(self.base.llcx)],
        );
        self.thunks.borrow_mut().push(Thunk {
            symbol,
            origin: self.function(),
            code,
            params,
            output,
            used: used.to_vec(),
            lines,
        });
        let call = self.invoke(
            ty,
            None,
            None,
            Value::External(symbol),
            ReturnSlot::Direct,
            &args,
            dest,
            cleanup,
            None,
            None,
        );
        self.switch_to_block(dest);
        match result {
            Some(ptr) => self.load(output, ptr, Align::ONE),
            None => call,
        }
    }
}

impl<'ll> Thunk<'ll> {
    pub(super) fn emit(self, cx: &Context<'ll, '_>) {
        let entry = Builder::append_block(cx, self.symbol, "entry");
        let mut bx = Builder::build(cx, entry);
        let dst = self.used.iter().any(|&b| b).then(|| bx.get_param(0));
        let mut n = usize::from(dst.is_some());
        let inputs = self
            .params
            .into_iter()
            .map(|p| match p {
                Some(c) => Value::External(c),
                None => {
                    let v = bx.get_param(n);
                    n += 1;
                    v
                }
            })
            .collect::<Vec<_>>();
        let x = bx.assembly_op(
            self.code,
            self.origin,
            &inputs,
            self.output,
            &self.used,
            self.lines,
            &[],
            None,
        );
        if let Some(ptr) = dst {
            bx.store(x, ptr, Align::ONE);
        }
        bx.ret_void();
    }
}

/// The assembler sees generated register loads and stores around the user's
/// template. Map locations in the template back to the original Rust lines.
pub(crate) struct Diagnostics<'a> {
    cgcx: &'a CodegenContext,
    emitter: &'a SharedEmitter,
    extra: &'a [u32],
}
impl Unit {
    pub(crate) fn diagnostics<'a>(
        &'a self,
        cgcx: &'a CodegenContext,
        emitter: &'a SharedEmitter,
    ) -> Diagnostics<'a> {
        Diagnostics {
            cgcx,
            emitter,
            extra: &self.extra,
        }
    }
}

/// Called synchronously by the assembler, with the borrowed LLVM diagnostic
/// still live. A negative map indicates global assembly.
pub(super) unsafe extern "C" fn report(
    ctx: *mut c_void,
    info: &llvm::DiagnosticInfo,
    map: i64,
    start: usize,
    end: usize,
) -> bool {
    let d = unsafe { &*ctx.cast::<Diagnostics<'_>>() };
    let llvm::diagnostic::InlineAsm(mut diag) =
        (unsafe { llvm::diagnostic::Diagnostic::unpack(info) })
    else {
        return false;
    };
    let mut cookie = 0;
    if map >= 0 {
        let at = map as usize;
        let Some(&[intel, count]) = d.extra.get(at..at + 2) else {
            return false;
        };
        let lead = if intel != 0 {
            "\t.intel_syntax noprefix\n\t"
        } else {
            "\t"
        };
        let mut line = 0;
        if let Some((buffer, ranges)) = diag.source.as_mut() {
            let Some(text) = buffer.get(start..end) else {
                return false;
            };
            let Some(offset) = ranges.first().and_then(|r| r.start.checked_sub(start)) else {
                return false;
            };
            let Some(prefix) = text.get(..offset) else {
                return false;
            };
            line = prefix.bytes().filter(|&c| c == b'\n').count();
            for r in ranges {
                r.start = r.start.clamp(start, end) - start + lead.len();
                r.end = r.end.clamp(start, end) - start + lead.len();
            }
            *buffer = format!("{lead}{text}\n");
        }
        if count > 0 {
            let row = at + 2 + 2 * if line < count as usize { line } else { 0 };
            if let Some(&[lo, hi]) = d.extra.get(row..row + 2) {
                cookie = u64::from(lo) | (u64::from(hi) << 32);
            }
        }
    }
    let failed = matches!(diag.severity, llvm::DiagnosticSeverity::Error);
    d.emitter
        .inline_asm_error(crate::back::write::report_inline_asm(
            d.cgcx,
            diag.message,
            diag.severity,
            cookie,
            diag.source,
        ));
    failed
}
