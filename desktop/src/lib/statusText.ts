import type { TaskKind } from './types';

export function resultKindMatchesTask(kind: string | undefined, task: TaskKind | ''): boolean {
  if (!kind || !task) return true;
  if (task === 'edit') return kind === 'edit';
  if (task === 'video') return kind === 'video';
  return kind === 'upscale' || kind === 'restore';
}
