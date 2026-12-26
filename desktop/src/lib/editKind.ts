/**
 * Quiet model hint by kind of edit instruction (W-12, C9).
 * Driven by the catalog's `edit_kinds` table so keywords and preferred families stay data-only.
 */
import { editFamilyLabel, editModelFits, recommendAnyEditModel } from './editing';
import { formatBytes } from './format';
import { translate, type Translator } from './i18n';
import type { CapabilityInfo, DeviceInfo, EditKindRule, EditModel } from './types';

const UNCHANGED_CLAUSE_RE = /\bkeep\b[^.!?]*\bunchanged\b/gi;
const LIGHT_COLOUR_MODIFIER =
  '(?!\\s+(?:grey|gray|blue|green|red|pink|yellow|brown|purple|orange|beige|tan)(?![\\p{L}\\p{N}_]))';

function escapeRegex(value: string): string {
  return value.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
}

function wordPattern(word: string): RegExp | null {
  const trimmed = word.trim();
  if (!trimmed) return null;
  const body = trimmed.split(/\s+/).map(escapeRegex).join('\\s+');
  const guard = trimmed.toLowerCase() === 'light' ? LIGHT_COLOUR_MODIFIER : '';
  return new RegExp(`(?<![\\p{L}\\p{N}_])${body}${guard}(?![\\p{L}\\p{N}_])`, 'iu');
}

/**
 * Classifies an instruction against the catalog's `edit_kinds` rules (whole words, case ignored).
 * Returns the rule only when the instruction matches exactly one kind; zero or multiple kinds
 * return undefined so mixed instructions never flicker or guess.
 */
export function editKind(
  instruction: string,
  kinds: readonly EditKindRule[] | undefined,
): EditKindRule | undefined {
  if (!kinds?.length) return undefined;
  const active = instruction.replace(UNCHANGED_CLAUSE_RE, ' ').trim();
  if (!active) return undefined;
  const matched: EditKindRule[] = [];
  const seenKinds = new Set<string>();
  for (const rule of kinds) {
    if (!rule.kind || !rule.family || !rule.words?.length || seenKinds.has(rule.kind)) continue;
    const hit = rule.words.some((word) => {
      const pattern = wordPattern(word);
      return pattern ? pattern.test(active) : false;
    });
    if (hit) {
      seenKinds.add(rule.kind);
      matched.push(rule);
      if (matched.length > 1) return undefined;
    }
  }
  return matched.length === 1 ? matched[0] : undefined;
}

export interface EditKindHint {
  kind: EditKindRule['kind'];
  family: string;
  familyName: string;
  model: EditModel;
  tip: string;
  actionLabel: string;
}

function hintTip(kind: string, familyName: string, currentName: string, tr: Translator): string {
  if (kind === 'remove') {
    return tr('edit.kind.tipRemove', { family: familyName, current: currentName });
  }
  if (kind === 'restyle') {
    return tr('edit.kind.tipRestyle', { family: familyName, current: currentName });
  }
  if (kind === 'light') {
    return tr('edit.kind.tipLight', { family: familyName, current: currentName });
  }
  return tr('edit.kind.tipDefault', { family: familyName, current: currentName });
}

function bundleSizeBytes(model: EditModel): number {
  return model.total_size_bytes || model.files.reduce((sum, file) => sum + file.size_bytes, 0);
}

/**
 * Returns a quiet family hint when Labs Suggestions is on, `edit_kinds` matches a single kind
 * whose preferred family differs from the chosen catalog model, and a size of that family fits
 * this computer. Returns null for custom models or whenever no fitting size exists.
 */
export function editHint(
  params: {
    enabled: boolean;
    instruction: string;
    kinds: readonly EditKindRule[] | undefined;
    models: readonly EditModel[];
    currentModel: EditModel | undefined;
    capabilities: CapabilityInfo;
    device: DeviceInfo | undefined;
    quickFor?: (model: EditModel) => boolean;
  },
  tr: Translator = translate,
): EditKindHint | null {
  const { enabled, instruction, kinds, models, currentModel, capabilities, device, quickFor } =
    params;
  if (!enabled || !currentModel || currentModel.model_id === '__custom__' || !device) return null;
  const match = editKind(instruction, kinds);
  if (!match || match.family === currentModel.family) return null;

  const familyModels = models.filter((model) => model.family === match.family);
  const candidate = recommendAnyEditModel(familyModels, capabilities, device, quickFor);
  if (!candidate || !editModelFits(candidate, capabilities, device)) return null;

  const familyName = editFamilyLabel(candidate.family);
  const currentName = editFamilyLabel(currentModel.family);
  const bytes = bundleSizeBytes(candidate);
  const actionLabel =
    !candidate.installed && bytes > 0
      ? tr('edit.kind.actionUseDownload', { size: formatBytes(bytes) })
      : tr('edit.kind.actionUse');
  return {
    kind: match.kind,
    family: candidate.family,
    familyName,
    model: candidate,
    tip: hintTip(match.kind, familyName, currentName, tr),
    actionLabel,
  };
}
