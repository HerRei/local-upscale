import * as api from './api';
import { suggestedEntries } from './autopilot';
import { backendDetail } from './backendText';
import { formatBytes } from './format';
import { translate, type MessageKey, type Translator } from './i18n';
import { findDownloadModel, modelDisplayName } from './modelNames';
import { plainError } from './plainError';
import {
  displayName,
  FIX_LABELS,
  stagePrimaryTarget,
  type PlanStage,
  type StageTarget,
} from './plan';
import {
  PREVIEW_PATCH_SIZES,
  isPatchPlanStage,
  normalizePatchSize,
  patchRequestKey,
  patchStepDone,
  type PatchPlanEntry,
} from './previewPatch';
import { FAST_PREVIEW_DECODER_PARAM, FLASH_FAMILY, RECOVER_ENGINE_KIND } from './photoBundles';
import { buildStartInput } from './startInput';
import { preparingNote } from './startReasons';
import type {
  AppSnapshot,
  AutopilotChange,
  AutopilotPlan,
  CapabilityInfo,
  CatalogModel,
  CatalogVideoModel,
  EditModel,
  FixKind,
  MediaItem,
  PatchRegion,
  PatchReplace,
  PatchState,
  PreviewPatchSize,
  StartBatchInput,
  TaskKind,
  UiSettings,
} from './types';

import type { SectionPhase } from './videoSection';

export type PatchSlot = 'a' | 'b';
export type SuggestionPick = {
  planId: string;
  mediaId: string;
  change: AutopilotChange;
  offers?: string[];
};
export type StepDraft = { step: string; params: Record<string, unknown> };
export type PatchWanted = {
  mediaId: string;
  slot: PatchSlot;
  region: PatchRegion;
  frameIndex?: number;
  input: StartBatchInput;
  replace?: PatchReplace;
  alternative?: string;
  alternativeOffers?: string[];
  repairRev?: number;
  removeRev?: number;
  /** A slider is moving: only the stages up to and including this many are mixed again. */
  stageLimit?: number | null;
};

export interface PatchSyncSlot {
  request: PatchWanted | null;
  installed: string;
  renewed: boolean;
  dragReady: boolean;
}

export interface PatchSyncPlan {
  pickKey: string;
  a: PatchSyncSlot;
  b: PatchSyncSlot;
}

export type PatchCompare =
  | {
      kind: 'model';
      label: string;
      aName: string;
      bName: string;
      fix: string;
      modelId: string;
    }
  | {
      kind: 'plan';
      label: string;
      groupLabel: string;
      aName: string;
      bName: string;
      bEntries: PatchPlanEntry[];
    };

type DownloadableModel = CatalogModel | CatalogVideoModel | EditModel;

// A step's own bundle (Reflections' size) is the missing model of its chip too.
export function patchMissingStageFor(plan: readonly PlanStage[]): PlanStage | undefined {
  return plan.find(
    (stage) =>
      (stage.model || stage.photoModel || (stage.role === 'step' && stage.editModel)) &&
      !stage.installed &&
      stage.canDownload,
  );
}

export function patchActiveAnswerFor(input: {
  patchBPick: PatchReplace | null;
  suggestionPick: SuggestionPick | null;
  patchSide: PatchSlot;
  patchAnswerA: PatchState | null;
  patchAnswerB: PatchState | null;
}): PatchState | null {
  return (input.patchBPick || input.suggestionPick) && input.patchSide === 'b'
    ? input.patchAnswerB
    : input.patchAnswerA;
}

export function patchMissingStepIdFor(answer: PatchState | null): string {
  return answer?.steps.find((step) => step.state === 'missing')?.model_id ?? '';
}

export function patchMissingModelFor(
  snapshot: Pick<AppSnapshot, 'catalog' | 'edit'> | null | undefined,
  missingStepId: string,
): DownloadableModel | undefined {
  return missingStepId && snapshot ? findDownloadModel(snapshot, missingStepId) : undefined;
}

export function patchMissingTargetFor(
  missingModel: DownloadableModel | undefined,
  missingStage: PlanStage | undefined,
): DownloadableModel | undefined {
  return (
    (missingModel && !missingModel.installed && missingModel.automated_download_allowed
      ? missingModel
      : undefined) ??
    missingStage?.model ??
    missingStage?.photoModel ??
    missingStage?.editModel
  );
}

export const TAEF1_MODEL_ID = 'taef1';

export interface PatchPendingDownloads {
  targets: StageTarget[];
  bytes: number;
  unknownSize: boolean;
  sizeLabel: string;
  hasManualOrTermsMissing: boolean;
  fileCount: number;
  onlyTaef1: boolean;
  resumable: boolean;
  singleName: string;
  tooltip: string;
}

function downloadFileKey(file: {
  sha256?: string;
  filename?: string;
  download_url?: string;
}): string {
  return file.sha256 || file.filename || file.download_url || '';
}

export function bundleUsesTaef1(
  modelId: string | undefined,
  snapshot: Pick<AppSnapshot, 'catalog'> | null | undefined,
  primaryParams: Readonly<Record<string, unknown>> | null | undefined,
): boolean {
  if (!modelId || !snapshot || primaryParams?.[FAST_PREVIEW_DECODER_PARAM] !== true) return false;
  const bundle = (snapshot.catalog.photo_models ?? []).find((entry) => entry.model_id === modelId);
  return Boolean(bundle?.parameters?.includes(FAST_PREVIEW_DECODER_PARAM));
}

function targetDisplayName(
  target: StageTarget,
  snapshot: Pick<AppSnapshot, 'catalog' | 'edit'> | null | undefined,
): string {
  if (target.model_id === TAEF1_MODEL_ID) return '';
  if (snapshot) {
    const named = modelDisplayName(snapshot, target.model_id, true);
    if (named && named !== 'a model') return named;
  }
  return 'display_name' in target && target.display_name
    ? target.display_name
    : target.name.split(' — ')[0];
}

/**
 * Combined remaining download targets and bytes for a square preview:
 * covers slot A's non-video-only stages (primary + step downloads + optional TAEF1 preview decoder),
 * slot B (`patchBPick` or `suggestionPick`), and any host-reported missing step models;
 * deduplicates models and shared bundle files; subtracts resumable partial bytes kept on disk.
 */
export function patchPendingDownloads(input: {
  plan: readonly PlanStage[];
  snapshot: Pick<AppSnapshot, 'catalog' | 'edit'> | null | undefined;
  primaryParams?: Readonly<Record<string, unknown>> | null;
  patchBPick?: PatchReplace | null;
  suggestionPick?: SuggestionPick | null;
  patchAnswerA?: PatchState | null;
  patchAnswerB?: PatchState | null;
  kept?: Readonly<Record<string, number>>;
  termsAccepted?: Readonly<Record<string, boolean>>;
}): PatchPendingDownloads {
  const kept = input.kept ?? {};
  const termsAccepted = input.termsAccepted ?? {};
  const seenIds = new Set<string>();
  const candidates: StageTarget[] = [];
  let hasManualOrTermsMissing = false;

  const consider = (target: StageTarget | undefined): void => {
    if (!target || target.installed) return;
    if (seenIds.has(target.model_id)) return;
    seenIds.add(target.model_id);
    if (
      !target.automated_download_allowed ||
      (target.terms_acceptance_required && !termsAccepted[target.model_id])
    ) {
      hasManualOrTermsMissing = true;
      return;
    }
    candidates.push(target);
  };

  const taef1Entry = (input.snapshot?.catalog.step_downloads ?? []).find(
    (entry) => entry.model_id === TAEF1_MODEL_ID,
  );
  let wantsTaef1 = false;

  for (const stage of input.plan) {
    if (!isPatchPlanStage(stage)) continue;
    if (stage.needsFile) hasManualOrTermsMissing = true;
    consider(stagePrimaryTarget(stage));
    for (const file of stage.downloads ?? []) consider(file);
    if (
      stage.role === 'primary' &&
      stage.photoModel &&
      bundleUsesTaef1(stage.photoModel.model_id, input.snapshot, input.primaryParams)
    ) {
      wantsTaef1 = true;
    }
  }

  if (input.snapshot) {
    if (input.patchBPick?.model_id) {
      consider(findDownloadModel(input.snapshot, input.patchBPick.model_id));
      if (
        input.patchBPick.fix === 'upscale' &&
        bundleUsesTaef1(input.patchBPick.model_id, input.snapshot, input.primaryParams)
      ) {
        wantsTaef1 = true;
      }
    }
    if (input.suggestionPick) {
      const change = input.suggestionPick.change;
      const ids = [
        change.model_id,
        change.upscaler_model_id,
        ...(change.fixes ?? []).map((entry) => entry.model_id),
        ...(change.steps ?? []).map((entry) => entry.model_id ?? ''),
      ];
      for (const id of ids) {
        if (id) consider(findDownloadModel(input.snapshot, id));
        if (bundleUsesTaef1(id, input.snapshot, input.primaryParams)) wantsTaef1 = true;
      }
    }
    for (const answer of [input.patchAnswerA, input.patchAnswerB]) {
      for (const step of answer?.steps ?? []) {
        if (step.state === 'missing' && step.model_id) {
          consider(findDownloadModel(input.snapshot, step.model_id));
        }
      }
    }
  }

  if (wantsTaef1 && taef1Entry) {
    consider(taef1Entry);
  }

  if (candidates.length === 0) {
    return {
      targets: [],
      bytes: 0,
      unknownSize: false,
      sizeLabel: '',
      hasManualOrTermsMissing,
      fileCount: 0,
      onlyTaef1: false,
      resumable: false,
      singleName: '',
      tooltip: '',
    };
  }

  const seenMissingFiles = new Set<string>();
  let bytes = 0;
  let unknownSize = false;
  let unkeyedFileCount = 0;
  let resumable = false;
  const tooltipParts: string[] = [];

  for (const target of candidates) {
    const labelName =
      target.model_id === TAEF1_MODEL_ID ? 'TAEF1' : targetDisplayName(target, input.snapshot);
    if ('total_size_bytes' in target) {
      const total = target.total_size_bytes || 0;
      const baseMissing = target.missing_size_bytes ?? total;
      if (total <= 0) {
        unknownSize = true;
        unkeyedFileCount += 1;
        if (labelName) tooltipParts.push(labelName);
        continue;
      }
      const alreadyInstalled = Math.max(0, total - baseMissing);
      let overlap = 0;
      let hadFiles = false;
      for (const file of target.files ?? []) {
        const key = downloadFileKey(file);
        if (!key) continue;
        hadFiles = true;
        if (seenMissingFiles.has(key)) {
          overlap += file.size_bytes || 0;
        } else if (alreadyInstalled === 0 || (file.size_bytes || 0) > alreadyInstalled) {
          seenMissingFiles.add(key);
        }
      }
      if (!hadFiles) unkeyedFileCount += 1;
      const marginal = Math.max(0, baseMissing - overlap);
      const partialKept = Math.max(0, Math.max(0, kept[target.model_id] ?? 0) - alreadyInstalled);
      if (partialKept > 0) resumable = true;
      const rem = Math.max(0, marginal - partialKept);
      bytes += rem;
      if (labelName) tooltipParts.push(rem > 0 ? `${labelName} (${formatBytes(rem)})` : labelName);
    } else {
      const size = target.size_bytes || 0;
      if (size <= 0) {
        unknownSize = true;
        unkeyedFileCount += 1;
        if (labelName) tooltipParts.push(labelName);
        continue;
      }
      const key = downloadFileKey(target);
      if (key && seenMissingFiles.has(key)) continue;
      if (key) seenMissingFiles.add(key);
      else unkeyedFileCount += 1;
      const partialKept = Math.max(0, kept[target.model_id] ?? 0);
      if (partialKept > 0) resumable = true;
      const rem = Math.max(0, size - partialKept);
      bytes += rem;
      if (labelName) tooltipParts.push(rem > 0 ? `${labelName} (${formatBytes(rem)})` : labelName);
    }
  }

  const isUnknown = unknownSize || bytes <= 0;
  const fileCount = Math.max(1, seenMissingFiles.size + unkeyedFileCount);
  const onlyTaef1 = candidates.length === 1 && candidates[0].model_id === TAEF1_MODEL_ID;
  const singleName =
    candidates.length === 1 && !onlyTaef1 ? targetDisplayName(candidates[0], input.snapshot) : '';
  return {
    targets: candidates,
    bytes,
    unknownSize: isUnknown,
    sizeLabel: isUnknown ? '' : formatBytes(bytes),
    hasManualOrTermsMissing,
    fileCount,
    onlyTaef1,
    resumable,
    singleName,
    tooltip: tooltipParts.join(', '),
  };
}

const GIB = 1024 ** 3;
const PATCH_PADDING_PX = 32;

/**
 * Largest safe preview patch preset (`<= preferredSize`) when a whole-crop generative model's
 * memory requirement exceeds known live free memory on the active device; returns `preferredSize`
 * when no reduction is required or live telemetry is unavailable.
 */
export function memoryLimitedPatchSizeFor(input: {
  preferredSize: number;
  imageWidth: number;
  imageHeight: number;
  outputScale: number;
  precision?: string;
  deviceId: string;
  capabilities?: Pick<
    CapabilityInfo,
    'devices' | 'system_ram_total' | 'system_ram_available'
  > | null;
  liveAvailableRam?: number;
  models: readonly (CatalogVideoModel | undefined)[];
}): PreviewPatchSize {
  const preferred = normalizePatchSize(input.preferredSize);
  const bundles = input.models.filter((m): m is CatalogVideoModel => Boolean(m));
  if (!bundles.length || !input.capabilities) return preferred;
  const device = input.capabilities.devices.find((entry) => entry.id === input.deviceId);
  const backend = device?.type.toLowerCase() ?? '';
  if (backend !== 'mps' && backend !== 'cuda' && backend !== 'rocm') return preferred;
  const hostFree =
    (input.liveAvailableRam ?? 0) > 0
      ? input.liveAvailableRam!
      : (input.capabilities.system_ram_available ?? 0);
  const gpuFree =
    backend === 'mps'
      ? Math.min(device?.free_memory || hostFree, hostFree || device?.free_memory || 0)
      : (device?.free_memory ?? 0);
  if (!(gpuFree > 0)) return preferred;

  const fitsAtSide = (bundle: CatalogVideoModel, candidateSide: number): boolean => {
    const clampedSide = Math.max(
      1,
      Math.min(candidateSide, Math.max(1, input.imageWidth), Math.max(1, input.imageHeight)),
    );
    const cropW = Math.min(Math.max(1, input.imageWidth), clampedSide + 2 * PATCH_PADDING_PX);
    const cropH = Math.min(Math.max(1, input.imageHeight), clampedSide + 2 * PATCH_PADDING_PX);
    const scales = bundle.scales ?? [4];
    const factor =
      input.outputScale <= 1 && scales.includes(1)
        ? 1
        : input.outputScale <= 2 && scales.includes(2)
          ? 2
          : Math.max(...scales);
    const outW = cropW * factor;
    const outH = cropH * factor;
    if (bundle.family === FLASH_FAMILY) {
      const padSide = (n: number) => n + Math.max(496 - n, (16 - (n % 16)) % 16);
      const pixels = padSide(outW) * padSide(outH);
      const fixed = (input.precision === 'fp32' && backend !== 'mps' ? 2 : 1) * 4.04 * GIB;
      let need = fixed + Math.max(278 * pixels, 1.25 * GIB) + 1.5 * GIB;
      if (backend === 'rocm') need = Math.max(need, 9.75 * GIB + fixed - 4.04 * GIB);
      if (backend === 'mps') need += 64 * pixels;
      return gpuFree >= need;
    }
    if (bundle.engine_kind === 'vosr') {
      const pixels = Math.ceil(outW / 16) * 16 * Math.ceil(outH / 16) * 16;
      if (backend === 'mps') {
        const minMapped = 2.75 * GIB + 80 * pixels;
        return gpuFree >= minMapped;
      }
      const extra = Math.max(0, pixels - 4096 * 4096);
      const minGpu = (backend === 'rocm' ? 2.0 : 1.3) * GIB + 4 * extra;
      if (gpuFree < minGpu) return false;
      const residentGpu = (backend === 'rocm' ? 6.0 : 5.15) * GIB + 64 * extra;
      if (gpuFree >= residentGpu) return true;
      return !(hostFree > 0) || hostFree >= 8 * GIB + 80 * extra;
    }
    if (bundle.engine_kind === RECOVER_ENGINE_KIND) {
      const pixels = Math.max(512 * 512, outW * outH);
      const base = backend === 'mps' ? 5.0 * GIB : backend === 'rocm' ? 3.8 * GIB : 3.3 * GIB;
      const perMp = backend === 'mps' ? 2.3 * GIB : backend === 'rocm' ? 0.85 * GIB : 1.1 * GIB;
      const reserve = backend === 'mps' ? 1.0 * GIB : 0.5 * GIB;
      return gpuFree - reserve >= base + (perMp * Math.min(pixels, 512 * 512)) / 1_000_000;
    }
    return true;
  };

  // Only step down when a smaller preset genuinely fits whereas the larger one does not.
  const smallest = PREVIEW_PATCH_SIZES[0];
  if (!bundles.every((bundle) => fitsAtSide(bundle, smallest))) {
    return preferred;
  }
  const descending = [...PREVIEW_PATCH_SIZES].reverse().filter((size) => size <= preferred);
  for (const candidate of descending) {
    if (bundles.every((bundle) => fitsAtSide(bundle, candidate))) {
      return candidate;
    }
  }
  return preferred;
}

export function patchDownloadSizeFor(
  missingModel: DownloadableModel | undefined,
  missingStage: PlanStage | undefined,
): string {
  if (missingModel && !missingModel.installed && missingModel.automated_download_allowed) {
    const bytes =
      'size_bytes' in missingModel ? missingModel.size_bytes : missingModel.total_size_bytes;
    return bytes > 0 ? formatBytes(bytes) : '';
  }
  return missingStage && missingStage.sizeBytes > 0 ? formatBytes(missingStage.sizeBytes) : '';
}

export function isPatchActive(input: {
  patchAvailable: boolean;
  patchOn: boolean;
  patchJobBusy: boolean;
  speedProbeState: string | undefined;
  patchMedia: MediaItem | undefined;
  patchPlan: readonly PatchPlanEntry[];
  suggestionPick: SuggestionPick | null;
  patchRegion: PatchRegion | null;
  paintingRepair: boolean;
  planStatus: string;
}): boolean {
  return (
    input.patchAvailable &&
    input.patchOn &&
    !input.patchJobBusy &&
    input.speedProbeState !== 'running' &&
    input.patchMedia?.probe_status === 'ready' &&
    (input.patchPlan.length > 0 || Boolean(input.suggestionPick)) &&
    input.patchRegion !== null &&
    !input.paintingRepair &&
    input.planStatus === 'ready'
  );
}

export function patchEstimateSecondsFor(input: {
  patchActive: boolean;
  patchMedia: MediaItem | undefined;
  patchRegion: PatchRegion | null;
  startSeconds: number | null;
  usingTemporalVideo: boolean;
}): number {
  if (!input.patchActive || !input.patchMedia || !input.patchRegion) return 0;
  const full = input.startSeconds;
  if (full === null || !(full > 0)) return 0;
  const areaRatio = Math.min(
    1,
    ((input.patchRegion.width + 64) * (input.patchRegion.height + 64)) /
      Math.max(1, input.patchMedia.width * input.patchMedia.height),
  );
  if (input.patchMedia.kind === 'video') {
    if (input.usingTemporalVideo) {
      const totalFrames = Math.max(1, input.patchMedia.frame_count || 37);
      const previewFrames = Math.min(totalFrames, 5);
      return Math.max(1, full * (previewFrames / totalFrames) * Math.max(0.18, areaRatio));
    }
    const perFrame = full / Math.max(1, input.patchMedia.frame_count || 1);
    return perFrame * Math.max(0.15, areaRatio);
  }
  return full * Math.max(0.15, areaRatio);
}

export function draftSettingsFor(settings: UiSettings, stepDraft: StepDraft | null): UiSettings {
  if (!stepDraft) return settings;
  return {
    ...settings,
    step_stages: (settings.step_stages ?? []).map((entry) =>
      entry.step === stepDraft.step
        ? { ...entry, params: { ...entry.params, ...stepDraft.params } }
        : entry,
    ),
  };
}

export function patchStageLimitFor(
  plan: readonly PlanStage[],
  stepDraft: StepDraft | null,
): number | null {
  if (!stepDraft) return null;
  const at = plan.findIndex((stage) => stage.kind === stepDraft.step);
  return at < 0 ? null : at + 1;
}

export function patchDragReadyFor(input: {
  patches: AppSnapshot['runtime']['patches'];
  patchMedia: MediaItem | undefined;
  patchRegion: PatchRegion | null;
  patchStageLimit: number | null;
  isStepDone?: (
    state: PatchState | undefined,
    mediaId: string,
    region: PatchRegion,
    stageLimit: number,
  ) => boolean;
}): Record<PatchSlot, boolean> {
  const stepDone = input.isStepDone ?? patchStepDone;
  const ready = (slot: PatchSlot): boolean =>
    Boolean(
      input.patchStageLimit !== null &&
      input.patchMedia &&
      input.patchRegion &&
      stepDone(
        input.patches?.[slot],
        input.patchMedia.id,
        input.patchRegion,
        input.patchStageLimit,
      ),
    );
  return { a: ready('a'), b: ready('b') };
}

export function patchInputFor(input: {
  patchActive: boolean;
  patchMedia: MediaItem | undefined;
  draftSettings: UiSettings;
  task: TaskKind;
  audioHasSource: boolean;
  capabilities?: CapabilityInfo | null;
}): StartBatchInput | null {
  return input.patchActive && input.patchMedia
    ? buildStartInput(input.draftSettings, {
        mediaIds: [input.patchMedia.id],
        task: input.task,
        batchMode: false,
        hasAudio: input.audioHasSource,
        ...(input.capabilities ? { capabilities: input.capabilities } : {}),
      })
    : null;
}

export function patchSyncPlanFor(input: {
  installed: string;
  seenPick: string;
  patchBPick: PatchReplace | null;
  suggestionPick: SuggestionPick | null;
  catalog: AppSnapshot['catalog'];
  patchInput: StartBatchInput | null;
  patchMedia: MediaItem | undefined;
  patchRegion: PatchRegion | null;
  patchFrame: number;
  patchPlan: readonly PatchPlanEntry[];
  patchStageLimit: number | null;
  patchDragReady: Record<PatchSlot, boolean>;
}): PatchSyncPlan {
  const pickKey = input.patchBPick
    ? `replace:${input.patchBPick.fix}|${input.patchBPick.model_id}`
    : input.suggestionPick
      ? `alt:${input.suggestionPick.planId}${input.suggestionPick.offers?.length ? `:${input.suggestionPick.offers.join(',')}` : ''}`
      : '';
  const renewed = Boolean(pickKey) && pickKey !== input.seenPick;
  const bInstalled = input.patchBPick
    ? input.catalog.models.some(
        (model) => model.model_id === input.patchBPick!.model_id && model.installed,
      ) ||
      (input.patchBPick.fix === 'upscale' &&
        (input.catalog.photo_models ?? []).some(
          (model) => model.model_id === input.patchBPick!.model_id && model.installed,
        ))
      ? '1'
      : '0'
    : input.suggestionPick
      ? [
          input.suggestionPick.change.model_id,
          input.suggestionPick.change.upscaler_model_id,
          ...(input.suggestionPick.change.fixes ?? []).map((entry) => entry.model_id),
          ...(input.suggestionPick.change.steps ?? []).map((entry) => entry.model_id ?? ''),
        ]
          .filter(Boolean)
          .every(
            (id) =>
              input.catalog.models.some((model) => model.model_id === id && model.installed) ||
              (input.catalog.photo_models ?? []).some(
                (model) => model.model_id === id && model.installed,
              ),
          )
        ? '1'
        : '0'
      : '';
  const aRequest: PatchWanted | null =
    input.patchInput && input.patchMedia && input.patchRegion && input.patchPlan.length > 0
      ? {
          mediaId: input.patchMedia.id,
          slot: 'a',
          region: input.patchRegion,
          frameIndex: input.patchFrame,
          input: input.patchInput,
          repairRev: input.patchMedia.repair_rev ?? 0,
          removeRev: input.patchMedia.remove_rev ?? 0,
          stageLimit: input.patchStageLimit,
        }
      : null;
  const bRequest: PatchWanted | null =
    input.patchInput &&
    input.patchMedia &&
    input.patchRegion &&
    (input.patchBPick || input.suggestionPick)
      ? {
          mediaId: input.patchMedia.id,
          slot: 'b',
          region: input.patchRegion,
          frameIndex: input.patchFrame,
          input: input.patchInput,
          ...(input.patchBPick
            ? { replace: input.patchBPick }
            : {
                alternative: input.suggestionPick!.planId,
                ...(input.suggestionPick!.offers?.length
                  ? { alternativeOffers: input.suggestionPick!.offers }
                  : {}),
              }),
          repairRev: input.patchMedia.repair_rev ?? 0,
          removeRev: input.patchMedia.remove_rev ?? 0,
          stageLimit: input.patchStageLimit,
        }
      : null;
  return {
    pickKey,
    a: {
      request: aRequest,
      installed: input.installed,
      renewed: false,
      dragReady: input.patchDragReady.a,
    },
    b: {
      request: bRequest,
      installed: `${input.installed}|${bInstalled}`,
      renewed,
      dragReady: input.patchDragReady.b,
    },
  };
}

export function patchSlotStageFor(plan: readonly PlanStage[], fix: string): PlanStage | undefined {
  return plan.find((stage) =>
    fix === 'upscale' ? stage.kind === 'upscale' && stage.role === 'primary' : stage.fix === fix,
  );
}

export function patchBModelFor(
  catalog: AppSnapshot['catalog'],
  patchBPick: PatchReplace | null,
): CatalogModel | undefined {
  return patchBPick
    ? catalog.models.find((model) => model.model_id === patchBPick.model_id)
    : undefined;
}

// A photo bundle (Kandinsky ImageSR) can be B for the size step too.
export function patchBBundleFor(
  catalog: AppSnapshot['catalog'],
  patchBPick: PatchReplace | null,
): CatalogVideoModel | undefined {
  return patchBPick && patchBPick.fix === 'upscale'
    ? (catalog.photo_models ?? []).find((model) => model.model_id === patchBPick.model_id)
    : undefined;
}

export function patchBNameFor(
  patchBModel: CatalogModel | undefined,
  patchBBundle: CatalogVideoModel | undefined,
): string {
  return patchBModel
    ? displayName(patchBModel)
    : patchBBundle
      ? patchBBundle.name.split(' — ')[0]
      : '';
}

export function followAutopilotSuggestionPick(
  suggestionPick: SuggestionPick,
  autopilot: AutopilotPlan | null | undefined,
): SuggestionPick {
  if (
    autopilot &&
    autopilot.plan_id !== suggestionPick.planId &&
    !autopilot.alternatives?.some((alternative) => alternative.plan_id === suggestionPick.planId) &&
    autopilot.change
  ) {
    return {
      ...suggestionPick,
      planId: autopilot.plan_id,
      change: { ...autopilot.change },
    };
  }
  return suggestionPick;
}

export function suggestionModelNameFor(
  snapshot: Pick<AppSnapshot, 'catalog' | 'edit'>,
  suggestionPick: SuggestionPick | null,
): string {
  if (!suggestionPick) return '';
  const id = suggestionPick.change.model_id || suggestionPick.change.upscaler_model_id || '';
  if (!id) return '';
  const name = modelDisplayName(snapshot, id, true);
  return name === 'a model' ? id : name;
}

export function patchCompareFor(
  input: {
    patchBPick: PatchReplace | null;
    patchBModel: CatalogModel | undefined;
    patchBBundle: CatalogVideoModel | undefined;
    patchBName: string;
    getSlotStage: (fix: string) => PlanStage | undefined;
    suggestionPick: SuggestionPick | null;
    patchPlan: PatchPlanEntry[];
    patchAnswerB: PatchState | null;
    suggestionModelName: string;
    snapshot: Pick<AppSnapshot, 'catalog' | 'edit'>;
  },
  tr: Translator = translate,
): PatchCompare | null {
  if (input.patchBPick && (input.patchBModel || input.patchBBundle)) {
    const stage = input.getSlotStage(input.patchBPick.fix);
    const fixLabel =
      patchRowLabel(input.patchBPick.fix, tr) || FIX_LABELS[input.patchBPick.fix as FixKind];
    return {
      kind: 'model',
      label:
        input.patchBPick.fix === 'upscale'
          ? tr('viewer.patch.upscaler')
          : tr('viewer.patch.fixModel', { fix: fixLabel }),
      aName: stage?.model
        ? displayName(stage.model)
        : stage?.photoModel
          ? stage.photoModel.name.split(' — ')[0]
          : tr('viewer.patch.current'),
      bName: input.patchBName,
      fix: input.patchBPick.fix,
      modelId: input.patchBPick.model_id,
    };
  }
  if (input.suggestionPick) {
    return {
      kind: 'plan',
      label: tr('viewer.patch.plan'),
      groupLabel: tr('viewer.patch.comparePlansAria'),
      aName: tr('viewer.patch.asSet'),
      bName: tr('viewer.patch.suggested'),
      bEntries: suggestedEntries(
        input.patchPlan,
        input.patchAnswerB?.steps,
        input.suggestionPick.change,
        input.suggestionModelName,
        (id) => {
          const name = modelDisplayName(input.snapshot, id, true);
          return name === 'a model' ? id : name;
        },
      ),
    };
  }
  return null;
}

const PATCH_ROW_KEYS: Record<string, MessageKey> = {
  lowlight: 'modelCatalog.step.lowlight',
  dereflect: 'modelCatalog.step.dereflect',
  upscale: 'viewer.patch.upscaler',
  dehalo: 'modelCatalog.step.dehalo',
  sharpen: 'modelCatalog.step.sharpen',
  grain: 'modelCatalog.step.grain',
  faces: 'benchmark.role.faces',
  text: 'modelCatalog.step.text',
  noise: 'benchmark.role.noise',
  blur: 'benchmark.role.blur',
  jpeg: 'modelCatalog.fix.jpeg',
  colour: 'benchmark.role.colour',
};

export function patchRowLabel(key: string, tr: Translator = translate): string {
  const msgKey = PATCH_ROW_KEYS[key];
  if (msgKey) return tr(msgKey);
  return FIX_LABELS[key as FixKind] ?? '';
}

export function previewMediaReasonFor(
  selectedMedia: MediaItem | undefined,
  note: (media: MediaItem) => string = (media) => preparingNote({ media }),
): string {
  return selectedMedia && selectedMedia.probe_status !== 'ready' ? note(selectedMedia) : '';
}

export function isSquareOffered(input: {
  task: UiSettings['task'];
  singleFrame: boolean;
  patchAvailable: boolean;
  patchMedia: MediaItem | undefined;
  patchSequence: boolean;
}): boolean {
  return Boolean(
    input.task !== 'edit' &&
    !input.singleFrame &&
    input.patchAvailable &&
    (input.patchMedia || input.patchSequence),
  );
}

export function isSectionOffer(input: {
  sectionOffered: boolean;
  task: UiSettings['task'];
  selectedMedia: MediaItem | undefined;
}): boolean {
  return Boolean(
    (input.sectionOffered ||
      (input.task === 'video' &&
        input.selectedMedia?.kind === 'video' &&
        input.selectedMedia.probe_status !== 'ready')) &&
    input.task !== 'edit' &&
    input.selectedMedia?.kind === 'video',
  );
}

export function isSquareDisabled(input: {
  patchJobBusy: boolean;
  previewMediaReason: string;
  patchSequence: boolean;
  patchPlan: readonly PatchPlanEntry[];
  suggestionPick: SuggestionPick | null;
}): boolean {
  return (
    input.patchJobBusy ||
    Boolean(input.previewMediaReason) ||
    input.patchSequence ||
    (input.patchPlan.length === 0 && !input.suggestionPick)
  );
}

export function squareDisabledReasonFor(
  input: {
    patchJobBusy: boolean;
    previewMediaReason: string;
    patchSequence: boolean;
    patchPlan: readonly PatchPlanEntry[];
    suggestionPick: SuggestionPick | null;
  },
  tr: Translator = translate,
): string {
  return input.patchJobBusy
    ? tr('modelPicker.availableWhenFinished')
    : input.previewMediaReason
      ? input.previewMediaReason
      : input.patchSequence
        ? tr('viewer.patch.playbackCopyReady')
        : input.patchPlan.length === 0 && !input.suggestionPick
          ? tr('viewer.patch.tickToolOrSize')
          : '';
}

/** Playable image sequence: at least 2 frames (under 2 shows as a photo with no copy). */
export function isPlayableSequence(
  media: Pick<MediaItem, 'kind' | 'image_sequence' | 'frame_count'> | undefined,
): boolean {
  return Boolean(media?.kind === 'video' && media.image_sequence && (media.frame_count ?? 0) >= 2);
}

/** True when a playable image sequence already has a ready playback copy URL. */
export function isSequenceProxyReady(
  media: Pick<MediaItem, 'kind' | 'image_sequence' | 'frame_count' | 'proxy'> | undefined,
): boolean {
  return Boolean(isPlayableSequence(media) && media?.proxy?.state === 'ready' && media.proxy.url);
}

// A section is chosen in the player; an image sequence waits until its playback copy is ready.
export function isSectionSequence(selectedMedia: MediaItem | undefined): boolean {
  return Boolean(
    selectedMedia?.kind === 'video' &&
    selectedMedia.image_sequence &&
    !isSequenceProxyReady(selectedMedia),
  );
}

export function isSectionDisabled(input: {
  otherJobBusy: boolean;
  previewMediaReason: string;
  sectionSequence: boolean;
  previewVideoWaiting: boolean;
  previewVideoReady: boolean;
  hasNothingToRun: boolean;
}): boolean {
  return (
    input.otherJobBusy ||
    Boolean(input.previewMediaReason) ||
    input.sectionSequence ||
    input.previewVideoWaiting ||
    !input.previewVideoReady ||
    input.hasNothingToRun
  );
}

export function sectionDisabledReasonFor(
  input: {
    otherJobBusy: boolean;
    previewMediaReason: string;
    sectionSequence: boolean;
    previewVideoWaiting: boolean;
    previewVideoReady: boolean;
    /** The viewer could not play the video: nothing is loading any more. */
    previewVideoFailed?: boolean;
    hasNothingToRun: boolean;
  },
  tr: Translator = translate,
): string {
  return input.otherJobBusy || input.previewVideoWaiting
    ? tr('modelPicker.availableWhenFinished')
    : input.previewMediaReason
      ? input.previewMediaReason
      : input.sectionSequence
        ? tr('viewer.patch.playbackCopyReady')
        : !input.previewVideoReady
          ? input.previewVideoFailed
            ? tr('viewer.patch.videoPlaybackFailed')
            : tr('viewer.patch.videoPlaybackLoads')
          : input.hasNothingToRun
            ? tr('viewer.patch.tickFixOrSize')
            : '';
}

export function isFootPreviewDisabled(input: {
  anyPreviewOn: boolean;
  patchOn?: boolean;
  bothPreviewsOffered: boolean;
  patchJobBusy: boolean;
  otherJobBusy: boolean;
  previewMediaReason: string;
  squareOffered: boolean;
  squareDisabled: boolean;
  sectionDisabled: boolean;
  patchNeedsDownload?: boolean;
  patchDownloading?: boolean;
  offline?: boolean;
}): boolean {
  return input.anyPreviewOn
    ? false
    : input.bothPreviewsOffered
      ? (input.patchJobBusy && input.otherJobBusy) || Boolean(input.previewMediaReason)
      : input.squareOffered
        ? input.squareDisabled ||
          Boolean(input.patchNeedsDownload && !input.patchDownloading && input.offline)
        : input.sectionDisabled;
}

export function footPreviewTitleFor(
  input: {
    anyPreviewOn: boolean;
    patchOn: boolean;
    sectionOn: boolean;
    sectionState: SectionPhase;
    bothPreviewsOffered: boolean;
    patchJobBusy: boolean;
    otherJobBusy: boolean;
    previewMediaReason: string;
    squareOffered: boolean;
    squareDisabled: boolean;
    patchSequence: boolean;
    selectedMediaKind: MediaItem['kind'] | undefined;
    sectionOffer: boolean;
    sectionDisabled: boolean;
    sectionDisabledReason: string;
    patchNeedsDownload?: boolean;
    patchDownloading?: boolean;
    patchDownloadSize?: string;
    offline?: boolean;
  },
  tr: Translator = translate,
): string {
  const downloadTitle = () =>
    input.offline
      ? tr('viewer.patch.offline')
      : input.patchDownloadSize
        ? tr('viewer.patch.downloadThenPreviewTitle', { size: input.patchDownloadSize })
        : tr('viewer.patch.downloadThenPreviewUnknownTitle');
  if (input.sectionOn) {
    if (input.sectionState.kind === 'empty') return backendDetail(input.sectionState.reason, tr);
    if (input.sectionState.kind === 'done' && !input.sectionState.stale)
      return tr('viewer.section.closeTitle');
    const secNeedsDl =
      (input.sectionState.kind === 'ready' ||
        (input.sectionState.kind === 'done' && input.sectionState.stale) ||
        input.sectionState.kind === 'failed') &&
      Boolean(input.sectionState.download || input.sectionState.downloadNeeded);
    if (input.offline && secNeedsDl) return tr('viewer.patch.offline');
    return '';
  }
  if (input.anyPreviewOn) {
    return input.patchOn
      ? tr('viewer.patch.closeSquareTitle')
      : tr('viewer.patch.closePreviewTitle');
  }
  return input.bothPreviewsOffered
    ? input.patchJobBusy && input.otherJobBusy
      ? tr('modelPicker.availableWhenFinished')
      : input.previewMediaReason || tr('viewer.patch.bothTitle')
    : input.squareOffered
      ? input.squareDisabled
        ? input.patchJobBusy
          ? tr('modelPicker.availableWhenFinished')
          : input.previewMediaReason
            ? input.previewMediaReason
            : input.patchSequence
              ? tr('viewer.patch.playbackCopyReady')
              : tr('viewer.patch.chooseSizeOrTool')
        : input.patchNeedsDownload && !input.patchDownloading
          ? downloadTitle()
          : input.selectedMediaKind === 'video'
            ? tr('viewer.patch.dragSquareVideo')
            : tr('viewer.patch.dragSquarePhoto')
      : input.sectionOffer
        ? input.sectionDisabled
          ? input.sectionDisabledReason
          : tr('viewer.patch.runsSectionTitle')
        : '';
}

interface PreviewSquareBindings {
  isOpen: () => boolean;
  patchState: (slot: PatchSlot) => PatchState | undefined;
  setPending: (value: Record<PatchSlot, boolean>) => void;
  setErrors: (value: Record<PatchSlot, string>) => void;
  onWantedKeyChange: () => void;
  onAnsweredKeyChange: () => void;
  onSettleTimersChange: () => void;
}

const PATCH_REPORT_DELAY = 300;
const PATCH_DRAG_INTERVAL = 100;

export class PreviewSquare {
  // Per slot: the last request's key and place, its pending timer, and the request itself.
  private readonly patchKeys: Record<PatchSlot, string> = { a: '', b: '' };
  private readonly patchPlaces: Record<PatchSlot, string> = { a: '', b: '' };
  private readonly patchActiveOnHost: Record<PatchSlot, boolean> = { a: false, b: false };
  private readonly patchTimers: Record<PatchSlot, ReturnType<typeof setTimeout> | undefined> = {
    a: undefined,
    b: undefined,
  };
  private readonly patchLatest: Record<PatchSlot, PatchWanted | null> = { a: null, b: null };
  // Set by Download and preview: the request that follows the install must run, not wait.
  patchForceNext = false;
  // A request the host refused: shown as that slot's failed state until the next request.
  private patchErrors: Record<PatchSlot, string> = { a: '', b: '' };
  private readonly patchSentCount: Record<PatchSlot, number> = { a: 0, b: 0 };
  // The request of a slot that the host has not answered yet, and the force flag a request has to
  // go out with again once its answer was dropped (the plan was worked out again meanwhile).
  private readonly patchInFlight: Record<PatchSlot, { force: boolean } | null> = {
    a: null,
    b: null,
  };
  private readonly patchRedo: Record<PatchSlot, { force: boolean } | null> = { a: null, b: null };
  // The picture on a slot is of earlier settings from the moment the wanted request differs from
  // the last one the host answered, until the host has had time to report the new run.
  readonly patchWantedKey: Record<PatchSlot, string> = { a: '', b: '' };
  readonly patchAnsweredKey: Record<PatchSlot, string> = { a: '', b: '' };
  readonly patchSettleTimers: Record<PatchSlot, ReturnType<typeof setTimeout> | undefined> = {
    a: undefined,
    b: undefined,
  };
  private patchPending: Record<PatchSlot, boolean> = { a: false, b: false };
  private readonly patchDragSent: Record<PatchSlot, number> = { a: 0, b: 0 };
  private readonly patchHadMissing: Record<PatchSlot, boolean> = { a: false, b: false };
  private readonly patchMissingTargetKey: Record<PatchSlot, string> = { a: '', b: '' };

  constructor(private readonly bindings: PreviewSquareBindings) {}

  setPatchPending(slot: PatchSlot, pending: boolean): void {
    if (this.patchPending[slot] !== pending) {
      this.patchPending = { ...this.patchPending, [slot]: pending };
      this.bindings.setPending(this.patchPending);
    }
  }

  private markPatchPending(slot: PatchSlot): void {
    const differs =
      this.patchWantedKey[slot] !== '' && this.patchWantedKey[slot] !== this.patchAnsweredKey[slot];
    if (differs || !this.patchSettleTimers[slot]) this.setPatchPending(slot, differs);
  }

  private setPatchError(slot: PatchSlot, error: string): void {
    this.patchErrors = { ...this.patchErrors, [slot]: error };
    this.bindings.setErrors(this.patchErrors);
  }

  holdPatch(slot: PatchSlot): void {
    this.patchLatest[slot] = null;
    this.patchSentCount[slot]++;
    // The answer of a request still on its way is dropped now: the plan that follows asks again.
    const flying = this.patchInFlight[slot];
    if (flying) {
      this.patchInFlight[slot] = null;
      this.patchRedo[slot] = flying;
      this.patchKeys[slot] = '';
    }
    // What is on the square is about to be of earlier settings.
    if (this.patchWantedKey[slot]) this.setPatchPending(slot, true);
    if (this.patchTimers[slot]) {
      clearTimeout(this.patchTimers[slot]);
      this.patchTimers[slot] = undefined;
      // Never sent: the request is made again from the plan that follows.
      this.patchKeys[slot] = '';
    }
  }

  private sendPatch(request: PatchWanted, force: boolean): void {
    const { slot } = request;
    if (this.patchTimers[slot]) clearTimeout(this.patchTimers[slot]);
    this.patchTimers[slot] = undefined;
    if (!api.isTauri()) return;
    const forced = force || this.patchForceNext;
    this.patchForceNext = false;
    const sentAt = ++this.patchSentCount[slot];
    this.patchActiveOnHost[slot] = true;
    this.patchInFlight[slot] = { force: forced };
    this.patchRedo[slot] = null;
    const sentKey = patchRequestKey(request);
    if (this.patchErrors[slot]) this.setPatchError(slot, '');
    const before = this.bindings.patchState(slot);
    const hadPicture = Boolean(
      before &&
      before.media_id === request.mediaId &&
      before.region?.x === request.region.x &&
      before.region?.y === request.region.y &&
      before.region?.width === request.region.width &&
      before.region?.height === request.region.height &&
      before.steps.some((step) => step.url !== ''),
    );
    api
      .requestPatchPreview({
        mediaId: request.mediaId,
        slot,
        region: request.region,
        frameIndex: request.frameIndex ?? null,
        input: request.input,
        replace: request.replace ?? null,
        alternative: request.alternative ?? null,
        ...(request.alternativeOffers?.length
          ? { alternativeOffers: request.alternativeOffers }
          : {}),
        stageLimit: request.stageLimit ?? null,
        force: forced,
      })
      .then(() => {
        if (sentAt !== this.patchSentCount[slot]) return;
        this.patchInFlight[slot] = null;
        this.patchAnsweredKey[slot] = sentKey;
        this.bindings.onAnsweredKeyChange();
        // The host reports the run a moment after it has answered; only an older picture at this
        // place needs to stay marked while waiting for that report.
        clearTimeout(this.patchSettleTimers[slot]);
        if (!hadPicture) {
          this.patchSettleTimers[slot] = undefined;
          this.bindings.onSettleTimersChange();
          this.markPatchPending(slot);
          return;
        }
        this.patchSettleTimers[slot] = setTimeout(() => {
          this.patchSettleTimers[slot] = undefined;
          this.bindings.onSettleTimersChange();
          this.markPatchPending(slot);
        }, PATCH_REPORT_DELAY);
        this.bindings.onSettleTimersChange();
      })
      .catch((error) => {
        console.error('Could not ask for the preview patch', error);
        // Only the newest request of a slot says what is on screen.
        if (sentAt === this.patchSentCount[slot]) this.patchInFlight[slot] = null;
        if (this.bindings.isOpen() && sentAt === this.patchSentCount[slot]) {
          this.setPatchError(slot, plainError(error).message);
        }
      });
  }

  syncPatch(
    slot: PatchSlot,
    request: PatchWanted | null,
    installed: string,
    renewed = false,
    dragReady = false,
  ): void {
    this.patchLatest[slot] = request;
    if (!request) {
      this.patchSentCount[slot]++;
      this.patchInFlight[slot] = null;
      this.patchRedo[slot] = null;
      this.patchWantedKey[slot] = '';
      this.bindings.onWantedKeyChange();
      this.patchAnsweredKey[slot] = '';
      this.bindings.onAnsweredKeyChange();
      clearTimeout(this.patchSettleTimers[slot]);
      this.patchSettleTimers[slot] = undefined;
      this.bindings.onSettleTimersChange();
      this.setPatchPending(slot, false);
      if (this.patchErrors[slot]) this.setPatchError(slot, '');
      if (this.patchTimers[slot]) clearTimeout(this.patchTimers[slot]);
      this.patchTimers[slot] = undefined;
      if ((this.patchKeys[slot] || this.patchActiveOnHost[slot]) && api.isTauri()) {
        void Promise.resolve(api.cancelPatchPreview(slot)).catch(() => undefined);
      }
      this.patchActiveOnHost[slot] = false;
      this.patchKeys[slot] = '';
      this.patchPlaces[slot] = '';
      this.patchHadMissing[slot] = false;
      this.patchMissingTargetKey[slot] = '';
      return;
    }
    this.patchWantedKey[slot] = patchRequestKey(request);
    this.bindings.onWantedKeyChange();
    this.markPatchPending(slot);
    const targetIdentity = `${request.mediaId}|${request.input.model_id ?? ''}|${request.input.video_model_id ?? ''}|${request.replace?.model_id ?? ''}|${request.alternative ?? ''}`;
    const hasMissing = installed.includes('0');
    const becameInstalled =
      this.patchHadMissing[slot] &&
      !hasMissing &&
      installed !== '' &&
      this.patchMissingTargetKey[slot] === targetIdentity;
    this.patchHadMissing[slot] = hasMissing;
    this.patchMissingTargetKey[slot] = targetIdentity;
    const key = `${patchRequestKey(request)}|${installed}`;
    if (key === this.patchKeys[slot]) return;
    if (request.stageLimit != null) {
      // The slider moves: at most one request every 100 ms, the last one always, and only
      // once the photo has been analysed (the step is done), so the model runs no more.
      if (!dragReady) return;
      this.patchKeys[slot] = key;
      this.patchPlaces[slot] =
        `${request.mediaId}|${request.frameIndex ?? -1}|${request.region.x}|${request.region.y}|${request.region.width}|${request.region.height}`;
      if (this.patchTimers[slot]) clearTimeout(this.patchTimers[slot]);
      const wait = Math.max(0, PATCH_DRAG_INTERVAL - (Date.now() - this.patchDragSent[slot]));
      const fire = (): void => {
        this.patchTimers[slot] = undefined;
        const latest = this.patchLatest[slot];
        if (!latest || latest.stageLimit == null) return;
        this.patchDragSent[slot] = Date.now();
        this.sendPatch(latest, false);
      };
      if (wait === 0) fire();
      else this.patchTimers[slot] = setTimeout(fire, wait);
      return;
    }
    this.patchKeys[slot] = key;
    const place = `${request.mediaId}|${request.frameIndex ?? -1}|${request.region.x}|${request.region.y}|${request.region.width}|${request.region.height}`;
    if (this.patchTimers[slot]) clearTimeout(this.patchTimers[slot]);
    const redo = this.patchRedo[slot];
    if (place !== this.patchPlaces[slot] || renewed || becameInstalled) {
      // Opening, resizing, moving the square, seeking a frame, or finishing a required download runs immediately.
      this.patchPlaces[slot] = place;
      this.sendPatch(request, true);
    } else if (redo) {
      // The answer of the request before was dropped: it goes out again as it was.
      this.sendPatch(request, redo.force);
    } else {
      this.patchTimers[slot] = setTimeout(() => this.sendPatch(request, false), 400);
    }
  }

  updatePatch(): void {
    for (const slot of ['a', 'b'] as const) {
      const request = this.patchLatest[slot];
      if (request) this.sendPatch(request, true);
    }
  }

  clearRequestTimers(): void {
    for (const timer of Object.values(this.patchTimers)) if (timer) clearTimeout(timer);
  }
}
