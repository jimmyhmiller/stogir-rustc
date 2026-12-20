//! Decide who owns a module before rustc schedules LLVM work. Direct units
//! contain Stogir bodies and LLVM declarations. When a request needs LLVM
//! IR, keep the original IR, including for any subsequent LLVM fallback.
use crate::back::llvm_backend::ModuleRefs;
use crate::back::owned_mc_subtarget_info::OwnedMCSubtargetInfo;
use crate::back::lto::{ModuleBuffer, ThinData, run_pass_manager};
use crate::back::write::{self, AutodiffStage};
use crate::llvm_util::LLVMFeature;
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
use rustc_attr_ir::Linkage;
use rustc_middle::middle::codegen_fn_attrs::CodegenFnAttrFlags;
use rustc_middle::mono::{
    CodegenUnit, MonoItem, MonoItemData, MonoItemPartitions, Visibility,
};
use rustc_middle::ty::TyCtxt;
use rustc_middle::util::Providers;
use rustc_session::{CodegenUnits, EarlySession, Session};
use rustc_session::config::{
    CFProtection, Lto, LtoCli, OptLevel, SplitDwarfKind,
};
use rustc_session::output::OutputType;
use rustc_structures::CrateType;
use rustc_target::spec::{CodeModel, SanitizerSet, SplitDebuginfo, SymbolVisibility, Target};
use std::ffi::{CStr, CString, c_char, c_void};
use std::path::Path;
use std::sync::atomic::{AtomicI64, Ordering};
use std::sync::{Arc, Mutex, OnceLock, RwLock};

// Why LLVM has the whole of this session, if it does. A module read again
// from bitcode belongs to no session rustc would let it ask.
static OWNER: RwLock<Option<&'static CStr>> = RwLock::new(None);

/// Settle who owns the session, and whether rustc may ask for thin LTO:
/// by itself it only does so where LLVM owns it.
pub(crate) fn begin(sess: &EarlySession) -> bool {
    let reason = llvm_reason(sess);
    *OWNER.write().unwrap() = reason;
    // What says how instructions are written is for LLVM's reader of them, which we use.
    if reason.is_none()
        && sess.opts.cg.llvm_args.iter().any(|arg| !arg.contains("x86-asm-syntax"))
    {
        sess.dcx().warn("Stogir compiles this crate, and takes nothing from `-Cllvm-args`");
    }
    reason.is_some() || sess.opts.cg.lto == LtoCli::Thin
}

pub(crate) fn native() -> bool {
    OWNER.read().unwrap().is_none()
}

/// The sanitizers that are LLVM passes and a library: what those make of a
/// module is like any other.
const BY_PASSES: SanitizerSet = SanitizerSet::ADDRESS
    .union(SanitizerSet::LEAK)
    .union(SanitizerSet::MEMORY)
    .union(SanitizerSet::THREAD)
    .union(SanitizerSet::HWADDRESS)
    .union(SanitizerSet::DATAFLOW)
    .union(SanitizerSet::REALTIME);

// The machine that the importer's backend was built for, and the systems whose
// object files it writes.
const MACHINE: &str = env!("STOGIR_ARCH");
fn has_code_for(target: &Target) -> bool {
    target.arch.desc() == MACHINE
        && target.pointer_width == 64
        && match (target.os.desc(), target.env.desc()) {
            ("macos", "") => MACHINE == "aarch64",
            ("linux", "gnu" | "musl") => true,
            _ => false,
        }
}

// Explicit requests that need LLVM must not silently lose their semantics.
// Do not use Session::lto() here: rustc enables *implicit* ThinLTO based on
// the backend's answer to thin_lto_supported(), which it asks after init().
pub(crate) fn llvm_reason(sess: &EarlySession) -> Option<&'static CStr> {
    let opts = &sess.opts;
    let cg = &opts.cg;
    let unstable = &opts.unstable_opts;
    if std::env::var_os("SG_FORCE_LLVM").is_some() {
        Some(c"forced LLVM")
    } else if !has_code_for(&sess.target) {
        Some(c"code for another machine or system than this build of Stogir is for")
    } else if cg.linker_plugin_lto.enabled()
        && !matches!(opts.crate_types[..], [CrateType::Rlib] | [])
    {
        // Cargo asks this of the libraries that LTO will read: their bitcode
        // and no object. Anything else is for an LLVM in the linker. A crate
        // that says in its source what it is, `provide` asks.
        Some(c"LTO by the linker")
    } else if sess.target.requires_lto
        || opts.output_types.contains_key(&OutputType::ThinLinkBitcode)
    {
        Some(c"explicit LLVM LTO")
    } else if !BY_PASSES.contains(sess.sanitizers()) {
        Some(c"a sanitizer that LLVM's code generation is part of")
    } else if cg.profile_generate.enabled()
        || cg.profile_use.is_some()
        || cg.profile_sample_use.is_some()
        || unstable.debuginfo_for_profiling
    {
        Some(c"LLVM profiling")
    } else if !unstable.llvm_plugins.is_empty()
        || !unstable.autodiff.is_empty()
        || !unstable.offload.is_empty()
        || unstable.emit_stack_sizes
        || unstable.llvm_tpde.is_some()
    {
        Some(c"explicit LLVM passes or extensions")
    } else if matches!(sess.code_model(), Some(CodeModel::Medium | CodeModel::Large)) {
        Some(c"a code model for what is further than 2 GB")
    } else if unstable.cf_protection != CFProtection::None {
        Some(c"control flow protection")
    } else {
        None
    }
}

/// A crate whose units LLVM would optimize apart and then together, by thin
/// LTO, is one unit for Stogir: that is optimized as a whole, and by several
/// threads. How many units there are is rustc's to say if it was asked for a
/// number, if it keeps them for the next time, and where nothing is optimized.
pub(crate) fn provide(providers: &mut Providers) {
    static DIVIDE: OnceLock<for<'tcx> fn(TyCtxt<'tcx>, ()) -> MonoItemPartitions<'tcx>> =
        OnceLock::new();
    DIVIDE.get_or_init(|| providers.queries.collect_and_partition_mono_items);
    providers.queries.collect_and_partition_mono_items = |tcx, key| {
        let parts = DIVIDE.get().unwrap()(tcx, key);
        let sess = tcx.sess;
        if native()
            && sess.opts.cg.linker_plugin_lto.enabled()
            && !matches!(tcx.crate_types()[..], [CrateType::Rlib])
        {
            sess.dcx().fatal(
                "LTO by the linker is left to LLVM, which Stogir learns of only if \
                 `--crate-type` is on the command line",
            );
        }
        if parts.codegen_units.len() < 2
            || !native()
            || sess.opts.optimize == OptLevel::No
            || sess.opts.incremental.is_some()
            || !matches!(sess.codegen_units(), CodegenUnits::Default(_))
        {
            return parts;
        }
        MonoItemPartitions { codegen_units: one_unit(tcx, parts.codegen_units), ..parts }
    };
}

fn one_unit<'tcx>(tcx: TyCtxt<'tcx>, units: &[CodegenUnit<'tcx>]) -> &'tcx [CodegenUnit<'tcx>] {
    let first = &units[0];
    let mut one = CodegenUnit::new(first.name());
    one.set_symbol_name(first.symbol_name());
    for unit in units {
        for (&item, &data) in unit.items() {
            let mut data = data;
            if !tcx.sess.link_dead_code() && only_for_units(tcx, item, data) {
                data.linkage = Linkage::Internal;
                data.visibility = Visibility::Default;
            }
            one.items_mut().insert(item, data);
        }
    }
    one.compute_size_estimate();
    one.make_primary();
    tcx.arena.alloc_from_iter([one])
}

// Whether what is hidden from other libraries is seen in its crate only for
// the sake of the other units: rustc's `can_be_internalized`, which it does
// not keep.
fn only_for_units<'tcx>(tcx: TyCtxt<'tcx>, item: MonoItem<'tcx>, data: MonoItemData) -> bool {
    use CodegenFnAttrFlags as Flags;
    let outside = Flags::RUSTC_STD_INTERNAL_SYMBOL
        | Flags::EXTERNALLY_IMPLEMENTABLE_ITEM
        | Flags::OFFLOAD_KERNEL
        | Flags::NAKED;
    // With this default what other crates use is hidden as well.
    if data.linkage != Linkage::External
        || data.visibility != Visibility::Hidden
        || tcx.sess.default_visibility() == SymbolVisibility::Hidden
    {
        return false;
    }
    let def_id = match item {
        MonoItem::Fn(instance) => {
            if tcx.codegen_instance_attrs(instance.def).flags.intersects(outside) {
                return false;
            }
            instance.def_id()
        }
        MonoItem::Static(def_id) => def_id,
        MonoItem::GlobalAsm(_) => return false,
    };
    !tcx.is_entrypoint(def_id)
        && !(tcx.def_kind(def_id).has_codegen_attrs()
            && tcx.codegen_fn_attrs(def_id).flags.intersects(outside))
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

/// What of LLVM's passes a module is for: before Stogir compiles it only what
/// was asked for by name, as coverage, sanitizers and `-C passes` are; and
/// after it declines one, not those again.
pub(crate) struct Asked {
    pub(crate) only: bool,
    pub(crate) done: bool,
}

pub(crate) fn asked(route: Route) -> Asked {
    Asked {
        only: matches!(route, Route::Pending),
        done: matches!(route, Route::Declined),
    }
}

// Counters, checks and whatever else LLVM's passes add that were asked for:
// to each module by itself, before LTO joins it with others.
fn instrument(
    cgcx: &CodegenContext,
    prof: &SelfProfilerRef,
    dcx: DiagCtxtHandle<'_>,
    module: &ModuleCodegen<ModuleLlvm>,
    config: &ModuleConfig,
) {
    if !config.instrument_coverage
        && config.sanitizer.is_empty()
        && config.passes.is_empty()
        && !config.lint_llvm_ir
    {
        return;
    }
    let _phase = phases::start("instrument");
    module.module_llvm.with_module_refs(|module_refs| unsafe {
        write::llvm_optimize(
            cgcx,
            prof,
            dcx,
            module_refs,
            None,
            None,
            config,
            OptLevel::No,
            llvm::OptStage::PreLinkFatLTO,
            AutodiffStage::PostAD,
        )
    });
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

// What the whole of a module is for: the CPU, its features as LLVM writes them,
// and what tells whether one is among them.
fn machine_of(
    dcx: DiagCtxtHandle<'_>,
    machine: &llvm::TargetMachine,
) -> (CString, CString, OwnedMCSubtargetInfo) {
    unsafe extern "C" {
        fn LLVMGetTargetMachineTriple(machine: &llvm::TargetMachine) -> *mut c_char;
        fn LLVMGetTargetMachineCPU(machine: &llvm::TargetMachine) -> *mut c_char;
        fn LLVMGetTargetMachineFeatureString(machine: &llvm::TargetMachine) -> *mut c_char;
        fn LLVMDisposeMessage(text: *mut c_char);
    }
    let text = |get: unsafe extern "C" fn(&llvm::TargetMachine) -> *mut c_char| unsafe {
        let text = get(machine);
        let kept = CStr::from_ptr(text).to_owned();
        LLVMDisposeMessage(text);
        kept
    };
    let cpu = text(LLVMGetTargetMachineCPU);
    let features = text(LLVMGetTargetMachineFeatureString);
    let told = OwnedMCSubtargetInfo::new(&text(LLVMGetTargetMachineTriple), &cpu, &features)
        .unwrap_or_else(|error| dcx.emit_fatal(error));
    (cpu, features, told)
}

unsafe extern "C" fn has_feature(machine: *const c_void, name: *const c_char) -> bool {
    let machine = unsafe { &*machine.cast::<OwnedMCSubtargetInfo>() };
    let name = unsafe { CStr::from_ptr(name) }.to_str().expect("a feature's name is ASCII");
    machine.has_features(LLVMFeature::new(name))
}

fn emit(
    dcx: DiagCtxtHandle<'_>,
    module: &ModuleLlvm,
    config: &ModuleConfig,
    object: Option<&Path>,
    assembly: Option<&Path>,
    (in_two, apart): (bool, Option<&Path>),
    bitcode: &[u8],
    threads: &AtomicI64,
    reason: Option<&CStr>,
    diagnostics: Option<(&CodegenContext, &SharedEmitter)>,
) -> bool {
    unsafe extern "C" {
        fn sg_rust_emit(
            module: llvm::Module<'_>,
            cpu: *const c_char,
            features: *const c_char,
            machine: *const c_void,
            has: unsafe extern "C" fn(*const c_void, *const c_char) -> bool,
            object: *const c_char,
            assembly: *const c_char,
            bitcode: *const u8,
            bitcode_len: usize,
            threads: *const AtomicI64,
            in_two: bool,
            apart: *const c_char,
            folding: bool,
            verify: bool,
            level: *const c_char,
            unsupported: *const c_char,
            direct: *mut crate::direct::View,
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
    let [object, assembly, apart] = [object, assembly, apart].map(|path| path.map(path_to_c_string));
    let pointer = |path: &Option<CString>| path.as_ref().map_or(std::ptr::null(), |p| p.as_ptr());
    let (cpu, features, machine) =
        module.with_module_refs(|ModuleRefs { tm, .. }| machine_of(dcx, tm));
    let mut asm_diagnostics = module.direct.get().map(|unit| {
        let (cgcx, emitter) = diagnostics.expect("a direct unit is emitted during codegen");
        unit.diagnostics(cgcx, emitter)
    });
    let mut direct = module
        .direct
        .get()
        .zip(asm_diagnostics.as_mut())
        .map(|(unit, diagnostics)| unit.view(diagnostics));
    let result = module.with_module_refs(|ModuleRefs { llmod, .. }| unsafe {
        sg_rust_emit(
            llmod,
            cpu.as_ptr(),
            features.as_ptr(),
            (&raw const machine).cast(),
            has_feature,
            pointer(&object),
            pointer(&assembly),
            bitcode.as_ptr(),
            bitcode.len(),
            threads,
            in_two,
            pointer(&apart),
            config.merge_functions,
            config.verify_llvm_ir && reason.is_none(),
            level.as_ptr(),
            reason.map_or(std::ptr::null(), CStr::as_ptr),
            direct.as_mut().map_or(std::ptr::null_mut(), std::ptr::from_mut),
        )
    });
    match result {
        1 => true,
        // As in LLVM codegen, the shared emitter reports assembly errors
        // to the main thread. rustc stops before linking the invalid unit.
        -2 if direct.as_ref().is_some_and(|view| view.diagnosed) => true,
        0 if direct.is_some() => {
            dcx.fatal("Stogir rejected a direct unit. No LLVM instruction bodies exist for this unit")
        }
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
    prof: &SelfProfilerRef,
    emitter: &SharedEmitter,
    dcx: DiagCtxtHandle<'_>,
    module: &ModuleCodegen<ModuleLlvm>,
    config: &ModuleConfig,
) -> bool {
    if let Route::Llvm(reason) = module.module_llvm.route.get() {
        require_llvm(dcx, reason);
        return false;
    }
    if module.module_llvm.direct.get().is_some() {
        assert!(!to_be_joined(cgcx) && !config.embed_bitcode());
        return compile(cgcx, dcx, module, config, Some(emitter));
    }
    instrument(cgcx, prof, dcx, module, config);
    if config.embed_bitcode() && module.kind == ModuleKind::Regular {
        let _phase = phases::start("serialize");
        let buffer = module
            .module_llvm
            .with_module_refs(|ModuleRefs { llmod, .. }| ModuleBuffer::new(llmod, true));
        let kept = module.module_llvm.thin_lto_buffer.set(buffer.data().to_vec());
        kept.expect("a module is optimized once");
    }
    to_be_joined(cgcx) || compile(cgcx, dcx, module, config, None)
}

// The number of functions to aim for per codegen worker.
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
    if most < 2 || cgcx.module_config.opt_level.unwrap_or(OptLevel::No) == OptLevel::No {
        return work(&threads);
    }
    // Direct units lack the LLVM intrinsic declarations that the IR path
    // counted towards its cost. Divide the bodies we actually have into
    // batches, asking for a worker for the last partial batch as well.
    let wanted = most.min(if let Some(unit) = ll.direct.get() {
        unit.function_count().div_ceil(WORTH_A_THREAD)
    } else {
        ll.with_module_refs(|ModuleRefs { llmod, .. }| unsafe { llvm::LLVMRustModuleCost(llmod) })
            / WORTH_A_THREAD
    });
    if wanted < 2 {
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

// The module as an object file or as assembly, if that is wanted and Stogir can.
fn compile(
    cgcx: &CodegenContext,
    dcx: DiagCtxtHandle<'_>,
    module: &ModuleCodegen<ModuleLlvm>,
    config: &ModuleConfig,
    emitter: Option<&SharedEmitter>,
) -> bool {
    assert!(matches!(module.module_llvm.route.get(), Route::Pending));
    // Bitcode and IR that is asked for is rustc's unoptimized module.
    let object = matches!(config.emit_obj, EmitObj::ObjectCode(_));
    if !object && !config.emit_asm {
        return true;
    }
    let ll = &module.module_llvm;
    // Where the part of the debugging information that no linker reads is to be.
    let in_two = cgcx.target_can_use_split_dwarf && cgcx.split_debuginfo != SplitDebuginfo::Off;
    let apart = (in_two && object && cgcx.split_dwarf_kind == SplitDwarfKind::Split)
        .then(|| cgcx.output_filenames.temp_path_dwo_for_cgu(&module.name));
    let at = |kind| cgcx.output_filenames.temp_path_for_cgu(kind, &module.name);
    let path = at(OutputType::Object);
    let object = object.then_some(&*path);
    let assembly = config.emit_asm.then(|| at(OutputType::Assembly));
    let mut phase = phases::start("stogir");
    let mut timer = timing::Emission::start(&path);
    let bitcode = ll.thin_lto_buffer.get().map_or(&[][..], |bitcode| bitcode);
    if with_threads(cgcx, ll, |threads| {
        emit(
            dcx, ll, config, object, assembly.as_deref(), (in_two, apart.as_deref()),
            bitcode, threads, None, emitter.map(|e| (cgcx, e)),
        )
    }) {
        ll.route.set(Route::Emitted);
        true
    } else {
        // Time the actual LLVM writer separately from the failed import.
        if let Some(t) = &mut timer {
            t.cancel();
        }
        if let Some(p) = &mut phase {
            p.declined();
        }
        ll.route.set(Route::Declined);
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
            module: llvm::Module<'_>,
            passes: *const c_char,
            machine: &llvm::TargetMachine,
            options: *mut Options,
        ) -> *mut c_void;
    }
    module.module_llvm.with_module_refs(|ModuleRefs { llmod, tm, .. }| unsafe {
        let options = LLVMCreatePassBuilderOptions();
        let error = LLVMRunPasses(llmod, c"globaldce".as_ptr(), tm, options);
        LLVMDisposePassBuilderOptions(options);
        assert!(error.is_null(), "LLVM has no globaldce");
    });
}

/// A module that others have been joined into, before its code is written.
pub(crate) fn finish(
    cgcx: &CodegenContext,
    prof: &SelfProfilerRef,
    dcx: DiagCtxtHandle<'_>,
    module: &ModuleCodegen<ModuleLlvm>,
) {
    let config = &cgcx.module_config;
    if matches!(module.module_llvm.route.get(), Route::Pending) {
        remove_unreachable(module);
        if compile(cgcx, dcx, module, config, None) {
            return;
        }
        // Nothing in it has been optimized yet.
        module.module_llvm.with_module_refs(|module_refs| unsafe {
            write::llvm_optimize(
                cgcx,
                prof,
                dcx,
                module_refs,
                None,
                None,
                config,
                config.opt_level.unwrap_or(OptLevel::No),
                llvm::OptStage::PreLinkFatLTO,
                AutodiffStage::PostAD,
            )
        });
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
            ThinLtoInput::Red { name, buffer, path: _ } => (buffer, name),
            ThinLtoInput::Green { name, bitcode_path } => {
                (SerializedModule::from_file(&bitcode_path), name)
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
    module.module_llvm.with_module_refs(|ModuleRefs { llcx, llmod, .. }| unsafe {
        let _handler = write::DiagnosticHandlers::new(
            cgcx,
            shared_emitter,
            llcx,
            &module,
            write::CodegenDiagnosticsStage::LTO,
        );
        let linker = llvm::LLVMRustLinkerNew(llmod);
        for (bitcode, name) in std::iter::zip(&shared.modules, &shared.module_names).skip(1) {
            let data = bitcode.data();
            if !llvm::LLVMRustLinkerAdd(linker, data.as_ptr(), data.len()) {
                let name = name.clone();
                write::llvm_err(dcx, crate::diagnostics::LlvmError::LoadBitcode { name })
            }
        }
        llvm::LLVMRustLinkerFree(linker);
        let symbols: Vec<_> = symbols.iter().map(|c| c.as_ptr()).collect();
        llvm::LLVMRustRunRestrictionPass(llmod, symbols.as_ptr(), symbols.len());
    });
    module
}

pub(crate) fn record_llvm(
    dcx: DiagCtxtHandle<'_>,
    ll: &ModuleLlvm,
    config: &ModuleConfig,
    path: &Path,
) {
    match ll.route.get() {
        Route::Llvm(reason) => {
            require_llvm(dcx, reason);
            assert!(!emit(dcx, ll, config, Some(path), None, (false, None), &[], &AtomicI64::new(1), Some(reason), None));
        }
        Route::Declined => {}
        _ => dcx.fatal("unaccounted LLVM object emission"),
    }
}
