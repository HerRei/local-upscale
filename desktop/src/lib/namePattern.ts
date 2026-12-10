export type NamePartKey = 'name' | 'task' | 'scale' | 'model' | 'date' | 'seed';

export interface NamePartDefinition {
  key: NamePartKey;
  token: string;
  label: string;
  tip: string;
}

export const DEFAULT_NAME_PATTERN = '{name}_{task}_{scale}';

export const NAME_PARTS: readonly NamePartDefinition[] = [
  { key: 'name', token: '{name}', label: 'Name', tip: "The photo's name" },
  { key: 'task', token: '{task}', label: 'Task', tip: 'What was done, like upscaled or edit' },
  { key: 'scale', token: '{scale}', label: 'Scale', tip: 'The scale or size, like 4x' },
  { key: 'model', token: '{model}', label: 'Model', tip: 'The model' },
  { key: 'date', token: '{date}', label: 'Date', tip: 'The date, like 2026-12-08' },
  { key: 'seed', token: '{seed}', label: 'Seed', tip: 'The Edit seed' },
];

const KNOWN_KEYS = new Set<string>(NAME_PARTS.map((part) => part.key));

/** Returns the set of known part keys present in `pattern` (ignoring unknown `{...}` tokens). */
export function usedParts(pattern: string): Set<NamePartKey> {
  const found = new Set<NamePartKey>();
  for (const match of pattern.matchAll(/\{([^{}]+)\}/g)) {
    if (KNOWN_KEYS.has(match[1])) found.add(match[1] as NamePartKey);
  }
  return found;
}

/**
 * Inserts `{part}` at `caret`, adding `_` before it when the text before `caret`
 * does not end in a separator (`_`, `-`, space or `.`) and `_` after it when the
 * text after `caret` does not start with one.
 */
export function insertPart(
  pattern: string,
  part: NamePartKey,
  caret = pattern.length,
): { value: string; caret: number } {
  const pos = Math.max(0, Math.min(pattern.length, caret));
  const before = pattern.slice(0, pos);
  const after = pattern.slice(pos);
  const token = `{${part}}`;
  const prefix = before.length > 0 && !/[_\- .]$/.test(before) ? '_' : '';
  const suffix = after.length > 0 && !/^[_\- .]/.test(after) ? '_' : '';
  return {
    value: `${before}${prefix}${token}${suffix}${after}`,
    caret: pos + prefix.length + token.length,
  };
}

/** Removes `{part}` and one separator (`_`, `-`, space or `.`) next to it. */
export function removePart(pattern: string, part: NamePartKey): string {
  const token = `{${part}}`;
  let result = pattern;
  let index = result.indexOf(token);
  while (index !== -1) {
    const prev = index > 0 ? result[index - 1] : '';
    const afterStart = index + token.length;
    const next = afterStart < result.length ? result[afterStart] : '';
    if (prev && /^[_\- .]$/.test(prev)) {
      result = result.slice(0, index - 1) + result.slice(afterStart);
    } else if (next && /^[_\- .]$/.test(next)) {
      result = result.slice(0, index) + result.slice(afterStart + 1);
    } else {
      result = result.slice(0, index) + result.slice(afterStart);
    }
    index = result.indexOf(token);
  }
  return result;
}
