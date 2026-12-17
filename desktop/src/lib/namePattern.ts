import { translate, type Translator } from './i18n';

export type NamePartKey = 'name' | 'task' | 'scale' | 'model' | 'date' | 'seed';

export interface NamePartDefinition {
  key: NamePartKey;
  token: string;
  label: string;
  tip: string;
}

export const DEFAULT_NAME_PATTERN = '{name}_{task}_{scale}';

export function nameParts(tr: Translator = translate): NamePartDefinition[] {
  return [
    {
      key: 'name',
      token: '{name}',
      label: tr('output.name.label'),
      tip: tr('output.name.partTip.name'),
    },
    {
      key: 'task',
      token: '{task}',
      label: tr('enhance.panel.task.label'),
      tip: tr('output.name.partTip.task'),
    },
    {
      key: 'scale',
      token: '{scale}',
      label: tr('modelLibrary.fact.scale'),
      tip: tr('output.name.partTip.scale'),
    },
    {
      key: 'model',
      token: '{model}',
      label: tr('benchmark.task.defaultModel'),
      tip: tr('output.name.partTip.model'),
    },
    {
      key: 'date',
      token: '{date}',
      label: tr('output.name.part.date'),
      tip: tr('output.name.partTip.date'),
    },
    {
      key: 'seed',
      token: '{seed}',
      label: tr('output.name.part.seed'),
      tip: tr('output.name.partTip.seed'),
    },
  ];
}

export const NAME_PARTS: readonly NamePartDefinition[] = nameParts();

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
