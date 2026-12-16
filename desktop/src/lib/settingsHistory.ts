import { STEPS } from './steps';
import type { EnhanceSettings, FixKind, FixStageSelection, StepStageSelection } from './types';

export const HISTORY_LIMIT = 30;
export const COALESCE_MS = 500;

export type SettingsScope = { kind: 'shared' } | { kind: 'item'; mediaId: string };

export interface SettingsHistoryEntry {
  scope: SettingsScope;
  before: EnhanceSettings;
  after: EnhanceSettings;
  at: number;
  label?: string;
}

export interface SettingsHistory {
  past: SettingsHistoryEntry[];
  future: SettingsHistoryEntry[];
}

export interface HistoryStepResult {
  history: SettingsHistory;
  scope: SettingsScope;
  settings: EnhanceSettings;
  label: string;
}

export interface PushOptions {
  scope?: SettingsScope;
  now?: number;
  label?: string;
}

const FIX_LABELS: Record<Exclude<FixKind, 'faces'>, string> = {
  jpeg: 'JPEG artifacts',
  noise: 'Noise',
  blur: 'Blur',
  colour: 'Colour',
};

const STEP_LABELS: Record<string, string> = {
  deinterlace: 'Scan',
  stabilise: 'Stabilise',
  raw_denoise: 'RAW noise',
  remove: 'Remove objects',
  repair: 'Dust & scratches',
  dereflect: 'Reflections',
  lowlight: 'Low light',
  remove_background: 'Remove background',
  dehalo: 'Dehalo',
  sharpen: 'Natural sharpen',
  temporal_denoise: 'Temporal denoise',
  analog_cleanup: 'VHS clean-up',
  text: 'Text',
  grain: 'Film grain',
  sdr_to_hdr: 'SDR to HDR',
  faces: 'Faces',
};

export function createHistory(): SettingsHistory {
  return { past: [], future: [] };
}

function canonical(value: unknown): string {
  if (value === null || value === undefined) return 'null';
  if (typeof value !== 'object') return JSON.stringify(value);
  if (Array.isArray(value)) return `[${value.map((item) => canonical(item)).join(',')}]`;
  const entries = Object.entries(value as Record<string, unknown>)
    .filter(([, entry]) => entry !== undefined)
    .sort(([a], [b]) => (a < b ? -1 : a > b ? 1 : 0));
  return `{${entries.map(([key, entry]) => `${JSON.stringify(key)}:${canonical(entry)}`).join(',')}}`;
}

function normalizeEnhance(settings: EnhanceSettings): EnhanceSettings {
  const normalized: EnhanceSettings = {
    quality: settings.quality,
    content: settings.content,
    fixes: [...settings.fixes],
    preset_pins: { ...settings.preset_pins },
    selected_model_id: settings.selected_model_id,
    selected_video_model_id: settings.selected_video_model_id,
    fix_stages: structuredClone(settings.fix_stages),
    step_stages: structuredClone(settings.step_stages ?? []),
    output_scale: settings.output_scale,
    target_size: settings.target_size ? structuredClone(settings.target_size) : null,
  };
  if (settings.primary_params && Object.keys(settings.primary_params).length > 0) {
    normalized.primary_params = structuredClone(settings.primary_params);
  }
  return normalized;
}

export function enhanceEquals(a: EnhanceSettings, b: EnhanceSettings): boolean {
  return canonical(normalizeEnhance(a)) === canonical(normalizeEnhance(b));
}

function sameScope(a: SettingsScope, b: SettingsScope): boolean {
  return (
    a.kind === b.kind && (a.kind === 'shared' || b.kind === 'shared' || a.mediaId === b.mediaId)
  );
}

function stepLabel(id: string): string {
  return STEP_LABELS[id] ?? STEPS.find((step) => step.id === id)?.label ?? id;
}

function mapFixes(stages: readonly FixStageSelection[]): Map<string, FixStageSelection> {
  return new Map(stages.map((stage) => [stage.fix, stage]));
}

function mapSteps(
  stages: readonly StepStageSelection[] | undefined,
): Map<string, StepStageSelection> {
  return new Map((stages ?? []).map((stage) => [stage.step, stage]));
}

interface ChangeSummary {
  labels: string[];
  signature: string;
}

function analyzeChange(before: EnhanceSettings, after: EnhanceSettings): ChangeSummary {
  const labels: string[] = [];
  const tags: string[] = [];
  const add = (label: string, tag: string): void => {
    if (!labels.includes(label)) labels.push(label);
    if (!tags.includes(tag)) tags.push(tag);
  };

  const contentChanged = before.content !== after.content;
  const qualityPresetChanged =
    before.quality !== after.quality &&
    (before.quality === 'quick' || before.quality === 'best') &&
    (after.quality === 'quick' || after.quality === 'best');
  const sizeChanged =
    before.output_scale !== after.output_scale ||
    canonical(before.target_size ?? null) !== canonical(after.target_size ?? null);

  if (contentChanged) add('Content', 'content');
  if (sizeChanged) add('Size', 'size');

  // Fix stages: ignore pure automatic model_id updates triggered by Content or Preset switches.
  const beforeFixes = mapFixes(before.fix_stages);
  const afterFixes = mapFixes(after.fix_stages);
  const fixKinds = new Set([...beforeFixes.keys(), ...afterFixes.keys()]);
  let fixStructureChanged = false;
  for (const fix of fixKinds) {
    const prev = beforeFixes.get(fix);
    const next = afterFixes.get(fix);
    const presenceChanged = Boolean(prev) !== Boolean(next);
    const paramsChanged = canonical(prev?.params ?? {}) !== canonical(next?.params ?? {});
    const modelChanged = (prev?.model_id ?? '') !== (next?.model_id ?? '');
    if (
      presenceChanged ||
      paramsChanged ||
      (modelChanged && !contentChanged && !qualityPresetChanged)
    ) {
      if (presenceChanged) fixStructureChanged = true;
      const label = FIX_LABELS[fix as Exclude<FixKind, 'faces'>] ?? fix;
      add(label, `fix:${fix}`);
    }
  }
  if (
    !fixStructureChanged &&
    before.fix_stages.length === after.fix_stages.length &&
    before.fix_stages.some((stage, index) => stage.fix !== after.fix_stages[index]?.fix)
  ) {
    add('settings', 'fix-order');
  }

  // Step stages (Finish, Scan, Stabilise, Low light, etc.).
  const beforeSteps = mapSteps(before.step_stages);
  const afterSteps = mapSteps(after.step_stages);
  const stepIds = new Set([...beforeSteps.keys(), ...afterSteps.keys()]);
  for (const id of stepIds) {
    const prev = beforeSteps.get(id);
    const next = afterSteps.get(id);
    if (canonical(prev ?? null) !== canonical(next ?? null)) {
      add(stepLabel(id), `step:${id}`);
    }
  }

  // Primary parameters (Creativity, VSR tuning).
  const beforeParams = before.primary_params ?? {};
  const afterParams = after.primary_params ?? {};
  if (canonical(beforeParams) !== canonical(afterParams)) {
    const paramKeys = new Set([...Object.keys(beforeParams), ...Object.keys(afterParams)]);
    const changedKeys = [...paramKeys].filter(
      (key) => canonical(beforeParams[key]) !== canonical(afterParams[key]),
    );
    if (changedKeys.length > 0 && changedKeys.every((key) => key === 'creativity')) {
      add('Creativity', 'param:creativity');
    } else if (changedKeys.length > 0 && changedKeys.every((key) => key.startsWith('vsr_'))) {
      add('Tuning', 'param:vsr');
    } else {
      add('Model', 'param:other');
    }
  }

  // Preset switch (Quick <-> Best).
  if (qualityPresetChanged) {
    add('Preset', 'preset');
  }

  // Direct model picks / pins when not already accounted for by Content, Preset, Size, or Restore fix.
  const modelChanged =
    before.selected_model_id !== after.selected_model_id ||
    before.selected_video_model_id !== after.selected_video_model_id ||
    canonical(before.preset_pins) !== canonical(after.preset_pins);
  const explainedByRestoreFix =
    (before.output_scale === 1 || after.output_scale === 1) &&
    tags.some((tag) => tag.startsWith('fix:'));
  if (
    modelChanged &&
    !contentChanged &&
    !qualityPresetChanged &&
    !sizeChanged &&
    !explainedByRestoreFix
  ) {
    add('Model', 'model');
  }

  return {
    labels,
    signature: tags.sort().join('+') || 'settings',
  };
}

/**
 * Names the Enhance panel row that changed between `before` and `after` (`Noise`, `Size`,
 * `Content`, etc.), or `settings` when several rows changed.
 */
export function describeChange(before: EnhanceSettings, after: EnhanceSettings): string {
  const { labels } = analyzeChange(before, after);
  return labels.length === 1 ? labels[0] : 'settings';
}

export function push(
  history: SettingsHistory,
  before: EnhanceSettings,
  after: EnhanceSettings,
  options: PushOptions = {},
): SettingsHistory {
  const scope: SettingsScope = options.scope ?? { kind: 'shared' };
  const now = options.now ?? Date.now();
  const label = options.label;
  const cleanBefore = normalizeEnhance(before);
  const cleanAfter = normalizeEnhance(after);
  if (enhanceEquals(cleanBefore, cleanAfter)) return history;

  const top = history.past.at(-1);
  if (
    top &&
    sameScope(top.scope, scope) &&
    now - top.at <= COALESCE_MS &&
    top.label === label &&
    analyzeChange(top.before, top.after).signature ===
      analyzeChange(cleanBefore, cleanAfter).signature
  ) {
    if (enhanceEquals(top.before, cleanAfter)) {
      return { past: history.past.slice(0, -1), future: [] };
    }
    const updated: SettingsHistoryEntry = {
      ...top,
      after: cleanAfter,
      at: now,
    };
    return {
      past: [...history.past.slice(0, -1), updated],
      future: [],
    };
  }

  const entry: SettingsHistoryEntry = {
    scope,
    before: cleanBefore,
    after: cleanAfter,
    at: now,
    ...(label ? { label } : {}),
  };
  const nextPast = [...history.past, entry];
  return {
    past:
      nextPast.length > HISTORY_LIMIT ? nextPast.slice(nextPast.length - HISTORY_LIMIT) : nextPast,
    future: [],
  };
}

export function undo(history: SettingsHistory): HistoryStepResult | null {
  if (history.past.length === 0) return null;
  const entry = history.past[history.past.length - 1];
  return {
    history: {
      past: history.past.slice(0, -1),
      future: [entry, ...history.future],
    },
    scope: entry.scope,
    settings: normalizeEnhance(entry.before),
    label: entry.label ?? describeChange(entry.before, entry.after),
  };
}

export function redo(history: SettingsHistory): HistoryStepResult | null {
  if (history.future.length === 0) return null;
  const [entry, ...rest] = history.future;
  return {
    history: {
      past: [...history.past, entry],
      future: rest,
    },
    scope: entry.scope,
    settings: normalizeEnhance(entry.after),
    label: entry.label ?? describeChange(entry.before, entry.after),
  };
}

/** Removes any item-scoped entries for a photo/video whose own settings were dropped or removed. */
export function pruneMedia(history: SettingsHistory, mediaId: string): SettingsHistory {
  const keep = (entry: SettingsHistoryEntry) =>
    entry.scope.kind !== 'item' || entry.scope.mediaId !== mediaId;
  const past = history.past.filter(keep);
  const future = history.future.filter(keep);
  if (past.length === history.past.length && future.length === history.future.length) {
    return history;
  }
  return { past, future };
}
