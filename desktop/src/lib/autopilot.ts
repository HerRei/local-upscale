/**
 * What the window says about Suggestions (docs/design/autopilot.md, 4.1, 7.6 and 8.3): the host
 * sends a state, reason codes and numbers; this turns them into the two lines `Found` and
 * `Suggested` and their buttons. Wording that section 4.1 spells out is quoted from it; wording it
 * does not give is in `PROVISIONAL` and waits for the designer.
 */
import { strengthLabel } from './fixRows';
import { FIX_LABELS } from './steps';
import type { AutopilotFinding, AutopilotPlan, AutopilotReason } from './types';
import type { FixKind } from './types';

/** Wording 4.1 does not give. Each entry is a plain statement of the fact until it is designed. */
export const PROVISIONAL = {
  /** `Not offered: <reason>` for each reason the host names (7.6). */
  notOffered: {
    no_photo: 'no photo is open',
    several_photos: 'several photos are selected',
    video: 'it is a video',
    not_ready: 'the photo is still loading',
    hdr: 'HDR photos are not checked',
    too_small: 'the photo is too small',
    edit: 'Edit is chosen',
    task: 'this task is not checked',
    not_photo: 'Content is not Photo',
    quality: 'Quality is not Quick or Best',
    main_model: 'this upscaler was not measured',
    engine: 'this engine cannot check photos',
  } as Record<string, string>,
  /** `Not offered: Not measured at 3×`, named in 4.1's table for 3×. */
  size: (scale: number) => `Not measured at ${scale}×`,
  /** Why a checked photo gets no suggestion with the settings as they are. */
  notSuggested: {
    other_steps: 'another step is ticked',
    two_fixes: 'two fixes are ticked',
    upscaler_not_measured: 'this upscaler was not measured',
    size: 'this size was not measured',
    busy: 'the queue is running',
  } as Record<string, string>,
  /** `Found` when the finding is not one of the two named levels. */
  also: (words: string) => `${words} was found too`,
  /** The verb of the exact change when its row is already ticked. */
  change: 'Change',
} as const;

const LEVEL_WORDS: Record<string, string> = { slight: 'Slight', clear: 'Clear', strong: 'Strong' };

/** A finding in words (4.1, rule 2): levels are Slight, Clear and Strong; JPEG damage never shows a quality number. */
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

/** One sentence of evidence per finding, for the `?` (4.1, rule 2). */
export function evidenceSentences(
  findings: readonly AutopilotFinding[],
  placesChecked: number,
): string[] {
  const out: string[] = [];
  const places = placesChecked > 0 ? ` of ${placesChecked} places checked` : '';
  for (const finding of confident(findings)) {
    const evidence = finding.evidence;
    if (finding.defect === 'noise') {
      if (typeof evidence.iso === 'number') out.push(`ISO ${evidence.iso} in the file`);
      if (typeof evidence.crops_over === 'number' && evidence.crops_over > 0)
        out.push(`Noise in ${evidence.crops_over}${places}`);
    } else if (finding.defect === 'jpeg') {
      if (typeof evidence.grid_crops === 'number' && evidence.grid_crops > 0)
        out.push(`Blocks along the 8-pixel grid in ${evidence.grid_crops}${places}`);
    }
  }
  return out;
}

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
}

export type FoundAction = 'check' | 'retry' | 'download';

export interface FoundRow {
  text: string;
  /** A button instead of (or after) the text. */
  action?: { kind: FoundAction; label: string };
  /** The explanation behind `?`, empty when there is none. */
  tip: string;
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

function reasonText(reason: AutopilotReason, table: Record<string, string>): string {
  if (reason.code === 'size') return PROVISIONAL.size(Number(reason.args.scale));
  return table[reason.code] ?? reason.code.replaceAll('_', ' ');
}

/** The change a plan would make, as 4.1 writes it: `Tick Noise · NAFNet SIDD Width64 · Full`. */
function changeLine(plan: AutopilotPlan, context: SuggestionContext): string {
  const change = plan.change;
  if (!change) return '';
  const verb = context.ticked.has(change.fix) ? PROVISIONAL.change : 'Tick';
  return [
    `${verb} ${fixLabel(change.fix)}`,
    context.modelName(change.model_id),
    strengthLabel(change.strength),
  ].join(' · ');
}

function costLine(plan: AutopilotPlan, context: SuggestionContext): string {
  const parts: string[] = [];
  if (context.addedSeconds !== undefined && context.addedSeconds > 0) {
    parts.push(`adds ${context.formatTime(context.addedSeconds).replace('≈ ', 'about ')}`);
  }
  if (plan.download_bytes > 0) parts.push(`${context.formatBytes(plan.download_bytes)} download`);
  return parts.join(' · ');
}

function foundWords(plan: AutopilotPlan): string {
  const words = confident(plan.findings).map(findingWords);
  return words.join(', ');
}

/**
 * The rows for the photo the plan is about. `null` when Suggestions are off (no plan) or the plan
 * has nothing to say (no photo is open).
 */
export function suggestionView(
  plan: AutopilotPlan | undefined,
  context: SuggestionContext,
): SuggestionView | null {
  if (!plan) return null;
  const code = plan.reason.code;
  if (plan.check === 'not_offered' && code === 'no_photo') return null;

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
        text: `Not offered: ${reasonText(plan.reason, PROVISIONAL.notOffered)}`,
        tip: '',
      });
    case 'unavailable':
      return view({ text: `Not offered: ${PROVISIONAL.notOffered.engine}`, tip: '' });
    case 'model_missing':
      return view({
        text: '',
        action: {
          kind: 'download',
          label: `Check this photo · ${context.formatBytes(plan.download_bytes)} download`,
        },
        tip: '',
      });
    case 'not_checked':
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
        tip: '',
      });
    default:
      break;
  }

  // Checked.
  const words = foundWords(plan);
  if (!words) return view({ text: 'No confident finding', tip: '' });
  const evidence = evidenceSentences(plan.findings, plan.regions.length);
  const noted = plan.notes
    .filter((note) => note.code === 'also_found')
    .map((note) =>
      PROVISIONAL.also(
        findingWords({ defect: String(note.args.defect), level: String(note.args.level) as never }),
      ),
    );
  const change = plan.change;
  const doing = change
    ? `Ticking ${fixLabel(change.fix)} runs ${context.modelName(change.model_id)} at ${strengthLabel(change.strength)} strength`
    : '';
  const found: FoundRow = {
    text: words,
    tip: [...evidence, ...noted, doing].filter(Boolean).join('. '),
  };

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
      const why = PROVISIONAL.notSuggested[code];
      return view(found, why ? { text: `Not suggested: ${why}`, undo: false } : undefined);
    }
  }
}
