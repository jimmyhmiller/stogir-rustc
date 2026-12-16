//! Decide who owns a module before rustc schedules LLVM work. The standard
//! release path uses LLVM as the IR builder only, and as what joins the
//! modules of several crates when that is asked for. A declined unit still has
//! its original IR, so the LLVM fallback can run its full per-module pipeline.
use crate::back::lto::{ModuleBuffer, ThinData, run_pass_manager};
use crate::back::write::{self, AutodiffStage};
use crate::{LlvmCodegenBackend, ModuleLlvm, llvm, phases, timing};
use rustc_codegen_ssa::back::lto::{SerializedModule, ThinModule, ThinShared};
use rustc_codegen_ssa::back::write::{
    CodegenContext, EmitObj, ModuleConfig, SharedEmitter, TargetMachineFactoryFn, ThinLtoInput,
};
use rustc_codegen_ssa::traits::ModuleBufferMethods;
use rustc_codegen_ssa::{ModuleCodegen, ModuleKind};
use rustc_data_structures::jobserver;
use rustc_data_structures::profiling::SelfProfilerRef;
use rustc_errors::DiagCtxtHandle;
use rustc_fs_util::path_to_c_string;
use rustc_session::Session;
use rustc_session::config::{CrateType, Lto, LtoCli, OptLevel, OutputType};
use std::ffi::{CStr, CString, c_char};
use std::path::Path;
use std::sync::atomic::{AtomicI64, Ordering};
use std::sync::{Arc, Mutex, RwLock};

// Why LLVM has the whole of this session, if it does. A module read again
// from bitcode belongs to no session rustc would let it ask.
static OWNER: RwLock<Option<&'static CStr>> = RwLock::new(None);

/// Settle who owns the session, and whether rustc may ask for thin LTO:
/// by itself it only does so where LLVM owns it.
pub(crate) fn begin(sess: &Session) -> bool {
    let reason = llvm_reason(sess);
    *OWNER.write().unwrap() = reason;
    reason.is_some() || sess.opts.cg.lto == LtoCli::Thin
}

pub(crate) fn native() -> bool {
    OWNER.read().unwrap().is_none()
}

// Explicit requests that need LLVM must not silently lose their semantics.
// Do not use Session::lto() here: rustc enables *implicit* ThinLTO based on
// the backend's answer to thin_lto_supported(), which it asks after init().
pub(crate) fn llvm_reason(sess: &Session) -> Option<&'static CStr> {
    let opts = &sess.opts;
    let cg = &opts.cg;
    let unstable = &opts.unstable_opts;
    if std::env::var_os("SG_FORCE_LLVM").is_some() {
        Some(c"forced LLVM")
    } else if cg.linker_plugin_lto.enabled()
        && !matches!(opts.crate_types[..], [CrateType::Rlib])
    {
        // Cargo asks this of the libraries that LTO will read: their bitcode
        // and no object. Anything else is for an LLVM in the linker.
        Some(c"LTO by the linker")
    } else if unstable.thinlto == Some(true)
        || sess.target.requires_lto
        || opts.output_types.contains_key(&OutputType::ThinLinkBitcode)
    {
        Some(c"explicit LLVM LTO")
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

    /// For a module read from bitcode.
    pub(crate) fn again() -> Self {
        OWNER.read().unwrap().map_or(Self::Pending, Self::Llvm)
    }
}

fn emit(
    dcx: DiagCtxtHandle<'_>,
    module: &ModuleLlvm,
    config: &ModuleConfig,
    output: &Path,
    bitcode: &[u8],
    threads: &AtomicI64,
    reason: Option<&CStr>,
) -> bool {
    unsafe extern "C" {
        fn sg_rust_emit(
            module: *const llvm::Module,
            machine: *const llvm::TargetMachine,
            output: *const c_char,
            bitcode: *const u8,
            bitcode_len: usize,
            threads: *const AtomicI64,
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
            bitcode.as_ptr(),
            bitcode.len(),
            threads,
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

// Whether rustc joins this crate's modules with others' before code is made.
fn to_be_joined(cgcx: &CodegenContext) -> bool {
    !matches!(cgcx.crate_types[..], [CrateType::Rlib])
        && match cgcx.lto {
            Lto::Fat => true,
            Lto::Thin => !cgcx.use_linker_plugin_lto,
            Lto::No | Lto::ThinLocal => false,
        }
}

/// What rustc calls optimizing a module: for Stogir, all of it but the
/// writing of other kinds of output.
pub(crate) fn try_native(
    cgcx: &CodegenContext,
    dcx: DiagCtxtHandle<'_>,
    module: &mut ModuleCodegen<ModuleLlvm>,
    config: &ModuleConfig,
) -> bool {
    if let Route::Llvm(reason) = module.module_llvm.route {
        require_llvm(dcx, reason);
        return false;
    }
    if config.embed_bitcode() && module.kind == ModuleKind::Regular {
        let _phase = phases::start("serialize");
        let buffer = ModuleBuffer::new(module.module_llvm.llmod(), true);
        module.thin_lto_buffer = Some(buffer.data().to_vec());
    }
    to_be_joined(cgcx) || compile(cgcx, dcx, module, config)
}

// How many functions, declarations among them, are worth asking for a thread.
const WORTH_A_THREAD: u64 = 64;

// How many threads may work on a module at once: this one, and one for each
// token that Cargo's job server gives, as they come.
fn with_threads<R>(
    cgcx: &CodegenContext,
    ll: &ModuleLlvm,
    work: impl FnOnce(&AtomicI64) -> R,
) -> R {
    let threads = Arc::new(AtomicI64::new(1));
    let most = cgcx.parallel.map_or(1, |n| n.get() as u64);
    let wanted = most.min(unsafe { llvm::LLVMRustModuleCost(ll.llmod()) } / WORTH_A_THREAD);
    if wanted < 2 || cgcx.module_config.opt_level.unwrap_or(OptLevel::No) == OptLevel::No {
        return work(&threads);
    }
    let held = Arc::new(Mutex::new(Vec::new()));
    let helper = {
        let (threads, held) = (threads.clone(), held.clone());
        jobserver::client().into_helper_thread(move |token| {
            if let Ok(token) = token {
                held.lock().unwrap().push(token);
                threads.fetch_add(1, Ordering::Relaxed);
            }
        })
    }
    .expect("failed to spawn helper thread");
    for _ in 1..wanted {
        helper.request_token();
    }
    let result = work(&threads);
    // It must not get one more once the rest are given back.
    drop(helper);
    held.lock().unwrap().clear();
    result
}

// The module as an object file, if that is wanted and Stogir can.
fn compile(
    cgcx: &CodegenContext,
    dcx: DiagCtxtHandle<'_>,
    module: &mut ModuleCodegen<ModuleLlvm>,
    config: &ModuleConfig,
) -> bool {
    assert!(matches!(module.module_llvm.route, Route::Pending));
    // Bitcode and IR that is asked for is rustc's unoptimized module.
    if !matches!(config.emit_obj, EmitObj::ObjectCode(_)) {
        return true;
    }
    let ll = &mut module.module_llvm;
    if cgcx.target_can_use_split_dwarf
        && cgcx.split_debuginfo != rustc_target::spec::SplitDebuginfo::Off
    {
        let reason = c"split DWARF file";
        require_llvm(dcx, reason);
        ll.route = Route::Llvm(reason);
        return false;
    }
    let path = cgcx
        .output_filenames
        .temp_path_for_cgu(OutputType::Object, &module.name);
    let mut phase = phases::start("stogir");
    let mut timer = timing::Emission::start(&path);
    let bitcode = module.thin_lto_buffer.as_deref().unwrap_or(&[]);
    if with_threads(cgcx, ll, |threads| emit(dcx, ll, config, &path, bitcode, threads, None)) {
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

// What nothing reaches now that only a few symbols are for others: most of
// the libraries a program is joined with.
fn remove_unreachable(module: &ModuleCodegen<ModuleLlvm>) {
    unsafe extern "C" {
        type Options;
        fn LLVMCreatePassBuilderOptions() -> *mut Options;
        fn LLVMDisposePassBuilderOptions(options: *mut Options);
        fn LLVMRunPasses(
            module: *const llvm::Module,
            passes: *const c_char,
            machine: *const llvm::TargetMachine,
            options: *mut Options,
        ) -> *mut std::ffi::c_void;
    }
    let ll = &module.module_llvm;
    unsafe {
        let options = LLVMCreatePassBuilderOptions();
        let error =
            LLVMRunPasses(ll.llmod(), c"globaldce".as_ptr(), ll.tm.raw(), options);
        LLVMDisposePassBuilderOptions(options);
        assert!(error.is_null(), "LLVM has no globaldce");
    }
}

/// A module that others have been joined into, before its code is written.
pub(crate) fn finish(
    cgcx: &CodegenContext,
    prof: &SelfProfilerRef,
    dcx: DiagCtxtHandle<'_>,
    module: &mut ModuleCodegen<ModuleLlvm>,
) {
    let config = &cgcx.module_config;
    if matches!(module.module_llvm.route, Route::Pending) {
        remove_unreachable(module);
        if compile(cgcx, dcx, module, config) {
            return;
        }
        // Nothing in it has been optimized yet.
        unsafe {
            write::llvm_optimize(
                cgcx,
                prof,
                dcx,
                module,
                None,
                None,
                config,
                config.opt_level.unwrap_or(OptLevel::No),
                llvm::OptStage::PreLinkFatLTO,
                AutodiffStage::PostAD,
            )
        }
    }
    run_pass_manager(cgcx, prof, dcx, module, false);
}

/// What thin LTO knows of the modules it is of: LLVM's summary of them all,
/// or for Stogir, which makes one module of them, the symbols others may use.
pub enum Linked {
    Index(ThinData),
    Joined(Vec<CString>),
}

impl Linked {
    pub(crate) fn index(&self) -> &ThinData {
        match self {
            Self::Index(data) => data,
            Self::Joined(_) => panic!("there is no index of joined modules"),
        }
    }
}

type Serialized = SerializedModule<ModuleBuffer>;

/// The one piece of work that thin LTO is for Stogir.
pub(crate) fn join(
    local: Vec<ThinLtoInput<LlvmCodegenBackend>>,
    upstream: Vec<(Serialized, CString)>,
    symbols: Vec<CString>,
) -> Vec<ThinModule<LlvmCodegenBackend>> {
    let mut all: Vec<_> = local
        .into_iter()
        .map(|module| match module {
            ThinLtoInput::Red { name, buffer } => (buffer, name),
            ThinLtoInput::Green { wp, bitcode_path } => {
                (SerializedModule::from_file(&bitcode_path), wp.cgu_name)
            }
        })
        .map(|(buffer, name)| (buffer, CString::new(name).unwrap()))
        .collect();
    // The crate's largest is what the rest go into, in an order that is
    // always the same.
    all.sort_by(|a, b| (b.0.data().len(), &a.1).cmp(&(a.0.data().len(), &b.1)));
    let mut upstream = upstream;
    upstream.sort_by(|a, b| a.1.cmp(&b.1));
    all.extend(upstream);
    let (modules, module_names) = all.into_iter().unzip();
    let shared = Arc::new(ThinShared { data: Linked::Joined(symbols), modules, module_names });
    vec![ThinModule { shared, idx: 0 }]
}

pub(crate) fn joined(
    cgcx: &CodegenContext,
    prof: &SelfProfilerRef,
    shared_emitter: &SharedEmitter,
    dcx: DiagCtxtHandle<'_>,
    tm_factory: TargetMachineFactoryFn<LlvmCodegenBackend>,
    shared: &ThinShared<LlvmCodegenBackend>,
    symbols: &[CString],
) -> ModuleCodegen<ModuleLlvm> {
    let _timer = prof.generic_activity("LLVM_fat_lto_build_monolithic_module");
    let _phase = phases::start("import");
    let name = &shared.module_names[0];
    let module = ModuleCodegen::new_regular(
        name.to_str().unwrap(),
        ModuleLlvm::parse(cgcx, tm_factory, name, shared.modules[0].data(), dcx),
    );
    let llmod = module.module_llvm.llmod();
    let _handler = write::DiagnosticHandlers::new(
        cgcx,
        shared_emitter,
        &module.module_llvm.llcx,
        &module,
        write::CodegenDiagnosticsStage::LTO,
    );
    unsafe {
        let linker = llvm::LLVMRustLinkerNew(llmod);
        for (bitcode, name) in std::iter::zip(&shared.modules, &shared.module_names).skip(1) {
            let data = bitcode.data();
            if !llvm::LLVMRustLinkerAdd(linker, data.as_ptr().cast(), data.len()) {
                let name = name.clone();
                write::llvm_err(dcx, crate::diagnostics::LlvmError::LoadBitcode { name })
            }
        }
        llvm::LLVMRustLinkerFree(linker);
        let symbols: Vec<_> = symbols.iter().map(|c| c.as_ptr()).collect();
        llvm::LLVMRustRunRestrictionPass(llmod, symbols.as_ptr(), symbols.len());
    }
    drop(_handler);
    module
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
            assert!(!emit(dcx, ll, config, path, &[], &AtomicI64::new(1), Some(reason)));
        }
        Route::Declined => {}
        _ => dcx.fatal("unaccounted LLVM object emission"),
    }
}
