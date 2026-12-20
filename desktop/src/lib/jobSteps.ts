import { backendDetail, backendStageName } from './backendText';
import { formatNumber, translate, type Translator } from './i18n';
import { stepLabel as catalogStepLabel } from './modelCopy';
import { INTERPOLATION_BY_TARGET, slowMotionName } from './planLine';
import { STEPS } from './steps';
import type { JobStep, LastSteps, UiSettings } from './types';

export type StepNameSettings = Pick<UiSettings, 'output_scale'> &
  Partial<
    Pick<
      UiSettings,
      | 'task'
      | 'video_target_resolution'
      | 'video_interpolation'
      | 'video_slow_motion'
      | 'target_size'
    >
  > & {
    /** The upscale step is a photo bundle (Kandinsky ImageSR) run at the same size. */
    enhance?: boolean;
  };

export interface PlanMark {
  name: string;
  state: JobStep['state'];
}

export interface StepChip {
  id: string;
  label: string;
  pressed?: boolean;
  disabled?: boolean;
  title?: string;
  skipped?: boolean;
  running?: boolean;
  missing?: boolean;
}

/** Plan-line name for a running or queued job step. */
export function stepName(
  step: Pick<JobStep, 'kind' | 'fix'> & { label?: string },
  settings: StepNameSettings,
  isVideo = settings.task === 'video',
  tr: Translator = translate,
): string {
  const fmtInt = (n: number) => formatNumber(n, { useGrouping: false });
  if (step.fix) {
    if (step.fix === 'jpeg') return isVideo ? tr('modelCatalog.step.compression') : 'JPEG';
    if (step.fix === 'blur') return tr('benchmark.role.blur');
    if (step.fix === 'noise') return tr('benchmark.role.noise');
    if (step.fix === 'colour') return tr('benchmark.role.colour');
    return step.label ? backendStageName(step.label, tr) : tr('statusBar.processing');
  }
  if (step.kind === 'deblock') return isVideo ? tr('modelCatalog.step.compression') : 'JPEG';
  if (step.kind === 'upscale' || step.kind === 'video') {
    if (step.kind === 'video' && settings.video_target_resolution) {
      return tr('recipes.plan.upscaleToPx', { px: fmtInt(settings.video_target_resolution) });
    }
    // A photo's target size names itself (the label the plan row got).
    if (settings.task === 'upscale' && settings.target_size && step.label)
      return backendStageName(step.label, tr);
    if (settings.enhance && settings.output_scale === 1) return tr('shell.enhance.heading');
    return settings.output_scale > 0
      ? tr('recipes.plan.upscaleScale', { scale: fmtInt(settings.output_scale) })
      : tr('statusBar.action.upscale');
  }
  if (step.kind === 'restore') return tr('recipes.plan.fix');
  if (step.kind === 'edit') return tr('statusBar.action.edit');
  if (step.kind === 'deflicker') return tr('modelCatalog.step.deflicker');
  if (step.kind === 'interpolate') {
    const slow = slowMotionName(settings, tr);
    if (slow) return slow;
    const target = settings.video_interpolation;
    if (target === 'x2') return tr('recipes.plan.framesScale', { scale: fmtInt(2) });
    if (target === 'x4') return tr('recipes.plan.framesScale', { scale: fmtInt(4) });
    if (target && target !== 'off' && target in INTERPOLATION_BY_TARGET) {
      return INTERPOLATION_BY_TARGET[target as keyof typeof INTERPOLATION_BY_TARGET];
    }
    return step.label ?? tr('enhance.jobSteps.interpolateFallback');
  }
  if (step.kind === 'audio_denoise') return tr('modelCatalog.step.audioNoise');
  if (step.kind === 'remove_background') return tr('modelCatalog.step.background');
  if (step.kind === 'deinterlace') return tr('modelCatalog.step.deinterlace');
  if (step.kind === 'stabilise') return tr('modelCatalog.step.stabilise');
  if (step.kind === 'repair') return tr('modelCatalog.step.repair');
  if (step.kind === 'dereflect') return tr('modelCatalog.step.dereflect');
  if (step.kind === 'lowlight') return tr('modelCatalog.step.lowlight');
  return (
    (step.label ? backendStageName(step.label, tr) : '') ||
    catalogStepLabel(step.kind, tr) ||
    backendStageName(STEPS.find((entry) => entry.id === step.kind)?.label ?? '', tr) ||
    tr('statusBar.processing')
  );
}

/** Viewer and status-bar label for a job of two or more steps (excluding `skipped_before_start`). */
export function stepLabel(
  steps: readonly JobStep[],
  settings: StepNameSettings = { output_scale: 0 },
  isVideo = settings.task === 'video',
  tr: Translator = translate,
): string {
  const fmtInt = (n: number) => formatNumber(n, { useGrouping: false });
  const active = steps.filter((step) => !step.skipped_before_start);
  const hadSkippedBeforeStart = active.length < steps.length;
  if (active.length === 0) return '';
  if (active.length < 2 && !hadSkippedBeforeStart) return '';
  const runningIndex = active.findIndex((step) => step.state === 'running');
  if (runningIndex >= 0) {
    const name = stepName(active[runningIndex], settings, isVideo, tr);
    return tr('enhance.jobSteps.stepOf', {
      current: fmtInt(runningIndex + 1),
      total: fmtInt(active.length),
      name,
    });
  }
  for (let index = active.length - 1; index >= 0; index -= 1) {
    const step = active[index];
    if (step.state === 'skipped' || step.state === 'done') {
      const name = stepName(step, settings, isVideo, tr);
      return step.state === 'skipped'
        ? tr('enhance.jobSteps.stepOfSkipped', {
            current: fmtInt(index + 1),
            total: fmtInt(active.length),
            name,
          })
        : tr('enhance.jobSteps.stepOf', {
            current: fmtInt(index + 1),
            total: fmtInt(active.length),
            name,
          });
    }
  }
  return '';
}

/** Pair plan-line names with their live step states when they match the running job. */
export function planMarks(steps: readonly JobStep[], names: readonly string[]): PlanMark[] {
  const active = steps.filter((step) => !step.skipped_before_start);
  if (active.length < 2 || active.length !== names.length) return [];
  return names.map((name, index) => ({
    name,
    state: active[index].state,
  }));
}

/** Split `<job_id>#<index>` into its job id and step index, or null for other targets. */
export function parseStepTarget(target: string): { jobId: string; index: number } | null {
  const hash = target.indexOf('#');
  if (hash <= 0) return null;
  const raw = target.slice(hash + 1);
  if (!/^\d+$/.test(raw)) return null;
  return { jobId: target.slice(0, hash), index: Number(raw) };
}

/** False only when a `<job>#<index>` target no longer points to a kept step of `lastSteps`. */
export function validStepTarget(
  target: string,
  lastSteps: LastSteps | null | undefined,
  mediaId: string,
): boolean {
  if (!target.includes('#')) return true;
  if (!lastSteps || lastSteps.media_id !== mediaId || lastSteps.steps.length < 2) return false;
  const parsed = parseStepTarget(target);
  if (!parsed || parsed.jobId !== lastSteps.job_id) return false;
  if (parsed.index < 0 || parsed.index >= lastSteps.steps.length - 1) return false;
  const step = lastSteps.steps[parsed.index];
  return Boolean(step && step.state !== 'skipped' && step.kept);
}

/** Comparison side label (`After Noise`) for a step target of `lastSteps`. */
export function stepShowingLabel(
  target: string,
  lastSteps: LastSteps | null | undefined,
  settings: StepNameSettings,
  tr: Translator = translate,
): string {
  const parsed = parseStepTarget(target);
  if (!parsed || !lastSteps || parsed.jobId !== lastSteps.job_id) return '';
  if (parsed.index < 0 || parsed.index >= lastSteps.steps.length - 1) return '';
  const step = lastSteps.steps[parsed.index];
  if (!step) return '';
  return tr('enhance.jobSteps.afterStep', { step: stepName(step, settings, false, tr) });
}

/** Step result chips for the viewer head when the last photo job had two or more steps. */
export function resultStepChips(
  lastSteps: LastSteps,
  showingTarget: string,
  settings: StepNameSettings,
  jobScale?: number,
  tr: Translator = translate,
): StepChip[] {
  const { steps, job_id: jobId } = lastSteps;
  const active = steps
    .map((step, index) => ({ step, index }))
    .filter(({ step }) => !step.skipped_before_start);
  if (active.length < 2) return [];
  if (active.some(({ step }) => step.kind === 'edit' || step.kind === 'video')) return [];
  const lastIndex = active[active.length - 1].index;
  return active.map(({ step, index }) => {
    const isLast = index === lastIndex;
    const id = isLast ? jobId : `${jobId}#${index}`;
    const name = stepName(step, settings, false, tr);
    const scale = jobScale && jobScale > 0 ? jobScale : settings.output_scale;
    const enhanced = Boolean(settings.enhance) && step.kind === 'upscale' && scale === 1;
    const label = enhanced
      ? tr('shell.enhance.heading')
      : isLast && step.kind === 'upscale'
        ? scale > 0
          ? `${formatNumber(scale, { useGrouping: false })}×`
          : tr('statusBar.action.upscale')
        : name;
    const skipped = step.state === 'skipped';
    const disabled = skipped || (!isLast && !step.kept);
    let title: string | undefined = step.note ? backendDetail(step.note, tr) : undefined;
    if (!skipped) {
      if (enhanced && isLast) title = tr('enhance.jobSteps.chipTitleEnhance');
      else if (isLast) title = tr('enhance.jobSteps.chipTitleFinished');
      else if (!step.kept) title = tr('enhance.jobSteps.chipTitleNotKept');
      else if (step.kind === 'remove_background') {
        title = tr('enhance.jobSteps.chipTitleBackground');
      } else if (step.kind === 'repair') {
        title = tr('enhance.jobSteps.chipTitleRepair');
      } else if (step.kind === 'dereflect') {
        title = tr('enhance.jobSteps.chipTitleReflections');
      } else if (step.kind === 'lowlight') {
        title = tr('enhance.jobSteps.chipTitleLowlight');
      } else title = tr('enhance.jobSteps.chipTitleFix', { step: name });
    }
    return {
      id,
      label,
      pressed: !disabled && showingTarget === id,
      disabled,
      skipped,
      title,
    };
  });
}
