/**
 * What the window says about Suggestions (docs/design/autopilot.md, 4.1, 7.6 and 8.3, and the
 * strings of docs/design/autopilot-window-copy.md): the host sends a state, reason codes and
 * numbers; this turns them into the lines `Found` and `Suggested` and their buttons.
 */
import { strengthLabel } from './fixRows';
import { FIX_LABELS, STEPS } from './steps';
import type { AutopilotFinding, AutopilotPlan, AutopilotReason } from './types';
import type { FixKind } from './types';

/** The sentence the host refuses `Use` with when the photo or the settings changed (`CHANGED`). */
export const CHANGED_SENTENCE = 'The photo or the settings changed.';
/** The sentence the host refuses a check with while the check's own model is missing. */
export const MODEL_MISSING_SENTENCE = "Download the photo check's model first.";

/** The `?` of every `Not offered` line. */
const NOT_OFFERED_TIP =
  'Suggestions were measured for one photo at a time, with Content on Photo, Quality on Quick or Best, at Same size, 2× and 4×, and with the upscaler the Quality picks.';

const LEVEL_WORDS: Record<string, string> = {
  slight: 'slight',
  clear: 'Visible',
  strong: 'Strong',
};

function capital(text: string): string {
  return text.charAt(0).toUpperCase() + text.slice(1);
}

/** A finding in words (4.1, rule 2): levels are slight, Visible and Strong; JPEG damage never shows a quality number. */
export function findingWords(finding: Pick<AutopilotFinding, 'defect' | 'level'>): string {
  const level = LEVEL_WORDS[finding.level];
  if (!level) return '';
  if (finding.defect === 'jpeg')
    return finding.level === 'strong' ? 'Heavy JPEG compression' : `${level} JPEG compression`;
  if (finding.defect === 'noise') return `${level} noise`;
  return `${level} ${finding.defect}`;
}

/** The findings that lead to a suggestion: sure, and Clear or Strong (4.1, rule 2). */
export function confident(findings: readonly AutopilotFinding[]): AutopilotFinding[] {
  return findings.filter(
    (finding) => finding.sure && (finding.level === 'clear' || finding.level === 'strong'),
  );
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
      return `Content is ${capital(String(args.content ?? ''))}`.trim();
    case 'quality':
      return 'only at Quick or Best';
    case 'size':
      return `not measured at ${Number(args.scale)}×`;
    case 'main_model':
      return args.model_id === 'custom'
        ? 'not measured with your own file'
        : `not measured with ${context.modelName(String(args.model_id ?? ''))}`;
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
function changeLine(plan: AutopilotPlan, context: SuggestionContext): string {
  const change = plan.change;
  if (!change) return '';
  const row = fixLabel(change.fix);
  const model = context.modelName(change.model_id);
  const strength = strengthLabel(change.strength);
  return context.ticked.has(change.fix)
    ? `Change ${row} to ${model} · ${strength}`
    : `Tick ${row} · ${model} · ${strength}`;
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

/** The findings that lead to a suggestion, noise first, joined with ` · `. */
function foundWords(plan: AutopilotPlan): string {
  const found = confident(plan.findings);
  found.sort((left, right) => Number(right.defect === 'noise') - Number(left.defect === 'noise'));
  return found.map(findingWords).join(' · ');
}

/** The sentences behind the `?` beside `Found` of a checked photo, in the copy's order. */
function checkedTip(plan: AutopilotPlan, context: SuggestionContext): string {
  const sentences = evidenceSentences(plan.findings, plan.regions.length);
  const change = plan.change;
  const row = change ? fixLabel(change.fix) : '';
  if (change) {
    const other = plan.notes.find((note) => note.code === 'also_found');
    if (other) {
      const words = findingWords({
        defect: String(other.args.defect),
        level: String(other.args.level) as AutopilotFinding['level'],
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
    if (context.addedSeconds === undefined)
      sentences.push('No time is shown because this model has not been timed on this computer.');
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
      return { text: 'Checking this photo…', tip: '' };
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
          label: `Check this photo · ${context.formatBytes(plan.download_bytes)} download`,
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

  const applied = plan.applied;
  const appliedElsewhere =
    applied && applied.media_id !== plan.media_id && context.ticked.has(String(applied.fields.fix));
  const other: OtherPhotoLine | undefined = appliedElsewhere
    ? {
        text: `${fixLabel(String(applied.fields.fix))} was suggested for ${context.photoName(applied.media_id)}`,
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
        tip: NOT_OFFERED_TIP,
      });
    case 'unavailable':
      return view({ text: 'This engine cannot check photos. Update LocalSR.', tip: '' });
    case 'model_missing':
      return view(downloadRow(plan, context));
    case 'not_checked':
      // The check's model has just arrived: this photo is checked without a second click.
      if (context.download?.phase === 'done') return view(downloadRow(plan, context));
      return view({ text: '', action: { kind: 'check', label: 'Check this photo' }, tip: '' });
    case 'checking':
      return view({ text: 'Checking this photo…', tip: '' });
    case 'unsupported':
      return view({
        text: `Not checked: ${String(plan.reason.args.message ?? '').replace(/\.$/, '')}`,
        tip: '',
      });
    case 'failed':
      return view({
        text: 'Could not check this photo.',
        action: { kind: 'retry', label: 'Try again' },
        title: String(plan.reason.args.message ?? '') || undefined,
        tip: '',
      });
    default:
      break;
  }

  // Checked.
  const words = foundWords(plan);
  if (!words) {
    const places = plan.regions.length;
    return view({
      text: 'No confident finding',
      tip: `${places > 0 ? `Checked ${places} places` : 'Checked the photo'} for noise and JPEG compression. Blur, low light and other damage are not checked yet.`,
    });
  }
  const found: FoundRow = { text: words, tip: checkedTip(plan, context) };

  switch (plan.state) {
    case 'suggest':
      return view(found, {
        change: changeLine(plan, context),
        cost: costLine(plan, context),
        use: true,
        undo: false,
      });
    case 'matches':
      if (applied && applied.media_id === plan.media_id) {
        return view(found, { text: 'In use for this photo', undo: true });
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
      const text = notSuggested(plan.reason, context);
      return view(found, text ? { text, undo: false } : undefined);
    }
  }
}
