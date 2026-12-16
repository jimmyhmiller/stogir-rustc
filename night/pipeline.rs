//! Decide who owns a module before rustc schedules LLVM work. The standard
//! release path uses LLVM as the IR builder only. A declined unit still has
//! its original IR, so the LLVM fallback can run its full per-module pipeline.
use crate::{ModuleLlvm, llvm, phases, timing};
use rustc_codegen_ssa::ModuleCodegen;
use rustc_codegen_ssa::back::write::{CodegenContext, EmitObj, ModuleConfig};
use rustc_errors::DiagCtxtHandle;
use rustc_fs_util::path_to_c_string;
use rustc_session::Session;
use rustc_session::config::{DebugInfo, Lto, LtoCli, OptLevel, OutputType};
use std::ffi::{CStr, c_char};
use std::path::Path;

// Explicit requests that need LLVM must not silently lose their semantics.
// Do not use Session::lto() here: rustc enables *implicit* ThinLTO based on
// the backend's answer to thin_lto_supported(), which it asks after init().
pub(crate) fn llvm_reason(sess: &Session) -> Option<&'static CStr> {
    let opts = &sess.opts;
    let cg = &opts.cg;
    let unstable = &opts.unstable_opts;
    if std::env::var_os("SG_FORCE_LLVM").is_some() {
        Some(c"forced LLVM")
    } else if !matches!(cg.lto, LtoCli::No | LtoCli::Unspecified)
        || cg.linker_plugin_lto.enabled()
        || unstable.thinlto == Some(true)
        || sess.target.requires_lto
        || opts.output_types.contains_key(&OutputType::ThinLinkBitcode)
    {
        Some(c"explicit LLVM LTO")
    } else if !matches!(opts.debuginfo, DebugInfo::None | DebugInfo::LineTablesOnly)
        && !matches!(opts.optimize, OptLevel::No | OptLevel::Less)
    {
        Some(c"optimized DWARF debug info")
    } else if opts.output_types.contains_key(&OutputType::Assembly) {
        Some(c"assembly output")
    } else if sess.instrument_coverage()
        || !sess.sanitizers().is_empty()
        || cg.profile_generate.enabled()
        || cg.profile_use.is_some()
        || cg.profile_sample_use.is_some()
        || unstable.debuginfo_for_profiling
    {
        Some(c"LLVM instrumentation or profiling")
    } else if !cg.passes.is_empty()
        || !unstable.llvm_plugins.is_empty()
        || !unstable.autodiff.is_empty()
        || !unstable.offload.is_empty()
        || unstable.lint_llvm_ir
        || !cg.llvm_args.is_empty()
        || unstable.emit_stack_sizes
    {
        Some(c"explicit LLVM passes or extensions")
    } else {
        None
    }
}

pub(crate) fn require_llvm(dcx: DiagCtxtHandle<'_>, reason: &CStr) {
    if std::env::var_os("SG_ONLY").is_some() {
        dcx.fatal(format!("Stogir declined {}", reason.to_string_lossy()));
    }
}

#[derive(Clone, Copy)]
pub(crate) enum Route {
    Pending,
    Emitted,
    // Record delegated units only at final object output. LTO can change
    // the number and names of modules between optimize and codegen.
    Llvm(&'static CStr),
    // The importer has already recorded the reason for this unit.
    Declined,
}

impl Route {
    pub(crate) fn new(sess: &Session) -> Self {
        llvm_reason(sess).map_or(Self::Pending, Self::Llvm)
    }
}

fn emit(
    dcx: DiagCtxtHandle<'_>,
    module: &ModuleLlvm,
    config: &ModuleConfig,
    output: &Path,
    reason: Option<&CStr>,
) -> bool {
    unsafe extern "C" {
        fn sg_rust_emit(
            module: *const llvm::Module,
            machine: *const llvm::TargetMachine,
            output: *const c_char,
            verify: bool,
            level: *const c_char,
            unsupported: *const c_char,
        ) -> i32;
    }
    use OptLevel::*;
    // The synthetic allocator module has no requested opt level.
    let level = match config.opt_level.unwrap_or(No) {
        No => c"0",
        Less => c"1",
        More => c"2",
        Aggressive => c"3",
        Size => c"s",
        SizeMin => c"z",
    };
    let result = unsafe {
        sg_rust_emit(
            module.llmod(),
            module.tm.raw(),
            path_to_c_string(output).as_ptr(),
            config.verify_llvm_ir && reason.is_none(),
            level.as_ptr(),
            reason.map_or(std::ptr::null(), CStr::as_ptr),
        )
    };
    match result {
        1 => true,
        0 => false,
        _ => dcx.fatal("Stogir failed to emit a Rust object"),
    }
}

pub(crate) fn try_native(
    cgcx: &CodegenContext,
    dcx: DiagCtxtHandle<'_>,
    module: &mut ModuleCodegen<ModuleLlvm>,
    config: &ModuleConfig,
) -> bool {
    let ll = &mut module.module_llvm;
    if let Route::Llvm(reason) = ll.route {
        require_llvm(dcx, reason);
        return false;
    }
    assert!(matches!(ll.route, Route::Pending));
    let reason = if cgcx.lto != Lto::No || cgcx.use_linker_plugin_lto {
        Some(c"LLVM LTO")
    } else if config.embed_bitcode() {
        Some(c"embedded bitcode")
    } else if cgcx.target_can_use_split_dwarf
        && cgcx.split_debuginfo != rustc_target::spec::SplitDebuginfo::Off
    {
        Some(c"split DWARF file")
    } else {
        None
    };
    if let Some(reason) = reason {
        require_llvm(dcx, reason);
        ll.route = Route::Llvm(reason);
        return false;
    }
    if config.emit_obj == EmitObj::None {
        // Standalone bitcode/IR output is rustc's unoptimized module.
        return true;
    }
    let path = cgcx
        .output_filenames
        .temp_path_for_cgu(OutputType::Object, &module.name);
    let mut phase = phases::start("stogir");
    let mut timer = timing::Emission::start(&path);
    if emit(dcx, ll, config, &path, None) {
        ll.route = Route::Emitted;
        true
    } else {
        // Time the actual LLVM writer separately from the failed import.
        if let Some(t) = &mut timer {
            t.cancel();
        }
        if let Some(p) = &mut phase {
            p.declined();
        }
        ll.route = Route::Declined;
        false
    }
}

pub(crate) fn record_llvm(
    dcx: DiagCtxtHandle<'_>,
    ll: &ModuleLlvm,
    config: &ModuleConfig,
    path: &Path,
) {
    match ll.route {
        Route::Llvm(reason) => {
            require_llvm(dcx, reason);
            assert!(!emit(dcx, ll, config, path, Some(reason)));
        }
        Route::Declined => {}
        _ => dcx.fatal("unaccounted LLVM object emission"),
    }
}
