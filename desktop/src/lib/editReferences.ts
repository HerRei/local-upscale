import { editFamilyLabel } from './editing';
import { formatNumber, translate, type Translator } from './i18n';
import type { EditModel, EditReference } from './types';

export interface ComposerNote {
  text: string;
  action: string;
  ids: string[];
}

export function referenceLimit(
  model: Pick<EditModel, 'model_id' | 'max_references'> | undefined,
): number {
  if (!model || model.model_id === '__custom__') return 0;
  return Math.max(0, model.max_references ?? 0);
}

export function overLimit(references: readonly EditReference[], limit: number): EditReference[] {
  const kept = Math.max(0, limit);
  return references.slice(kept);
}

function modelShortName(
  model: Pick<EditModel, 'model_id' | 'name' | 'family'>,
  tr: Translator,
): string {
  if (model.model_id === '__custom__') return tr('enhance.panel.edit.yourOwnModel');
  return editFamilyLabel(model.family) || model.name.split(' · ')[0];
}

function countPhrase(limit: number, tr: Translator): string {
  if (limit <= 0) return tr('edit.references.none');
  return tr('edit.references.count', { count: limit });
}

export function referenceNote(
  references: readonly EditReference[],
  limit: number,
  tr: Translator = translate,
): ComposerNote | null {
  const fmtInt = (n: number) => formatNumber(n, { useGrouping: false });
  const extras = overLimit(references, limit);
  if (extras.length > 0) {
    const action =
      limit <= 0
        ? tr('edit.references.actionRemoveThem')
        : extras.length === 1
          ? tr('edit.references.actionRemoveImage', { number: fmtInt(limit + 2) })
          : tr('edit.references.actionRemoveExtra', { count: fmtInt(extras.length) });
    return {
      text: tr('edit.references.thisModelTakes', { phrase: countPhrase(limit, tr) }),
      action,
      ids: extras.map((ref) => ref.id),
    };
  }
  const failedIndex = references.findIndex((ref) => ref.status === 'failed');
  if (failedIndex >= 0) {
    return {
      text: tr('edit.references.failedText', { number: fmtInt(failedIndex + 2) }),
      action: tr('edit.references.actionRemoveIt'),
      ids: [references[failedIndex].id],
    };
  }
  return null;
}

export function referenceToolTip(
  model: Pick<EditModel, 'model_id' | 'name' | 'family'> | undefined,
  references: readonly EditReference[],
  limit: number,
  tr: Translator = translate,
): string {
  if (!model) return tr('edit.references.addTooltip');
  if (model.model_id === '__custom__') return tr('edit.references.customNoRefs');
  const name = modelShortName(model, tr);
  if (limit <= 0) return tr('edit.references.modelNoRefs', { name });
  if (references.length >= limit) {
    return tr('edit.references.modelTakes', { name, phrase: countPhrase(limit, tr) });
  }
  return tr('edit.references.addTooltip');
}

export function referenceBlockReason(
  references: readonly EditReference[],
  limit: number,
  tr: Translator = translate,
): string {
  const fmtInt = (n: number) => formatNumber(n, { useGrouping: false });
  const extras = overLimit(references, limit);
  if (extras.length > 0) {
    if (limit <= 0) return tr('edit.references.blockNoRefs');
    return tr('edit.references.blockOverLimit', { phrase: countPhrase(limit, tr) });
  }
  const failedIndex = references.findIndex((ref) => ref.status === 'failed');
  if (failedIndex >= 0) {
    return tr('edit.references.blockFailed', { number: fmtInt(failedIndex + 2) });
  }
  if (references.some((ref) => ref.status === 'pending')) {
    return tr('edit.references.blockPending');
  }
  return '';
}
