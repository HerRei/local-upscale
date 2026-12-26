import type { AppSnapshot, MediaItem } from './types';

export function without<T>(record: Record<string, T>, key: string): Record<string, T> {
  const copy = { ...record };
  delete copy[key];
  return copy;
}

export function mediaNamesFor(paths: string[], media: AppSnapshot['media']): string[] {
  return paths.map(
    (path) => media.find((media) => media.path === path)?.name ?? path.split(/[\\/]/).pop() ?? path,
  );
}

/** Whether two objects hold the same values (by identity) under the same keys. */
export function sameFields(left: object, right: object): boolean {
  const a = left as Record<string, unknown>;
  const b = right as Record<string, unknown>;
  const keys = Object.keys(a);
  return (
    keys.length === Object.keys(b).length &&
    keys.every((key) => Object.prototype.hasOwnProperty.call(b, key) && a[key] === b[key])
  );
}

/** `media` with `id` (none when undefined) as the selected item; the same array if it is. */
export function withSelected(media: MediaItem[], id: string | undefined): MediaItem[] {
  let changed = false;
  const next = media.map((item) => {
    if (item.selected === (item.id === id)) return item;
    changed = true;
    return { ...item, selected: item.id === id };
  });
  return changed ? next : media;
}
