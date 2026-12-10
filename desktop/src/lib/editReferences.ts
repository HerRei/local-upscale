import { editFamilyLabel } from './editing';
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

function modelShortName(model: Pick<EditModel, 'model_id' | 'name' | 'family'>): string {
  if (model.model_id === '__custom__') return 'Your own model';
  return editFamilyLabel(model.family) || model.name.split(' · ')[0];
}

function countPhrase(limit: number): string {
  if (limit <= 0) return 'no references';
  return `${limit} ${limit === 1 ? 'reference' : 'references'}`;
}

export function referenceNote(
  references: readonly EditReference[],
  limit: number,
): ComposerNote | null {
  const extras = overLimit(references, limit);
  if (extras.length > 0) {
    const action =
      limit <= 0
        ? 'Remove them'
        : extras.length === 1
          ? `Remove image ${limit + 2}`
          : `Remove the extra ${extras.length}`;
    return {
      text: `This model takes ${countPhrase(limit)}.`,
      action,
      ids: extras.map((ref) => ref.id),
    };
  }
  const failedIndex = references.findIndex((ref) => ref.status === 'failed');
  if (failedIndex >= 0) {
    return {
      text: `Image ${failedIndex + 2} could not be read.`,
      action: 'Remove it',
      ids: [references[failedIndex].id],
    };
  }
  return null;
}

export function referenceToolTip(
  model: Pick<EditModel, 'model_id' | 'name' | 'family'> | undefined,
  references: readonly EditReference[],
  limit: number,
): string {
  if (!model) return 'Add a reference image';
  if (model.model_id === '__custom__') return 'Your own model takes no reference images.';
  const name = modelShortName(model);
  if (limit <= 0) return `${name} takes no reference images.`;
  if (references.length >= limit) return `${name} takes ${countPhrase(limit)}.`;
  return 'Add a reference image';
}

export function referenceBlockReason(references: readonly EditReference[], limit: number): string {
  const extras = overLimit(references, limit);
  if (extras.length > 0) {
    if (limit <= 0) return 'This model takes no references. Remove them first.';
    return `This model takes ${countPhrase(limit)}. Remove one first.`;
  }
  const failedIndex = references.findIndex((ref) => ref.status === 'failed');
  if (failedIndex >= 0) {
    return `Image ${failedIndex + 2} could not be read. Remove it first.`;
  }
  if (references.some((ref) => ref.status === 'pending')) {
    return 'A reference is still loading.';
  }
  return '';
}
