//! Detect GPU engine compatibility and recommend an engine for this computer.

use crate::types::{CapabilityInfo, EngineRecommendation};

// The Windows and Linux x86-64 locks pin PyTorch 2.15 +cu132. Turing (sm_75)
// is the oldest architecture in that CUDA build.
// https://github.com/pytorch/pytorch/blob/v2.15.0/RELEASE.md#pytorch-cuda-support-matrix
#[cfg(any(windows, target_os = "linux", test))]
const MIN_CUDA_COMPUTE_CAPABILITY: (u32, u32) = (7, 5);

/// CUDA 13.x minor version compatibility starts at driver branch 580.
/// https://docs.nvidia.com/deploy/cuda-compatibility/minor-version-compatibility.html
#[cfg(any(windows, target_os = "linux", test))]
const MIN_CUDA_DRIVER_MAJOR: u32 = 580;

// The Linux CUDA 12 (Legacy) edition pins PyTorch 2.14.1 +cu126, whose kernels start at
// sm_50 and include sm_60 and sm_70 (requirements/backend-cuda12-legacy.in); LocalSR
// offers it from Pascal (sm_60) on, and the main CUDA edition from Turing (sm_75) on.
#[cfg(any(windows, target_os = "linux", test))]
const MIN_CUDA12_COMPUTE_CAPABILITY: (u32, u32) = (6, 0);

/// CUDA 12.x minor version compatibility starts at driver branch 525.
/// https://docs.nvidia.com/deploy/cuda-compatibility/minor-version-compatibility.html
#[cfg(any(windows, target_os = "linux", test))]
const MIN_CUDA12_DRIVER_MAJOR: u32 = 525;

/// The engine backend of the Linux CUDA 12 (Legacy) edition (`ci/tauri-targets.json`).
pub(crate) const CUDA12_BACKEND: &str = "cuda12";

/// One line of `nvidia-smi --query-gpu=...`.
#[cfg(any(windows, target_os = "linux", test))]
#[derive(Clone, Debug, PartialEq, Eq)]
struct NvidiaCard {
    name: String,
    /// `None` when the driver reports `N/A` or cannot be asked.
    capability: Option<(u32, u32)>,
    driver: Option<String>,
}

#[cfg(any(windows, target_os = "linux", test))]
#[derive(Clone, Debug, Default, PartialEq, Eq)]
struct NvidiaProbe {
    cards: Vec<NvidiaCard>,
}

#[cfg(any(windows, target_os = "linux", test))]
impl NvidiaProbe {
    /// Parse `name,compute_cap,driver_version` rows, or `name,driver_version` rows (the
    /// query older drivers answer) when `with_capability` is false. `None` when any row
    /// is malformed or there is no row: an unreadable answer is "unknown", never "old".
    fn parse(output: &str, with_capability: bool) -> Option<Self> {
        let columns = if with_capability { 3 } else { 2 };
        let mut cards = Vec::new();
        for line in output.lines().filter(|line| !line.trim().is_empty()) {
            let fields: Vec<&str> = line.split(',').collect();
            if fields.len() < columns {
                return None;
            }
            let name_fields = fields.len() - (columns - 1);
            let name = clean_adapter_name(fields[..name_fields].join(",").trim().trim_matches('"'));
            if name.is_empty() {
                return None;
            }
            let capability = if with_capability {
                fields[name_fields]
                    .trim()
                    .split_once('.')
                    .and_then(|(major, minor)| {
                        Some((major.trim().parse().ok()?, minor.trim().parse().ok()?))
                    })
            } else {
                None
            };
            let driver = fields[fields.len() - 1].trim();
            cards.push(NvidiaCard {
                name,
                capability,
                driver: driver
                    .starts_with(|c: char| c.is_ascii_digit())
                    .then(|| driver.to_string()),
            });
        }
        (!cards.is_empty()).then_some(Self { cards })
    }

    fn driver_major(&self) -> Option<u32> {
        self.cards
            .iter()
            .filter_map(|card| card.driver.as_deref())
            .find_map(|driver| driver.split('.').next()?.parse().ok())
    }
}

/// Why the CUDA engine cannot be used on this computer.
#[cfg(any(windows, target_os = "linux", test))]
#[derive(Clone, Debug, PartialEq, Eq)]
enum CudaBlock {
    /// Every NVIDIA card is below compute capability 7.5.
    OldCards(Vec<String>),
    /// The driver is older than `minimum`, CUDA 13's (or, for the CUDA 12 engine, CUDA 12's).
    OldDriver {
        driver: String,
        card: String,
        minimum: u32,
    },
}

/// What the last successful `nvidia-smi` said, kept so that a probe that times out or
/// fails at a later start (a cold boot, a hybrid laptop waking its dGPU) gives the same
/// answer instead of letting an unsupported card start the CUDA engine. Keyed by the
/// NVIDIA adapters seen without `nvidia-smi` (DXGI, `lspci`), so a different card never
/// reuses it. Only the verdict about the cards is replayed; a driver verdict is not,
/// because the driver may have been updated since.
#[cfg(any(windows, target_os = "linux", test))]
#[derive(Clone, Debug, PartialEq, Eq, serde::Serialize, serde::Deserialize)]
struct StoredVerdict {
    seen: Vec<String>,
    cards: Vec<String>,
    driver: Option<String>,
    old: bool,
    /// The CUDA 12 (Legacy) engine runs these cards on that driver (`cuda12_runs`); absent
    /// in verdicts kept before it existed.
    #[serde(default)]
    cuda12: bool,
}

#[cfg(any(windows, target_os = "linux", test))]
fn sorted_names(names: impl IntoIterator<Item = String>) -> Vec<String> {
    let mut names: Vec<String> = names.into_iter().collect();
    names.sort();
    names
}

/// The cached verdict of these cards, when it says they are old.
#[cfg(any(windows, target_os = "linux", test))]
fn cached_old_cards(seen: &[String], cached: Option<&StoredVerdict>) -> Option<CudaBlock> {
    let cached = cached?;
    (cached.old && !seen.is_empty() && cached.seen == seen)
        .then(|| CudaBlock::OldCards(cached.cards.clone()))
}

/// Judge the NVIDIA hardware: the block (if any) and the verdict to keep.
#[cfg(any(windows, target_os = "linux", test))]
fn judge_nvidia(
    seen: &[String],
    probe: Option<&NvidiaProbe>,
    cached: Option<&StoredVerdict>,
) -> (Option<CudaBlock>, Option<StoredVerdict>) {
    let Some(probe) = probe else {
        return (cached_old_cards(seen, cached), None);
    };
    let names: Vec<String> = probe.cards.iter().map(|card| card.name.clone()).collect();
    // Every card known, and none left unseen (nvidia-smi may list fewer cards than the
    // system has).
    let known =
        probe.cards.len() >= seen.len() && probe.cards.iter().all(|card| card.capability.is_some());
    let driver_block = || {
        probe
            .driver_major()
            .filter(|major| *major < MIN_CUDA_DRIVER_MAJOR)?;
        let card = probe.cards.iter().find(|card| card.driver.is_some())?;
        Some(CudaBlock::OldDriver {
            driver: card.driver.clone()?,
            card: card.name.clone(),
            minimum: MIN_CUDA_DRIVER_MAJOR,
        })
    };
    if known {
        let old = probe.cards.iter().all(|card| {
            card.capability
                .is_some_and(|cap| cap < MIN_CUDA_COMPUTE_CAPABILITY)
        });
        let store = StoredVerdict {
            seen: seen.to_vec(),
            cards: names.clone(),
            driver: probe.cards.first().and_then(|card| card.driver.clone()),
            old,
            cuda12: cuda12_runs(Some(probe)),
        };
        let block = if old {
            Some(CudaBlock::OldCards(names))
        } else {
            driver_block()
        };
        return (block, Some(store));
    }
    (cached_old_cards(seen, cached).or_else(driver_block), None)
}

#[cfg(any(windows, target_os = "linux", test))]
fn join_names(names: &[String]) -> String {
    let names: Vec<String> = names
        .iter()
        .map(|name| {
            if name.to_ascii_lowercase().contains("nvidia") {
                name.clone()
            } else {
                format!("NVIDIA {name}")
            }
        })
        .collect();
    match names.split_last() {
        Some((last, rest)) if !rest.is_empty() => format!("{} and {last}", rest.join(", ")),
        Some((last, _)) => last.clone(),
        None => String::new(),
    }
}

/// The recommendation while CUDA is blocked: `backend` is the engine to use instead and
/// `adapter_name` the card it runs on.
#[cfg(any(target_os = "linux", test))]
fn blocked_recommendation(
    block: &CudaBlock,
    backend: &str,
    adapter_name: Option<String>,
    legacy_clause: &str,
) -> EngineRecommendation {
    let mut recommendation = blocked_recommendation_with_note(block, backend, adapter_name, false);
    if let (CudaBlock::OldCards(_), Some(reason)) =
        (block, recommendation.cuda_unavailable_reason.as_mut())
    {
        if let Some(at) = reason.find(". Use the ") {
            reason.insert_str(at, legacy_clause);
        }
    }
    recommendation
}

#[cfg(any(windows, target_os = "linux", test))]
fn blocked_recommendation_with_note(
    block: &CudaBlock,
    backend: &str,
    adapter_name: Option<String>,
    no_directml: bool,
) -> EngineRecommendation {
    let engine = match backend {
        "directml" => "DirectML engine",
        "rocm" => "ROCm engine",
        "cuda12" => "NVIDIA CUDA 12 engine",
        _ => "CPU engine (slower than a graphics card)",
    };
    let reason = match block {
        CudaBlock::OldCards(names) => {
            let (major, minor) = MIN_CUDA_COMPUTE_CAPABILITY;
            let clause = if no_directml {
                ", and cannot run DirectML (it needs Direct3D 12)"
            } else {
                ""
            };
            format!(
                "Your {} {} below compute capability {major}.{minor}, which LocalSR's CUDA \
                 engine needs (Turing, including the RTX 20 series, or newer){clause}. Use the \
                 {engine} on this computer.",
                join_names(names),
                if names.len() == 1 { "is" } else { "are" },
            )
        }
        CudaBlock::OldDriver {
            driver,
            card,
            minimum,
        } => {
            let clause = if no_directml {
                ", and DirectML cannot run (it needs Direct3D 12)"
            } else {
                ""
            };
            format!(
                "Your NVIDIA driver ({driver}) is older than {minimum}, which \
                 LocalSR's CUDA engine needs for your {}{clause}. Update your NVIDIA driver, or \
                 use the {engine} on this computer.",
                join_names(std::slice::from_ref(card)),
            )
        }
    };
    let first = match block {
        CudaBlock::OldCards(names) => names.first().cloned(),
        CudaBlock::OldDriver { card, .. } => Some(card.clone()),
    };
    EngineRecommendation {
        backend: backend.into(),
        adapter_name: adapter_name.or(first),
        cuda_unavailable_reason: Some(reason),
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum GpuVendor {
    Nvidia,
    Amd,
    Intel,
    Other(u32),
}

impl GpuVendor {
    pub const fn from_pci_id(vendor_id: u32) -> Self {
        match vendor_id {
            0x10DE => Self::Nvidia,
            0x1002 => Self::Amd,
            0x8086 => Self::Intel,
            other => Self::Other(other),
        }
    }

    const fn priority(self) -> u8 {
        match self {
            Self::Nvidia => 3,
            Self::Amd => 2,
            Self::Intel => 1,
            Self::Other(_) => 0,
        }
    }
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct DxgiAdapter {
    pub name: String,
    pub vendor_id: u32,
    pub dedicated_video_memory: u64,
    pub is_software: bool,
    pub supports_d3d12: bool,
}

/// Remove trademark noise (`(R)`, `(TM)`, `®`, etc.) and collapse extra spaces.
pub fn clean_adapter_name(name: &str) -> String {
    let stripped = name
        .replace("(R)", "")
        .replace("(r)", "")
        .replace("(TM)", "")
        .replace("(tm)", "")
        .replace("(C)", "")
        .replace("(c)", "")
        .replace(['®', '™', '©'], "");
    stripped.split_whitespace().collect::<Vec<_>>().join(" ")
}

fn select_best_hardware_adapter(
    adapters: &[DxgiAdapter],
    require_d3d12: bool,
) -> Option<&DxgiAdapter> {
    adapters
        .iter()
        .filter(|adapter| {
            !adapter.is_software
                && (!require_d3d12 || adapter.supports_d3d12)
                && !clean_adapter_name(&adapter.name).is_empty()
                && !matches!(
                    GpuVendor::from_pci_id(adapter.vendor_id),
                    GpuVendor::Other(_)
                )
        })
        .max_by_key(|adapter| {
            (
                adapter.dedicated_video_memory,
                GpuVendor::from_pci_id(adapter.vendor_id).priority(),
            )
        })
}

/// Pick the strongest DirectX 12 capable AMD, Intel or NVIDIA adapter.
pub fn select_best_adapter(adapters: &[DxgiAdapter]) -> Option<&DxgiAdapter> {
    select_best_hardware_adapter(adapters, true)
}

/// Intel adapters with less dedicated memory than this are integrated graphics (UHD, Iris Xe,
/// Core Ultra Arc iGPUs report about 128 MB); every discrete Arc card has 4 GB or more.
const INTEL_DISCRETE_MIN_DEDICATED: u64 = 2 * 1024 * 1024 * 1024;

/// Whether the DirectML engine is worth advising for this adapter. Not for Intel integrated
/// graphics: on a UHD 620 (lane 278) DirectML took 3-4.6x as long as the CPU (Quick 40 s vs
/// 10 s, Photo S 30 s vs 9.8 s, Real-ESRGAN 119 s vs 25.7 s), and the DirectML engine's
/// Automatic falls back to the CPU there after its first-tile check anyway.
fn directml_helps(adapter: &DxgiAdapter) -> bool {
    match GpuVendor::from_pci_id(adapter.vendor_id) {
        GpuVendor::Intel => adapter.dedicated_video_memory >= INTEL_DISCRETE_MIN_DEDICATED,
        GpuVendor::Amd | GpuVendor::Nvidia => true,
        GpuVendor::Other(_) => false,
    }
}

/// Format the one-line GPU download suggestion for the highest-ranked adapter.
pub fn download_notice_for_adapters(adapters: &[DxgiAdapter]) -> Option<String> {
    let adapter = select_best_adapter(adapters)?;
    let name = clean_adapter_name(&adapter.name);
    let download = match GpuVendor::from_pci_id(adapter.vendor_id) {
        GpuVendor::Nvidia => "CUDA",
        GpuVendor::Amd | GpuVendor::Intel if directml_helps(adapter) => "DirectML",
        GpuVendor::Amd | GpuVendor::Intel | GpuVendor::Other(_) => return None,
    };
    Some(format!(
        "Your {name} can run LocalSR much faster with the {download} edition."
    ))
}

/// Whether `backend` already covers `recommendation`, so no separate GPU edition or engine
/// download notice is needed.
pub fn backend_satisfies_recommendation(
    backend: &str,
    recommendation: &EngineRecommendation,
) -> bool {
    if backend.is_empty() {
        return false;
    }
    if recommendation.backend.is_empty() {
        return matches!(
            backend,
            "directml" | "cuda" | "cuda12" | "rocm" | "xpu" | "qnn" | "mps"
        );
    }
    if backend == "qnn"
        || recommendation.backend == backend
        || recommendation.cuda_fallback() == Some(backend)
    {
        return true;
    }
    // On Windows, DXGI recommends `directml` for AMD and discrete Intel GPUs; the Windows
    // ROCm and Intel XPU engines serve those GPUs natively and carry DirectML beside them.
    recommendation.backend == "directml" && matches!(backend, "rocm" | "xpu")
}

/// Whether the Windows CPU edition should show the GPU download notice.
pub fn should_show_windows_cpu_notice(
    is_windows: bool,
    update_backend: &str,
    active_backend: &str,
    recommendation: &EngineRecommendation,
    capabilities: &CapabilityInfo,
    dismissed: bool,
) -> bool {
    if !is_windows || dismissed {
        return false;
    }
    if matches!(
        update_backend,
        "directml" | "cuda" | "cuda12" | "rocm" | "xpu" | "qnn" | "mps"
    ) {
        return false;
    }
    if backend_satisfies_recommendation(active_backend, recommendation)
        || capabilities.devices.iter().any(|device| {
            device.device_type != "cpu"
                && backend_satisfies_recommendation(&device.device_type, recommendation)
        })
    {
        return false;
    }
    if update_backend == "cpu" {
        return true;
    }
    // In a local build without LOCALSR_UPDATE_BACKEND, wait until worker
    // capabilities arrive and confirm only the CPU backend is present.
    let detecting = capabilities
        .devices
        .iter()
        .all(|device| device.name.contains("detecting hardware"));
    !detecting
        && !capabilities.devices.is_empty()
        && capabilities
            .devices
            .iter()
            .all(|device| device.device_type == "cpu")
}

#[cfg(windows)]
pub fn detect_dxgi_adapters() -> Vec<DxgiAdapter> {
    if std::env::var_os("LOCALSR_SKIP_DIRECTML_PROBE").as_deref() == Some(std::ffi::OsStr::new("1"))
    {
        return Vec::new();
    }
    win_dxgi::enumerate_adapters()
}

#[cfg(not(windows))]
pub fn detect_dxgi_adapters() -> Vec<DxgiAdapter> {
    Vec::new()
}

/// The NVIDIA adapters Windows lists without asking `nvidia-smi`, sorted.
#[cfg(any(windows, test))]
fn windows_nvidia_seen(adapters: &[DxgiAdapter]) -> Vec<String> {
    sorted_names(
        adapters
            .iter()
            .filter(|adapter| {
                !adapter.is_software
                    && GpuVendor::from_pci_id(adapter.vendor_id) == GpuVendor::Nvidia
            })
            .map(|adapter| clean_adapter_name(&adapter.name)),
    )
}

/// On Windows, a CUDA block recommends DirectML when a Direct3D 12 hardware adapter is
/// present that DirectML is faster on (an AMD integrated GPU beside a Fermi or Kepler card
/// counts, an Intel one does not), and the CPU engine with a reason otherwise.
#[cfg(any(windows, test))]
fn windows_blocked_recommendation(
    block: &CudaBlock,
    adapters: &[DxgiAdapter],
) -> EngineRecommendation {
    match select_best_adapter(adapters) {
        Some(adapter) if directml_helps(adapter) => blocked_recommendation_with_note(
            block,
            "directml",
            Some(clean_adapter_name(&adapter.name)),
            false,
        ),
        // DirectML runs on this integrated GPU, but slower than the CPU.
        Some(_) => blocked_recommendation_with_note(block, "cpu", None, false),
        None => blocked_recommendation_with_note(block, "cpu", None, true),
    }
}

/// The recommendation and the verdict to keep for the next start.
#[cfg(any(windows, test))]
fn recommend_for_windows_outputs(
    adapters: &[DxgiAdapter],
    probe: Option<&NvidiaProbe>,
    cached: Option<&StoredVerdict>,
) -> (EngineRecommendation, Option<StoredVerdict>) {
    let (block, store) = judge_nvidia(&windows_nvidia_seen(adapters), probe, cached);
    let recommendation = match block {
        Some(block) => windows_blocked_recommendation(&block, adapters),
        None => recommend_for_dxgi_adapters(adapters),
    };
    (recommendation, store)
}

/// Recommend an engine backend and adapter name from DXGI adapters on Windows.
#[cfg(any(windows, test))]
pub fn recommend_for_dxgi_adapters(adapters: &[DxgiAdapter]) -> EngineRecommendation {
    let Some(adapter) = select_best_adapter(adapters) else {
        if let Some(legacy) = select_best_hardware_adapter(adapters, false) {
            let name = clean_adapter_name(&legacy.name);
            let subject = if GpuVendor::from_pci_id(legacy.vendor_id) == GpuVendor::Nvidia {
                join_names(std::slice::from_ref(&name))
            } else {
                name.clone()
            };
            return EngineRecommendation {
                backend: "cpu".into(),
                adapter_name: Some(name),
                cuda_unavailable_reason: Some(format!(
                    "Your {subject} cannot run DirectML (it needs Direct3D 12). Use the CPU \
                     engine (slower than a graphics card) on this computer."
                )),
            };
        }
        return EngineRecommendation {
            backend: "cpu".into(),
            adapter_name: None,
            cuda_unavailable_reason: None,
        };
    };
    let backend = match GpuVendor::from_pci_id(adapter.vendor_id) {
        GpuVendor::Nvidia => "cuda",
        GpuVendor::Amd | GpuVendor::Intel if directml_helps(adapter) => "directml",
        GpuVendor::Amd | GpuVendor::Intel | GpuVendor::Other(_) => "cpu",
    };
    EngineRecommendation {
        backend: backend.into(),
        adapter_name: (backend != "cpu").then(|| clean_adapter_name(&adapter.name)),
        cuda_unavailable_reason: None,
    }
}

#[cfg(any(target_os = "linux", test))]
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct LinuxGpu {
    pub vendor: GpuVendor,
    pub name: String,
}

#[cfg(any(target_os = "linux", test))]
fn is_pci_display_line(line: &str) -> bool {
    let bytes = line.as_bytes();
    for window in bytes.windows(6) {
        if window[0] == b'['
            && window[1] == b'0'
            && window[2] == b'3'
            && window[3].is_ascii_hexdigit()
            && window[4].is_ascii_hexdigit()
            && window[5] == b']'
        {
            return true;
        }
    }
    line.contains("VGA compatible controller")
        || line.contains("3D controller")
        || line.contains("Display controller")
}

#[cfg(any(target_os = "linux", test))]
fn find_pci_vendor_device(line: &str) -> Option<(usize, u32)> {
    let bytes = line.as_bytes();
    if bytes.len() < 11 {
        return None;
    }
    let mut found = None;
    for idx in 0..=bytes.len() - 11 {
        let slice = &bytes[idx..idx + 11];
        if slice[0] == b'['
            && slice[5] == b':'
            && slice[10] == b']'
            && slice[1..5].iter().all(u8::is_ascii_hexdigit)
            && slice[6..10].iter().all(u8::is_ascii_hexdigit)
        {
            if let Ok(vendor_str) = std::str::from_utf8(&slice[1..5]) {
                if let Ok(vendor_id) = u32::from_str_radix(vendor_str, 16) {
                    found = Some((idx, vendor_id));
                }
            }
        }
    }
    found
}

/// Parse display GPUs and vendor IDs from `lspci -nn` output.
#[cfg(any(target_os = "linux", test))]
pub fn parse_lspci_gpus(output: &str) -> Vec<LinuxGpu> {
    let mut gpus = Vec::new();
    for line in output.lines() {
        let line = line.trim();
        if line.is_empty() || !is_pci_display_line(line) {
            continue;
        }
        let Some((id_offset, vendor_id)) = find_pci_vendor_device(line) else {
            continue;
        };
        let vendor = GpuVendor::from_pci_id(vendor_id);
        let prefix = &line[..id_offset];
        let raw_name = prefix
            .split_once("]: ")
            .map(|(_, rest)| rest)
            .or_else(|| prefix.split_once(": ").map(|(_, rest)| rest))
            .unwrap_or("")
            .trim();
        let cleaned = clean_adapter_name(raw_name);
        let name = if cleaned.is_empty() {
            match vendor {
                GpuVendor::Nvidia => "NVIDIA GPU".into(),
                GpuVendor::Amd => "AMD GPU".into(),
                GpuVendor::Intel => "Intel GPU".into(),
                GpuVendor::Other(_) => "GPU".into(),
            }
        } else {
            cleaned
        };
        gpus.push(LinuxGpu { vendor, name });
    }
    gpus
}

/// The NVIDIA adapters `lspci` lists, sorted.
#[cfg(any(target_os = "linux", test))]
fn linux_nvidia_seen(gpus: &[LinuxGpu]) -> Vec<String> {
    sorted_names(
        gpus.iter()
            .filter(|gpu| gpu.vendor == GpuVendor::Nvidia)
            .map(|gpu| gpu.name.clone()),
    )
}

/// GPU architectures LocalSR's Linux ROCm engine runs on: the torch 2.13.0+rocm7.2 wheel's
/// arch list that also has a rocBLAS Tensile library (the engine ships gfx906's itself).
/// RDNA1 (gfx1010/1012), Polaris (gfx803), Vega 10 (gfx900), most APUs and gfx1031/1032
/// without `HSA_OVERRIDE_GFX_VERSION` are not in it: on those the ROCm engine cannot run a
/// job, so LocalSR stays on the CPU (PA-02). Keep in step with `ROCM_ENGINE_ARCHES` in
/// src/localsr/core/rocm_env.py (tests/test_rocm_arch_gate.py compares them).
#[cfg(any(target_os = "linux", test))]
const ROCM_ENGINE_ARCHES: &[&str] = &[
    "gfx906", "gfx908", "gfx90a", "gfx942", "gfx950", "gfx1030", "gfx1100", "gfx1101", "gfx1102",
    "gfx1150", "gfx1151", "gfx1200", "gfx1201",
];

/// Decode KFD's `gfx_target_version` (90006 -> gfx906, 100300 -> gfx1030).
#[cfg(any(target_os = "linux", test))]
fn gfx_from_target_version(code: u32) -> Option<String> {
    let (major, minor, stepping) = (code / 10_000, (code / 100) % 100, code % 100);
    (major > 0 && minor < 16 && stepping < 16).then(|| format!("gfx{major}{minor:x}{stepping:x}"))
}

/// Decode `HSA_OVERRIDE_GFX_VERSION` ("10.3.0" -> gfx1030), which ROCm applies to every card.
#[cfg(any(target_os = "linux", test))]
fn gfx_from_override(value: &str) -> Option<String> {
    let parts: Vec<u32> = value
        .trim()
        .split('.')
        .map(|part| part.parse().ok())
        .collect::<Option<_>>()?;
    match parts.as_slice() {
        [major, minor, stepping] if *major > 0 && *minor < 16 && *stepping < 16 => {
            Some(format!("gfx{major}{minor:x}{stepping:x}"))
        }
        _ => None,
    }
}

/// The GPU architectures in KFD topology node `properties` texts (CPU nodes have none, or 0),
/// with ROCm's own override applied. None when a GPU node cannot be read.
#[cfg(any(target_os = "linux", test))]
fn kfd_gpu_arches(properties: &[String], hsa_override: Option<&str>) -> Option<Vec<String>> {
    let mut arches = Vec::new();
    for text in properties {
        let code = text.lines().find_map(|line| {
            let mut fields = line.split_whitespace();
            (fields.next() == Some("gfx_target_version"))
                .then(|| fields.next()?.parse::<u32>().ok())
                .flatten()
        });
        match code {
            None | Some(0) => continue,
            Some(code) => arches.push(gfx_from_target_version(code)?),
        }
    }
    if let Some(value) = hsa_override.filter(|value| !value.trim().is_empty()) {
        let arch = gfx_from_override(value)?;
        arches.iter_mut().for_each(|entry| *entry = arch.clone());
    }
    Some(arches)
}

#[cfg(any(target_os = "linux", test))]
fn read_kfd_gpu_arches() -> Option<Vec<String>> {
    let nodes = std::fs::read_dir("/sys/class/kfd/kfd/topology/nodes").ok()?;
    let properties: Vec<String> = nodes
        .filter_map(Result::ok)
        .filter_map(|node| std::fs::read_to_string(node.path().join("properties")).ok())
        .collect();
    kfd_gpu_arches(
        &properties,
        std::env::var("HSA_OVERRIDE_GFX_VERSION").ok().as_deref(),
    )
}

/// Whether the ROCm engine can use one of the AMD GPUs. Unknown (no KFD reading, or no GPU
/// node in it) keeps the ROCm advice; only a reading where every card is outside
/// `ROCM_ENGINE_ARCHES` turns it to the CPU.
#[cfg(any(target_os = "linux", test))]
fn rocm_runs_on(amd_arches: Option<&[String]>) -> bool {
    match amd_arches {
        Some(arches) if !arches.is_empty() => arches
            .iter()
            .any(|arch| ROCM_ENGINE_ARCHES.contains(&arch.as_str())),
        _ => true,
    }
}

#[cfg(any(target_os = "linux", test))]
fn linux_blocked_recommendation(
    block: &CudaBlock,
    gpus: &[LinuxGpu],
    amd_arches: Option<&[String]>,
    legacy_clause: &str,
) -> EngineRecommendation {
    match gpus.iter().find(|gpu| gpu.vendor == GpuVendor::Amd) {
        Some(amd) if rocm_runs_on(amd_arches) => {
            blocked_recommendation(block, "rocm", Some(amd.name.clone()), legacy_clause)
        }
        _ => blocked_recommendation(block, "cpu", None, legacy_clause),
    }
}

/// Whether the CUDA 12 (Legacy) engine runs on these cards where the main CUDA engine is
/// ruled out: `nvidia-smi` answered for every card, one of them is Pascal (sm_60) or newer, and the
/// driver is 525 or newer. Without an answer, no (a kept verdict records the answer).
#[cfg(any(windows, target_os = "linux", test))]
fn cuda12_runs(probe: Option<&NvidiaProbe>) -> bool {
    let Some(probe) = probe else {
        return false;
    };
    let driver_ok = probe
        .driver_major()
        .is_some_and(|major| major >= MIN_CUDA12_DRIVER_MAJOR);
    let card_ok = probe.cards.iter().all(|card| card.capability.is_some())
        && probe.cards.iter().any(|card| {
            card.capability
                .is_some_and(|cap| cap >= MIN_CUDA12_COMPUTE_CAPABILITY)
        });
    driver_ok && card_ok
}

/// The clause the main and CPU editions add for cards the CUDA 12 (Legacy) AppImage runs:
/// by this answer of `nvidia-smi` (`store`), or, when the block is the kept verdict
/// replayed, by that verdict.
#[cfg(any(target_os = "linux", test))]
fn legacy_appimage_clause(
    block: &CudaBlock,
    store: Option<&StoredVerdict>,
    cached: Option<&StoredVerdict>,
) -> &'static str {
    let cuda12 = store.or(cached).is_some_and(|verdict| verdict.cuda12);
    match block {
        CudaBlock::OldCards(names) if cuda12 => {
            if names.len() == 1 {
                "; LocalSR's CUDA 12 (Legacy) AppImage runs it"
            } else {
                "; LocalSR's CUDA 12 (Legacy) AppImage runs them"
            }
        }
        _ => "",
    }
}

/// Recommend a Linux engine backend and adapter name from `lspci -nn` and `nvidia-smi`
/// outputs, with the verdict to keep for the next start. A block recommends ROCm when an
/// AMD GPU is there and the CPU otherwise.
#[cfg(any(target_os = "linux", test))]
fn recommend_for_linux_outputs(
    lspci_output: Option<&str>,
    probe: Option<&NvidiaProbe>,
    cached: Option<&StoredVerdict>,
    amd_arches: Option<&[String]>,
) -> (EngineRecommendation, Option<StoredVerdict>) {
    let gpus = lspci_output.map(parse_lspci_gpus).unwrap_or_default();
    // PA-02: an AMD GPU ROCm has no code for is no reason to advise the ROCm engine.
    let amd = gpus
        .iter()
        .find(|gpu| gpu.vendor == GpuVendor::Amd)
        .filter(|_| rocm_runs_on(amd_arches));
    let (block, store) = judge_nvidia(&linux_nvidia_seen(&gpus), probe, cached);
    if let Some(block) = block {
        let clause = legacy_appimage_clause(&block, store.as_ref(), cached);
        return (
            linux_blocked_recommendation(&block, &gpus, amd_arches, clause),
            store,
        );
    }
    let nvidia_name = probe
        .and_then(|probe| probe.cards.first().map(|card| card.name.clone()))
        .or_else(|| {
            gpus.iter()
                .find(|gpu| gpu.vendor == GpuVendor::Nvidia)
                .map(|gpu| gpu.name.clone())
        });
    let recommendation = if let Some(name) = nvidia_name {
        EngineRecommendation {
            backend: "cuda".into(),
            adapter_name: Some(name),
            cuda_unavailable_reason: None,
        }
    } else if let Some(amd) = amd {
        EngineRecommendation {
            backend: "rocm".into(),
            adapter_name: Some(amd.name.clone()),
            cuda_unavailable_reason: None,
        }
    } else {
        EngineRecommendation {
            backend: "cpu".into(),
            adapter_name: None,
            cuda_unavailable_reason: None,
        }
    };
    (recommendation, store)
}

/// The recommendation for this Linux build. The CUDA 12 (Legacy) edition (`legacy_host`)
/// runs its own engine where the main CUDA engine is ruled out and the CUDA 12 one runs:
/// that engine is the recommendation, with the reason the main one is not. Elsewhere, and
/// in every other edition, it is the main judgement.
#[cfg(any(target_os = "linux", test))]
fn recommend_for_linux_host(
    lspci_output: Option<&str>,
    probe: Option<&NvidiaProbe>,
    cached: Option<&StoredVerdict>,
    amd_arches: Option<&[String]>,
    legacy_host: bool,
) -> (EngineRecommendation, Option<StoredVerdict>) {
    if legacy_host {
        let gpus = lspci_output.map(parse_lspci_gpus).unwrap_or_default();
        let (block, store) = judge_nvidia(&linux_nvidia_seen(&gpus), probe, cached);
        // Cards the CUDA 12 engine runs, on a driver too old for it: the driver is the block.
        let driver_block = probe.and_then(|probe| {
            let card = probe.cards.iter().find(|card| {
                card.capability
                    .is_some_and(|cap| cap >= MIN_CUDA12_COMPUTE_CAPABILITY)
            })?;
            probe
                .driver_major()
                .filter(|major| *major < MIN_CUDA12_DRIVER_MAJOR)?;
            Some(CudaBlock::OldDriver {
                driver: card.driver.clone()?,
                card: card.name.clone(),
                minimum: MIN_CUDA12_DRIVER_MAJOR,
            })
        });
        if let (Some(_), Some(driver_block)) = (&block, driver_block) {
            return (
                linux_blocked_recommendation(&driver_block, &gpus, amd_arches, ""),
                store,
            );
        }
        if let Some(block) = block.filter(|_| cuda12_runs(probe)) {
            let card = probe
                .and_then(|probe| {
                    probe
                        .cards
                        .iter()
                        .filter(|card| {
                            card.capability
                                .is_some_and(|cap| cap >= MIN_CUDA12_COMPUTE_CAPABILITY)
                        })
                        .max_by_key(|card| card.capability)
                })
                .map(|card| card.name.clone());
            return (
                blocked_recommendation_with_note(&block, CUDA12_BACKEND, card, false),
                store,
            );
        }
    }
    recommend_for_linux_outputs(lspci_output, probe, cached, amd_arches)
}

/// Whether this build is the Linux CUDA 12 (Legacy) edition.
#[cfg(any(target_os = "linux", test))]
fn legacy_host() -> bool {
    option_env!("LOCALSR_UPDATE_BACKEND") == Some(CUDA12_BACKEND)
}

#[cfg(any(windows, target_os = "linux", test))]
fn run_tool_with_timeout(
    program: &str,
    args: &[&str],
    timeout: std::time::Duration,
) -> Option<String> {
    use std::io::Read;
    use std::process::Stdio;

    let mut command = crate::host_open::host_command(program);
    #[cfg(windows)]
    crate::process_priority::configure_command(&mut command, false);
    let mut child = command
        .args(args)
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .spawn()
        .ok()?;
    let stdout = child.stdout.take()?;
    let start = std::time::Instant::now();
    let (send, receive) = std::sync::mpsc::channel();
    std::thread::spawn(move || {
        const MAX_OUTPUT: u64 = 256 * 1024;
        let mut buf = Vec::new();
        if stdout.take(MAX_OUTPUT + 1).read_to_end(&mut buf).is_ok()
            && buf.len() as u64 <= MAX_OUTPUT
        {
            let _ = send.send(buf);
        }
    });
    loop {
        match child.try_wait() {
            Ok(Some(status)) if status.success() => break,
            Ok(Some(_)) => return None,
            Ok(None) if start.elapsed() < timeout => {
                std::thread::sleep(std::time::Duration::from_millis(20));
            }
            _ => {
                let _ = child.kill();
                let _ = child.wait();
                return None;
            }
        }
    }
    let bytes = receive
        .recv_timeout(timeout.saturating_sub(start.elapsed()))
        .ok()?;
    Some(String::from_utf8_lossy(&bytes).into_owned())
}

/// `nvidia-smi` can take several seconds on the first call after boot, longer while a
/// hybrid laptop wakes its graphics card. It runs on a background thread
/// (`warm_engine_recommendation`), so a long wait costs nothing.
#[cfg(any(windows, target_os = "linux", test))]
const NVIDIA_SMI_TIMEOUT: std::time::Duration = std::time::Duration::from_secs(10);
#[cfg(any(target_os = "linux", test))]
const LSPCI_TIMEOUT: std::time::Duration = std::time::Duration::from_secs(3);
const VERDICT_FILE: &str = "gpu-verdict.json";

/// One `nvidia-smi` query with the compute capability and driver, then, when the driver
/// does not know `compute_cap` (it fails the whole query), one with names and driver.
#[cfg(any(windows, target_os = "linux", test))]
fn probe_nvidia(timeout: std::time::Duration) -> Option<NvidiaProbe> {
    let started = std::time::Instant::now();
    let ask = |fields: &str, timeout| {
        run_tool_with_timeout(
            "nvidia-smi",
            &[&format!("--query-gpu={fields}"), "--format=csv,noheader"],
            timeout,
        )
    };
    let full = ask("name,compute_cap,driver_version", timeout)
        .and_then(|output| NvidiaProbe::parse(&output, true));
    if full.is_some() {
        return full;
    }
    let remaining = timeout
        .checked_sub(started.elapsed())
        .filter(|left| *left > std::time::Duration::from_millis(500))?;
    ask("name,driver_version", remaining).and_then(|output| NvidiaProbe::parse(&output, false))
}

#[cfg(any(windows, target_os = "linux", test))]
fn load_verdict(file: Option<&std::path::Path>) -> Option<StoredVerdict> {
    serde_json::from_slice(&std::fs::read(file?).ok()?).ok()
}

/// Keep the verdict of a probe that worked, unless it is already what the file holds.
#[cfg(any(windows, target_os = "linux", test))]
fn keep_verdict(
    file: Option<&std::path::Path>,
    cached: Option<&StoredVerdict>,
    verdict: Option<StoredVerdict>,
) {
    let (Some(file), Some(verdict)) = (file, verdict) else {
        return;
    };
    if cached == Some(&verdict) {
        return;
    }
    let Ok(bytes) = serde_json::to_vec(&verdict) else {
        return;
    };
    if let Err(error) = crate::update_storage::write_atomic(file, &bytes) {
        eprintln!("LocalSR could not keep the graphics card check: {error}");
    }
}

/// The engine detection runs once, on its own thread, so the first window state and the
/// first worker start never wait for `nvidia-smi` or `lspci`.
struct Detection {
    /// Where the last good verdict is kept (set before the thread starts).
    cache_file: std::sync::OnceLock<std::path::PathBuf>,
    /// An answer from the kept verdict, available before the probe is done.
    provisional: std::sync::OnceLock<EngineRecommendation>,
    settled: std::sync::OnceLock<EngineRecommendation>,
    started: std::sync::Once,
    wake: (std::sync::Mutex<()>, std::sync::Condvar),
}

static DETECTION: Detection = Detection {
    cache_file: std::sync::OnceLock::new(),
    provisional: std::sync::OnceLock::new(),
    settled: std::sync::OnceLock::new(),
    started: std::sync::Once::new(),
    wake: (std::sync::Mutex::new(()), std::sync::Condvar::new()),
};

/// What the window shows while the detection is still running: no engine is recommended
/// and none is blocked.
static DETECTING: EngineRecommendation = EngineRecommendation {
    backend: String::new(),
    adapter_name: None,
    cuda_unavailable_reason: None,
};

impl Detection {
    fn wake_waiters(&self) {
        let _held = self.wake.0.lock().unwrap_or_else(|e| e.into_inner());
        self.wake.1.notify_all();
    }

    fn known(&self) -> Option<&EngineRecommendation> {
        self.settled.get().or_else(|| self.provisional.get())
    }
}

fn start_detection(on_settled: Option<Box<dyn FnOnce() + Send>>) {
    DETECTION.started.call_once(|| {
        std::thread::spawn(move || {
            let provisional = |recommendation| {
                let _ = DETECTION.provisional.set(recommendation);
                DETECTION.wake_waiters();
            };
            let settled = detect_engine_recommendation(
                DETECTION.cache_file.get().map(|file| file.as_path()),
                &provisional,
            );
            let _ = DETECTION.settled.set(settled);
            DETECTION.wake_waiters();
            if let Some(on_settled) = on_settled {
                on_settled();
            }
        });
    });
}

/// Start the detection in the background, with the verdict kept in `next_root`;
/// `on_settled` runs when the answer is final (the window then refreshes).
pub(crate) fn warm_engine_recommendation(
    next_root: &std::path::Path,
    on_settled: impl FnOnce() + Send + 'static,
) {
    let _ = DETECTION.cache_file.set(next_root.join(VERDICT_FILE));
    start_detection(Some(Box::new(on_settled)));
}

/// What is known right now, never waiting: the final answer, the one from the kept
/// verdict, or the "detecting" placeholder.
pub(crate) fn engine_recommendation_now() -> &'static EngineRecommendation {
    start_detection(None);
    DETECTION.known().unwrap_or(&DETECTING)
}

/// The final answer, when there is one.
pub(crate) fn engine_recommendation_settled() -> Option<&'static EngineRecommendation> {
    DETECTION.settled.get()
}

/// The answer for deciding which engine to start or install: the final one, or the one
/// from the kept verdict for the same cards, and otherwise it waits for the probe (it is
/// bounded; a stuck detection gives the placeholder after 30 s).
pub(crate) fn engine_recommendation() -> &'static EngineRecommendation {
    start_detection(None);
    let deadline = std::time::Instant::now() + std::time::Duration::from_secs(30);
    let mut held = DETECTION.wake.0.lock().unwrap_or_else(|e| e.into_inner());
    loop {
        if let Some(known) = DETECTION.known() {
            return known;
        }
        if std::time::Instant::now() >= deadline {
            return &DETECTING;
        }
        held = DETECTION
            .wake
            .1
            .wait_timeout(held, std::time::Duration::from_millis(500))
            .unwrap_or_else(|e| e.into_inner())
            .0;
    }
}

pub(crate) fn ensure_engine_supported(backend: &str) -> crate::error::AppResult<()> {
    let recommendation = engine_recommendation();
    if crate::types::nvidia_backend_blocked(backend, recommendation.cuda_fallback()) {
        if let Some(reason) = &recommendation.cuda_unavailable_reason {
            return Err(crate::error::AppError::Validation(reason.clone()));
        }
    }
    Ok(())
}

#[cfg(any(windows, test))]
fn detect_windows(
    cache: Option<&std::path::Path>,
    provisional: &dyn Fn(EngineRecommendation),
) -> EngineRecommendation {
    let adapters = detect_dxgi_adapters();
    let cached = load_verdict(cache);
    if let Some(block) = cached_old_cards(&windows_nvidia_seen(&adapters), cached.as_ref()) {
        provisional(windows_blocked_recommendation(&block, &adapters));
    }
    let probe = probe_nvidia(NVIDIA_SMI_TIMEOUT);
    let (recommendation, verdict) =
        recommend_for_windows_outputs(&adapters, probe.as_ref(), cached.as_ref());
    keep_verdict(cache, cached.as_ref(), verdict);
    recommendation
}

#[cfg(any(target_os = "linux", test))]
fn detect_linux(
    cache: Option<&std::path::Path>,
    provisional: &dyn Fn(EngineRecommendation),
) -> EngineRecommendation {
    let lspci = run_tool_with_timeout("lspci", &["-nn"], LSPCI_TIMEOUT);
    let gpus = lspci.as_deref().map(parse_lspci_gpus).unwrap_or_default();
    let amd_arches = gpus
        .iter()
        .any(|gpu| gpu.vendor == GpuVendor::Amd)
        .then(read_kfd_gpu_arches)
        .flatten();
    let cached = load_verdict(cache);
    // A kept verdict knows no capabilities, so it cannot tell the cards the CUDA 12 engine runs:
    // the CUDA 12 (Legacy) edition waits for `nvidia-smi` instead of starting on the CPU.
    let legacy = legacy_host();
    if let Some(block) =
        cached_old_cards(&linux_nvidia_seen(&gpus), cached.as_ref()).filter(|_| !legacy)
    {
        provisional(linux_blocked_recommendation(
            &block,
            &gpus,
            amd_arches.as_deref(),
            "",
        ));
    }
    // Without lspci, ask nvidia-smi anyway.
    let has_nvidia = lspci.is_none() || gpus.iter().any(|gpu| gpu.vendor == GpuVendor::Nvidia);
    let probe = has_nvidia
        .then(|| probe_nvidia(NVIDIA_SMI_TIMEOUT))
        .flatten();
    let (recommendation, verdict) = recommend_for_linux_host(
        lspci.as_deref(),
        probe.as_ref(),
        cached.as_ref(),
        amd_arches.as_deref(),
        legacy,
    );
    keep_verdict(cache, cached.as_ref(), verdict);
    recommendation
}

#[cfg_attr(not(any(windows, target_os = "linux")), allow(unused_variables))]
fn detect_engine_recommendation(
    cache: Option<&std::path::Path>,
    provisional: &dyn Fn(EngineRecommendation),
) -> EngineRecommendation {
    #[cfg(windows)]
    {
        detect_windows(cache, provisional)
    }
    #[cfg(target_os = "linux")]
    {
        detect_linux(cache, provisional)
    }
    #[cfg(target_os = "macos")]
    {
        EngineRecommendation {
            backend: "mps".into(),
            adapter_name: None,
            cuda_unavailable_reason: None,
        }
    }
    #[cfg(not(any(windows, target_os = "linux", target_os = "macos")))]
    {
        EngineRecommendation {
            backend: "cpu".into(),
            adapter_name: None,
            cuda_unavailable_reason: None,
        }
    }
}

#[cfg(windows)]
mod win_dxgi {
    use std::{ffi::c_void, ptr};

    use super::DxgiAdapter;

    const LOAD_LIBRARY_SEARCH_SYSTEM32: u32 = 0x0000_0800;
    const DXGI_ERROR_NOT_FOUND: i32 = 0x887A_0002_u32 as i32;
    const DXGI_ADAPTER_FLAG_SOFTWARE: u32 = 2;
    const MICROSOFT_VENDOR_ID: u32 = 0x1414;
    const D3D_FEATURE_LEVEL_11_0: i32 = 0xB000;

    #[repr(C)]
    struct Guid {
        data1: u32,
        data2: u16,
        data3: u16,
        data4: [u8; 8],
    }

    // 770aae78-f26f-4dba-a829-253c83d1b387
    const IID_IDXGIFACTORY1: Guid = Guid {
        data1: 0x770a_ae78,
        data2: 0xf26f,
        data3: 0x4dba,
        data4: [0xa8, 0x29, 0x25, 0x3c, 0x83, 0xd1, 0xb3, 0x87],
    };

    // 189819f1-1db6-4b57-be54-1821339b85f7
    const IID_ID3D12DEVICE: Guid = Guid {
        data1: 0x1898_19f1,
        data2: 0x1db6,
        data3: 0x4b57,
        data4: [0xbe, 0x54, 0x18, 0x21, 0x33, 0x9b, 0x85, 0xf7],
    };

    #[repr(C)]
    struct Luid {
        low: u32,
        high: i32,
    }

    #[repr(C)]
    struct DxgiAdapterDesc1 {
        description: [u16; 128],
        vendor_id: u32,
        device_id: u32,
        subsys_id: u32,
        revision: u32,
        dedicated_video_memory: usize,
        dedicated_system_memory: usize,
        shared_system_memory: usize,
        luid: Luid,
        flags: u32,
    }

    #[link(name = "kernel32")]
    extern "system" {
        fn LoadLibraryExW(
            lp_lib_file_name: *const u16,
            h_file: *mut c_void,
            dw_flags: u32,
        ) -> *mut c_void;
        fn GetProcAddress(h_module: *mut c_void, lp_proc_name: *const u8) -> *const c_void;
        fn FreeLibrary(h_lib_module: *mut c_void) -> i32;
    }

    struct LoadedLibrary(*mut c_void);

    impl LoadedLibrary {
        fn system(name: &str) -> Option<Self> {
            let wide: Vec<u16> = name.encode_utf16().chain(std::iter::once(0)).collect();
            // SAFETY: null-terminated UTF-16 DLL name loaded strictly from System32.
            let handle = unsafe {
                LoadLibraryExW(wide.as_ptr(), ptr::null_mut(), LOAD_LIBRARY_SEARCH_SYSTEM32)
            };
            if handle.is_null() {
                None
            } else {
                Some(Self(handle))
            }
        }

        fn symbol(&self, name: &[u8]) -> Option<*const c_void> {
            debug_assert!(name.ends_with(b"\0"));
            // SAFETY: valid module handle and null-terminated ASCII symbol name.
            let address = unsafe { GetProcAddress(self.0, name.as_ptr()) };
            if address.is_null() {
                None
            } else {
                Some(address)
            }
        }
    }

    impl Drop for LoadedLibrary {
        fn drop(&mut self) {
            if !self.0.is_null() {
                // SAFETY: handle returned by LoadLibraryExW.
                unsafe {
                    FreeLibrary(self.0);
                }
            }
        }
    }

    struct ComPtr(*mut c_void);

    impl ComPtr {
        unsafe fn vtable_slot(&self, index: usize) -> *const c_void {
            let vtable = *(self.0 as *const *const *const c_void);
            *vtable.add(index)
        }
    }

    impl Drop for ComPtr {
        fn drop(&mut self) {
            if !self.0.is_null() {
                // SAFETY: slot 2 on every COM interface is IUnknown::Release.
                unsafe {
                    let release: extern "system" fn(*mut c_void) -> u32 =
                        std::mem::transmute(self.vtable_slot(2));
                    release(self.0);
                }
            }
        }
    }

    type CreateDxgiFactory1Fn = extern "system" fn(*const Guid, *mut *mut c_void) -> i32;
    type D3d12CreateDeviceFn =
        extern "system" fn(*mut c_void, i32, *const Guid, *mut *mut c_void) -> i32;
    type EnumAdapters1Fn = extern "system" fn(*mut c_void, u32, *mut *mut c_void) -> i32;
    type GetDesc1Fn = extern "system" fn(*mut c_void, *mut DxgiAdapterDesc1) -> i32;

    pub(super) fn enumerate_adapters() -> Vec<DxgiAdapter> {
        let Some(dxgi) = LoadedLibrary::system("dxgi.dll") else {
            return Vec::new();
        };
        let Some(d3d12) = LoadedLibrary::system("d3d12.dll") else {
            return Vec::new();
        };
        let Some(create_factory_ptr) = dxgi.symbol(b"CreateDXGIFactory1\0") else {
            return Vec::new();
        };
        let Some(create_device_ptr) = d3d12.symbol(b"D3D12CreateDevice\0") else {
            return Vec::new();
        };

        // SAFETY: symbol signatures match Windows SDK dxgi.h / d3d12.h.
        let create_factory: CreateDxgiFactory1Fn =
            unsafe { std::mem::transmute(create_factory_ptr) };
        let create_device: D3d12CreateDeviceFn = unsafe { std::mem::transmute(create_device_ptr) };

        let mut factory_raw = ptr::null_mut();
        if create_factory(&IID_IDXGIFACTORY1, &mut factory_raw) < 0 || factory_raw.is_null() {
            return Vec::new();
        }
        let factory = ComPtr(factory_raw);
        let mut adapters = Vec::new();

        for index in 0..64_u32 {
            let mut adapter_raw = ptr::null_mut();
            // SAFETY: IDXGIFactory1::EnumAdapters1 is COM vtable slot 12.
            let hr = unsafe {
                let enum_adapters: EnumAdapters1Fn = std::mem::transmute(factory.vtable_slot(12));
                enum_adapters(factory.0, index, &mut adapter_raw)
            };
            if hr == DXGI_ERROR_NOT_FOUND {
                break;
            }
            if hr < 0 || adapter_raw.is_null() {
                break;
            }
            let adapter = ComPtr(adapter_raw);
            // SAFETY: DxgiAdapterDesc1 is plain old data; IDXGIAdapter1::GetDesc1 is slot 10.
            let mut desc: DxgiAdapterDesc1 = unsafe { std::mem::zeroed() };
            let desc_hr = unsafe {
                let get_desc: GetDesc1Fn = std::mem::transmute(adapter.vtable_slot(10));
                get_desc(adapter.0, &mut desc)
            };
            if desc_hr < 0 {
                continue;
            }
            let end = desc
                .description
                .iter()
                .position(|&ch| ch == 0)
                .unwrap_or(desc.description.len());
            let name = String::from_utf16_lossy(&desc.description[..end]);
            let is_software = (desc.flags & DXGI_ADAPTER_FLAG_SOFTWARE) != 0
                || desc.vendor_id == MICROSOFT_VENDOR_ID;
            let supports_d3d12 = !is_software
                && create_device(
                    adapter.0,
                    D3D_FEATURE_LEVEL_11_0,
                    &IID_ID3D12DEVICE,
                    ptr::null_mut(),
                ) >= 0;
            adapters.push(DxgiAdapter {
                name,
                vendor_id: desc.vendor_id,
                dedicated_video_memory: desc.dedicated_video_memory as u64,
                is_software,
                supports_d3d12,
            });
        }
        adapters
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::types::DeviceInfo;

    const GIB: u64 = 1024 * 1024 * 1024;

    fn adapter(
        name: &str,
        vendor_id: u32,
        dedicated_video_memory: u64,
        is_software: bool,
        supports_d3d12: bool,
    ) -> DxgiAdapter {
        DxgiAdapter {
            name: name.into(),
            vendor_id,
            dedicated_video_memory,
            is_software,
            supports_d3d12,
        }
    }

    #[test]
    fn formats_directml_and_cuda_notices_for_supported_vendors() {
        let amd = [adapter(
            "AMD Radeon(TM) RX 7900 XT",
            0x1002,
            20 * GIB,
            false,
            true,
        )];
        assert_eq!(
            download_notice_for_adapters(&amd).as_deref(),
            Some(
                "Your AMD Radeon RX 7900 XT can run LocalSR much faster with the DirectML edition."
            )
        );

        let intel = [adapter(
            "Intel(R) Arc(TM) A770 Graphics",
            0x8086,
            16 * GIB,
            false,
            true,
        )];
        assert_eq!(
            download_notice_for_adapters(&intel).as_deref(),
            Some("Your Intel Arc A770 Graphics can run LocalSR much faster with the DirectML edition.")
        );

        let nvidia = [adapter(
            "NVIDIA GeForce RTX 4070",
            0x10DE,
            12 * GIB,
            false,
            true,
        )];
        assert_eq!(
            download_notice_for_adapters(&nvidia).as_deref(),
            Some("Your NVIDIA GeForce RTX 4070 can run LocalSR much faster with the CUDA edition.")
        );
    }

    #[test]
    fn intel_integrated_graphics_get_no_directml_advice() {
        // Lane 278 on a UHD 620: DirectML took 3-4.6x as long as the CPU (Quick 40 s vs 10 s,
        // Photo S 30 s vs 9.8 s, Real-ESRGAN 119 s vs 25.7 s), and the DirectML engine's
        // Automatic then runs on the CPU, so the download would gain nothing.
        for name in [
            "Intel(R) UHD Graphics 620",
            "Intel(R) Iris(R) Xe Graphics",
            "Intel(R) Arc(TM) 140V GPU (16GB)",
        ] {
            let igpu = [adapter(name, 0x8086, 128 * 1024 * 1024, false, true)];
            assert_eq!(download_notice_for_adapters(&igpu), None, "{name}");
            assert_eq!(
                recommend_for_dxgi_adapters(&igpu),
                EngineRecommendation {
                    backend: "cpu".into(),
                    adapter_name: None,
                    cuda_unavailable_reason: None,
                },
                "{name}"
            );
        }
        // A discrete Arc card beside the iGPU keeps the DirectML advice.
        let hybrid = [
            adapter(
                "Intel(R) UHD Graphics 770",
                0x8086,
                128 * 1024 * 1024,
                false,
                true,
            ),
            adapter(
                "Intel(R) Arc(TM) A380 Graphics",
                0x8086,
                6 * GIB,
                false,
                true,
            ),
        ];
        assert_eq!(recommend_for_dxgi_adapters(&hybrid).backend, "directml");
        assert_eq!(
            download_notice_for_adapters(&hybrid).as_deref(),
            Some("Your Intel Arc A380 Graphics can run LocalSR much faster with the DirectML edition.")
        );
        // AMD integrated graphics keep it (not measured slower).
        let amd_apu = [adapter(
            "AMD Radeon(TM) 780M",
            0x1002,
            512 * 1024 * 1024,
            false,
            true,
        )];
        assert_eq!(recommend_for_dxgi_adapters(&amd_apu).backend, "directml");
    }

    #[test]
    fn ranks_discrete_adapters_over_integrated_and_prefers_nvidia_on_tie() {
        let hybrid_nvidia = [
            adapter(
                "Intel(R) UHD Graphics",
                0x8086,
                128 * 1024 * 1024,
                false,
                true,
            ),
            adapter(
                "NVIDIA GeForce RTX 4060 Laptop GPU",
                0x10DE,
                8 * GIB,
                false,
                true,
            ),
        ];
        assert_eq!(
            download_notice_for_adapters(&hybrid_nvidia).as_deref(),
            Some("Your NVIDIA GeForce RTX 4060 Laptop GPU can run LocalSR much faster with the CUDA edition.")
        );

        let hybrid_amd = [
            adapter(
                "Intel(R) Iris(R) Xe Graphics",
                0x8086,
                128 * 1024 * 1024,
                false,
                true,
            ),
            adapter("AMD Radeon RX 7800 XT", 0x1002, 16 * GIB, false, true),
        ];
        assert_eq!(
            download_notice_for_adapters(&hybrid_amd).as_deref(),
            Some(
                "Your AMD Radeon RX 7800 XT can run LocalSR much faster with the DirectML edition."
            )
        );

        let tie = [
            adapter("Intel(R) Graphics", 0x8086, 8 * GIB, false, true),
            adapter("AMD Radeon Graphics", 0x1002, 8 * GIB, false, true),
            adapter("NVIDIA GeForce GPU", 0x10DE, 8 * GIB, false, true),
        ];
        assert_eq!(select_best_adapter(&tie).map(|a| a.vendor_id), Some(0x10DE));
    }

    #[test]
    fn skips_software_non_dx12_and_unknown_vendor_adapters() {
        let adapters = [
            adapter("Microsoft Basic Render Driver", 0x1414, 0, true, true),
            adapter("Legacy Radeon HD", 0x1002, 2 * GIB, false, false),
            adapter("Unknown Adapter", 0x1234, 8 * GIB, false, true),
        ];
        assert_eq!(download_notice_for_adapters(&adapters), None);
        assert_eq!(download_notice_for_adapters(&[]), None);
    }

    #[test]
    fn notice_visibility_respects_platform_edition_capabilities_and_dismissal() {
        let cpu_only = CapabilityInfo {
            devices: vec![DeviceInfo {
                id: "cpu".into(),
                device_type: "cpu".into(),
                name: "CPU".into(),
                ..DeviceInfo::default()
            }],
            ..CapabilityInfo::default()
        };
        let with_directml = CapabilityInfo {
            devices: vec![
                DeviceInfo {
                    id: "directml:0".into(),
                    device_type: "directml".into(),
                    name: "AMD Radeon RX 7900 XT (DirectML)".into(),
                    ..DeviceInfo::default()
                },
                cpu_only.devices[0].clone(),
            ],
            ..CapabilityInfo::default()
        };

        let cuda_rec = EngineRecommendation {
            backend: "cuda".into(),
            adapter_name: Some("NVIDIA GeForce RTX 5070 Ti".into()),
            cuda_unavailable_reason: None,
        };

        assert!(should_show_windows_cpu_notice(
            true, "cpu", "cpu", &cuda_rec, &cpu_only, false
        ));
        assert!(!should_show_windows_cpu_notice(
            true, "cpu", "cpu", &cuda_rec, &cpu_only, true
        ));
        assert!(!should_show_windows_cpu_notice(
            false, "cpu", "cpu", &cuda_rec, &cpu_only, false
        ));
        assert!(!should_show_windows_cpu_notice(
            true, "directml", "directml", &cuda_rec, &cpu_only, false
        ));
        assert!(!should_show_windows_cpu_notice(
            true, "cuda", "cuda", &cuda_rec, &cpu_only, false
        ));
        // The Intel XPU edition never offers a GPU download, even when only its CPU is seen.
        assert!(!should_show_windows_cpu_notice(
            true, "xpu", "xpu", &cuda_rec, &cpu_only, false
        ));

        // Dev builds (empty update_backend) show only after capabilities confirm CPU-only.
        assert!(!should_show_windows_cpu_notice(
            true,
            "",
            "cpu",
            &cuda_rec,
            &CapabilityInfo::detecting(),
            false
        ));
        assert!(should_show_windows_cpu_notice(
            true, "", "cpu", &cuda_rec, &cpu_only, false
        ));
        assert!(!should_show_windows_cpu_notice(
            true,
            "",
            "cpu",
            &cuda_rec,
            &with_directml,
            false
        ));
    }

    #[test]
    fn windows_cpu_build_hides_download_notice_once_recommended_gpu_engine_is_active() {
        let cpu_only = CapabilityInfo {
            devices: vec![DeviceInfo {
                id: "cpu".into(),
                device_type: "cpu".into(),
                name: "CPU".into(),
                ..DeviceInfo::default()
            }],
            ..CapabilityInfo::default()
        };
        let with_device = |device_type: &str, name: &str| CapabilityInfo {
            devices: vec![
                DeviceInfo {
                    id: format!("{device_type}:0"),
                    device_type: device_type.into(),
                    name: name.into(),
                    ..DeviceInfo::default()
                },
                cpu_only.devices[0].clone(),
            ],
            ..CapabilityInfo::default()
        };

        // RTX 5070 Ti on Windows CPU portable build: shown while CPU is active, suppressed as
        // soon as the in-app CUDA engine activates (even before worker capabilities refresh).
        let cuda_rec = EngineRecommendation {
            backend: "cuda".into(),
            adapter_name: Some("NVIDIA GeForce RTX 5070 Ti".into()),
            cuda_unavailable_reason: None,
        };
        assert!(should_show_windows_cpu_notice(
            true, "cpu", "cpu", &cuda_rec, &cpu_only, false
        ));
        assert!(!should_show_windows_cpu_notice(
            true, "cpu", "cuda", &cuda_rec, &cpu_only, false
        ));
        assert!(!should_show_windows_cpu_notice(
            true,
            "cpu",
            "cuda",
            &cuda_rec,
            &with_device("cuda", "NVIDIA GeForce RTX 5070 Ti"),
            false
        ));

        // AMD / discrete Intel GPUs recommend `directml` on Windows: satisfied by `directml`,
        // `rocm`, and `xpu` (both Windows ROCm and Windows XPU carry DirectML beside them).
        let directml_rec = EngineRecommendation {
            backend: "directml".into(),
            adapter_name: Some("AMD Radeon RX 7900 XT".into()),
            cuda_unavailable_reason: None,
        };
        assert!(should_show_windows_cpu_notice(
            true,
            "cpu",
            "cpu",
            &directml_rec,
            &cpu_only,
            false
        ));
        for active in ["directml", "rocm", "xpu"] {
            assert!(
                !should_show_windows_cpu_notice(
                    true,
                    "cpu",
                    active,
                    &directml_rec,
                    &cpu_only,
                    false
                ),
                "expected {active} to satisfy directml recommendation"
            );
            assert!(
                !should_show_windows_cpu_notice(
                    true,
                    "cpu",
                    active,
                    &directml_rec,
                    &with_device(active, "GPU"),
                    false
                ),
                "expected {active} with GPU capability to satisfy directml recommendation"
            );
        }

        // Direct `rocm` / `xpu` recommendations and blocked-CUDA fallback recommendations.
        for backend in ["rocm", "xpu"] {
            let rec = EngineRecommendation {
                backend: backend.into(),
                adapter_name: Some("GPU".into()),
                cuda_unavailable_reason: None,
            };
            assert!(should_show_windows_cpu_notice(
                true, "cpu", "cpu", &rec, &cpu_only, false
            ));
            assert!(!should_show_windows_cpu_notice(
                true, "cpu", backend, &rec, &cpu_only, false
            ));
        }

        let pascal_fallback = EngineRecommendation {
            backend: "directml".into(),
            adapter_name: Some("NVIDIA GeForce GTX 1070".into()),
            cuda_unavailable_reason: Some("Use the DirectML engine on this computer.".into()),
        };
        assert!(should_show_windows_cpu_notice(
            true,
            "cpu",
            "cpu",
            &pascal_fallback,
            &cpu_only,
            false
        ));
        assert!(!should_show_windows_cpu_notice(
            true,
            "cpu",
            "directml",
            &pascal_fallback,
            &cpu_only,
            false
        ));

        let cpu_fallback = EngineRecommendation {
            backend: "cpu".into(),
            adapter_name: Some("GeForce GTX 560".into()),
            cuda_unavailable_reason: Some("Use the CPU engine on this computer.".into()),
        };
        assert!(!should_show_windows_cpu_notice(
            true,
            "cpu",
            "cpu",
            &cpu_fallback,
            &cpu_only,
            false
        ));
    }

    #[test]
    fn windows_engine_recommendation_maps_nvidia_to_cuda_and_amd_or_intel_to_directml() {
        let nvidia = [adapter(
            "NVIDIA GeForce RTX 4070",
            0x10DE,
            12 * GIB,
            false,
            true,
        )];
        assert_eq!(
            recommend_for_dxgi_adapters(&nvidia),
            EngineRecommendation {
                backend: "cuda".into(),
                adapter_name: Some("NVIDIA GeForce RTX 4070".into()),
                cuda_unavailable_reason: None,
            }
        );

        let amd = [adapter(
            "AMD Radeon(TM) RX 7900 XT",
            0x1002,
            20 * GIB,
            false,
            true,
        )];
        assert_eq!(
            recommend_for_dxgi_adapters(&amd),
            EngineRecommendation {
                backend: "directml".into(),
                adapter_name: Some("AMD Radeon RX 7900 XT".into()),
                cuda_unavailable_reason: None,
            }
        );

        let intel = [adapter(
            "Intel(R) Arc(TM) A770 Graphics",
            0x8086,
            16 * GIB,
            false,
            true,
        )];
        assert_eq!(
            recommend_for_dxgi_adapters(&intel),
            EngineRecommendation {
                backend: "directml".into(),
                adapter_name: Some("Intel Arc A770 Graphics".into()),
                cuda_unavailable_reason: None,
            }
        );

        let software_only = [adapter(
            "Microsoft Basic Render Driver",
            0x1414,
            0,
            true,
            true,
        )];
        assert_eq!(
            recommend_for_dxgi_adapters(&software_only),
            EngineRecommendation {
                backend: "cpu".into(),
                adapter_name: None,
                cuda_unavailable_reason: None,
            }
        );
    }

    fn kfd_node(target: u32) -> String {
        format!("cpu_cores_count 0\nsimd_count 120\ngfx_target_version {target}\nvendor_id 4098\n")
    }

    #[test]
    fn kfd_topology_gives_the_gpu_architectures_with_rocms_override() {
        let cpu = "cpu_cores_count 24\ngfx_target_version 0\n".to_string();
        let nodes = [cpu, kfd_node(90006), kfd_node(120000)];
        assert_eq!(
            kfd_gpu_arches(&nodes, None),
            Some(vec!["gfx906".to_string(), "gfx1200".to_string()])
        );
        // RX 6700 XT (gfx1031) is run as gfx1030 when the user sets the override.
        assert_eq!(
            kfd_gpu_arches(&[kfd_node(100301)], Some("10.3.0")),
            Some(vec!["gfx1030".to_string()])
        );
        assert_eq!(
            kfd_gpu_arches(&[kfd_node(100301)], Some("")),
            Some(vec!["gfx1031".to_string()])
        );
        // An override ROCm cannot read means unknown, not a guess.
        assert_eq!(kfd_gpu_arches(&[kfd_node(100301)], Some("ten")), None);
        assert_eq!(gfx_from_target_version(90010), Some("gfx90a".to_string()));
        assert_eq!(gfx_from_target_version(100100), Some("gfx1010".to_string()));
    }

    #[test]
    fn amd_gpus_rocm_has_no_code_for_are_not_advised_the_rocm_engine() {
        let navi10 = "\
0a:00.0 VGA compatible controller [0300]: Advanced Micro Devices, Inc. [AMD/ATI] Navi 10 [Radeon RX 5600 OEM/5600 XT / 5700/5700 XT] [1002:731f] (rev c1)
";
        let cpu = EngineRecommendation {
            backend: "cpu".into(),
            adapter_name: None,
            cuda_unavailable_reason: None,
        };
        for arch in [
            "gfx1010", "gfx1012", "gfx803", "gfx900", "gfx1031", "gfx1032", "gfx1103",
        ] {
            let arches = vec![arch.to_string()];
            let (recommendation, _) =
                recommend_for_linux_outputs(Some(navi10), None, None, Some(&arches));
            assert_eq!(recommendation, cpu, "{arch}");
        }
        for arch in [
            "gfx906", "gfx1030", "gfx1100", "gfx1151", "gfx1200", "gfx1201",
        ] {
            let arches = vec![arch.to_string()];
            let (recommendation, _) =
                recommend_for_linux_outputs(Some(navi10), None, None, Some(&arches));
            assert_eq!(recommendation.backend, "rocm", "{arch}");
        }
        // One supported card is enough; no KFD reading keeps the ROCm advice.
        let mixed = vec!["gfx1010".to_string(), "gfx1100".to_string()];
        let (recommendation, _) =
            recommend_for_linux_outputs(Some(navi10), None, None, Some(&mixed));
        assert_eq!(recommendation.backend, "rocm");
        let (recommendation, _) = recommend_for_linux_outputs(Some(navi10), None, None, None);
        assert_eq!(recommendation.backend, "rocm");
        let (recommendation, _) = recommend_for_linux_outputs(Some(navi10), None, None, Some(&[]));
        assert_eq!(recommendation.backend, "rocm");
        // An NVIDIA card the CUDA engine cannot use beside an RDNA1 card: the CPU, not ROCm.
        let both = format!(
            "{navi10}01:00.0 VGA compatible controller [0300]: NVIDIA Corporation GP104 [GeForce GTX 1070] [10de:1b81] (rev a1)\n"
        );
        let rdna1 = vec!["gfx1010".to_string()];
        let (recommendation, _) = recommend_for_linux_outputs(
            Some(&both),
            Some("NVIDIA GeForce GTX 1070, 6.1, 581.15\n")
                .and_then(smi)
                .as_ref(),
            None,
            Some(&rdna1),
        );
        assert_eq!(recommendation.backend, "cpu");
        assert!(recommendation.cuda_unavailable_reason.is_some());
    }

    #[test]
    fn linux_lspci_and_nvidia_smi_outputs_recommend_expected_backends() {
        let lspci_nvidia = "\
00:02.0 VGA compatible controller [0300]: Intel Corporation Arrow Lake-S [Intel Graphics] [8086:7d67] (rev 06)
01:00.0 VGA compatible controller [0300]: NVIDIA Corporation AD104 [GeForce RTX 4070] [10de:2786] (rev a1)
01:00.1 Audio device [0403]: NVIDIA Corporation AD104 High Definition Audio Controller [10de:22bd] (rev a1)
";
        assert_eq!(
            linux(
                Some(lspci_nvidia),
                Some("NVIDIA GeForce RTX 4070, 8.9, 581.15\n")
            ),
            EngineRecommendation {
                backend: "cuda".into(),
                adapter_name: Some("NVIDIA GeForce RTX 4070".into()),
                cuda_unavailable_reason: None,
            }
        );
        // Without nvidia-smi, falls back to the parsed lspci NVIDIA adapter name.
        assert_eq!(
            linux(Some(lspci_nvidia), None),
            EngineRecommendation {
                backend: "cuda".into(),
                adapter_name: Some("NVIDIA Corporation AD104 [GeForce RTX 4070]".into()),
                cuda_unavailable_reason: None,
            }
        );

        let lspci_amd = "\
03:00.0 Display controller [0380]: Advanced Micro Devices, Inc. [AMD/ATI] Navi 44 [Radeon RX 9060 XT] [1002:7590] (rev c0)
03:00.1 Audio device [0403]: Advanced Micro Devices, Inc. [AMD/ATI] Audio [1002:ab40]
";
        assert_eq!(
            linux(Some(lspci_amd), None),
            EngineRecommendation {
                backend: "rocm".into(),
                adapter_name: Some(
                    "Advanced Micro Devices, Inc. [AMD/ATI] Navi 44 [Radeon RX 9060 XT]".into()
                ),
                cuda_unavailable_reason: None,
            }
        );

        // Non-display NVIDIA/AMD devices (e.g. HDMI audio only) must not trigger CUDA/ROCm.
        let lspci_intel_plus_audio = "\
00:02.0 VGA compatible controller [0300]: Intel Corporation UHD Graphics 770 [8086:4680] (rev 0c)
00:1f.3 Audio device [0403]: Advanced Micro Devices, Inc. [AMD/ATI] Audio [1002:ab40]
";
        assert_eq!(
            linux(Some(lspci_intel_plus_audio), None),
            EngineRecommendation {
                backend: "cpu".into(),
                adapter_name: None,
                cuda_unavailable_reason: None,
            }
        );

        // Missing lspci with working nvidia-smi still recommends CUDA.
        assert_eq!(
            linux(None, Some("NVIDIA GeForce RTX 3080, 8.6, 581.1\n")),
            EngineRecommendation {
                backend: "cuda".into(),
                adapter_name: Some("NVIDIA GeForce RTX 3080".into()),
                cuda_unavailable_reason: None,
            }
        );

        // Missing tools never panic and fall back to CPU.
        assert_eq!(
            linux(None, None),
            EngineRecommendation {
                backend: "cpu".into(),
                adapter_name: None,
                cuda_unavailable_reason: None,
            }
        );
    }

    fn smi(output: &str) -> Option<NvidiaProbe> {
        NvidiaProbe::parse(output, true)
    }

    fn windows(
        adapters: &[DxgiAdapter],
        output: Option<&str>,
        cached: Option<&StoredVerdict>,
    ) -> (EngineRecommendation, Option<StoredVerdict>) {
        recommend_for_windows_outputs(adapters, output.and_then(smi).as_ref(), cached)
    }

    fn linux(lspci: Option<&str>, output: Option<&str>) -> EngineRecommendation {
        linux_with_cache(lspci, output, None).0
    }

    fn linux_with_cache(
        lspci: Option<&str>,
        output: Option<&str>,
        cached: Option<&StoredVerdict>,
    ) -> (EngineRecommendation, Option<StoredVerdict>) {
        recommend_for_linux_outputs(lspci, output.and_then(smi).as_ref(), cached, None)
    }

    fn nvidia_adapter(name: &str) -> DxgiAdapter {
        adapter(name, 0x10DE, 8 * GIB, false, true)
    }

    const GTX_1070: &str = "NVIDIA GeForce GTX 1070";
    const RTX_2080: &str = "NVIDIA GeForce RTX 2080";

    #[test]
    fn pascal_and_volta_use_the_fallback_engine_even_with_a_new_driver() {
        for (name, capability) in [
            ("NVIDIA GeForce GTX 1080 Ti", "6.1"),
            ("NVIDIA Tesla V100", "7.0"),
        ] {
            let output = format!("{name}, {capability}, 580.178.04");
            let (windows, _) = windows(&[nvidia_adapter(name)], Some(&output), None);
            let linux = linux(None, Some(&output));

            for (recommendation, backend, label) in
                [(windows, "directml", "DirectML"), (linux, "cpu", "CPU")]
            {
                assert_eq!(recommendation.backend, backend);
                assert_eq!(recommendation.adapter_name.as_deref(), Some(name));
                let reason = recommendation.cuda_unavailable_reason.unwrap();
                assert!(reason.contains(name) && reason.contains("below compute capability 7.5"));
                assert!(reason.contains(label), "{reason}");
            }
        }
    }

    #[test]
    fn older_nvidia_windows_recommends_directml_with_a_reason() {
        let adapters = [nvidia_adapter(GTX_1070)];
        let (recommendation, _) = windows(
            &adapters,
            Some(" NVIDIA  GeForce GTX 1070 , 6.1 , 472.12 "),
            None,
        );
        assert_eq!(recommendation.backend, "directml");
        assert_eq!(recommendation.adapter_name.as_deref(), Some(GTX_1070));
        let reason = recommendation.cuda_unavailable_reason.unwrap();
        assert!(reason.contains("Your NVIDIA GeForce GTX 1070 is below compute capability 7.5"));
        assert!(!reason.contains("NVIDIA NVIDIA"), "{reason}");
        assert!(reason.contains("DirectML"));

        for output in [
            None,
            Some("NVIDIA GeForce GTX 1070, N/A, 581.15"),
            Some("NVIDIA RTX 2080, 7.5, 581.15"),
            Some("NVIDIA GeForce GTX 1070, 6.1, 581.15\r\nNVIDIA RTX 2080, 7.5, 581.15\r\n"),
            Some("NVIDIA GeForce GTX 1070, 6.1, 581.15\nNVIDIA GPU, N/A, 581.15"),
        ] {
            let (recommendation, _) = windows(&adapters, output, None);
            assert_eq!(recommendation.backend, "cuda", "{output:?}");
            assert!(recommendation.cuda_unavailable_reason.is_none());
        }
        let two_adapters = [adapters[0].clone(), adapters[0].clone()];
        assert_eq!(
            windows(&two_adapters, Some("GTX 1070, 6.1, 581.15"), None)
                .0
                .backend,
            "cuda"
        );
    }

    #[test]
    fn the_reason_names_every_old_card_once() {
        let adapters = [
            nvidia_adapter(GTX_1070),
            nvidia_adapter("NVIDIA GeForce GTX 960"),
        ];
        let (recommendation, _) = windows(
            &adapters,
            Some("NVIDIA GeForce GTX 1070, 6.1, 472.12\nNVIDIA GeForce GTX 960, 5.2, 472.12\n"),
            None,
        );
        let reason = recommendation.cuda_unavailable_reason.unwrap();
        assert!(
            reason.starts_with(
                "Your NVIDIA GeForce GTX 1070 and NVIDIA GeForce GTX 960 are below compute capability 7.5"
            ),
            "{reason}"
        );
        // A name without the vendor gets it once.
        let (recommendation, _) = windows(
            &[nvidia_adapter("Tesla K80")],
            Some("Tesla K80, 3.7, 470.1\n"),
            None,
        );
        assert!(recommendation
            .cuda_unavailable_reason
            .unwrap()
            .starts_with("Your NVIDIA Tesla K80 is below"));
    }

    #[test]
    fn nvidia_rows_parse_with_and_without_the_compute_capability() {
        let probe = smi(" GTX 1070 , 6.1 , 472.12 \n Tesla V100, 7.0, 472.12\n").unwrap();
        assert_eq!(probe.cards.len(), 2);
        assert_eq!(probe.cards[0].name, "GTX 1070");
        assert_eq!(probe.cards[0].capability, Some((6, 1)));
        assert_eq!(probe.cards[0].driver.as_deref(), Some("472.12"));
        assert_eq!(probe.driver_major(), Some(472));
        assert_eq!(
            smi("GTX 1070, N/A, 472.12").unwrap().cards[0].capability,
            None
        );
        assert_eq!(smi("GTX 1070, 6.1"), None);
        assert_eq!(smi(""), None);
        let names = NvidiaProbe::parse("GeForce GTX 560, 340.108\n", false).unwrap();
        assert_eq!(names.cards[0].name, "GeForce GTX 560");
        assert_eq!(names.cards[0].capability, None);
        assert_eq!(names.driver_major(), Some(340));
    }

    #[test]
    fn old_nvidia_recommends_cpu_on_linux_and_rocm_beside_an_amd_card() {
        let output = Some(" NVIDIA GeForce GTX 1070 , 6.1 , 535.1\n");
        let recommendation = linux(None, output);
        assert_eq!(recommendation.backend, "cpu");
        let reason = recommendation.cuda_unavailable_reason.unwrap();
        assert!(
            reason.contains("CPU engine (slower than a graphics card)"),
            "{reason}"
        );

        let lspci = "\
01:00.0 VGA compatible controller [0300]: NVIDIA Corporation GP104 [GeForce GTX 1070] [10de:1b81] (rev a1)
03:00.0 Display controller [0380]: Advanced Micro Devices, Inc. [AMD/ATI] Navi 44 [Radeon RX 9060 XT] [1002:7590] (rev c0)
";
        let recommendation = linux(Some(lspci), output);
        assert_eq!(recommendation.backend, "rocm");
        assert_eq!(
            recommendation.adapter_name.as_deref(),
            Some("Advanced Micro Devices, Inc. [AMD/ATI] Navi 44 [Radeon RX 9060 XT]")
        );
        let reason = recommendation.cuda_unavailable_reason.unwrap();
        assert!(reason.contains("GeForce GTX 1070") && reason.contains("ROCm engine"));
    }

    #[test]
    fn linux_with_several_cards_and_an_integrated_one() {
        let lspci_two_nvidia = "\
00:02.0 VGA compatible controller [0300]: Intel Corporation UHD Graphics 770 [8086:4680] (rev 0c)
01:00.0 VGA compatible controller [0300]: NVIDIA Corporation GP104 [GeForce GTX 1070] [10de:1b81] (rev a1)
02:00.0 VGA compatible controller [0300]: NVIDIA Corporation TU104 [GeForce RTX 2080] [10de:1e82] (rev a1)
";
        // Old card beside a Turing card, and beside an iGPU only: the RTX keeps CUDA,
        // the old card with an iGPU gets the CPU.
        let mixed = "NVIDIA GeForce GTX 1070, 6.1, 581.15\nNVIDIA GeForce RTX 2080, 7.5, 581.15\n";
        assert_eq!(linux(Some(lspci_two_nvidia), Some(mixed)).backend, "cuda");
        let lspci_igpu_old = "\
00:02.0 VGA compatible controller [0300]: Intel Corporation UHD Graphics 770 [8086:4680] (rev 0c)
01:00.0 VGA compatible controller [0300]: NVIDIA Corporation GP104 [GeForce GTX 1070] [10de:1b81] (rev a1)
";
        let old = "NVIDIA GeForce GTX 1070, 6.1, 535.1\n";
        assert_eq!(linux(Some(lspci_igpu_old), Some(old)).backend, "cpu");
        // nvidia-smi lists one of the two NVIDIA cards lspci sees: the other is unknown.
        let one_of_two = "NVIDIA GeForce GTX 1070, 6.1, 581.15\n";
        assert_eq!(
            linux(Some(lspci_two_nvidia), Some(one_of_two)).backend,
            "cuda"
        );
        // lspci missing: the names alone decide.
        assert_eq!(linux(None, Some(old)).backend, "cpu");
    }

    #[test]
    fn a_driver_older_than_580_gets_an_update_reason() {
        // Turing card, driver 535: CUDA 13 cannot start, and the card is not the problem.
        let rtx = "NVIDIA GeForce RTX 2080, 7.5, 535.183.01\n";
        let recommendation = linux(None, Some(rtx));
        assert_eq!(recommendation.backend, "cpu");
        let reason = recommendation.cuda_unavailable_reason.unwrap();
        assert!(reason.contains("535.183.01"), "{reason}");
        assert!(reason.contains("Update your NVIDIA driver"), "{reason}");
        let (recommendation, store) = windows(
            &[nvidia_adapter(RTX_2080)],
            Some("NVIDIA GeForce RTX 2080, 7.5, 576.80\n"),
            None,
        );
        assert_eq!(recommendation.backend, "directml");
        assert!(recommendation
            .cuda_unavailable_reason
            .unwrap()
            .contains("Update your NVIDIA driver"));
        assert!(
            !store.unwrap().old,
            "a driver verdict is never kept as an old card"
        );
        // 580 and newer are fine.
        for driver in ["580.65.06", "581.15", "595.1"] {
            let output = format!("NVIDIA GeForce RTX 2080, 7.5, {driver}\n");
            assert_eq!(linux(None, Some(&output)).backend, "cuda", "{driver}");
        }
        // A driver too old to know compute_cap answers the names-and-driver query only.
        let names = NvidiaProbe::parse("GeForce GTX 560, 340.108\n", false);
        let (recommendation, _) = recommend_for_linux_outputs(None, names.as_ref(), None, None);
        assert_eq!(recommendation.backend, "cpu");
        assert!(recommendation
            .cuda_unavailable_reason
            .unwrap()
            .contains("Update your NVIDIA driver"));
        let names = NvidiaProbe::parse("NVIDIA GeForce RTX 3080, 585.1\n", false);
        let (recommendation, _) = recommend_for_linux_outputs(None, names.as_ref(), None, None);
        assert_eq!(recommendation.backend, "cuda");
        assert_eq!(
            recommendation.adapter_name.as_deref(),
            Some("NVIDIA GeForce RTX 3080")
        );
    }

    #[test]
    fn a_failed_probe_repeats_the_last_verdict_for_the_same_cards_only() {
        let adapters = [nvidia_adapter(GTX_1070)];
        let (first, verdict) = windows(
            &adapters,
            Some("NVIDIA GeForce GTX 1070, 6.1, 472.12\n"),
            None,
        );
        assert_eq!(first.backend, "directml");
        let verdict = verdict.unwrap();
        assert!(verdict.old);
        assert_eq!(verdict.driver.as_deref(), Some("472.12"));

        // The cold-start timeout: same card, no answer -> still DirectML, not CUDA.
        let (again, kept) = windows(&adapters, None, Some(&verdict));
        assert_eq!(again, first);
        assert_eq!(kept, None);
        // Windows lists a different card (or none): the verdict is not used.
        assert_eq!(
            windows(&[nvidia_adapter(RTX_2080)], None, Some(&verdict))
                .0
                .backend,
            "cuda"
        );
        assert_eq!(
            windows(
                &[nvidia_adapter(GTX_1070), nvidia_adapter(RTX_2080)],
                None,
                Some(&verdict)
            )
            .0
            .backend,
            "cuda"
        );
        assert_eq!(windows(&[], None, Some(&verdict)).0.backend, "cpu");
        // A fresh answer beats the kept one: the old card was replaced by an RTX that
        // Windows names the same way is impossible, but a fresh "supported" is final.
        let (fresh, kept) = windows(
            &adapters,
            Some("NVIDIA GeForce GTX 1070, 7.5, 581.15\n"),
            Some(&verdict),
        );
        assert_eq!(fresh.backend, "cuda");
        assert!(!kept.unwrap().old);
        // A kept "supported" verdict never blocks anything.
        let supported = StoredVerdict {
            old: false,
            ..verdict.clone()
        };
        assert_eq!(windows(&adapters, None, Some(&supported)).0.backend, "cuda");
        // A names-and-driver answer (no capability) also falls back on the kept verdict.
        let names = NvidiaProbe::parse("NVIDIA GeForce GTX 1070, 472.12\n", false);
        let (again, _) = recommend_for_windows_outputs(&adapters, names.as_ref(), Some(&verdict));
        assert_eq!(again.backend, "directml");
    }

    #[test]
    fn fermi_without_direct3d_12_recommends_cpu_with_reason_and_keeps_amd_igpu_directml() {
        let fermi_only = [adapter("NVIDIA GeForce GTX 560", 0x10DE, GIB, false, false)];
        // Both with compute capability (2.1) and on an older driver that only answers
        // name+driver, Fermi lacks Direct3D 12 and must fall back to CPU with a reason.
        let (recommendation, verdict) =
            windows(&fermi_only, Some("GeForce GTX 560, 2.1, 391.35\n"), None);
        assert_eq!(recommendation.backend, "cpu");
        assert_eq!(
            recommendation.adapter_name.as_deref(),
            Some("GeForce GTX 560")
        );
        let reason = recommendation.cuda_unavailable_reason.as_deref().unwrap();
        assert!(reason.contains("Direct3D 12"), "{reason}");
        assert!(reason.contains("DirectML"), "{reason}");
        assert!(reason.contains("CPU"), "{reason}");

        // Cached Fermi verdict on a subsequent cold start where nvidia-smi fails stays CPU.
        let (cached_rec, _) = windows(&fermi_only, None, verdict.as_ref());
        assert_eq!(cached_rec.backend, "cpu");
        assert!(cached_rec
            .cuda_unavailable_reason
            .as_deref()
            .is_some_and(|text| text.contains("Direct3D 12")));

        let legacy_probe = NvidiaProbe::parse("GeForce GTX 560, 391.35\n", false);
        let (legacy_rec, _) =
            recommend_for_windows_outputs(&fermi_only, legacy_probe.as_ref(), None);
        assert_eq!(legacy_rec.backend, "cpu");
        assert!(legacy_rec
            .cuda_unavailable_reason
            .as_deref()
            .is_some_and(|text| text.contains("Direct3D 12")));

        // An Intel integrated GPU beside it runs DirectML slower than the CPU (lane 278), so
        // the CPU engine is advised, without claiming that DirectML cannot run.
        let fermi_plus_igpu = [
            adapter(
                "Intel(R) UHD Graphics 630",
                0x8086,
                128 * 1024 * 1024,
                false,
                true,
            ),
            fermi_only[0].clone(),
        ];
        let (hybrid_rec, _) = windows(
            &fermi_plus_igpu,
            Some("GeForce GTX 560, 2.1, 391.35\n"),
            None,
        );
        assert_eq!(hybrid_rec.backend, "cpu");
        let reason = hybrid_rec.cuda_unavailable_reason.as_deref().unwrap();
        assert!(reason.contains("CPU engine"), "{reason}");
        assert!(!reason.contains("Direct3D 12"), "{reason}");

        // A Direct3D 12 AMD GPU beside it still runs DirectML.
        let fermi_plus_amd = [
            adapter(
                "AMD Radeon(TM) 780M",
                0x1002,
                512 * 1024 * 1024,
                false,
                true,
            ),
            fermi_only[0].clone(),
        ];
        let (amd_rec, _) = windows(
            &fermi_plus_amd,
            Some("GeForce GTX 560, 2.1, 391.35\n"),
            None,
        );
        assert_eq!(amd_rec.backend, "directml");
        assert_eq!(amd_rec.adapter_name.as_deref(), Some("AMD Radeon 780M"));
    }

    #[test]
    fn kepler_recommends_directml_only_when_driver_supports_direct3d_12() {
        let kepler_with_d3d12 = [nvidia_adapter("NVIDIA GeForce GTX 760")];
        let (rec_470, _) = windows(
            &kepler_with_d3d12,
            Some("NVIDIA GeForce GTX 760, 3.0, 472.12\n"),
            None,
        );
        assert_eq!(rec_470.backend, "directml");
        assert_eq!(
            rec_470.adapter_name.as_deref(),
            Some("NVIDIA GeForce GTX 760")
        );
        assert!(rec_470
            .cuda_unavailable_reason
            .as_deref()
            .is_some_and(|text| text.contains("DirectML")));

        // Older pre-WDDM 2.0 driver without Direct3D 12 falls back to CPU.
        let kepler_no_d3d12 = [adapter(
            "NVIDIA GeForce GTX 760",
            0x10DE,
            2 * GIB,
            false,
            false,
        )];
        let old_probe = NvidiaProbe::parse("NVIDIA GeForce GTX 760, 340.108\n", false);
        let (rec_old, _) =
            recommend_for_windows_outputs(&kepler_no_d3d12, old_probe.as_ref(), None);
        assert_eq!(rec_old.backend, "cpu");
        let old_reason = rec_old.cuda_unavailable_reason.as_deref().unwrap();
        assert!(old_reason.contains("Direct3D 12"), "{old_reason}");
        assert!(old_reason.contains("CPU"), "{old_reason}");

        // Post-470 driver without Direct3D 12 support also falls back to CPU.
        let (rec_new_no_d3d12, _) = windows(
            &kepler_no_d3d12,
            Some("NVIDIA GeForce GTX 760, 3.0, 535.1\n"),
            None,
        );
        assert_eq!(rec_new_no_d3d12.backend, "cpu");
        let new_reason = rec_new_no_d3d12.cuda_unavailable_reason.as_deref().unwrap();
        assert!(new_reason.contains("Direct3D 12"), "{new_reason}");
        assert!(new_reason.contains("CPU"), "{new_reason}");
    }

    #[test]
    fn maxwell_and_pascal_cards_still_recommend_directml() {
        for (name, cap, driver) in [
            ("NVIDIA GeForce GTX 960", "5.2", "472.12"),
            ("NVIDIA GeForce GTX 1070", "6.1", "535.1"),
        ] {
            let adapters = [nvidia_adapter(name)];
            let output = format!("{name}, {cap}, {driver}\n");
            let (recommendation, _) = windows(&adapters, Some(&output), None);
            assert_eq!(recommendation.backend, "directml", "{name}");
            assert_eq!(recommendation.adapter_name.as_deref(), Some(name));
            assert!(recommendation
                .cuda_unavailable_reason
                .as_deref()
                .is_some_and(|text| text.contains("DirectML")));
        }
    }

    #[test]
    fn amd_and_intel_without_direct3d_12_recommend_cpu_with_reason() {
        for (name, vendor_id) in [
            ("AMD Radeon(TM) HD 6850", 0x1002_u32),
            ("Intel(R) HD Graphics 3000", 0x8086_u32),
        ] {
            let adapters = [
                adapter("Microsoft Basic Render Driver", 0x1414, 0, true, true),
                adapter(name, vendor_id, GIB, false, false),
            ];
            let (recommendation, _) = windows(&adapters, None, None);
            assert_eq!(recommendation.backend, "cpu", "{name}");
            assert_eq!(
                recommendation.adapter_name.as_deref(),
                Some(clean_adapter_name(name).as_str())
            );
            let reason = recommendation.cuda_unavailable_reason.as_deref().unwrap();
            assert!(reason.contains("Direct3D 12"), "{reason}");
            assert!(reason.contains("DirectML"), "{reason}");
            assert!(reason.contains("CPU"), "{reason}");
        }

        // A second D3D12-capable GPU beside a legacy one keeps DirectML.
        let mixed = [
            adapter(
                "Intel(R) HD Graphics 3000",
                0x8086,
                128 * 1024 * 1024,
                false,
                false,
            ),
            adapter("AMD Radeon RX 7800 XT", 0x1002, 16 * GIB, false, true),
        ];
        let (mixed_rec, _) = windows(&mixed, None, None);
        assert_eq!(mixed_rec.backend, "directml");
        assert_eq!(
            mixed_rec.adapter_name.as_deref(),
            Some("AMD Radeon RX 7800 XT")
        );
        assert_eq!(mixed_rec.cuda_unavailable_reason, None);
    }

    #[test]
    fn probe_failure_keeps_existing_windows_behaviour() {
        let gtx = [nvidia_adapter(GTX_1070)];
        let (no_probe, _) = windows(&gtx, None, None);
        assert_eq!(no_probe.backend, "cuda");
        assert_eq!(no_probe.adapter_name.as_deref(), Some(GTX_1070));
        assert_eq!(no_probe.cuda_unavailable_reason, None);

        let (empty_probe, _) = windows(&[], None, None);
        assert_eq!(
            empty_probe,
            EngineRecommendation {
                backend: "cpu".into(),
                adapter_name: None,
                cuda_unavailable_reason: None,
            }
        );
    }

    #[test]
    fn the_last_verdict_is_kept_in_a_file_and_read_back() {
        let directory = tempfile::tempdir().unwrap();
        let file = directory.path().join(VERDICT_FILE);
        assert_eq!(load_verdict(Some(&file)), None);
        let verdict = StoredVerdict {
            seen: vec![GTX_1070.into()],
            cards: vec![GTX_1070.into()],
            driver: Some("472.12".into()),
            old: true,
            cuda12: false,
        };
        keep_verdict(Some(&file), None, Some(verdict.clone()));
        assert_eq!(load_verdict(Some(&file)), Some(verdict.clone()));
        // Nothing to keep, or no place to keep it, changes nothing.
        keep_verdict(Some(&file), Some(&verdict), None);
        keep_verdict(None, None, Some(verdict.clone()));
        assert_eq!(load_verdict(Some(&file)), Some(verdict));
        // A damaged file is "no verdict".
        std::fs::write(&file, b"{not json").unwrap();
        assert_eq!(load_verdict(Some(&file)), None);
    }

    #[test]
    fn a_verdict_kept_before_the_cuda_12_edition_reads_back_without_its_clause() {
        let lspci = "01:00.0 VGA compatible controller [0300]: NVIDIA Corporation GP104 [GeForce GTX 1070] [10de:1b81] (rev a1)\n";
        let (fresh, verdict) = linux_with_cache(
            Some(lspci),
            Some("NVIDIA GeForce GTX 1070, 6.1, 535.1\n"),
            None,
        );
        let verdict = verdict.unwrap();
        assert!(verdict.old && verdict.cuda12);
        assert!(fresh
            .cuda_unavailable_reason
            .as_deref()
            .unwrap()
            .contains("; LocalSR's CUDA 12 (Legacy) AppImage runs it."));
        // The same verdict as an older LocalSR kept it, without the field.
        let mut older = serde_json::to_value(&verdict).unwrap();
        older.as_object_mut().unwrap().remove("cuda12");
        let directory = tempfile::tempdir().unwrap();
        let file = directory.path().join(VERDICT_FILE);
        std::fs::write(&file, older.to_string()).unwrap();
        let kept = load_verdict(Some(&file)).unwrap();
        assert!(kept.old && !kept.cuda12);
        let (replayed, _) = linux_with_cache(Some(lspci), None, Some(&kept));
        assert_eq!(replayed.backend, "cpu");
        let reason = replayed.cuda_unavailable_reason.unwrap();
        assert!(!reason.contains("CUDA 12"), "{reason}");
    }

    #[test]
    fn linux_failed_probe_repeats_the_last_verdict_for_the_same_cards() {
        let lspci = "01:00.0 VGA compatible controller [0300]: NVIDIA Corporation GP104 [GeForce GTX 1070] [10de:1b81] (rev a1)\n";
        let (first, verdict) = linux_with_cache(
            Some(lspci),
            Some("NVIDIA GeForce GTX 1070, 6.1, 535.1\n"),
            None,
        );
        assert_eq!(first.backend, "cpu");
        let (again, _) = linux_with_cache(Some(lspci), None, verdict.as_ref());
        assert_eq!(again, first);
        // Without a verdict the old behaviour holds: CUDA from the lspci name.
        assert_eq!(linux_with_cache(Some(lspci), None, None).0.backend, "cuda");
    }

    #[test]
    fn the_platform_detections_run_without_the_tools_and_keep_nothing_then() {
        // lspci, nvidia-smi and DXGI are not all here (or not NVIDIA): no panic, an answer.
        let directory = tempfile::tempdir().unwrap();
        let file = directory.path().join(VERDICT_FILE);
        let none = |_: EngineRecommendation| {};
        let linux = detect_linux(Some(&file), &none);
        let windows = detect_windows(Some(&file), &none);
        assert!(!linux.backend.is_empty());
        assert!(!windows.backend.is_empty());
        // A verdict is kept only from a probe that worked: where nvidia-smi gives nothing,
        // neither detection may have written one.
        if probe_nvidia(NVIDIA_SMI_TIMEOUT).is_none() {
            assert!(!file.exists(), "a verdict was kept without a working probe");
        }
    }

    fn legacy(lspci: Option<&str>, output: Option<&str>) -> EngineRecommendation {
        recommend_for_linux_host(lspci, output.and_then(smi).as_ref(), None, None, true).0
    }

    #[test]
    fn linux_pascal_and_volta_are_pointed_to_the_cuda_12_legacy_appimage() {
        // Main CUDA and CPU editions: the engine to use here stays the CPU (or ROCm) one, and
        // the reason names the AppImage that runs these cards on the graphics card.
        for (output, cards) in [
            ("NVIDIA GeForce GTX 1080, 6.1, 580.105.08\n", "it"),
            ("Tesla P100-PCIE-16GB, 6.0, 535.247.01\n", "it"),
            ("Tesla V100-SXM2-16GB, 7.0, 570.86.15\n", "it"),
            (
                "NVIDIA GeForce GTX 1080, 6.1, 580.105.08\nNVIDIA TITAN V, 7.0, 580.105.08\n",
                "them",
            ),
        ] {
            let recommendation = linux(None, Some(output));
            assert_eq!(recommendation.backend, "cpu", "{output}");
            let reason = recommendation.cuda_unavailable_reason.unwrap();
            assert!(reason.contains("below compute capability 7.5"), "{reason}");
            assert!(
                reason.contains(&format!(
                    "; LocalSR's CUDA 12 (Legacy) AppImage runs {cards}. Use the CPU engine"
                )),
                "{reason}"
            );
        }
        // Not for cards the CUDA 12 build cannot run either, nor below its driver floor (525).
        for output in [
            "Tesla K80, 3.7, 470.256.02\n",
            "NVIDIA GeForce GTX 960, 5.2, 580.105.08\n",
            "NVIDIA GeForce GTX 1080, 6.1, 470.256.02\n",
        ] {
            let reason = linux(None, Some(output)).cuda_unavailable_reason.unwrap();
            assert!(!reason.contains("CUDA 12"), "{reason}");
        }
    }

    #[test]
    fn the_cuda_12_legacy_appimage_runs_pascal_and_volta_and_points_newer_cards_to_cuda() {
        // Pascal and Volta: its own engine, explained against the main CUDA engine's floor.
        for output in [
            "NVIDIA GeForce GTX 1080 Ti, 6.1, 580.105.08\n",
            "Tesla P100-PCIE-16GB, 6.0, 535.247.01\n",
            "Tesla V100-SXM2-16GB, 7.0, 525.60.13\n",
        ] {
            let recommendation = legacy(None, Some(output));
            assert_eq!(recommendation.backend, "cuda12", "{output}");
            let reason = recommendation.cuda_unavailable_reason.unwrap();
            assert!(reason.contains("below compute capability 7.5"), "{reason}");
            assert!(
                reason.ends_with("Use the NVIDIA CUDA 12 engine on this computer."),
                "{reason}"
            );
            assert!(!reason.contains("AppImage"), "{reason}");
        }
        // Turing and newer: the main CUDA engine is the one for them.
        let rtx = legacy(None, Some("NVIDIA GeForce RTX 3080, 8.6, 580.105.08\n"));
        assert_eq!(rtx.backend, "cuda");
        assert!(rtx.cuda_unavailable_reason.is_none());
        // ... unless their driver is too old for CUDA 13 but new enough for CUDA 12.
        let old_driver = legacy(None, Some("NVIDIA GeForce RTX 3080, 8.6, 550.144.03\n"));
        assert_eq!(old_driver.backend, "cuda12");
        let reason = old_driver.cuda_unavailable_reason.unwrap();
        assert!(reason.contains("older than 580"), "{reason}");
        assert!(
            reason.ends_with("or use the NVIDIA CUDA 12 engine on this computer."),
            "{reason}"
        );
        // Below what CUDA 12 runs (Maxwell, Kepler) or its driver floor: the CPU engine.
        let kepler = legacy(None, Some("Tesla K80, 3.7, 535.247.01\n"));
        assert_eq!(kepler.backend, "cpu");
        assert!(kepler
            .cuda_unavailable_reason
            .unwrap()
            .contains("CPU engine"));
        let driver = legacy(None, Some("NVIDIA GeForce GTX 1080, 6.1, 470.256.02\n"));
        assert_eq!(driver.backend, "cpu");
        let reason = driver.cuda_unavailable_reason.unwrap();
        assert!(
            reason.contains("(470.256.02) is older than 525"),
            "{reason}"
        );
        // With an AMD card beside a Kepler card, ROCm as before.
        let lspci = "\
01:00.0 VGA compatible controller [0300]: NVIDIA Corporation GK210GL [Tesla K80] [10de:102d] (rev a1)
03:00.0 Display controller [0380]: Advanced Micro Devices, Inc. [AMD/ATI] Navi 44 [Radeon RX 9060 XT] [1002:7590] (rev c0)
";
        assert_eq!(
            legacy(Some(lspci), Some("Tesla K80, 3.7, 535.247.01\n")).backend,
            "rocm"
        );
    }

    #[test]
    fn the_engine_recommendation_never_waits_for_the_probe_in_the_window_state() {
        // The window's state reads what is known (the placeholder at worst) and returns.
        let started = std::time::Instant::now();
        let _ = engine_recommendation_now();
        assert!(started.elapsed() < std::time::Duration::from_secs(1));
        // The deciding callers get a final answer (this host's engine).
        let settled = engine_recommendation();
        assert!(!settled.backend.is_empty());
        assert_eq!(engine_recommendation_settled(), Some(settled));
    }

    #[test]
    fn linux_tool_runner_handles_missing_binary_and_timeouts_without_panicking() {
        assert_eq!(
            run_tool_with_timeout(
                "definitely-missing-localsr-tool-xyz",
                &[],
                std::time::Duration::from_millis(200)
            ),
            None
        );
        #[cfg(unix)]
        assert_eq!(
            run_tool_with_timeout("sleep", &["5"], std::time::Duration::from_millis(80)),
            None
        );
    }
}
