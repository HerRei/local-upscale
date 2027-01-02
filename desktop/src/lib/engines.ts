import { backendDetail } from './backendText';
import { formatBytes } from './format';
import { formatList, translate, type Translator } from './i18n';
import { plainError } from './plainError';
import type {
  CapabilityInfo,
  EngineCatalogEntry,
  EngineManagerSnapshot,
  FeedUnreachableError,
  InstalledEngine,
  UiSettings,
} from './types';

const BACKEND_RANK: Record<string, number> = {
  cuda: 0,
  cuda12: 1,
  rocm: 2,
  xpu: 3,
  directml: 4,
  qnn: 5,
  mps: 6,
  cpu: 7,
};

/**
 * Whether an NVIDIA engine may not run on this computer (the host's `nvidia_backend_blocked`):
 * with the main CUDA engine ruled out, only the engine recommended instead runs, which is the
 * CUDA 12 (Legacy) engine on the Pascal and Volta cards its edition runs.
 */
export function nvidiaEngineBlocked(engines: EngineManagerSnapshot, backend: string): boolean {
  return (
    (backend === 'cuda' || backend === 'cuda12') &&
    Boolean(engines.recommendation.cuda_unavailable_reason) &&
    engines.recommendation.backend !== backend
  );
}

export interface EngineOffer {
  backend: string;
  adapterName: string;
  shortName: string;
  sizeText: string;
  currentEngine?: string;
  message: string;
}

/** Whether an installed engine can be chosen and run now (the host's `InstalledEngine::usable`). */
export function engineUsable(item: InstalledEngine | undefined): boolean {
  return Boolean(item && !item.needs_reinstall && !item.awaiting_file_list);
}

export interface EngineListRow {
  backend: string;
  label: string;
  installedEntry: InstalledEngine | undefined;
  catalogEntry: EngineCatalogEntry | undefined;
  installed: boolean;
  active: boolean;
  bundled: boolean;
  removable: boolean;
  recommended: boolean;
  unavailable: boolean;
  sizeBytes: number;
  /** The row's engine waits for its file list while the engine that came with the app runs. */
  bundledRunsMeanwhile: boolean;
}

export function engineDisplayName(backend: string): string {
  switch (backend) {
    case 'cpu':
      return 'CPU';
    case 'directml':
      return 'DirectML';
    case 'cuda':
      return 'NVIDIA CUDA';
    case 'cuda12':
      return 'NVIDIA CUDA 12';
    case 'rocm':
      return 'AMD ROCm';
    case 'xpu':
      return 'Intel XPU';
    case 'qnn':
      return 'Snapdragon (QNN)';
    case 'mps':
      return 'Apple Silicon (MPS)';
    default:
      return backend ? backend.toUpperCase() : 'CPU';
  }
}

export function engineShortName(backend: string): string {
  switch (backend) {
    case 'cuda':
      return 'NVIDIA';
    case 'cuda12':
      return 'NVIDIA CUDA 12';
    case 'rocm':
      return 'AMD';
    case 'directml':
      return 'DirectML';
    case 'qnn':
      return 'Snapdragon';
    default:
      return engineDisplayName(backend);
  }
}

export function isGpuBackend(backend: string): boolean {
  return (
    backend === 'cuda' ||
    backend === 'cuda12' ||
    backend === 'rocm' ||
    backend === 'xpu' ||
    backend === 'directml'
  );
}

/**
 * The engine card's offer. First, a portable copy whose data folder came from another
 * version: this version's engine of the kind the folder brought (`offer_after_move`), as an
 * in-app update would have brought it. Then a copy with no engine at all, the Windows CUDA
 * zip on its first start: its own engine. Then the first start's offer of the graphics card's
 * engine. Not now ends each of them.
 */
export function recommendedEngineOffer(
  engines: EngineManagerSnapshot | undefined,
  settings: UiSettings,
  tr: Translator = translate,
): EngineOffer | null {
  if (!engines || !engines.supported || engines.managed_by_store) return null;
  if (settings.privacy_choice_made === false) return null;
  // Windows on ARM ships a single Snapdragon (QNN) engine holding CPU and Qualcomm Hexagon NPU.
  if (
    engines.bundled_backend === 'qnn' ||
    engines.active_backend === 'qnn' ||
    engines.installed.some((item) => item.backend === 'qnn')
  ) {
    return null;
  }
  const unavailableReason = engines.recommendation.cuda_unavailable_reason;
  const moved = engines.offer_after_move ?? '';
  if (
    isGpuBackend(moved) &&
    !nvidiaEngineBlocked(engines, moved) &&
    !engines.catalog.some((entry) => entry.backend === moved && entry.installed)
  ) {
    return engineOffer(
      engines,
      moved,
      ({ shortName, sizeText }) =>
        sizeText
          ? tr('engine.offer.afterMoveWithSize', { engine: shortName, size: sizeText })
          : tr('engine.offer.afterMove', { engine: shortName }),
      tr,
    );
  }
  if (settings.gpu_download_notice_dismissed) return null;
  const carriesDirectml =
    engines.bundled_backend === 'rocm' ||
    engines.active_backend === 'rocm' ||
    engines.bundled_backend === 'xpu' ||
    engines.active_backend === 'xpu';
  if (unavailableReason) {
    const backend = engines.recommendation.backend;
    // The Windows ROCm and Intel XPU engines carry DirectML themselves, for the GPUs their own
    // route cannot serve.
    if (backend === 'directml' && carriesDirectml) return null;
    // The CUDA 12 (Legacy) edition recommends the engine it comes with.
    const installed =
      engines.bundled_backend === backend ||
      engines.installed.some(
        (item) => item.backend === backend && (engineUsable(item) || item.awaiting_file_list),
      );
    return installed
      ? null
      : engineOffer(engines, backend, () => backendDetail(unavailableReason, tr), tr);
  }
  // An engine that waits for its file list has its own row, with Check again and Download.
  if (
    isGpuBackend(engines.bundled_backend) &&
    !engines.installed.some((item) => engineUsable(item) || item.awaiting_file_list)
  ) {
    return engineOffer(
      engines,
      engines.bundled_backend,
      ({ shortName, sizeText }) =>
        sizeText
          ? tr('engine.offer.missingWithSize', { engine: shortName, size: sizeText })
          : tr('engine.offer.missing', { engine: shortName }),
      tr,
    );
  }
  const backend = engines.recommendation.backend;
  if (!isGpuBackend(backend)) return null;
  if (engines.installed.some((item) => item.backend === backend)) return null;
  // The Windows ROCm and Intel XPU engines carry DirectML themselves, for the GPUs their own
  // route cannot serve.
  if (backend === 'directml' && carriesDirectml) {
    return null;
  }
  const offer = engineOffer(
    engines,
    backend,
    ({ adapterName, shortName, sizeText }) =>
      sizeText
        ? tr('engine.offer.fasterWithSize', {
            adapter: adapterName,
            engine: shortName,
            size: sizeText,
          })
        : tr('engine.offer.faster', { adapter: adapterName, engine: shortName }),
    tr,
  );
  const current = engines.installed.find((item) => item.active && engineUsable(item));
  if (offer && current) offer.currentEngine = engineDisplayName(current.backend);
  return offer;
}

/**
 * The graphics card engine to switch to before a benchmark, or null when the run already covers
 * the card. It follows the host's recommendation and not `capabilities.gpu_suggestion`, which
 * also names Intel integrated graphics that DirectML runs slower than the CPU does. Turning down
 * the first-start offer does not silence it: the score would still leave the card out.
 */
export function benchmarkGpuEngine(
  engines: EngineManagerSnapshot | undefined,
  capabilities: Pick<CapabilityInfo, 'devices'>,
): string | null {
  if (!engines || !engines.supported || engines.managed_by_store) return null;
  if (engines.active_backend !== 'cpu') return null;
  // A source build reports the CPU engine whatever its Python environment can run.
  if (capabilities.devices.some((device) => isGpuBackend(device.type) || device.type === 'mps'))
    return null;
  const backend = engines.recommendation.backend;
  if (!isGpuBackend(backend) || nvidiaEngineBlocked(engines, backend)) return null;
  // The CPU engine runs Intel graphics through OpenVINO, so a discrete Arc card is in the score
  // although the host recommends DirectML for it. An integrated OpenVINO device alone does not
  // cover a discrete Arc card, and beside another maker's card OpenVINO covers only Intel's.
  if (
    /\bintel\b/i.test(engines.recommendation.adapter_name ?? '') &&
    capabilities.devices.some((device) => device.type === 'openvino' && !device.is_integrated)
  )
    return null;
  const available =
    engines.configured ||
    engines.installed.some((item) => item.backend === backend && engineUsable(item)) ||
    engines.catalog.some((entry) => entry.backend === backend);
  return available ? backend : null;
}

function engineOffer(
  engines: EngineManagerSnapshot,
  backend: string,
  message: (names: { adapterName: string; shortName: string; sizeText: string }) => string,
  tr: Translator = translate,
): EngineOffer | null {
  const catalogEntry = engines.catalog.find((entry) => entry.backend === backend);
  if (!engines.configured && !catalogEntry) return null;
  const adapterName =
    (engines.recommendation.backend === backend && engines.recommendation.adapter_name?.trim()) ||
    tr('engine.offer.defaultAdapter');
  const shortName = engineShortName(backend);
  const sizeText = catalogEntry && catalogEntry.size > 0 ? formatBytes(catalogEntry.size) : '';
  return {
    backend,
    adapterName,
    shortName,
    sizeText,
    message: message({ adapterName, shortName, sizeText }),
  };
}

export function engineListRows(engines: EngineManagerSnapshot): EngineListRow[] {
  const backends = new Set<string>();
  for (const item of engines.installed) backends.add(item.backend);
  for (const entry of engines.catalog) backends.add(entry.backend);
  const cudaBlocked = Boolean(engines.recommendation.cuda_unavailable_reason);
  for (const nvidia of ['cuda', 'cuda12']) {
    if (
      nvidiaEngineBlocked(engines, nvidia) &&
      !engines.installed.some((item) => item.backend === nvidia)
    ) {
      backends.delete(nvidia);
    }
  }
  if (cudaBlocked || isGpuBackend(engines.recommendation.backend)) {
    backends.add(engines.recommendation.backend);
  }
  const sorted = [...backends].sort((a, b) => {
    const rankDiff = (BACKEND_RANK[a] ?? 99) - (BACKEND_RANK[b] ?? 99);
    return rankDiff !== 0 ? rankDiff : a.localeCompare(b);
  });

  return sorted.map((backend) => {
    const unavailable = nvidiaEngineBlocked(engines, backend);
    const installedEntry =
      engines.installed.find(
        (item) => item.backend === backend && !item.bundled && engineUsable(item),
      ) ??
      engines.installed.find(
        (item) => item.backend === backend && !item.bundled && item.awaiting_file_list,
      ) ??
      engines.installed.find((item) => item.backend === backend && !item.bundled) ??
      engines.installed.find((item) => item.backend === backend);
    const catalogEntry = unavailable
      ? undefined
      : engines.catalog.find((entry) => entry.backend === backend);
    const installed = Boolean(installedEntry || catalogEntry?.installed);
    const awaiting = Boolean(installedEntry?.awaiting_file_list);
    const bundledRunsMeanwhile =
      awaiting &&
      engines.installed.some((item) => item.bundled && item.backend === backend && item.active);
    const active =
      !unavailable &&
      (awaiting
        ? bundledRunsMeanwhile
        : !installedEntry?.needs_reinstall &&
          (engines.active_backend === backend || Boolean(installedEntry?.active)));
    const bundled = Boolean(installedEntry?.bundled);
    return {
      backend,
      label: engineDisplayName(backend),
      installedEntry,
      catalogEntry,
      installed,
      active,
      bundled,
      // The host keeps the waiting engine it was told to use; others can go.
      removable: Boolean(
        installedEntry &&
        !installedEntry.bundled &&
        (unavailable || (!installedEntry.active && !(awaiting && installedEntry.selected))),
      ),
      recommended: !unavailable && engines.recommendation.backend === backend,
      unavailable,
      sizeBytes: catalogEntry?.size ?? 0,
      bundledRunsMeanwhile,
    };
  });
}

export interface EngineErrorActions {
  unreachable: true;
  headline: string;
  detail: string;
  hosts: string[];
  portableUrl: string;
  portableTitle: string;
}

function parseCodedJsonObject(raw: unknown): Record<string, unknown> | null {
  if (typeof raw === 'string') {
    const trimmed = raw.trim();
    if (!trimmed.startsWith('{') || !trimmed.endsWith('}')) return null;
    try {
      const parsed: unknown = JSON.parse(trimmed);
      return parsed && typeof parsed === 'object' ? (parsed as Record<string, unknown>) : null;
    } catch {
      return null;
    }
  }
  if (raw instanceof Error) {
    return parseCodedJsonObject(raw.message);
  }
  if (raw && typeof raw === 'object') {
    return raw as Record<string, unknown>;
  }
  return null;
}

/** Recognise a coded `{ code: 'unreachable', hosts, portable_url }` feed error (C23). */
export function extractFeedUnreachableError(raw: unknown): FeedUnreachableError | null {
  const candidate = parseCodedJsonObject(raw);
  if (!candidate || candidate.code !== 'unreachable' || !Array.isArray(candidate.hosts)) {
    return null;
  }
  const hosts: string[] = [];
  for (const host of candidate.hosts) {
    if (typeof host !== 'string') continue;
    const trimmed = host.trim();
    if (trimmed && !hosts.includes(trimmed)) hosts.push(trimmed);
  }
  if (!hosts.length) return null;
  const portable_url =
    typeof candidate.portable_url === 'string' ? candidate.portable_url.trim() : '';
  return { code: 'unreachable', hosts, portable_url };
}

export function engineErrorActions(
  raw: unknown,
  tr: Translator = translate,
): EngineErrorActions | null {
  const coded = extractFeedUnreachableError(raw);
  if (!coded) return null;
  const hosts = formatList(coded.hosts, { style: 'long', type: 'disjunction' });
  const headline = tr('engine.error.couldNotReach', { hosts });
  const detail = tr('engine.error.checkConnection', { count: coded.hosts.length });
  return {
    unreachable: true,
    headline,
    detail,
    hosts: coded.hosts,
    portableUrl: coded.portable_url,
    portableTitle: tr('engine.error.portableDownloadTitle'),
  };
}

export function plainEngineError(raw: unknown, tr: Translator = translate): string {
  const actions = engineErrorActions(raw, tr);
  if (actions) return `${actions.headline} ${actions.detail}`;
  const candidate = parseCodedJsonObject(raw);
  if (candidate?.code === 'unreachable') return tr('engine.error.unreachableFallback');
  return plainError(raw, tr('engine.error.operationFailed')).message;
}
