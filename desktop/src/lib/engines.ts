import { plainError } from './plainError';
import { formatBytes } from './format';
import type {
  EngineCatalogEntry,
  EngineManagerSnapshot,
  FeedUnreachableError,
  InstalledEngine,
  UiSettings,
} from './types';

const BACKEND_RANK: Record<string, number> = {
  cuda: 0,
  rocm: 1,
  directml: 2,
  qnn: 3,
  mps: 4,
  cpu: 5,
};

export interface EngineOffer {
  backend: string;
  adapterName: string;
  shortName: string;
  sizeText: string;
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
    case 'rocm':
      return 'AMD ROCm';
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
  return backend === 'cuda' || backend === 'rocm' || backend === 'directml';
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
): EngineOffer | null {
  if (!engines || !engines.supported || engines.managed_by_store) return null;
  if (settings.privacy_choice_made === false) return null;
  // Windows on ARM ships a single Snapdragon (QNN) engine holding CPU, Adreno GPU and NPU.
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
    !(moved === 'cuda' && unavailableReason) &&
    !engines.catalog.some((entry) => entry.backend === moved && entry.installed)
  ) {
    return engineOffer(
      engines,
      moved,
      ({ shortName, sizeSuffix }) =>
        `Your ${shortName} engine came with an earlier version of LocalSR. Download the one for this version${sizeSuffix}.`,
    );
  }
  if (settings.gpu_download_notice_dismissed) return null;
  if (unavailableReason) {
    const backend = engines.recommendation.backend;
    const installed = engines.installed.some(
      (item) => item.backend === backend && (engineUsable(item) || item.awaiting_file_list),
    );
    return installed ? null : engineOffer(engines, backend, () => unavailableReason);
  }
  // An engine that waits for its file list has its own row, with Check again and Download.
  if (
    isGpuBackend(engines.bundled_backend) &&
    !engines.installed.some((item) => engineUsable(item) || item.awaiting_file_list)
  ) {
    return engineOffer(
      engines,
      engines.bundled_backend,
      ({ shortName, sizeSuffix }) =>
        `This copy has no engine yet. Download the ${shortName} engine${sizeSuffix}, or import its files under Settings › Performance › Engine.`,
    );
  }
  const backend = engines.recommendation.backend;
  if (!isGpuBackend(backend)) return null;
  if (engines.installed.some((item) => item.backend === backend)) return null;
  return engineOffer(
    engines,
    backend,
    ({ adapterName, shortName, sizeSuffix }) =>
      `Your ${adapterName} can run LocalSR much faster with the ${shortName} engine${sizeSuffix}.`,
  );
}

function engineOffer(
  engines: EngineManagerSnapshot,
  backend: string,
  message: (names: { adapterName: string; shortName: string; sizeSuffix: string }) => string,
): EngineOffer | null {
  const catalogEntry = engines.catalog.find((entry) => entry.backend === backend);
  if (!engines.configured && !catalogEntry) return null;
  const adapterName =
    (engines.recommendation.backend === backend && engines.recommendation.adapter_name?.trim()) ||
    'graphics card';
  const shortName = engineShortName(backend);
  const sizeText = catalogEntry && catalogEntry.size > 0 ? formatBytes(catalogEntry.size) : '';
  const sizeSuffix = sizeText ? ` (${sizeText})` : '';
  return {
    backend,
    adapterName,
    shortName,
    sizeText,
    message: message({ adapterName, shortName, sizeSuffix }),
  };
}

export function engineListRows(engines: EngineManagerSnapshot): EngineListRow[] {
  const backends = new Set<string>();
  for (const item of engines.installed) backends.add(item.backend);
  for (const entry of engines.catalog) backends.add(entry.backend);
  const cudaBlocked = Boolean(engines.recommendation.cuda_unavailable_reason);
  if (cudaBlocked && !engines.installed.some((item) => item.backend === 'cuda')) {
    backends.delete('cuda');
  }
  if (cudaBlocked || isGpuBackend(engines.recommendation.backend)) {
    backends.add(engines.recommendation.backend);
  }
  const sorted = [...backends].sort((a, b) => {
    const rankDiff = (BACKEND_RANK[a] ?? 99) - (BACKEND_RANK[b] ?? 99);
    return rankDiff !== 0 ? rankDiff : a.localeCompare(b);
  });

  return sorted.map((backend) => {
    const unavailable = cudaBlocked && backend === 'cuda';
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

export const PORTABLE_DOWNLOAD_TITLE =
  'Opens the download page for the portable copy, which has its engine inside.';

const UNREACHABLE_FALLBACK =
  'Could not reach the download server. Check your internet connection and try again.';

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

function formatUnreachableHosts(hosts: string[]): string {
  if (hosts.length === 1) return hosts[0];
  if (hosts.length === 2) return `${hosts[0]} or ${hosts[1]}`;
  return `${hosts.slice(0, -1).join(', ')} or ${hosts[hosts.length - 1]}`;
}

export function engineErrorActions(raw: unknown): EngineErrorActions | null {
  const coded = extractFeedUnreachableError(raw);
  if (!coded) return null;
  const headline = `Could not reach ${formatUnreachableHosts(coded.hosts)}.`;
  const detail =
    coded.hosts.length === 1
      ? 'Check your connection, or a firewall or antivirus that blocks it.'
      : 'Check your connection, or a firewall or antivirus that blocks them.';
  return {
    unreachable: true,
    headline,
    detail,
    hosts: coded.hosts,
    portableUrl: coded.portable_url,
    portableTitle: PORTABLE_DOWNLOAD_TITLE,
  };
}

export function plainEngineError(raw: unknown): string {
  const actions = engineErrorActions(raw);
  if (actions) return `${actions.headline} ${actions.detail}`;
  const candidate = parseCodedJsonObject(raw);
  if (candidate?.code === 'unreachable') return UNREACHABLE_FALLBACK;
  return plainError(raw, 'The engine operation failed.').message;
}
