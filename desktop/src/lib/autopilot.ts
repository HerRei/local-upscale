/**
 * What the window says about Suggestions (docs/design/autopilot.md, 4.1, 7.6 and 8.3, and the
 * strings of docs/design/autopilot-window-copy.md): the host sends a state, reason codes and
 * numbers; this turns them into the lines `Found` and `Suggested` and their buttons.
 */
import { available } from './comingSoon';
import { sharpenLabel } from './finishRows';
import { strengthLabel } from './fixRows';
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
  'Suggestions are calibrated on single photos with Content on Photo, Preset on Quick or Best, and Size on Same, 2×, or 4×.';

const LEVEL_WORDS: Record<string, string> = {
  slight: 'slight',
  clear: 'Visible',
  strong: 'Strong',
};

function capital(text: string): string {
  return text.charAt(0).toUpperCase() + text.slice(1);
}

/** A finding in words (4.1, rule 2): levels are slight, Visible and Strong; JPEG damage never shows a quality number. */
export function findingWords(
  finding: Pick<AutopilotFinding, 'defect' | 'level' | 'evidence'>,
  isVideo = false,
): string {
  const level = LEVEL_WORDS[finding.level];
  if (!level) return '';
  if (finding.defect === 'jpeg') {
    if (isVideo) {
      return finding.level === 'strong' ? 'Heavy compression' : `${level} compression`;
    }
    return finding.level === 'strong' ? 'Heavy JPEG compression' : `${level} JPEG compression`;
  }
  if (finding.defect === 'noise') return `${level} noise`;
  if (finding.defect === 'blur') {
    const motion = finding.evidence?.kind === 'motion';
    if (motion) return finding.level === 'strong' ? 'Strong motion blur' : 'Motion blur';
    return `${level} blur`;
  }
  if (finding.defect === 'lowlight') {
    return finding.level === 'strong' ? 'Very dark' : 'Low light';
  }
  if (finding.defect === 'halos') {
    return finding.level === 'strong' ? 'Strong edge halos' : 'Edge halos';
  }
  if (finding.defect === 'text') return 'Text';
  if (finding.defect === 'scan') {
    return finding.evidence?.mode === 'telecine' ? '3:2 telecine' : 'Interlaced fields';
  }
  if (finding.defect === 'flicker') {
    return finding.level === 'strong' ? 'Strong flicker' : 'Brightness flicker';
  }
  if (finding.defect === 'shake') {
    return finding.level === 'strong' ? 'Strong camera shake' : 'Camera shake';
  }
  return `${level} ${finding.defect}`;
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

export function contentDisplayName(content: string, isVideo = false): string {
  switch (content) {
    case 'illustration':
      return isVideo ? 'Animation' : 'Illustration';
    case 'film':
      return isVideo ? 'Film' : 'Film still';
    case 'old_video':
      return 'Old video';
    default:
      return isVideo ? 'Video' : 'Photo';
  }
}

function fixLabel(fix: string): string {
  return FIX_LABELS[fix as FixKind] ?? fix;
}

/** The label of the row or step a reason names (a step id, a fix kind or `faces`). */
function stepLabel(name: unknown): string {
  const step = STEPS.find((entry) => entry.id === name || entry.fix_kind === name);
  return step?.label ?? 'another step';
}

/** One sentence of evidence per finding, for the `?` (4.1, rule 2). */
export function evidenceSentences(
  findings: readonly AutopilotFinding[],
  placesChecked: number,
): string[] {
  const out: string[] = [];
  const places = (count: number) =>
    placesChecked > 0 ? `${count} of ${placesChecked} places checked` : `${count} places`;
  for (const finding of confident(findings)) {
    const evidence = finding.evidence;
    if (finding.defect === 'noise') {
      if (typeof evidence.iso === 'number') out.push(`ISO ${evidence.iso} in the file.`);
      if (typeof evidence.crops_over === 'number' && evidence.crops_over > 0)
        out.push(`Noise in ${places(evidence.crops_over)}.`);
    } else if (finding.defect === 'jpeg') {
      if (typeof evidence.grid_crops === 'number' && evidence.grid_crops > 0)
        out.push(`Blocks along the 8-pixel grid in ${places(evidence.grid_crops)}.`);
    } else if (finding.defect === 'blur') {
      out.push(
        evidence.kind === 'motion'
          ? 'Directional edge spread indicates motion blur.'
          : 'Soft edge transitions across checked regions indicate blur.',
      );
    } else if (finding.defect === 'lowlight') {
      out.push('Deep shadow histogram indicates an underexposed frame.');
    } else if (finding.defect === 'halos') {
      out.push('Bright and dark overshoot rings appear along sharp edges.');
    } else if (finding.defect === 'scan') {
      out.push(
        evidence.mode === 'telecine'
          ? '3:2 pulldown cadence detected across frames.'
          : 'Interlaced combing detected between odd and even scanlines.',
      );
    } else if (finding.defect === 'flicker') {
      out.push('Frame-to-frame luma median swings indicate brightness flicker.');
    } else if (finding.defect === 'shake') {
      out.push('High-frequency camera jitter detected across consecutive frames.');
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
function notOffered(reason: AutopilotReason, context: SuggestionContext): string {
  const args = reason.args;
  switch (reason.code) {
    case 'several_photos':
      return `${Number(args.count)} photos selected`;
    case 'video':
      return 'photos only';
    case 'hdr':
      return 'HDR photo';
    case 'too_small':
      return `under ${Number(args.minimum)} px`;
    case 'task':
      return 'only in Upscale & restore';
    case 'not_photo':
      if (args.content === 'astro') return 'astro photos are not checked.';
      return `Content is ${capital(String(args.content ?? ''))}`.trim();
    case 'astro':
      return 'astro photos are not checked.';
    case 'quality':
      return 'only at Quick or Best';
    case 'size':
      return `not measured at ${Number(args.scale)}×`;
    case 'main_model':
      if (args.model_id === 'custom') return 'not measured with your own file';
      if (context.isVideo) {
        return `switch Method to Per frame to inspect (${context.modelName(String(args.model_id ?? ''))} runs its own full-clip pipeline)`;
      }
      return `not measured with ${context.modelName(String(args.model_id ?? ''))}`;
    default:
      return reason.code.replaceAll('_', ' ');
  }
}

/** The reason a checked photo gets no suggestion, as `Suggested` shows it. */
function notSuggested(reason: AutopilotReason, context: SuggestionContext): string | undefined {
  const args = reason.args;
  switch (reason.code) {
    case 'other_steps':
      return `Not suggested: not measured with ${stepLabel(args.step)}`;
    case 'two_fixes':
      return 'Not suggested: not measured with two fixes';
    case 'upscaler_not_measured':
      return `Not suggested: not measured with ${context.modelName(String(args.model_id ?? ''))}`;
    case 'size':
      return `Not suggested: not measured at ${Number(args.scale)}×`;
    case 'busy':
      return 'Available when the job finishes.';
    default:
      return undefined;
  }
}

const NOT_SUGGESTED_CODES = new Set(['other_steps', 'two_fixes', 'upscaler_not_measured', 'size']);

/** The change a plan would make, as 4.1 writes it: `Tick Noise · NAFNet SIDD Width64 · Full`. */
export function suggestionChangeText(
  change: Pick<AutopilotChange, 'fix' | 'model_id' | 'strength'>,
  ticked: boolean,
  modelName: string,
): string {
  const row = fixLabel(change.fix);
  const strength = strengthLabel(change.strength);
  return ticked
    ? `Change ${row} to ${modelName} · ${strength}`
    : `Tick ${row} · ${modelName} · ${strength}`;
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
): string {
  if (!hasMultiFields(change)) {
    return suggestionChangeText(
      change,
      context.ticked.has(change.fix),
      context.modelName(change.model_id),
    );
  }
  const isVideo = Boolean(context.isVideo);
  const parts: string[] = [];
  if (change.content) {
    parts.push(`Content: ${contentDisplayName(change.content, isVideo)}`);
  }
  if (change.output_scale !== undefined || change.upscaler_model_id) {
    const scaleText = change.output_scale === 1 ? 'Same' : `${change.output_scale}×`;
    if (change.output_scale !== undefined && change.upscaler_model_id) {
      parts.push(`Size: ${scaleText} · ${context.modelName(change.upscaler_model_id)}`);
    } else if (change.output_scale !== undefined) {
      parts.push(`Size: ${scaleText}`);
    } else if (change.upscaler_model_id) {
      parts.push(`Upscaler: ${context.modelName(change.upscaler_model_id)}`);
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
      suggestionChangeText(fx, context.ticked.has(fx.fix), context.modelName(fx.model_id)),
    );
  }
  for (const st of change.steps ?? []) {
    const hasStep = Boolean(context.tickedSteps?.has(st.step));
    if (st.step === 'faces') {
      const s =
        typeof st.params?.strength === 'number' ? ` · ${strengthLabel(st.params.strength)}` : '';
      parts.push(hasStep ? `Change Faces${s}` : `Tick Faces${s}`);
    } else if (st.step === 'lowlight') {
      parts.push(hasStep ? 'Change Low light' : 'Tick Low light');
    } else if (st.step === 'dehalo') {
      parts.push(hasStep ? 'Change Dehalo' : 'Tick Dehalo');
    } else if (st.step === 'sharpen') {
      const s =
        typeof st.params?.strength === 'number' ? ` · ${sharpenLabel(st.params.strength)}` : '';
      parts.push(hasStep ? `Change Natural sharpen${s}` : `Tick Natural sharpen${s}`);
    } else if (st.step === 'text') {
      const s =
        typeof st.params?.text_strength === 'number' && st.params.text_strength < 0.995
          ? ` · ${strengthLabel(st.params.text_strength)}`
          : '';
      parts.push(hasStep ? `Keep Text${s}` : `Tick Text${s}`);
    } else if (st.step === 'deinterlace') {
      parts.push(st.params?.mode === 'film' ? 'Scan: Film (23.976 fps)' : 'Scan: Deinterlace');
    } else if (st.step === 'stabilise') {
      const sm = typeof st.params?.smoothing === 'string' ? ` (${st.params.smoothing})` : '';
      parts.push(hasStep ? `Change Stabilise${sm}` : `Tick Stabilise${sm}`);
    } else {
      parts.push(`Tick ${stepLabel(st.step)}`);
    }
  }
  for (const fix of change.remove_fixes ?? []) parts.push(`Untick ${fixLabel(fix)}`);
  for (const step of change.remove_steps ?? []) parts.push(`Untick ${stepLabel(step)}`);
  if (change.video_deflicker !== undefined) {
    parts.push(change.video_deflicker ? 'Tick De-flicker' : 'Untick De-flicker');
  }
  return parts.join(' · ');
}

function changeLine(plan: AutopilotPlan, context: SuggestionContext): string {
  const change = plan.change;
  if (!change) return '';
  return describeChange(change, context);
}

function costLine(plan: AutopilotPlan, context: SuggestionContext): string {
  const parts: string[] = [];
  if (context.addedSeconds !== undefined) {
    parts.push(
      context.addedSeconds > 0
        ? `adds ${context.formatTime(context.addedSeconds).replace('≈ ', 'about ')}`
        : 'no extra time',
    );
  }
  if (plan.download_bytes > 0) parts.push(`${context.formatBytes(plan.download_bytes)} download`);
  return parts.join(' · ');
}

function recipeFoundWords(plan: AutopilotPlan, context: SuggestionContext): string {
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
      domainLabel = 'Halftone scan';
    } else if (kind === 'old_video' && subkind === 'interlaced') {
      domainLabel = 'Old video (interlaced)';
    } else {
      domainLabel = contentDisplayName(kind, isVideo);
    }
    if (monochrome) {
      domainLabel += tone === 'sepia' ? ' (sepia)' : ' (B&W)';
    }
    parts.push(domainLabel);
  }

  const facesFinding = plan.findings.find((finding) => finding.defect === 'faces');
  if (facesFinding) {
    const count = Number(facesFinding.evidence?.count ?? 0);
    if (count <= 0) {
      parts.push('No faces');
    } else {
      const base = count === 1 ? '1 face' : `${count} faces`;
      const minPx = Number(facesFinding.evidence?.min_face_px ?? 0);
      const needsRestore = facesFinding.evidence?.needs_restore;
      const qualifier =
        needsRestore === false ? ' (sharp)' : minPx > 0 && minPx < 140 ? ' (small)' : '';
      parts.push(`${base}${qualifier}`);
    }
  }

  const upscaleFinding = plan.findings.find((finding) => finding.defect === 'upscale');
  if (upscaleFinding?.evidence?.already_upscaled === true) {
    parts.push('Already upscaled');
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
    const words = findingWords(finding, isVideo);
    if (words) parts.push(words);
  }
  for (const temporal of ['scan', 'flicker', 'shake'] as const) {
    const finding = plan.findings.find((entry) => entry.defect === temporal);
    if (finding && finding.sure && (finding.level === 'clear' || finding.level === 'strong')) {
      const words = findingWords(finding, isVideo);
      if (words) parts.push(words);
    }
  }
  if (filmGrainKept) {
    parts.push('Film grain (kept)');
  }
  return parts.join(' · ');
}

/** The findings that lead to a suggestion, noise first, joined with ` · `. */
function foundWords(plan: AutopilotPlan, context: SuggestionContext): string {
  if (isRecipePlan(plan)) return recipeFoundWords(plan, context);
  const found = confident(plan.findings);
  found.sort((left, right) => Number(right.defect === 'noise') - Number(left.defect === 'noise'));
  return found.map((finding) => findingWords(finding, Boolean(context.isVideo))).join(' · ');
}

function recipeCheckedTip(plan: AutopilotPlan, context: SuggestionContext): string {
  const sentences = evidenceSentences(plan.findings, plan.regions.length);
  const upscaleFinding = plan.findings.find((finding) => finding.defect === 'upscale');
  if (upscaleFinding) {
    const scale = Number(upscaleFinding.evidence?.scale ?? 1);
    const reason = String(upscaleFinding.evidence?.reason ?? '');
    if (reason === 'already_upscaled') {
      sentences.push(
        'Soft high-frequency detail suggests this file was already enlarged, so Same size avoids sharpening artefacts twice.',
      );
    } else if (reason === 'high_res' || scale === 1) {
      sentences.push('Resolution is already high enough that Same size is recommended.');
    } else if (scale > 1) {
      sentences.push(`Source resolution suits ${scale}× enlargement.`);
    }
  }
  const facesFinding = plan.findings.find((finding) => finding.defect === 'faces');
  if (facesFinding) {
    const count = Number(facesFinding.evidence?.count ?? 0);
    if (count > 0 && facesFinding.evidence?.needs_restore === false) {
      sentences.push(
        'Detected face is already large and sharp at Same size, so Faces is left off.',
      );
    } else if (count > 0) {
      const minPx = facesFinding.evidence?.min_face_px;
      sentences.push(
        `${count === 1 ? '1 face' : `${count} faces`} detected${typeof minPx === 'number' && minPx > 0 ? ` (smallest ${minPx} px)` : ''}, so Faces restores facial detail gently.`,
      );
    }
  }
  if (plan.notes.some((note) => note.code === 'film_grain_kept')) {
    sentences.push('Film grain was kept instead of smoothed out as digital noise.');
  }
  if (plan.notes.some((note) => note.code === 'old_scan')) {
    sentences.push('Periodic halftone dots detected from a printed scan.');
  }
  if (plan.change && plan.state === 'suggest') {
    sentences.push(
      'Use applies this recipe in one step, and Undo reverts any setting you have not changed since.',
    );
    if (context.previewOffered) {
      sentences.push('Preview compares your current settings with the suggested recipe.');
    }
  }
  return sentences.join(' ');
}

/** The sentences behind the `?` beside `Found` of a checked photo, in the copy's order. */
function checkedTip(plan: AutopilotPlan, context: SuggestionContext): string {
  if (plan.explain?.length) {
    const sentences = evidenceSentences(plan.findings, plan.regions.length);
    if (plan.change && plan.state === 'suggest') {
      sentences.push(
        'Use applies this plan in one step, and Undo reverts any setting you have not changed since.',
      );
      if (context.previewOffered)
        sentences.push('Preview compares your current settings with the suggested plan.');
    }
    return sentences.join(' ');
  }
  if (isRecipePlan(plan)) return recipeCheckedTip(plan, context);
  const sentences = evidenceSentences(plan.findings, plan.regions.length);
  const change = plan.change;
  const row = change ? fixLabel(change.fix) : '';
  if (change) {
    const other = plan.notes.find((note) => note.code === 'also_found');
    if (other) {
      const words = findingWords({
        defect: String(other.args.defect),
        level: String(other.args.level) as AutopilotFinding['level'],
        evidence: {},
      });
      if (words)
        sentences.push(
          `${capital(words)} was found too. One fix is suggested at a time, and ${row} measured better.`,
        );
    }
  }
  if (change && plan.state === 'suggest') {
    const verb = context.ticked.has(change.fix) ? 'changes' : 'ticks';
    const joiner = verb === 'changes' ? 'to' : 'with';
    sentences.push(
      `Use ${verb} ${row} ${joiner} ${context.modelName(change.model_id)} at ${strengthLabel(change.strength)} strength. Nothing else changes.`,
    );
    if (context.previewOffered) {
      sentences.push('Preview shows a square of the photo with and without it.');
    }
  }
  if (plan.state === 'nothing_at_quality') {
    const why = String(plan.reason.args.why ?? '');
    if (why === 'chance') sentences.push('A fix was not likely enough to help.');
    else if (why === 'time')
      sentences.push(`A fix would add more time than ${context.qualityName} is meant to take.`);
    else if (why === 'not_measured') sentences.push('No fix was measured for this finding.');
  }
  if (plan.state === 'none' && NOT_SUGGESTED_CODES.has(plan.reason.code)) {
    sentences.push(
      `A suggestion is made with at most one fix ticked, no other step, and the upscaler ${context.qualityName} picks.`,
    );
  }
  return sentences.join(' ');
}

/** `Found` while the check's model is missing, being fetched, or just arrived (section 6). */
function downloadRow(plan: AutopilotPlan, context: SuggestionContext): FoundRow {
  const noun = context.isVideo ? 'video' : 'photo';
  const download = context.download;
  switch (download?.phase) {
    case 'waiting':
      return {
        text: 'Waiting to download…',
        action: { kind: 'cancel', label: 'Cancel' },
        tip: '',
      };
    case 'downloading':
      return {
        text: `Downloading the check… ${download.percent} %`,
        action: { kind: 'cancel', label: 'Cancel' },
        tip: '',
      };
    case 'verifying':
      return { text: 'Verifying…', tip: '' };
    case 'done':
      return { text: `Checking this ${noun}…`, tip: '' };
    case 'failed':
      return {
        text: 'Could not download the check.',
        action: { kind: 'retry_download', label: 'Try again' },
        title: download.message,
        tip: '',
      };
    default:
      return {
        text: '',
        action: {
          kind: 'download',
          label: `Check this ${noun} · ${context.formatBytes(plan.download_bytes)} download`,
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
): SuggestionView | null {
  if (!plan) return null;
  const code = plan.reason.code;
  if (plan.check === 'not_offered' && ['no_photo', 'not_ready', 'edit'].includes(code)) return null;

  const noun = context.isVideo ? 'video' : 'photo';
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
        text: `${fixLabel(String(applied.fields.fix))} was suggested for ${context.photoName(applied.media_id)}`,
      }
    : multiAppliedElsewhere
      ? {
          text: `Recipe suggested for ${context.photoName(applied.media_id)} is still active`,
        }
      : undefined;
  const view = (found: FoundRow, suggested?: SuggestionView['suggested']): SuggestionView => ({
    other,
    found,
    suggested,
  });

  switch (plan.check) {
    case 'not_offered':
      return view({
        text: `Not offered: ${notOffered(plan.reason, context)}`,
        tip:
          context.isVideo && plan.reason.code === 'main_model'
            ? 'Suggestions check frames for noise, blur, compression, shake, flicker, and interlacing, which run in Per frame mode.'
            : NOT_OFFERED_TIP,
      });
    case 'unavailable':
      return view({ text: 'This engine cannot check photos. Update LocalSR.', tip: '' });
    case 'model_missing':
      return view(downloadRow(plan, context));
    case 'not_checked':
      // The check's model has just arrived: this photo is checked without a second click.
      if (context.download?.phase === 'done') return view(downloadRow(plan, context));
      return view({ text: '', action: { kind: 'check', label: `Check this ${noun}` }, tip: '' });
    case 'checking':
      return view({ text: `Checking this ${noun}…`, tip: '' });
    case 'unsupported':
      return view({
        text: `Not checked: ${String(plan.reason.args.message ?? '').replace(/\.$/, '')}`,
        tip: '',
      });
    case 'failed':
      return view({
        text: `Could not check this ${noun}.`,
        action: { kind: 'retry', label: 'Try again' },
        title: String(plan.reason.args.message ?? '') || undefined,
        tip: '',
      });
    default:
      break;
  }

  if (applied?.kind === 'strict' && applied.media_id === plan.media_id) {
    const text = 'Strict in use · no added texture';
    return view({ text, tip: '' }, { text, undo: true });
  }

  // An alternative remains undoable even when the refreshed main recommendation differs.
  if (
    (applied?.kind === 'quicker' || applied?.kind === 'more_detail') &&
    applied.media_id === plan.media_id
  ) {
    const text =
      applied.kind === 'more_detail'
        ? 'More detail in use · redraws fine detail'
        : 'Quicker plan in use';
    return view({ text, tip: '' }, { text, undo: true });
  }

  // Checked.
  const words = foundWords(plan, context);
  const places = plan.regions.length;
  const found: FoundRow = words
    ? { text: words, tip: checkedTip(plan, context) }
    : {
        text: 'No confident finding',
        tip: `${places > 0 ? `Checked ${places} places` : `Checked the ${noun}`} for noise and JPEG compression. Blur, low light and other damage are not checked yet.`,
      };
  if (!words && plan.change?.look !== 'strict') return view(found);

  switch (plan.state) {
    case 'suggest': {
      if (changeNamesComingSoon(plan.change, context.models)) {
        return view(found);
      }
      const changeText = changeLine(plan, context).trim();
      if (!changeText) {
        return view(found, {
          text: context.isVideo
            ? 'No issues found in this video. No cleanup fixes needed.'
            : 'No issues found in this photo. No cleanup fixes needed.',
          undo: false,
        });
      }
      return view(found, {
        change: changeText,
        cost: costLine(plan, context),
        use: true,
        undo: false,
      });
    }
    case 'matches':
      if (applied && applied.media_id === plan.media_id) {
        return view(found, { text: `In use for this ${noun}`, undo: true });
      }
      return view(found, { text: 'Already matches', undo: false });
    case 'nothing_at_quality': {
      const best = plan.reason.args.best_would;
      const text =
        `No extra fix at ${context.qualityName}` +
        (best ? `, Best would tick ${fixLabel(String(best))}` : '');
      return view(found, { text, undo: false });
    }
    default: {
      if (plan.reason.code === 'no_confident_finding') {
        return view(found, {
          text: context.isVideo
            ? 'No issues found in this video. No cleanup fixes needed.'
            : 'No issues found in this photo. No cleanup fixes needed.',
          undo: false,
        });
      }
      const text = notSuggested(plan.reason, context);
      return view(found, text ? { text, undo: false } : undefined);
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

function offerRowFor(offer: AutopilotOffer, context: OfferContext): OfferRow | null {
  if (offer.step === 'colour') {
    if (context.ticked.has('colour') || context.colourModelName === null) return null;
    return {
      step: 'colour',
      code: offer.code || 'monochrome',
      rowLabel: 'Colour',
      label: 'Colour · black-and-white photo',
      defaultValue: context.colourModelName || 'DDColor',
      title: "Colours are the model's guess.",
    };
  }
  if (offer.step === 'repair') {
    if (context.tickedSteps?.has('repair')) return null;
    if (context.features && !context.features.includes('image_repair')) return null;
    const count = Math.round(Number(offer.args?.count ?? 0));
    if (!(count > 0)) return null;
    const marks = count === 1 ? '1 mark' : `${count} marks`;
    return {
      step: 'repair',
      code: offer.code || 'marks_found',
      rowLabel: 'Dust & scratches',
      label: `Dust & scratches · ${marks}`,
      defaultValue: marks,
      title: 'The found marks are painted for you. Check them before you start.',
    };
  }
  if (offer.step === 'dereflect') {
    if (context.tickedSteps?.has('dereflect') || context.dereflectModelName === null) return null;
    if (context.features && !context.features.includes('image_dereflect')) return null;
    return {
      step: 'dereflect',
      code: offer.code || 'glass',
      rowLabel: 'Reflections',
      label: 'Reflections · looks taken through glass',
      defaultValue: context.dereflectModelName || 'WindowSeat',
      title: 'Slow, and needs the editing runtime.',
    };
  }
  return null;
}

/**
 * Optional offers from the photo check, in fixed order (Colour, Dust & scratches, Reflections),
 * leaving out steps that are already ticked, already in the suggestion, or cannot run here (W-11).
 */
export function offerRows(plan: AutopilotPlan | undefined, context: OfferContext): OfferRow[] {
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
    const row = offerRowFor(offer, context);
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
          name: fromA?.name ?? fixLabel(fixMatch.fix),
          modelName: resolveName(fixMatch.model_id) ?? fromA?.modelName,
          needsPanel: fromA?.needsPanel,
          key: fixMatch.fix,
          modelId: fixMatch.model_id,
        };
      }
      if (key === change.fix && change.fix) {
        return {
          name: fromA?.name ?? fixLabel(change.fix),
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
              ? `Upscale ${change.output_scale}×`
              : change.output_scale === 1
                ? 'Upscale Same'
                : (fromA?.name ?? 'Upscale'),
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
        name: stepLabel(key),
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
    const scaleLabel = change.output_scale === 1 ? 'Same' : `${change.output_scale}×`;
    const upEntry: PatchPlanEntry = {
      name: change.output_scale ? `Upscale ${scaleLabel}` : (next[upIdx]?.name ?? 'Upscale'),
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
        name: stepLabel(st.step),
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
