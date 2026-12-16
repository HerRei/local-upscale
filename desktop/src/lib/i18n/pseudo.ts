const PSEUDO_MAP: Record<string, string> = {
  a: 'å',
  b: 'ƀ',
  c: 'ç',
  d: 'ð',
  e: 'ë',
  f: 'ƒ',
  g: 'ĝ',
  h: 'ĥ',
  i: 'ï',
  j: 'ĵ',
  k: 'ķ',
  l: 'ĺ',
  m: 'ɱ',
  n: 'ñ',
  o: 'ö',
  p: 'þ',
  q: 'ɋ',
  r: 'ŕ',
  s: 'š',
  t: 'ţ',
  u: 'ü',
  v: 'ṽ',
  w: 'ŵ',
  x: 'ẋ',
  y: 'ÿ',
  z: 'ž',
  A: 'Å',
  B: 'Ɓ',
  C: 'Ç',
  D: 'Ð',
  E: 'Ë',
  F: 'Ƒ',
  G: 'Ĝ',
  H: 'Ĥ',
  I: 'Ï',
  J: 'Ĵ',
  K: 'Ķ',
  L: 'Ĺ',
  M: 'Ɱ',
  N: 'Ñ',
  O: 'Ö',
  P: 'Þ',
  Q: 'Ɋ',
  R: 'Ŕ',
  S: 'Š',
  T: 'Ţ',
  U: 'Ü',
  V: 'Ṽ',
  W: 'Ŵ',
  X: 'Ẋ',
  Y: 'Ÿ',
  Z: 'Ž',
};

const PAD_CHARS = '~åëïöü';
const PLACEHOLDER_SPLIT = /(\{\{\w+\}\})/g;
const PSEUDO_STORAGE_KEY = 'localsr.i18n.pseudo';

/**
 * Turn an English string into a bracketed, accented pseudo-localized string roughly 35% longer,
 * keeping `{{placeholders}}` untouched so UI truncation and missing extractions stand out.
 */
export function pseudoLocalize(text: string): string {
  const parts = text.split(PLACEHOLDER_SPLIT);
  let visibleChars = 0;
  const transformed = parts
    .map((part) => {
      if (part.startsWith('{{') && part.endsWith('}}')) return part;
      let out = '';
      for (const ch of part) {
        visibleChars += 1;
        out += PSEUDO_MAP[ch] ?? ch;
      }
      return out;
    })
    .join('');

  const padCount = Math.max(2, Math.round(visibleChars * 0.35));
  let pad = '';
  if (padCount >= 2 && transformed.length > 0) {
    pad = ' ';
    for (let i = 0; i < padCount - 1; i += 1) {
      pad += PAD_CHARS[i % PAD_CHARS.length];
    }
  } else {
    for (let i = 0; i < padCount; i += 1) {
      pad += PAD_CHARS[i % PAD_CHARS.length];
    }
  }
  return `[${transformed}${pad}]`;
}

/** Dev-only opt-in gate; evaluates to false in production builds unless VITE_I18N_PSEUDO=1. */
export function isPseudoLocaleEnabled(): boolean {
  const env = (import.meta as { env?: Record<string, unknown> }).env;
  if (env?.VITE_I18N_PSEUDO === '1') return true;
  if (!(env?.DEV || env?.MODE === 'test')) return false;
  if (typeof localStorage === 'undefined') return false;
  try {
    return localStorage.getItem(PSEUDO_STORAGE_KEY) === '1';
  } catch (error) {
    if (error instanceof DOMException && error.name === 'SecurityError') return false;
    throw error;
  }
}
