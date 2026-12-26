import { formatBytes } from './format';
import { translate, type Translator } from './i18n';

const GIB = 1024 ** 3;
const GB_DECIMAL = 1000 ** 3;

/**
 * Format memory capacity/free/need using the app's GiB-based GB convention (SPEC 'One decision'
 * rule 5): round needs UP and availability DOWN to tenths where needed, increasing precision when
 * the two figures are close so need > available remains visibly distinct.
 */
function formatMemoryPair(neededBytes: number, availableBytes: number): [string, string] {
  const needGb = neededBytes / GIB;
  const availGb = availableBytes / GIB;

  const formatValue = (value: number, direction: 'up' | 'down', decimals: number): string => {
    const factor = 10 ** decimals;
    const scaled =
      direction === 'up'
        ? Math.ceil(value * factor - 1e-9) / factor
        : Math.floor(value * factor + 1e-9) / factor;
    if (decimals === 0) return String(Math.max(0, Math.round(scaled)));
    const fixed = Math.max(0, scaled).toFixed(decimals);
    return fixed.replace(/\.0+$/, '').replace(/(\.\d*[1-9])0+$/, '$1');
  };

  // Start with whole GB when both are whole-number capacities, otherwise tenths, and step to
  // hundredths if rounding would make need and available print identically.
  const startDecimals =
    Math.abs(needGb - Math.round(needGb)) < 1e-6 && Math.abs(availGb - Math.round(availGb)) < 1e-6
      ? 0
      : 1;
  for (let decimals = startDecimals; decimals <= 2; decimals += 1) {
    const needText = formatValue(needGb, 'up', decimals);
    const availText = formatValue(availGb, 'down', decimals);
    if (neededBytes <= availableBytes || needText !== availText) {
      return [needText, availText];
    }
  }
  return [formatValue(needGb, 'up', 2), formatValue(availGb, 'down', 2)];
}

/** Format a single memory requirement rounded UP (GiB-based GB). */
export function formatMemoryNeedGb(bytes: number): string {
  const gb = bytes / GIB;
  if (Math.abs(gb - Math.round(gb)) < 1e-6) return String(Math.round(gb));
  return (Math.ceil(gb * 10 - 1e-9) / 10).toFixed(1).replace(/\.0$/, '');
}

/** Format a disk space requirement/availability in decimal GB (SPEC rule 5). */
function formatDiskPair(neededBytes: number, availableBytes: number): [string, string] {
  const needGb = neededBytes / GB_DECIMAL;
  const availGb = availableBytes / GB_DECIMAL;
  const fmt = (value: number, direction: 'up' | 'down', decimals: number): string => {
    const factor = 10 ** decimals;
    const scaled =
      direction === 'up'
        ? Math.ceil(value * factor - 1e-9) / factor
        : Math.floor(value * factor + 1e-9) / factor;
    return Math.max(0, scaled)
      .toFixed(decimals)
      .replace(/\.0+$/, '')
      .replace(/(\.\d*[1-9])0+$/, '$1');
  };
  for (let decimals = 1; decimals <= 2; decimals += 1) {
    const n = fmt(needGb, 'up', decimals);
    const a = fmt(availGb, 'down', decimals);
    if (neededBytes <= availableBytes || n !== a) return [n, a];
  }
  return [fmt(needGb, 'up', 2), fmt(availGb, 'down', 2)];
}

export type RefusalInput =
  | {
      kind: 'gpu_too_small';
      model: string;
      neededBytes: number;
      cardBytes: number;
      alternative: string;
    }
  | {
      kind: 'busy_gpu';
      model: string;
      neededBytes: number;
      freeBytes: number;
      alternative: string;
    }
  | {
      kind: 'busy_mac';
      model: string;
      neededBytes: number;
      freeBytes: number;
      alternative: string;
    }
  | {
      kind: 'host_shortage';
      model: string;
      neededBytes: number;
      freeBytes: number;
      alternative: string;
    }
  | {
      kind: 'photo_method_unavailable';
      model: string;
    }
  | {
      kind: 'lower_size_passes';
      sizePx: number;
      smallerPx: number;
    }
  | {
      kind: 'missing_disk_space';
      neededBytes: number;
      freeBytes: number;
      alternative: string;
    }
  | {
      kind: 'memory_changed_at_start';
      alternative: string;
    }
  | {
      kind: 'no_route';
    };

export interface RefusalPresentation {
  message: string;
  actionLabel?: string;
}

/**
 * Shared SPEC §6 refusal wording: one sentence for the limit and one for the next working action.
 * Never invents a second rule set; callers pass the admitted alternative resolved by the planner.
 */
export function formatRefusal(
  input: RefusalInput,
  tr: Translator = translate,
): RefusalPresentation {
  switch (input.kind) {
    case 'gpu_too_small': {
      const [needed, card] = formatMemoryPair(input.neededBytes, input.cardBytes);
      return {
        message: tr('refusal.gpuTooSmall', {
          model: input.model,
          needed,
          card,
          alternative: input.alternative,
        }),
      };
    }
    case 'busy_gpu': {
      const [needed, free] = formatMemoryPair(input.neededBytes, input.freeBytes);
      return {
        message: tr('refusal.busyGpu', {
          model: input.model,
          needed,
          free,
          alternative: input.alternative,
        }),
      };
    }
    case 'busy_mac': {
      const [needed, free] = formatMemoryPair(input.neededBytes, input.freeBytes);
      return {
        message: tr('refusal.busyMac', {
          model: input.model,
          needed,
          free,
          alternative: input.alternative,
        }),
      };
    }
    case 'host_shortage': {
      const [needed, free] = formatMemoryPair(input.neededBytes, input.freeBytes);
      return {
        message: tr('refusal.hostShortage', {
          model: input.model,
          needed,
          free,
          alternative: input.alternative,
        }),
      };
    }
    case 'photo_method_unavailable':
      return {
        message: tr('refusal.photoMethodUnavailable', { model: input.model }),
      };
    case 'lower_size_passes':
      return {
        message: tr('refusal.lowerSizePasses', {
          sizePx: input.sizePx,
          smallerPx: input.smallerPx,
        }),
      };
    case 'missing_disk_space': {
      const [needed, free] = formatDiskPair(input.neededBytes, input.freeBytes);
      return {
        message: tr('refusal.missingDiskSpace', {
          needed,
          free,
          alternative: input.alternative,
        }),
      };
    }
    case 'memory_changed_at_start':
      return {
        message: tr('refusal.memoryChangedAtStart', { alternative: input.alternative }),
      };
    case 'no_route':
      return {
        message: tr('refusal.noRoute'),
        actionLabel: tr('engine.action.checkAgain'),
      };
  }
}

export interface AlternativeCandidate {
  id: string;
  label: string;
  /** Whether the shared admission check admits this candidate right now. */
  admitted: boolean;
  /** Whether this candidate is already installed locally (zero transfer). */
  installed: boolean;
  /** Missing transfer bytes if not installed. */
  missingBytes?: number;
  /** Candidate tier in SPEC §6 fallback order. */
  tier: 'smaller_plan' | 'smaller_size' | 'same_task_installed' | 'baseline' | 'other_task';
  /** True for "Reduce GPU memory" so it is never suggested when already active. */
  isReduceGpuMemory?: boolean;
}

/**
 * Resolve the next working action using the same admission check (SPEC §6).
 * Order: smaller plan of the same file -> smaller compatible size/file -> another installed model
 * for the same task -> working baseline -> other task. Disk shortages prefer installed routes.
 */
export function resolveNextWorkingAction(
  candidates: readonly AlternativeCandidate[],
  options?: { diskShortage?: boolean; reduceGpuMemoryActive?: boolean },
): AlternativeCandidate | undefined {
  const tierRank: Record<AlternativeCandidate['tier'], number> = {
    smaller_plan: 0,
    smaller_size: 1,
    same_task_installed: 2,
    baseline: 3,
    other_task: 4,
  };
  const admitted = candidates.filter(
    (candidate) =>
      candidate.admitted && !(options?.reduceGpuMemoryActive && candidate.isReduceGpuMemory),
  );
  if (admitted.length === 0) return undefined;
  return [...admitted].sort((left, right) => {
    if (options?.diskShortage && left.installed !== right.installed) {
      return left.installed ? -1 : 1;
    }
    return (
      tierRank[left.tier] - tierRank[right.tier] ||
      (left.installed === right.installed ? 0 : left.installed ? -1 : 1) ||
      (left.missingBytes ?? 0) - (right.missingBytes ?? 0)
    );
  })[0];
}

/** Format an alternative label with its download size when a download is needed (SPEC §6). */
export function formatDownloadAlternative(
  modelName: string,
  missingBytes: number,
  tr: Translator = translate,
): string {
  return missingBytes > 0
    ? tr('refusal.downloadAlternative', { model: modelName, size: formatBytes(missingBytes) })
    : modelName;
}

/** Standard SPEC §6 alternative phrases by task. */
export const ALTERNATIVE_COPY = {
  videoBaseline: (model: string, tr: Translator = translate) =>
    tr('refusal.alt.videoBaseline', { model }),
  photoBaseline: (model: string, tr: Translator = translate) =>
    tr('refusal.alt.photoBaseline', { model }),
  editAtSize: (model: string, sizePx: number, tr: Translator = translate) =>
    tr('refusal.alt.editAtSize', { model, sizePx }),
  continueWithout: (step: string, tr: Translator = translate) =>
    tr('refusal.alt.continueWithout', { step }),
  useWorkingTask: (task: string, tr: Translator = translate) =>
    tr('refusal.alt.useWorkingTask', { task }),
} as const;
