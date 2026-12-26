/**
 * What the window says about Suggestions (docs/design/autopilot.md, 4.1, 7.6 and 8.3, and the
 * strings of docs/design/autopilot-window-copy.md): the host sends a state, reason codes and
 * numbers; this turns them into the lines `Found` and `Suggested` and their buttons.
 */
import { available } from './comingSoon';
import { sharpenLabel } from './finishRows';
import { strengthLabel } from './fixRows';
import { formatNumber, translate, type Translator } from './i18n';
import { fixLabel as catalogFixLabel, stepLabel as catalogStepLabel } from './modelCopy';
import type { PatchPlanEntry } from './previewPatch';
import { FIX_LABELS, PHASES, STEPS } from './steps';
import type {
  AppSnapshot,
  AutopilotApplied,
  AutopilotChange,
  AutopilotFinding,
  AutopilotFixChange,
  AutopilotOffer,
  AutopilotPlan,
  AutopilotReason,
  AutopilotRegion,
  FixKind,
  FixStageSelection,
  ModelAvailability,
  PatchStep,
  Quality,
  StepStageSelection,
  UiSettings,
} from './types';

type CatalogAvailabilityEntry = { model_id: string; availability?: ModelAvailability };

/** True when a suggested change names any coming-soon stand-in in the provided catalog. */
export function changeNamesComingSoon(
  change: AutopilotChange | undefined,
  models: readonly CatalogAvailabilityEntry[] | undefined,
): boolean {
  if (!change || !models?.length) return false;
  const availableIds = new Set(available(models).map((entry) => entry.model_id));
  const knownIds = new Set(models.map((entry) => entry.model_id));
  const isStandIn = (id: string | undefined): boolean =>
    Boolean(id && knownIds.has(id) && !availableIds.has(id));
  return (
    isStandIn(change.model_id) ||
    isStandIn(change.upscaler_model_id) ||
    (change.fixes ?? []).some((entry) => isStandIn(entry.model_id)) ||
    (change.steps ?? []).some((entry) => isStandIn(entry.model_id))
  );
}

/** The sentence the host refuses `Use` with when the photo or the settings changed (`CHANGED`). */
export const CHANGED_SENTENCE = 'The photo or the settings changed.';
/** The sentence the host refuses a check with while the check's own model is missing. */
export const MODEL_MISSING_SENTENCE = "Download the photo check's model first.";

/** The `?` of every `Not offered` line. */
const NOT_OFFERED_TIP =
  'Suggestions are calibrated with Content on Photo, Illustration, Film or Old video, Preset on Quick or Best, and Size on Same, 2×, or 4×.';

function levelWord(level: string, tr: Translator): string {
  switch (level) {
    case 'slight':
      return tr('suggestions.finding.level.slight');
    case 'clear':
      return tr('suggestions.finding.level.clear');
    case 'strong':
      return tr('suggestions.finding.level.strong');
    default:
      return '';
  }
}

function capital(text: string): string {
  return text.charAt(0).toUpperCase() + text.slice(1);
}

/** A finding in words (4.1, rule 2): levels are slight, Visible and Strong; JPEG damage never shows a quality number. */
export function findingWords(
  finding: Pick<AutopilotFinding, 'defect' | 'level' | 'evidence'>,
  isVideo = false,
  tr: Translator = translate,
): string {
  const level = levelWord(finding.level, tr);
  if (!level) return '';
  if (finding.defect === 'jpeg') {
    if (isVideo) {
      return finding.level === 'strong'
        ? tr('suggestions.finding.compressionHeavy')
        : tr('suggestions.finding.compression', { level });
    }
    return finding.level === 'strong'
      ? tr('suggestions.finding.jpegHeavy')
      : tr('suggestions.finding.jpeg', { level });
  }
  if (finding.defect === 'noise') return tr('suggestions.finding.noise', { level });
  if (finding.defect === 'blur') {
    const motion = finding.evidence?.kind === 'motion';
    if (motion) {
      return finding.level === 'strong'
        ? tr('suggestions.finding.motionBlurStrong')
        : tr('suggestions.finding.motionBlur');
    }
    return tr('suggestions.finding.blur', { level });
  }
  if (finding.defect === 'lowlight') {
    return finding.level === 'strong'
      ? tr('suggestions.finding.lowlightStrong')
      : tr('suggestions.finding.lowlight');
  }
  if (finding.defect === 'halos') {
    return finding.level === 'strong'
      ? tr('suggestions.finding.edgeHalosStrong')
      : tr('suggestions.finding.edgeHalos');
  }
  if (finding.defect === 'text') return tr('modelCatalog.step.text');
  if (finding.defect === 'scan') {
    return finding.evidence?.mode === 'telecine'
      ? tr('suggestions.finding.telecine')
      : tr('suggestions.finding.interlaced');
  }
  if (finding.defect === 'flicker') {
    return finding.level === 'strong'
      ? tr('suggestions.finding.flickerStrong')
      : tr('suggestions.finding.flicker');
  }
  if (finding.defect === 'shake') {
    return finding.level === 'strong'
      ? tr('suggestions.finding.shakeStrong')
      : tr('suggestions.finding.shake');
  }
  return tr('suggestions.finding.generic', { level, defect: finding.defect });
}

/** The findings that lead to a suggestion: sure, and Clear or Strong (4.1, rule 2). */
export function confident(findings: readonly AutopilotFinding[]): AutopilotFinding[] {
  return findings.filter(
    (finding) => finding.sure && (finding.level === 'clear' || finding.level === 'strong'),
  );
}

const SCENE_DEFECTS = new Set(['content', 'upscale', 'faces', 'scan', 'flicker', 'shake']);

function isRecipePlan(plan: AutopilotPlan): boolean {
  return (
    plan.reason.code === 'recipe' ||
    plan.findings.some((finding) => SCENE_DEFECTS.has(finding.defect))
  );
}

export function contentDisplayName(
  content: string,
  isVideo = false,
  tr: Translator = translate,
): string {
  switch (content) {
    case 'illustration':
      return isVideo
        ? tr('enhance.panel.content.animation')
        : tr('modelLibrary.group.illustration');
    case 'film':
      return isVideo ? tr('enhance.stepRows.scan.film') : tr('suggestions.content.filmStill');
    case 'old_video':
      return tr('enhance.panel.content.oldVideo');
    default:
      return isVideo ? tr('recipes.media.video') : tr('recipes.media.photo');
  }
}

function fixLabel(fix: string, tr: Translator = translate): string {
  if (fix in FIX_LABELS) return catalogFixLabel(fix as FixKind, tr);
  return fix;
}

/** The label of the row or step a reason names (a step id, a fix kind or `faces`). */
function stepLabel(name: unknown, tr: Translator = translate): string {
  const step = STEPS.find((entry) => entry.id === name || entry.fix_kind === name);
  if (step) return catalogStepLabel(step.id, tr) || step.label;
  return tr('suggestions.other.anotherStep');
}

/** One sentence of evidence per finding, for the `?` (4.1, rule 2). */
export function evidenceSentences(
  findings: readonly AutopilotFinding[],
  placesChecked: number,
  tr: Translator = translate,
): string[] {
  const fmtInt = (n: number) => formatNumber(n, { useGrouping: false });
  const out: string[] = [];
  const places = (count: number) =>
    placesChecked > 0
      ? tr('suggestions.evidence.placesOf', {
          count: fmtInt(count),
          total: fmtInt(placesChecked),
        })
      : tr('suggestions.evidence.placesCount', { count: fmtInt(count) });
  for (const finding of confident(findings)) {
    const evidence = finding.evidence;
    if (finding.defect === 'noise') {
      if (typeof evidence.iso === 'number')
        out.push(tr('suggestions.evidence.iso', { iso: fmtInt(evidence.iso) }));
      if (typeof evidence.crops_over === 'number' && evidence.crops_over > 0)
        out.push(tr('suggestions.evidence.noiseIn', { places: places(evidence.crops_over) }));
    } else if (finding.defect === 'jpeg') {
      if (typeof evidence.grid_crops === 'number' && evidence.grid_crops > 0)
        out.push(tr('suggestions.evidence.jpegBlocks', { places: places(evidence.grid_crops) }));
    } else if (finding.defect === 'blur') {
      out.push(
        evidence.kind === 'motion'
          ? tr('suggestions.evidence.blurMotion')
          : tr('suggestions.evidence.blurGeneric'),
      );
    } else if (finding.defect === 'lowlight') {
      out.push(tr('suggestions.evidence.lowlight'));
    } else if (finding.defect === 'halos') {
      out.push(tr('suggestions.evidence.halos'));
    } else if (finding.defect === 'scan') {
      out.push(
        evidence.mode === 'telecine'
          ? tr('suggestions.evidence.scanTelecine')
          : tr('suggestions.evidence.scanInterlaced'),
      );
    } else if (finding.defect === 'flicker') {
      out.push(tr('suggestions.evidence.flicker'));
    } else if (finding.defect === 'shake') {
      out.push(tr('suggestions.evidence.shake'));
    }
  }
  return out;
}

/** Where the check's own model is in its download (the copy's section 6). */
export type CheckDownload =
  | { phase: 'waiting' }
  | { phase: 'downloading'; percent: number }
  | { phase: 'verifying' }
  /** The model arrived; the photo is checked without a second click. */
  | { phase: 'done' }
  | { phase: 'failed'; message: string };

export interface SuggestionContext {
  /** The fix rows now ticked, with their model and strength. */
  ticked: ReadonlyMap<string, { model_id: string; strength: number }>;
  /** Step stage IDs currently ticked (`faces`, `lowlight`, `dehalo`, `text`, `deinterlace`, `stabilise`). */
  tickedSteps?: ReadonlySet<string>;
  /** Whether the open media is a video clip or sequence. */
  isVideo?: boolean;
  /** Whether video de-flicker is currently enabled. */
  deflicker?: boolean;
  /** Display name of a catalog model. */
  modelName: (modelId: string) => string;
  /** The name of a photo, by media id. */
  photoName: (mediaId: string) => string;
  /** Seconds the change adds on this photo, when this computer's speeds can say. */
  addedSeconds: number | undefined;
  /** The quality in words: Quick or Best. */
  qualityName: string;
  formatBytes: (bytes: number) => string;
  formatTime: (seconds: number) => string;
  /** The download of the check's model, when one was asked for or is running. */
  download?: CheckDownload;
  /** Whether Preview in the Suggested block is offered for the open photo. */
  previewOffered?: boolean;
  /** Known catalog models so suggestions never name or offer a coming-soon stand-in. */
  models?: readonly CatalogAvailabilityEntry[];
}

export type FoundAction = 'check' | 'retry' | 'download' | 'cancel' | 'retry_download';

export interface FoundRow {
  text: string;
  /** A button instead of (or after) the text. */
  action?: { kind: FoundAction; label: string };
  /** The explanation behind `?`, empty when there is none. */
  tip: string;
  /** The technical message behind the text, for its `title`. */
  title?: string;
  /** True when the check found no confident defects (locale-independent sentinel). */
  noConfidentFinding?: boolean;
  /** Unprefixed not-offered reason for card display. */
  notOfferedReason?: string;
}

export interface SuggestedRow {
  /** `Tick Noise · NAFNet SIDD Width64 · Full`. */
  change: string;
  /** `adds about 3 min · 464 MB download`; empty when neither is known. */
  cost: string;
  /** `Use`. Only a plan that would change something. */
  use: boolean;
  /** `Undo`, for a suggestion applied to this photo. */
  undo: boolean;
}

/** A suggestion line that is words only: nothing to apply, perhaps something to undo. */
export interface SuggestedNote {
  text: string;
  undo: boolean;
}

export interface OtherPhotoLine {
  text: string;
}

export interface SuggestionView {
  /** Shown above `Found`: a suggestion made for another photo that is still ticked. */
  other?: OtherPhotoLine;
  found: FoundRow;
  suggested?: SuggestedRow | SuggestedNote;
}

/** The value after `Not offered: `, for the settings the check does not cover. */
function notOffered(reason: AutopilotReason, context: SuggestionContext, tr: Translator): string {
  const fmtInt = (n: number) => formatNumber(n, { useGrouping: false });
  const args = reason.args;
  switch (reason.code) {
    case 'several_photos':
      return tr('suggestions.notOffered.severalPhotos', { count: fmtInt(Number(args.count)) });
    case 'video':
      return tr('suggestions.notOffered.video');
    case 'hdr':
      return tr('suggestions.notOffered.hdr');
    case 'too_small':
      return tr('suggestions.notOffered.tooSmall', { minimum: fmtInt(Number(args.minimum)) });
    case 'task':
      return tr('suggestions.notOffered.task');
    case 'not_photo':
      if (args.content === 'astro') return tr('suggestions.notOffered.astro');
      return tr('suggestions.notOffered.contentIs', {
        content: capital(String(args.content ?? '')),
      }).trim();
    case 'astro':
      return tr('suggestions.notOffered.astro');
    case 'quality':
      return tr('suggestions.notOffered.quality');
    case 'size':
      return tr('suggestions.notOffered.size', { scale: fmtInt(Number(args.scale)) });
    case 'main_model':
      if (args.model_id === 'custom') return tr('suggestions.notOffered.mainModelCustom');
      if (context.isVideo) {
        return tr('suggestions.notOffered.mainModelVideo', {
          model: context.modelName(String(args.model_id ?? '')),
        });
      }
      return tr('suggestions.notOffered.mainModel', {
        model: context.modelName(String(args.model_id ?? '')),
      });
    default:
      return reason.code.replaceAll('_', ' ');
  }
}

/** The reason a checked photo gets no suggestion, as `Suggested` shows it. */
function notSuggested(
  reason: AutopilotReason,
  context: SuggestionContext,
  tr: Translator,
): { text: string; rawReason?: string } | undefined {
  const fmtInt = (n: number) => formatNumber(n, { useGrouping: false });
  const args = reason.args;
  let raw: string | undefined;
  switch (reason.code) {
    case 'other_steps':
      raw = tr('suggestions.notSuggested.otherSteps', { step: stepLabel(args.step, tr) });
      break;
    case 'two_fixes':
      raw = tr('suggestions.notSuggested.twoFixes');
      break;
    case 'upscaler_not_measured':
      raw = tr('suggestions.notSuggested.upscaler', {
        model: context.modelName(String(args.model_id ?? '')),
      });
      break;
    case 'size':
      raw = tr('suggestions.notSuggested.size', { scale: fmtInt(Number(args.scale)) });
      break;
    case 'busy':
      return { text: tr('modelPicker.availableWhenFinished') };
    default:
      return undefined;
  }
  return { text: tr('suggestions.notSuggested.prefix', { reason: raw }), rawReason: raw };
}

const NOT_SUGGESTED_CODES = new Set(['other_steps', 'two_fixes', 'upscaler_not_measured', 'size']);

/** The change a plan would make, as 4.1 writes it: `Tick Noise · NAFNet SIDD Width64 · Full`. */
export function suggestionChangeText(
  change: Pick<AutopilotChange, 'fix' | 'model_id' | 'strength'>,
  ticked: boolean,
  modelName: string,
  tr: Translator = translate,
): string {
  const row = fixLabel(change.fix, tr);
  const strength = strengthLabel(change.strength, tr);
  return ticked
    ? tr('suggestions.change.changeFix', { row, model: modelName, strength })
    : tr('suggestions.change.tickFix', { row, model: modelName, strength });
}

function hasMultiFields(change: Partial<AutopilotChange>): boolean {
  return (
    change.content !== undefined ||
    change.output_scale !== undefined ||
    change.upscaler_model_id !== undefined ||
    (change.fixes !== undefined && change.fixes.length > 0) ||
    (change.steps !== undefined && change.steps.length > 0) ||
    Boolean(change.remove_fixes?.length || change.remove_steps?.length) ||
    change.video_deflicker !== undefined
  );
}

export function describeChange(
  change: AutopilotChange,
  context: Pick<SuggestionContext, 'ticked' | 'tickedSteps' | 'modelName' | 'isVideo'>,
  tr: Translator = translate,
): string {
  if (!hasMultiFields(change)) {
    return suggestionChangeText(
      change,
      context.ticked.has(change.fix),
      context.modelName(change.model_id),
      tr,
    );
  }
  const isVideo = Boolean(context.isVideo);
  const parts: string[] = [];
  if (change.content) {
    parts.push(
      tr('suggestions.change.content', {
        content: contentDisplayName(change.content, isVideo, tr),
      }),
    );
  }
  if (change.output_scale !== undefined || change.upscaler_model_id) {
    const scaleText =
      change.output_scale === 1 ? tr('enhance.panel.size.same') : `${change.output_scale}×`;
    if (change.output_scale !== undefined && change.upscaler_model_id) {
      parts.push(
        tr('suggestions.change.sizeWithModel', {
          scale: scaleText,
          model: context.modelName(change.upscaler_model_id),
        }),
      );
    } else if (change.output_scale !== undefined) {
      parts.push(tr('suggestions.change.sizeOnly', { scale: scaleText }));
    } else if (change.upscaler_model_id) {
      parts.push(
        tr('suggestions.change.upscaler', { model: context.modelName(change.upscaler_model_id) }),
      );
    }
  }
  const fixes: AutopilotFixChange[] =
    change.fixes && change.fixes.length > 0
      ? change.fixes
      : change.fix && change.model_id
        ? [
            {
              fix: change.fix as Exclude<FixKind, 'faces'>,
              model_id: change.model_id,
              strength: change.strength,
            },
          ]
        : [];
  for (const fx of fixes) {
    parts.push(
      suggestionChangeText(fx, context.ticked.has(fx.fix), context.modelName(fx.model_id), tr),
    );
  }
  for (const st of change.steps ?? []) {
    const hasStep = Boolean(context.tickedSteps?.has(st.step));
    if (st.step === 'faces') {
      const s =
        typeof st.params?.strength === 'number'
          ? ` · ${strengthLabel(st.params.strength, tr)}`
          : '';
      parts.push(
        tr(hasStep ? 'suggestions.change.changeStep' : 'suggestions.change.tickStep', {
          step: tr('benchmark.role.faces'),
          suffix: s,
        }),
      );
    } else if (st.step === 'lowlight') {
      parts.push(
        tr(hasStep ? 'suggestions.change.changeStep' : 'suggestions.change.tickStep', {
          step: tr('modelCatalog.step.lowlight'),
          suffix: '',
        }),
      );
    } else if (st.step === 'dehalo') {
      parts.push(
        tr(hasStep ? 'suggestions.change.changeStep' : 'suggestions.change.tickStep', {
          step: tr('modelCatalog.step.dehalo'),
          suffix: '',
        }),
      );
    } else if (st.step === 'sharpen') {
      const s =
        typeof st.params?.strength === 'number' ? ` · ${sharpenLabel(st.params.strength, tr)}` : '';
      parts.push(
        tr(hasStep ? 'suggestions.change.changeStep' : 'suggestions.change.tickStep', {
          step: tr('modelCatalog.step.sharpen'),
          suffix: s,
        }),
      );
    } else if (st.step === 'text') {
      const s =
        typeof st.params?.text_strength === 'number' && st.params.text_strength < 0.995
          ? ` · ${strengthLabel(st.params.text_strength, tr)}`
          : '';
      parts.push(
        hasStep
          ? tr('suggestions.change.keepText', { suffix: s })
          : tr('suggestions.change.tickStep', { step: tr('modelCatalog.step.text'), suffix: s }),
      );
    } else if (st.step === 'deinterlace') {
      parts.push(
        st.params?.mode === 'film'
          ? tr('suggestions.change.scanFilm')
          : tr('suggestions.change.scanDeinterlace'),
      );
    } else if (st.step === 'stabilise') {
      const sm = typeof st.params?.smoothing === 'string' ? ` (${st.params.smoothing})` : '';
      parts.push(
        tr(hasStep ? 'suggestions.change.changeStep' : 'suggestions.change.tickStep', {
          step: tr('modelCatalog.step.stabilise'),
          suffix: sm,
        }),
      );
    } else {
      parts.push(tr('suggestions.change.tickStep', { step: stepLabel(st.step, tr), suffix: '' }));
    }
  }
  for (const fix of change.remove_fixes ?? [])
    parts.push(tr('suggestions.change.untickStep', { step: fixLabel(fix, tr) }));
  for (const step of change.remove_steps ?? [])
    parts.push(tr('suggestions.change.untickStep', { step: stepLabel(step, tr) }));
  if (change.video_deflicker !== undefined) {
    parts.push(
      change.video_deflicker
        ? tr('suggestions.change.tickDeflicker')
        : tr('suggestions.change.untickDeflicker'),
    );
  }
  return parts.join(' · ');
}

function changeLine(plan: AutopilotPlan, context: SuggestionContext, tr: Translator): string {
  const change = plan.change;
  if (!change) return '';
  return describeChange(change, context, tr);
}

function costLine(plan: AutopilotPlan, context: SuggestionContext, tr: Translator): string {
  const parts: string[] = [];
  if (context.addedSeconds !== undefined) {
    const time = context.addedSeconds > 0 ? context.formatTime(context.addedSeconds) : '';
    parts.push(
      context.addedSeconds > 0
        ? tr('suggestions.cost.adds', {
            // "≈ 3 min" reads "about 3 min" in a sentence, in the language of the window.
            time: time.startsWith('≈ ')
              ? tr('estimate.time.about', { duration: time.slice(2) })
              : time,
          })
        : tr('suggestions.cost.noExtraTime'),
    );
  }
  if (plan.download_bytes > 0) {
    parts.push(tr('enhance.fix.downloadSize', { size: context.formatBytes(plan.download_bytes) }));
  }
  return parts.join(' · ');
}

function recipeFoundWords(plan: AutopilotPlan, context: SuggestionContext, tr: Translator): string {
  const isVideo = Boolean(context.isVideo);
  const parts: string[] = [];

  const contentFinding = plan.findings.find((finding) => finding.defect === 'content');
  if (contentFinding) {
    const kind = String(contentFinding.evidence?.kind ?? 'photo');
    const subkind = String(contentFinding.evidence?.subkind ?? '');
    const monochrome = contentFinding.evidence?.monochrome === true;
    const tone = String(contentFinding.evidence?.tone ?? '');
    let domainLabel: string;
    if (subkind === 'old_scan') {
      domainLabel = tr('suggestions.finding.halftoneScan');
    } else if (kind === 'old_video' && subkind === 'interlaced') {
      domainLabel = tr('suggestions.finding.oldVideoInterlaced');
    } else {
      domainLabel = contentDisplayName(kind, isVideo, tr);
    }
    if (monochrome) {
      domainLabel =
        tone === 'sepia'
          ? tr('suggestions.finding.monoSepia', { domain: domainLabel })
          : tr('suggestions.finding.monoBw', { domain: domainLabel });
    }
    parts.push(domainLabel);
  }

  const facesFinding = plan.findings.find((finding) => finding.defect === 'faces');
  if (facesFinding) {
    const count = Number(facesFinding.evidence?.count ?? 0);
    if (count <= 0) {
      parts.push(tr('suggestions.finding.noFaces'));
    } else {
      const base = tr('suggestions.explain.facesCount', { count });
      const minPx = Number(facesFinding.evidence?.min_face_px ?? 0);
      const needsRestore = facesFinding.evidence?.needs_restore;
      if (needsRestore === false) {
        parts.push(tr('suggestions.finding.facesSharp', { faces: base }));
      } else if (minPx > 0 && minPx < 140) {
        parts.push(tr('suggestions.finding.facesSmall', { faces: base }));
      } else {
        parts.push(base);
      }
    }
  }

  const upscaleFinding = plan.findings.find((finding) => finding.defect === 'upscale');
  if (upscaleFinding?.evidence?.already_upscaled === true) {
    parts.push(tr('suggestions.finding.alreadyUpscaled'));
  }

  const filmGrainKept = plan.notes.some((note) => note.code === 'film_grain_kept');
  const activeDefects = confident(plan.findings).filter(
    (finding) => !SCENE_DEFECTS.has(finding.defect),
  );
  if (isVideo && plan.change?.steps?.some((step) => step.step === 'temporal_denoise')) {
    const noise = plan.findings.find(
      (finding) => finding.defect === 'noise' && finding.level === 'strong' && !finding.sure,
    );
    if (noise) activeDefects.push(noise);
  }
  activeDefects.sort(
    (left, right) => Number(right.defect === 'noise') - Number(left.defect === 'noise'),
  );
  for (const finding of activeDefects) {
    if (finding.defect === 'noise' && filmGrainKept) continue;
    const words = findingWords(finding, isVideo, tr);
    if (words) parts.push(words);
  }
  for (const temporal of ['scan', 'flicker', 'shake'] as const) {
    const finding = plan.findings.find((entry) => entry.defect === temporal);
    if (finding && finding.sure && (finding.level === 'clear' || finding.level === 'strong')) {
      const words = findingWords(finding, isVideo, tr);
      if (words) parts.push(words);
    }
  }
  if (filmGrainKept) {
    parts.push(tr('suggestions.finding.filmGrainKept'));
  }
  return parts.join(' · ');
}

/** The findings that lead to a suggestion, noise first, joined with ` · `. */
function foundWords(plan: AutopilotPlan, context: SuggestionContext, tr: Translator): string {
  if (isRecipePlan(plan)) return recipeFoundWords(plan, context, tr);
  const found = confident(plan.findings);
  found.sort((left, right) => Number(right.defect === 'noise') - Number(left.defect === 'noise'));
  return found.map((finding) => findingWords(finding, Boolean(context.isVideo), tr)).join(' · ');
}

function recipeCheckedTip(plan: AutopilotPlan, context: SuggestionContext, tr: Translator): string {
  const fmtInt = (n: number) => formatNumber(n, { useGrouping: false });
  const sentences = evidenceSentences(plan.findings, plan.regions.length, tr);
  const upscaleFinding = plan.findings.find((finding) => finding.defect === 'upscale');
  if (upscaleFinding) {
    const scale = Number(upscaleFinding.evidence?.scale ?? 1);
    const reason = String(upscaleFinding.evidence?.reason ?? '');
    if (reason === 'already_upscaled') {
      sentences.push(tr('suggestions.tip.recipe.alreadyUpscaled'));
    } else if (reason === 'high_res' || scale === 1) {
      sentences.push(tr('suggestions.tip.recipe.highRes'));
    } else if (scale > 1) {
      sentences.push(tr('suggestions.tip.recipe.scaleSuits', { scale: fmtInt(scale) }));
    }
  }
  const facesFinding = plan.findings.find((finding) => finding.defect === 'faces');
  if (facesFinding) {
    const count = Number(facesFinding.evidence?.count ?? 0);
    if (count > 0 && facesFinding.evidence?.needs_restore === false) {
      sentences.push(tr('suggestions.tip.recipe.facesSharp'));
    } else if (count > 0) {
      const minPx = facesFinding.evidence?.min_face_px;
      const faces = tr('suggestions.explain.facesCount', { count });
      sentences.push(
        typeof minPx === 'number' && minPx > 0
          ? tr('suggestions.tip.recipe.facesDetectedMin', { faces, px: fmtInt(minPx) })
          : tr('suggestions.tip.recipe.facesDetected', { faces }),
      );
    }
  }
  if (plan.notes.some((note) => note.code === 'film_grain_kept')) {
    sentences.push(tr('suggestions.tip.recipe.filmGrainKept'));
  }
  if (plan.notes.some((note) => note.code === 'old_scan')) {
    sentences.push(tr('suggestions.tip.recipe.oldScan'));
  }
  if (plan.change && plan.state === 'suggest') {
    sentences.push(tr('suggestions.tip.recipe.useUndo'));
    if (context.previewOffered) {
      sentences.push(tr('suggestions.tip.recipe.preview'));
    }
  }
  return sentences.join(' ');
}

/** The sentences behind the `?` beside `Found` of a checked photo, in the copy's order. */
function checkedTip(plan: AutopilotPlan, context: SuggestionContext, tr: Translator): string {
  if (plan.explain?.length) {
    const sentences = evidenceSentences(plan.findings, plan.regions.length, tr);
    if (plan.change && plan.state === 'suggest') {
      sentences.push(tr('suggestions.tip.planUseUndo'));
      if (context.previewOffered) sentences.push(tr('suggestions.tip.planPreview'));
    }
    return sentences.join(' ');
  }
  if (isRecipePlan(plan)) return recipeCheckedTip(plan, context, tr);
  const sentences = evidenceSentences(plan.findings, plan.regions.length, tr);
  const change = plan.change;
  const row = change ? fixLabel(change.fix, tr) : '';
  if (change) {
    const other = plan.notes.find((note) => note.code === 'also_found');
    if (other) {
      const words = findingWords(
        {
          defect: String(other.args.defect),
          level: String(other.args.level) as AutopilotFinding['level'],
          evidence: {},
        },
        false,
        tr,
      );
      if (words) sentences.push(tr('suggestions.tip.alsoFound', { finding: capital(words), row }));
    }
  }
  if (change && plan.state === 'suggest') {
    sentences.push(
      tr(
        context.ticked.has(change.fix) ? 'suggestions.tip.useChanges' : 'suggestions.tip.useTicks',
        {
          row,
          model: context.modelName(change.model_id),
          strength: strengthLabel(change.strength, tr),
        },
      ),
    );
    if (context.previewOffered) {
      sentences.push(tr('suggestions.tip.previewSquare'));
    }
  }
  if (plan.state === 'nothing_at_quality') {
    const why = String(plan.reason.args.why ?? '');
    if (why === 'chance') sentences.push(tr('suggestions.tip.nothingChance'));
    else if (why === 'time')
      sentences.push(tr('suggestions.tip.nothingTime', { quality: context.qualityName }));
    else if (why === 'not_measured') sentences.push(tr('suggestions.tip.notMeasured'));
  }
  if (plan.state === 'none' && NOT_SUGGESTED_CODES.has(plan.reason.code)) {
    sentences.push(tr('suggestions.tip.notSuggestedScope', { quality: context.qualityName }));
  }
  return sentences.join(' ');
}

/** `Found` while the check's model is missing, being fetched, or just arrived (section 6). */
function downloadRow(plan: AutopilotPlan, context: SuggestionContext, tr: Translator): FoundRow {
  const download = context.download;
  switch (download?.phase) {
    case 'waiting':
      return {
        text: tr('suggestions.download.waiting'),
        action: { kind: 'cancel', label: tr('statusBar.action.cancel') },
        tip: '',
      };
    case 'downloading':
      return {
        text: tr('suggestions.download.downloading', {
          percent: formatNumber(download.percent, { useGrouping: false }),
        }),
        action: { kind: 'cancel', label: tr('statusBar.action.cancel') },
        tip: '',
      };
    case 'verifying':
      return { text: tr('suggestions.download.verifying'), tip: '' };
    case 'done':
      return {
        text: context.isVideo
          ? tr('suggestions.download.checkingVideo')
          : tr('suggestions.download.checkingPhoto'),
        tip: '',
      };
    case 'failed':
      return {
        text: tr('suggestions.download.failed'),
        action: { kind: 'retry_download', label: tr('common.tryAgain') },
        title: download.message,
        tip: '',
      };
    default:
      return {
        text: '',
        action: {
          kind: 'download',
          label: context.isVideo
            ? tr('suggestions.action.checkVideoDownload', {
                size: context.formatBytes(plan.download_bytes),
              })
            : tr('suggestions.action.checkPhotoDownload', {
                size: context.formatBytes(plan.download_bytes),
              }),
        },
        tip: '',
      };
  }
}

/**
 * The rows for the photo the plan is about. `null` when Suggestions are off (no plan) or there is
 * nothing to say: no photo open, the photo still being read, or Edit.
 */
export function suggestionView(
  plan: AutopilotPlan | undefined,
  context: SuggestionContext,
  tr: Translator = translate,
): SuggestionView | null {
  if (!plan) return null;
  const code = plan.reason.code;
  if (plan.check === 'not_offered' && ['no_photo', 'not_ready', 'edit'].includes(code)) return null;

  const applied = plan.applied;
  const singleAppliedElsewhere =
    applied &&
    applied.media_id !== plan.media_id &&
    typeof applied.fields.fix === 'string' &&
    context.ticked.has(applied.fields.fix);
  const multiAppliedElsewhere =
    applied && applied.media_id !== plan.media_id && applied.fields.multi === true;
  const other: OtherPhotoLine | undefined = singleAppliedElsewhere
    ? {
        text: tr('suggestions.other.fixSuggestedFor', {
          fix: fixLabel(String(applied.fields.fix), tr),
          name: context.photoName(applied.media_id),
        }),
      }
    : multiAppliedElsewhere
      ? {
          text: tr('suggestions.other.recipeSuggestedFor', {
            name: context.photoName(applied.media_id),
          }),
        }
      : undefined;
  const view = (found: FoundRow, suggested?: SuggestionView['suggested']): SuggestionView => ({
    other,
    found,
    suggested,
  });

  switch (plan.check) {
    case 'not_offered': {
      const reasonText = notOffered(plan.reason, context, tr);
      return view({
        text: tr('suggestions.notOffered.prefix', { reason: reasonText }),
        notOfferedReason: reasonText,
        tip:
          context.isVideo && plan.reason.code === 'main_model'
            ? tr('suggestions.notOffered.tipVideo')
            : tr('suggestions.notOffered.tip'),
      });
    }
    case 'unavailable':
      return view({ text: tr('suggestions.status.unavailable'), tip: '' });
    case 'model_missing':
      return view(downloadRow(plan, context, tr));
    case 'not_checked':
      // The check's model has just arrived: this photo is checked without a second click.
      if (context.download?.phase === 'done') return view(downloadRow(plan, context, tr));
      return view({
        text: '',
        action: {
          kind: 'check',
          label: context.isVideo
            ? tr('suggestions.action.checkVideo')
            : tr('suggestions.action.checkPhoto'),
        },
        tip: '',
      });
    case 'checking':
      return view({
        text: context.isVideo
          ? tr('suggestions.download.checkingVideo')
          : tr('suggestions.download.checkingPhoto'),
        tip: '',
      });
    case 'unsupported':
      return view({
        text: tr('suggestions.notChecked', {
          message: String(plan.reason.args.message ?? '').replace(/\.$/, ''),
        }),
        tip: '',
      });
    case 'failed':
      return view({
        text: context.isVideo
          ? tr('suggestions.error.couldNotCheckVideo')
          : tr('suggestions.error.couldNotCheckPhoto'),
        action: { kind: 'retry', label: tr('common.tryAgain') },
        title: String(plan.reason.args.message ?? '') || undefined,
        tip: '',
      });
    default:
      break;
  }

  if (applied?.kind === 'strict' && applied.media_id === plan.media_id) {
    const text = tr('suggestions.alt.strictInUse');
    return view({ text, tip: '' }, { text, undo: true });
  }

  // An alternative remains undoable even when the refreshed main recommendation differs.
  if (
    (applied?.kind === 'quicker' || applied?.kind === 'more_detail') &&
    applied.media_id === plan.media_id
  ) {
    const text =
      applied.kind === 'more_detail'
        ? tr('suggestions.alt.moreDetailInUse')
        : tr('suggestions.alt.quickerInUse');
    return view({ text, tip: '' }, { text, undo: true });
  }

  // Checked.
  const words = foundWords(plan, context, tr);
  const places = plan.regions.length;
  const found: FoundRow = words
    ? { text: words, tip: checkedTip(plan, context, tr) }
    : {
        text: tr('suggestions.found.noConfident'),
        noConfidentFinding: true,
        tip:
          places > 0
            ? tr('suggestions.found.noConfidentTipPlaces', {
                places: formatNumber(places, { useGrouping: false }),
              })
            : context.isVideo
              ? tr('suggestions.found.noConfidentTipVideo')
              : tr('suggestions.found.noConfidentTipPhoto'),
      };
  if (!words && plan.change?.look !== 'strict') return view(found);

  switch (plan.state) {
    case 'suggest': {
      if (changeNamesComingSoon(plan.change, context.models)) {
        return view(found);
      }
      const changeText = changeLine(plan, context, tr).trim();
      if (!changeText) {
        return view(found, {
          text: context.isVideo
            ? tr('suggestions.status.noIssuesVideo')
            : tr('suggestions.status.noIssuesPhoto'),
          undo: false,
        });
      }
      return view(found, {
        change: changeText,
        cost: costLine(plan, context, tr),
        use: true,
        undo: false,
      });
    }
    case 'matches':
      if (applied && applied.media_id === plan.media_id) {
        return view(found, {
          text: context.isVideo
            ? tr('suggestions.status.inUseVideo')
            : tr('suggestions.status.inUsePhoto'),
          undo: true,
        });
      }
      return view(found, { text: tr('suggestions.status.alreadyMatches'), undo: false });
    case 'nothing_at_quality': {
      const best = plan.reason.args.best_would;
      const text = best
        ? tr('suggestions.status.noExtraFixBestWould', {
            quality: context.qualityName,
            fix: fixLabel(String(best), tr),
          })
        : tr('suggestions.status.noExtraFix', { quality: context.qualityName });
      return view(found, { text, undo: false });
    }
    default: {
      if (plan.reason.code === 'no_confident_finding') {
        return view(found, {
          text: context.isVideo
            ? tr('suggestions.status.noIssuesVideo')
            : tr('suggestions.status.noIssuesPhoto'),
          undo: false,
        });
      }
      const res = notSuggested(plan.reason, context, tr);
      return view(found, res ? { text: res.text, undo: false } : undefined);
    }
  }
}

/** The `?` beside `Also possible` on the suggestion card (W-11). */
export const ALSO_POSSIBLE_TIP =
  'LocalSR saw these but does not switch them on by itself. Add puts one into the suggestion; Use then ticks it with the rest.';

export type OfferStep = 'colour' | 'repair' | 'dereflect';

const OFFER_ORDER: readonly OfferStep[] = ['colour', 'repair', 'dereflect'];

export interface OfferRow {
  step: OfferStep;
  code: string;
  /** Row label in the panel and in `+ {row label}` once added. */
  rowLabel: string;
  /** Line in `Also possible`: e.g. `Colour · black-and-white photo`. */
  label: string;
  /** Default value shown beside `+ {row label}` once added. */
  defaultValue: string;
  /** Tooltip (`title`) on the offer row. */
  title: string;
}

export interface OfferContext {
  ticked: ReadonlyMap<string, { model_id: string; strength: number }>;
  tickedSteps?: ReadonlySet<string>;
  isVideo?: boolean;
  /** Engine features when known; filters out steps whose feature is missing. */
  features?: readonly string[];
  /** Default colour model display name, or `null` when no colour model can run here. */
  colourModelName?: string | null;
  /** Default Reflections label (e.g. `WindowSeat · Medium`), or `null` when none fits here. */
  dereflectModelName?: string | null;
}

function offerRowFor(
  offer: AutopilotOffer,
  context: OfferContext,
  tr: Translator,
): OfferRow | null {
  if (offer.step === 'colour') {
    if (context.ticked.has('colour') || context.colourModelName === null) return null;
    return {
      step: 'colour',
      code: offer.code || 'monochrome',
      rowLabel: tr('benchmark.role.colour'),
      label: tr('suggestions.offer.colourLabel'),
      defaultValue: context.colourModelName || 'DDColor',
      title: tr('suggestions.offer.colourTitle'),
    };
  }
  if (offer.step === 'repair') {
    if (context.tickedSteps?.has('repair')) return null;
    if (context.features && !context.features.includes('image_repair')) return null;
    const count = Math.round(Number(offer.args?.count ?? 0));
    if (!(count > 0)) return null;
    const marks = tr('enhance.fix.marksCount', { count });
    return {
      step: 'repair',
      code: offer.code || 'marks_found',
      rowLabel: tr('modelCatalog.step.repair'),
      label: tr('suggestions.offer.repairLabel', { marks }),
      defaultValue: marks,
      title: tr('suggestions.offer.repairTitle'),
    };
  }
  if (offer.step === 'dereflect') {
    if (context.tickedSteps?.has('dereflect') || context.dereflectModelName === null) return null;
    if (context.features && !context.features.includes('image_dereflect')) return null;
    return {
      step: 'dereflect',
      code: offer.code || 'glass',
      rowLabel: tr('modelCatalog.step.dereflect'),
      label: tr('suggestions.offer.dereflectLabel'),
      defaultValue: context.dereflectModelName || 'WindowSeat',
      title: tr('suggestions.offer.dereflectTitle'),
    };
  }
  return null;
}

/**
 * Optional offers from the photo check, in fixed order (Colour, Dust & scratches, Reflections),
 * leaving out steps that are already ticked, already in the suggestion, or cannot run here (W-11).
 */
export function offerRows(
  plan: AutopilotPlan | undefined,
  context: OfferContext,
  tr: Translator = translate,
): OfferRow[] {
  if (!plan || plan.check !== 'checked' || context.isVideo || !plan.offers?.length) return [];
  if (plan.applied && plan.applied.media_id === plan.media_id) return [];
  const inChange = (step: OfferStep): boolean => {
    const change = plan.change;
    if (!change) return false;
    if (step === 'colour') {
      return (
        change.fix === 'colour' || Boolean(change.fixes?.some((entry) => entry.fix === 'colour'))
      );
    }
    return Boolean(change.steps?.some((entry) => entry.step === step));
  };
  const byStep = new Map<OfferStep, AutopilotOffer>();
  for (const offer of plan.offers) {
    if (
      (offer.step === 'colour' || offer.step === 'repair' || offer.step === 'dereflect') &&
      !byStep.has(offer.step) &&
      !inChange(offer.step)
    ) {
      byStep.set(offer.step, offer);
    }
  }
  const rows: OfferRow[] = [];
  for (const step of OFFER_ORDER) {
    const offer = byStep.get(step);
    if (!offer) continue;
    const row = offerRowFor(offer, context, tr);
    if (row) rows.push(row);
  }
  return rows;
}

/** The outcome of calling `use_suggestion`, classified into success, refusal or other failure. */
export type UseOutcome = { ok: true } | { ok: false; refused: boolean; message: string };

/** Calls `use_suggestion` once and classifies `CHANGED` as `refused`. */
export async function runUse(
  use: (planId: string, offers?: string[]) => Promise<void>,
  planId: string,
  offers?: readonly string[],
): Promise<UseOutcome> {
  try {
    if (offers && offers.length > 0) await use(planId, [...offers]);
    else await use(planId);
    return { ok: true };
  } catch (failure) {
    const message = failure instanceof Error ? failure.message : String(failure);
    return { ok: false, refused: message === CHANGED_SENTENCE, message };
  }
}

/** Strengths closer than this are the same stop (`SAME_STRENGTH` in autopilot.rs). */
const SAME_STRENGTH = 0.005;

/** The centre of the checked place with the highest score for the suggested fix, or null without regions. */
export function strongestPlace(
  regions: readonly AutopilotRegion[],
  fix: AutopilotChange['fix'],
): { x: number; y: number } | null {
  if (regions.length === 0) return null;
  const scoreOf = (region: AutopilotRegion): number => {
    if (fix === 'noise') return region.noise;
    if (fix === 'jpeg') return region.jpeg;
    return Math.max(region.noise, region.jpeg);
  };
  let best = regions[0];
  let bestScore = scoreOf(best);
  for (let index = 1; index < regions.length; index++) {
    const candidate = regions[index];
    const score = scoreOf(candidate);
    if (score > bestScore) {
      best = candidate;
      bestScore = score;
    }
  }
  return { x: best.x + best.size / 2, y: best.y + best.size / 2 };
}

/** Whether two suggestion changes name the same fix, model and strength stop (and multi-field recipe). */
export function sameChange(
  a:
    | (Partial<AutopilotChange> & Pick<AutopilotChange, 'fix' | 'model_id' | 'strength'>)
    | null
    | undefined,
  b:
    | (Partial<AutopilotChange> & Pick<AutopilotChange, 'fix' | 'model_id' | 'strength'>)
    | null
    | undefined,
): boolean {
  if (!a || !b) return false;
  return (
    a.fix === b.fix &&
    a.model_id === b.model_id &&
    Math.abs(a.strength - b.strength) < SAME_STRENGTH &&
    a.content === b.content &&
    a.output_scale === b.output_scale &&
    a.upscaler_model_id === b.upscaler_model_id &&
    a.video_deflicker === b.video_deflicker &&
    JSON.stringify(a.fixes ?? []) === JSON.stringify(b.fixes ?? []) &&
    JSON.stringify(a.steps ?? []) === JSON.stringify(b.steps ?? [])
  );
}

/** Whether a comparison opened from a suggestion carries on under a refreshed plan. */
export function carriesOn(
  previewed:
    | {
        mediaId: string;
        planId?: string;
        offers?: readonly string[];
        change: Partial<AutopilotChange> & Pick<AutopilotChange, 'fix' | 'model_id' | 'strength'>;
      }
    | null
    | undefined,
  plan: AutopilotPlan | undefined,
): boolean {
  if (!previewed || !plan) return false;
  if (plan.media_id !== previewed.mediaId) return false;
  const offersMatch =
    !previewed.offers?.length ||
    previewed.offers.every((step) => plan.offers?.some((offer) => offer.step === step));
  if (!offersMatch) return false;
  return (
    (plan.state === 'suggest' && sameChange(previewed.change, plan.change)) ||
    Boolean(
      previewed.offers?.length &&
      plan.plan_id === previewed.planId &&
      plan.check === 'checked' &&
      !plan.applied,
    ) ||
    Boolean(
      plan.alternatives?.some(
        (alternative) =>
          alternative.plan_id === previewed.planId &&
          sameChange(previewed.change, alternative.change),
      ),
    )
  );
}

function stepDefForKey(key: string | undefined) {
  if (!key) return undefined;
  return STEPS.find((step) => step.id === key || step.fix_kind === key);
}

function isFixKey(key: string | undefined): boolean {
  return Boolean(stepDefForKey(key)?.is_fix_stage);
}

function fixOrder(key: string | undefined): number {
  return stepDefForKey(key)?.order ?? Number.MAX_SAFE_INTEGER;
}

function phaseOrder(key: string | undefined): number {
  const phase = stepDefForKey(key)?.phase;
  const index = phase ? PHASES.indexOf(phase) : -1;
  return index >= 0 ? index : PHASES.indexOf('primary');
}

function upsertFixEntry(
  entries: PatchPlanEntry[],
  fix: string,
  modelId: string,
  resolvedModelName: string | undefined,
): PatchPlanEntry[] {
  const existing = entries.findIndex((entry) => entry.key === fix);
  if (existing >= 0) {
    return entries.map((entry, index) =>
      index === existing
        ? {
            ...entry,
            modelId,
            modelName: resolvedModelName ?? entry.modelName,
          }
        : entry,
    );
  }
  const added: PatchPlanEntry = {
    name: fixLabel(fix),
    modelName: resolvedModelName,
    key: fix,
    modelId,
  };
  const rank = fixOrder(fix);
  let lastFix = -1;
  let insertAt = -1;
  for (let index = 0; index < entries.length; index++) {
    const key = entries[index].key;
    if (isFixKey(key)) {
      lastFix = index;
      if (insertAt < 0 && fixOrder(key) > rank) {
        insertAt = index;
      }
    }
  }
  if (insertAt < 0) {
    if (lastFix >= 0) {
      insertAt = lastFix + 1;
    } else {
      const primaryPhase = PHASES.indexOf('primary');
      const afterFixes = entries.findIndex((entry) => phaseOrder(entry.key) >= primaryPhase);
      insertAt = afterFixes >= 0 ? afterFixes : entries.length;
    }
  }
  const next = [...entries];
  next.splice(insertAt, 0, added);
  return next;
}

/**
 * Side B's preview chip entries for a suggested plan: once the host has reported slot b's steps,
 * it follows their order; until then, it inserts or replaces the suggested fix/steps/upscaler.
 */
export function suggestedEntries(
  entriesA: readonly PatchPlanEntry[],
  stepsB: readonly PatchStep[] | null | undefined,
  change: AutopilotChange,
  modelName?: string,
  lookupModelName?: (modelId: string) => string,
  tr: Translator = translate,
): PatchPlanEntry[] {
  const resolveName = (id: string | undefined): string | undefined => {
    if (!id) return undefined;
    if (id === change.model_id && modelName) return modelName;
    return lookupModelName ? lookupModelName(id) : undefined;
  };
  if (stepsB && stepsB.length > 0) {
    return stepsB.map((step) => {
      const key = step.fix || step.kind;
      const fromA = entriesA.find((entry) => entry.key === key);
      const fixMatch = change.fixes?.find((fx) => fx.fix === key);
      if (fixMatch) {
        return {
          name: fromA?.name ?? fixLabel(fixMatch.fix, tr),
          modelName: resolveName(fixMatch.model_id) ?? fromA?.modelName,
          needsPanel: fromA?.needsPanel,
          key: fixMatch.fix,
          modelId: fixMatch.model_id,
        };
      }
      if (key === change.fix && change.fix) {
        return {
          name: fromA?.name ?? fixLabel(change.fix, tr),
          modelName: modelName ?? fromA?.modelName,
          needsPanel: fromA?.needsPanel,
          key: change.fix,
          modelId: change.model_id,
        };
      }
      if (key === 'upscale' && change.upscaler_model_id) {
        return {
          name:
            change.output_scale && change.output_scale > 1
              ? tr('recipes.plan.upscaleScale', {
                  scale: formatNumber(change.output_scale, { useGrouping: false }),
                })
              : change.output_scale === 1
                ? tr('suggestions.change.upscaleSame')
                : (fromA?.name ?? tr('statusBar.action.upscale')),
          modelName: resolveName(change.upscaler_model_id) ?? fromA?.modelName,
          key: 'upscale',
          modelId: change.upscaler_model_id,
        };
      }
      if (fromA) {
        return {
          ...fromA,
          key: fromA.key ?? key,
          modelId: fromA.modelId ?? (step.model_id || undefined),
        };
      }
      return {
        name: stepLabel(key, tr),
        modelName: resolveName(step.model_id || undefined) ?? (step.model_id || undefined),
        key,
        modelId: step.model_id || undefined,
      };
    });
  }

  if (!hasMultiFields(change)) {
    return upsertFixEntry([...entriesA], change.fix, change.model_id, modelName);
  }

  let next = [...entriesA];
  if (change.output_scale === 1 && !change.upscaler_model_id) {
    next = next.filter((entry) => entry.key !== 'upscale');
  } else if (change.upscaler_model_id || (change.output_scale && change.output_scale > 1)) {
    const upIdx = next.findIndex((entry) => entry.key === 'upscale');
    const upName =
      change.output_scale && change.output_scale > 1
        ? tr('recipes.plan.upscaleScale', {
            scale: formatNumber(change.output_scale, { useGrouping: false }),
          })
        : change.output_scale === 1
          ? tr('suggestions.change.upscaleSame')
          : (next[upIdx]?.name ?? tr('statusBar.action.upscale'));
    const upEntry: PatchPlanEntry = {
      name: upName,
      modelName: change.upscaler_model_id
        ? resolveName(change.upscaler_model_id)
        : next[upIdx]?.modelName,
      key: 'upscale',
      modelId: change.upscaler_model_id ?? next[upIdx]?.modelId,
    };
    if (upIdx >= 0) {
      next[upIdx] = upEntry;
    } else {
      const finishStart = next.findIndex(
        (entry) => phaseOrder(entry.key) > PHASES.indexOf('primary'),
      );
      next.splice(finishStart >= 0 ? finishStart : next.length, 0, upEntry);
    }
  }
  for (const fx of change.fixes ?? []) {
    next = upsertFixEntry(next, fx.fix, fx.model_id, resolveName(fx.model_id));
  }
  for (const st of change.steps ?? []) {
    if (!next.some((entry) => entry.key === st.step)) {
      next.push({
        name: stepLabel(st.step, tr),
        modelName: resolveName(st.model_id ?? undefined),
        key: st.step,
        modelId: st.model_id ?? undefined,
      });
    }
  }
  return next;
}

/**
 * The fix row holds the model `Use` wrote for the selected photo (docs/design/autopilot.md,
 * 4.3): a later tick or Quality changes the other rows but not this one.
 */
export function suggestionHolds(
  selection: Pick<FixStageSelection, 'fix' | 'model_id'>,
  applied: AutopilotApplied | undefined,
  selectedMediaId: string | undefined,
): boolean {
  if (!applied || !selectedMediaId || applied.media_id !== selectedMediaId) return false;
  if (applied.fields.fix === selection.fix && applied.fields.model_id === selection.model_id) {
    return true;
  }
  const fixes = Array.isArray(applied.fields.fixes) ? applied.fields.fixes : [];
  return fixes.some(
    (entry) =>
      entry &&
      typeof entry === 'object' &&
      (entry as Record<string, unknown>).fix === selection.fix &&
      (entry as Record<string, unknown>).model_id === selection.model_id,
  );
}

/**
 * Builds the `Partial<UiSettings>` patch for applying a suggestion plan (and any ticked optional
 * offers) through `applyEnhance` when a photo keeps its own settings (W-25). Mirrors the host's
 * `write_choice` and `change_with_offers`.
 */
export function suggestionEnhancePatch(
  plan: AutopilotPlan | undefined,
  planId: string,
  offers: readonly string[],
  current: UiSettings,
  snapshot: Pick<AppSnapshot, 'catalog' | 'edit'>,
): Partial<UiSettings> | null {
  if (!plan) return null;
  const alternative = plan.alternatives?.find((entry) => entry.plan_id === planId);
  const validOffers = offers.filter((step) => plan.offers?.some((offer) => offer.step === step));
  if (validOffers.length !== offers.length) return null;
  if (!alternative) {
    if (plan.plan_id !== planId) return null;
    if (plan.state !== 'suggest' && validOffers.length === 0) return null;
    if (!plan.change && validOffers.length === 0) return null;
  }

  const baseChange: AutopilotChange = alternative
    ? alternative.change
    : (plan.change ?? { fix: '', model_id: '', strength: 1 });

  const fixStages: FixStageSelection[] = structuredClone(current.fix_stages);
  const fixes: FixKind[] = [...current.fixes];
  const stepStages: StepStageSelection[] = structuredClone(current.step_stages ?? []);

  for (const rem of baseChange.remove_fixes ?? []) {
    const stageIdx = fixStages.findIndex((stage) => stage.fix === rem);
    if (stageIdx >= 0) fixStages.splice(stageIdx, 1);
    const fixIdx = fixes.indexOf(rem as FixKind);
    if (fixIdx >= 0) fixes.splice(fixIdx, 1);
  }
  for (const rem of baseChange.remove_steps ?? []) {
    const idx = stepStages.findIndex((stage) => stage.step === rem);
    if (idx >= 0) stepStages.splice(idx, 1);
  }

  const applyFix = (fix: string, modelId: string, strength: number): void => {
    if (!fix || !modelId) return;
    const kind = fix as Exclude<FixKind, 'faces'>;
    const existing = fixStages.find((stage) => stage.fix === kind);
    const nextParams =
      strength < 1
        ? { ...(existing?.params ?? {}), strength }
        : existing?.params
          ? Object.fromEntries(Object.entries(existing.params).filter(([k]) => k !== 'strength'))
          : undefined;
    const cleanedParams = nextParams && Object.keys(nextParams).length > 0 ? nextParams : undefined;
    if (existing) {
      existing.model_id = modelId;
      if (cleanedParams) existing.params = cleanedParams;
      else delete existing.params;
    } else {
      fixStages.push({
        fix: kind,
        model_id: modelId,
        ...(cleanedParams ? { params: cleanedParams } : {}),
      });
    }
    if (!fixes.includes(kind)) fixes.push(kind);
  };

  if (baseChange.fixes?.length) {
    for (const item of baseChange.fixes) {
      applyFix(item.fix, item.model_id, item.strength);
    }
  } else if (baseChange.fix && baseChange.model_id) {
    applyFix(baseChange.fix, baseChange.model_id, baseChange.strength);
  }

  const applyStep = (item: StepStageSelection): void => {
    const existing = stepStages.find((stage) => stage.step === item.step);
    if (existing) {
      if (item.model_id !== undefined) existing.model_id = item.model_id;
      if (item.params !== undefined) existing.params = structuredClone(item.params);
    } else {
      stepStages.push(structuredClone(item));
    }
  };

  for (const step of baseChange.steps ?? []) {
    applyStep(step);
  }

  for (const offer of validOffers) {
    if (offer === 'colour') {
      const colourModel = available(snapshot.catalog.models).find(
        (model) => model.native_scale === 1 && model.fixes?.includes('colour'),
      );
      if (colourModel) applyFix('colour', colourModel.model_id, 1);
    } else if (offer === 'repair') {
      applyStep({ step: 'repair' });
    } else if (offer === 'dereflect') {
      const candidates = available(snapshot.edit.step_models ?? []).filter(
        (model) => model.task === 'dereflect',
      );
      const chosen = candidates.find((model) => model.installed) ?? candidates[0];
      applyStep({ step: 'dereflect', ...(chosen ? { model_id: chosen.model_id } : {}) });
    }
  }

  const patch: Partial<UiSettings> = {
    fixes,
    fix_stages: fixStages,
    step_stages: stepStages,
  };
  if (baseChange.content !== undefined && baseChange.content !== 'face') {
    patch.content = baseChange.content;
  }
  if (alternative?.sets_preset) patch.quality = alternative.sets_preset as Quality;
  if (baseChange.output_scale !== undefined) {
    patch.output_scale = baseChange.output_scale;
    patch.target_size = null;
  }
  const nextScale = baseChange.output_scale ?? current.output_scale;
  const atSame =
    (current.task === 'denoise' ||
      (current.task === 'video' && current.video_task === 'denoise') ||
      (baseChange.output_scale === 1 && !alternative?.generative)) &&
    nextScale === 1;
  if (atSame) {
    patch.selected_model_id = fixStages.at(-1)?.model_id ?? '';
  } else if (baseChange.upscaler_model_id) {
    patch.selected_model_id = baseChange.upscaler_model_id;
  }
  if (alternative?.generative) {
    patch.primary_params = {
      ...(current.primary_params ?? {}),
      creativity: alternative.generative.creativity === 'balanced' ? 4 : 0,
    };
  }
  return patch;
}
