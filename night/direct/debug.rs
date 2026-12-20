use super::*;
use crate::debuginfo::gdb;
use crate::llvm::debuginfo::{DILexicalBlock, DILocation, DIScope, DIVariable};
use rustc_abi::Size;
use rustc_codegen_ssa::mir::debuginfo::VariableKind;
use rustc_middle::ty::Instance;
use rustc_span::{BytePos, Symbol};
use rustc_target::callconv::FnAbi;
use std::ops::Range;

impl<'ll, 'tcx> DebugInfoBuilderMethods<'tcx> for Builder<'_, 'll, 'tcx> {
    fn dbg_scope_fn(
        &mut self,
        instance: Instance<'tcx>,
        fn_abi: &FnAbi<'tcx, Ty<'tcx>>,
        maybe_definition_llfn: Option<llvm::Value<'ll>>,
    ) -> &'ll DIScope {
        self.base
            .dbg_scope_fn(instance, fn_abi, maybe_definition_llfn)
    }

    fn dbg_create_lexical_block(
        &mut self,
        pos: BytePos,
        parent_scope: &'ll DIScope,
    ) -> &'ll DIScope {
        self.base.dbg_create_lexical_block(pos, parent_scope)
    }

    fn dbg_location_clone_with_discriminator(
        &mut self,
        loc: &'ll DILocation,
        discriminator: u32,
    ) -> Option<&'ll DILocation> {
        self.base
            .dbg_location_clone_with_discriminator(loc, discriminator)
    }

    fn dbg_loc(
        &mut self,
        scope: &'ll DIScope,
        inlined_at: Option<&'ll DILocation>,
        span: Span,
    ) -> &'ll DILocation {
        self.base.dbg_loc(scope, inlined_at, span)
    }

    fn extend_scope_to_file(
        &mut self,
        scope_metadata: &'ll DIScope,
        file: &rustc_span::SourceFile,
    ) -> &'ll DILexicalBlock {
        self.base.extend_scope_to_file(scope_metadata, file)
    }

    fn create_dbg_var(
        &mut self,
        variable_name: Symbol,
        variable_type: Ty<'tcx>,
        scope_metadata: &'ll DIScope,
        variable_kind: VariableKind,
        span: Span,
    ) -> &'ll DIVariable {
        self.base.create_dbg_var(
            variable_name,
            variable_type,
            scope_metadata,
            variable_kind,
            span,
        )
    }

    fn dbg_var_addr(
        &mut self,
        var: Self::DIVariable,
        loc: Self::DILocation,
        v: Self::Value,
        offset: Size,
        indirect: &[Size],
        fragment: &Option<Range<Size>>,
    ) {
        self.variable(var, loc, v, false, offset, indirect, fragment)
    }
    fn dbg_var_value(
        &mut self,
        var: Self::DIVariable,
        loc: Self::DILocation,
        v: Self::Value,
        offset: Size,
        indirect: &[Size],
        fragment: &Option<Range<Size>>,
    ) {
        self.variable(var, loc, v, true, offset, indirect, fragment)
    }
    fn set_dbg_loc(&mut self, loc: Self::DILocation) {
        self.location = std::ptr::from_ref(loc).cast()
    }
    fn clear_dbg_loc(&mut self) {
        self.location = std::ptr::null()
    }
    fn insert_reference_to_gdb_debug_scripts_section_global(&mut self) {
        if gdb::needs_gdb_debug_scripts_section(&self.base) {
            let global = gdb::get_or_insert_gdb_debug_scripts_section_global(&self.base);
            self.volatile_load(
                self.type_i8(),
                Value::External(global),
                rustc_abi::Align::ONE,
            );
        }
    }
    // Rustc asks for local IR names even when no debuginfo or IR is requested.
    // Local IDs have no textual names in the object file.
    fn set_var_name(&mut self, _value: Self::Value, _name: &str) {}
}

impl<'ll> Builder<'_, 'll, '_> {
    /// Keep rustc's description of the variable, without manufacturing an
    /// LLVM debug instruction or an expression for the importer to parse.
    fn variable(
        &self,
        var: &'ll DIVariable,
        loc: &'ll DILocation,
        value: Value<'ll>,
        by_value: bool,
        offset: Size,
        indirect: &[Size],
        fragment: &Option<Range<Size>>,
    ) {
        let ty = self.val_ty(value);
        let mut unit = self.unit.borrow_mut();
        let start = index(unit.extra.len());
        unit.extra
            .extend([u32::from(by_value), index(indirect.len())]);
        let mut wide = |n: u64| unit.extra.extend([n as u32, (n >> 32) as u32]);
        wide(offset.bytes());
        wide(fragment.as_ref().map_or(u64::MAX, |x| x.start.bits()));
        wide(fragment.as_ref().map_or(0, |x| (x.end - x.start).bits()));
        for delta in indirect {
            wide(delta.bytes())
        }
        unit.push(
            self.block,
            std::ptr::from_ref(loc).cast(),
            op::VARIABLE,
            ty.stogir_raw(),
            &[value],
            std::ptr::from_ref(var) as i64,
            start.into(),
        );
    }
}
