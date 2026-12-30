import { existsSync, readdirSync, readFileSync, statSync, writeFileSync } from 'node:fs';
import { extname, join, relative, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import {
  PLACEHOLDER_SPLIT_RE,
  PLURAL_SUFFIX_RE,
  collectPluralBases,
  compareKeys,
  extractPlaceholders,
  formatSortedJson,
  getEnReferenceKey,
  getPluralCategories,
} from './i18n-rules.mjs';
import { generateTranslatePageHtml } from './make-translate-page.mjs';

const MODEL_CATALOG_SECTIONS = [
  'models',
  'video_models',
  'interpolation_models',
  'audio_models',
  'photo_models',
];
const MODEL_CATALOG_FIELDS = /** @type {const} */ (['role', 'summary', 'description']);
const MODEL_CATALOG_RESERVED_PREFIXES = [
  'modelCatalog.variant.',
  'modelCatalog.fix.',
  'modelCatalog.step.',
];

/**
 * @param {string} key
 * @returns {boolean}
 */
function isPerModelCatalogKey(key) {
  return (
    key.startsWith('modelCatalog.') &&
    !MODEL_CATALOG_RESERVED_PREFIXES.some((prefix) => key.startsWith(prefix))
  );
}

/**
 * @param {string} label
 * @param {string} modelId
 * @param {'role' | 'summary' | 'description'} field
 * @returns {string}
 */
function modelCatalogContextDescription(label, modelId, field) {
  if (field === 'role') {
    return `Short role subtitle for model '${label}' (${modelId}) in the Model library and picker.`;
  }
  if (field === 'summary') {
    return `Short row summary for model '${label}' (${modelId}) in the Model library and picker.`;
  }
  return `Full description paragraph for model '${label}' (${modelId}) in the Model library details pane.`;
}

/**
 * Extract the expected `modelCatalog.<id>.<field>` entries from
 * `src-tauri/resources/model-catalog.json` and (when present)
 * `src-tauri/resources/edit-catalog.json`.
 * @param {string} modelCatalogPath
 * @param {string} [editCatalogPath]
 * @returns {Map<string, { value: string, context: string }>}
 */
function readModelCatalogCopy(modelCatalogPath, editCatalogPath) {
  const parsed = JSON.parse(readFileSync(modelCatalogPath, 'utf8'));
  /** @type {Map<string, { value: string, context: string }>} */
  const expected = new Map();
  /** @param {Array<Record<string, unknown>>} entries */
  const collectEntries = (entries) => {
    for (const model of entries) {
      const modelId = typeof model?.model_id === 'string' ? model.model_id.trim() : '';
      if (!modelId) continue;
      const label =
        (typeof model?.name === 'string' && model.name.trim()) ||
        (typeof model?.display_name === 'string' && model.display_name.trim()) ||
        modelId;
      for (const field of MODEL_CATALOG_FIELDS) {
        const raw = typeof model?.[field] === 'string' ? model[field].trim() : '';
        if (!raw) continue;
        expected.set(`modelCatalog.${modelId}.${field}`, {
          value: raw,
          context: modelCatalogContextDescription(label, modelId, field),
        });
      }
    }
  };
  for (const section of MODEL_CATALOG_SECTIONS) {
    const entries = Array.isArray(parsed?.[section]) ? parsed[section] : [];
    collectEntries(entries);
  }
  if (editCatalogPath && existsSync(editCatalogPath)) {
    const editParsed = JSON.parse(readFileSync(editCatalogPath, 'utf8'));
    const editEntries = Array.isArray(editParsed)
      ? editParsed
      : Array.isArray(editParsed?.models)
        ? editParsed.models
        : [];
    collectEntries(editEntries);
  }
  return expected;
}

/**
 * Sync `en.json`, `en.context.json`, and `pseudo.json` modelCatalog.* entries from
 * `src-tauri/resources/model-catalog.json` and `src-tauri/resources/edit-catalog.json`.
 * @param {string} desktopRoot
 * @returns {{ updated: number, removed: number, totalKeys: number }}
 */
export function syncModelCatalogCopy(desktopRoot) {
  const localesDir = resolve(desktopRoot, 'src/locales');
  const modelCatalogPath = resolve(desktopRoot, 'src-tauri/resources/model-catalog.json');
  const editCatalogPath = resolve(desktopRoot, 'src-tauri/resources/edit-catalog.json');
  const enPath = join(localesDir, 'en.json');
  const contextPath = join(localesDir, 'en.context.json');
  const pseudoPath = join(localesDir, 'pseudo.json');

  const expected = readModelCatalogCopy(modelCatalogPath, editCatalogPath);
  /** @type {Record<string, string>} */
  const en = JSON.parse(readFileSync(enPath, 'utf8'));
  /** @type {Record<string, string>} */
  const context = JSON.parse(readFileSync(contextPath, 'utf8'));

  let removed = 0;
  for (const key of Object.keys(en)) {
    if (isPerModelCatalogKey(key) && !expected.has(key)) {
      delete en[key];
      delete context[key];
      removed += 1;
    }
  }

  let updated = 0;
  for (const [key, entry] of expected) {
    if (en[key] !== entry.value || context[key] !== entry.context) {
      updated += 1;
    }
    en[key] = entry.value;
    context[key] = entry.context;
  }

  const pseudo = generatePseudoCatalog(en);
  writeFileSync(enPath, formatSortedJson(en), 'utf8');
  writeFileSync(contextPath, formatSortedJson(context), 'utf8');
  writeFileSync(pseudoPath, formatSortedJson(pseudo), 'utf8');

  return { updated, removed, totalKeys: Object.keys(en).length };
}

/** @type {Record<string, string>} */
const PSEUDO_MAP = {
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

/**
 * @param {string} text
 * @returns {string}
 */
export function pseudoLocalize(text) {
  const parts = text.split(PLACEHOLDER_SPLIT_RE);
  let visibleChars = 0;
  const transformed = parts
    .map((/** @type {string} */ part) => {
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

/**
 * Scan raw JSON text for duplicate keys inside any object without relying on JSON.parse
 * (which silently drops earlier duplicates).
 * @param {string} raw
 * @returns {string[]}
 */
export function findDuplicateJsonKeys(raw) {
  /** @type {string[]} */
  const duplicates = [];
  let i = 0;
  const n = raw.length;

  const skipWs = () => {
    while (i < n && (raw[i] === ' ' || raw[i] === '\t' || raw[i] === '\n' || raw[i] === '\r')) {
      i += 1;
    }
  };

  /** @returns {string} */
  const readString = () => {
    if (raw[i] !== '"') throw new Error(`Expected string at offset ${i}`);
    const start = i;
    i += 1;
    while (i < n) {
      if (raw[i] === '\\') {
        i += 2;
      } else if (raw[i] === '"') {
        i += 1;
        return JSON.parse(raw.slice(start, i));
      } else {
        i += 1;
      }
    }
    throw new Error('Unterminated string');
  };

  const readValue = () => {
    skipWs();
    const ch = raw[i];
    if (ch === '{') {
      i += 1;
      skipWs();
      /** @type {Set<string>} */
      const seen = new Set();
      if (raw[i] === '}') {
        i += 1;
        return;
      }
      while (i < n) {
        skipWs();
        const key = readString();
        if (seen.has(key)) duplicates.push(key);
        seen.add(key);
        skipWs();
        if (raw[i] !== ':') throw new Error(`Expected ':' at offset ${i}`);
        i += 1;
        readValue();
        skipWs();
        if (raw[i] === ',') {
          i += 1;
          continue;
        }
        if (raw[i] === '}') {
          i += 1;
          return;
        }
        throw new Error(`Expected ',' or '}' at offset ${i}`);
      }
    } else if (ch === '[') {
      i += 1;
      skipWs();
      if (raw[i] === ']') {
        i += 1;
        return;
      }
      while (i < n) {
        readValue();
        skipWs();
        if (raw[i] === ',') {
          i += 1;
          continue;
        }
        if (raw[i] === ']') {
          i += 1;
          return;
        }
        throw new Error(`Expected ',' or ']' at offset ${i}`);
      }
    } else if (ch === '"') {
      readString();
    } else {
      while (i < n && !',}] \t\n\r'.includes(raw[i])) i += 1;
    }
  };

  readValue();
  return duplicates;
}

/**
 * @param {string} dir
 * @param {string[]} [out]
 * @returns {string[]}
 */
function collectSourceFiles(dir, out = []) {
  for (const entry of readdirSync(dir)) {
    const full = join(dir, entry);
    const info = statSync(full);
    if (info.isDirectory()) {
      if (entry === 'locales' || entry === '__fingerprints__' || entry === 'testing') continue;
      collectSourceFiles(full, out);
    } else {
      const ext = extname(entry);
      if ((ext === '.ts' || ext === '.svelte') && !entry.endsWith('.test.ts')) {
        out.push(full);
      }
    }
  }
  return out;
}

/**
 * @param {Record<string, string>} en
 * @returns {Record<string, string>}
 */
export function generatePseudoCatalog(en) {
  /** @type {Record<string, string>} */
  const pseudo = {};
  for (const key of Object.keys(en).sort(compareKeys)) {
    pseudo[key] = pseudoLocalize(en[key]);
  }
  return pseudo;
}

/**
 * @param {unknown} error
 * @returns {string}
 */
function errorMessage(error) {
  return error instanceof Error ? error.message : String(error);
}

/**
 * @param {string} desktopRoot
 * @returns {{ errors: string[], locales: string[], keyCount: number }}
 */
export function checkI18nCatalogs(desktopRoot) {
  const localesDir = resolve(desktopRoot, 'src/locales');
  const srcDir = resolve(desktopRoot, 'src');
  /** @type {string[]} */
  const errors = [];

  const enPath = join(localesDir, 'en.json');
  const contextPath = join(localesDir, 'en.context.json');
  const pseudoPath = join(localesDir, 'pseudo.json');

  /**
   * @param {string} filePath
   * @returns {Record<string, string> | null}
   */
  const readCheckedJson = (filePath) => {
    const label = relative(desktopRoot, filePath);
    let raw;
    try {
      raw = readFileSync(filePath, 'utf8');
    } catch (error) {
      errors.push(`${label}: could not read file (${errorMessage(error)})`);
      return null;
    }
    try {
      const dups = findDuplicateJsonKeys(raw);
      for (const dup of dups) {
        errors.push(`${label}: duplicate key "${dup}"`);
      }
    } catch (error) {
      errors.push(`${label}: invalid JSON structure (${errorMessage(error)})`);
      return null;
    }
    /** @type {unknown} */
    let parsed;
    try {
      parsed = JSON.parse(raw);
    } catch (error) {
      errors.push(`${label}: invalid JSON (${errorMessage(error)})`);
      return null;
    }
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
      errors.push(`${label}: catalog must be a flat JSON object`);
      return null;
    }
    const record = /** @type {Record<string, unknown>} */ (parsed);
    for (const [key, value] of Object.entries(record)) {
      if (typeof value !== 'string') {
        errors.push(`${label}: value for "${key}" must be a string`);
      }
    }
    const catalog = /** @type {Record<string, string>} */ (record);
    const expected = formatSortedJson(catalog);
    if (raw !== expected) {
      errors.push(`${label}: JSON keys are not canonically sorted or formatted`);
    }
    return catalog;
  };

  const en = readCheckedJson(enPath);
  const context = readCheckedJson(contextPath);
  const pseudo = readCheckedJson(pseudoPath);

  if (!en) {
    return { errors, locales: [], keyCount: 0 };
  }

  const enKeys = Object.keys(en);
  const enPluralBases = collectPluralBases(en);

  // Check en.context.json matches en.json 1:1 with non-empty descriptions.
  if (context) {
    for (const key of enKeys) {
      if (!(key in context) || !context[key].trim()) {
        errors.push(`src/locales/en.context.json: missing description for "${key}"`);
      }
    }
    for (const key of Object.keys(context)) {
      if (!(key in en)) {
        errors.push(`src/locales/en.context.json: extra key "${key}" not in en.json`);
      }
    }
  }

  // Check pseudo.json matches deterministic generator output.
  if (pseudo) {
    const expectedPseudo = generatePseudoCatalog(en);
    const expectedKeys = Object.keys(expectedPseudo);
    const pseudoKeys = Object.keys(pseudo);
    if (expectedKeys.length !== pseudoKeys.length) {
      errors.push(
        `src/locales/pseudo.json: out of date (${pseudoKeys.length} keys vs ${expectedKeys.length} in en.json); run node scripts/i18n-check.mjs --write-pseudo`,
      );
    } else {
      for (const key of expectedKeys) {
        if (pseudo[key] !== expectedPseudo[key]) {
          errors.push(
            `src/locales/pseudo.json: value mismatch for "${key}"; run node scripts/i18n-check.mjs --write-pseudo`,
          );
          break;
        }
      }
    }
  }

  // Discover all locale files (excluding en.context.json and pseudo.json).
  const localeFiles = readdirSync(localesDir)
    .filter((name) => name.endsWith('.json') && name !== 'en.context.json' && name !== 'pseudo.json')
    .sort();

  /** @type {string[]} */
  const checkedLocales = [];

  for (const filename of localeFiles) {
    const locale = filename.slice(0, -'.json'.length);
    /** @type {Record<string, string> | null} */
    const localeCatalog = filename === 'en.json' ? en : readCheckedJson(join(localesDir, filename));
    if (!localeCatalog) continue;
    checkedLocales.push(locale);

    const requiredCategories = getPluralCategories(locale);
    if (!requiredCategories) {
      errors.push(`src/locales/${filename}: "${locale}" is not a valid BCP 47 locale tag`);
      continue;
    }
    const allowedCategories = new Set(requiredCategories);
    const oneIncludesMultiples = new Intl.PluralRules(locale).select(21) === 'one';
    /** @type {Set<string>} */
    const seenPluralBases = new Set();

    for (const [entryKey, value] of Object.entries(localeCatalog)) {
      const pluralMatch = PLURAL_SUFFIX_RE.exec(entryKey);
      if (pluralMatch) {
        const [, base, cat] = pluralMatch;
        if (enPluralBases.has(base)) {
          seenPluralBases.add(base);
          if (!allowedCategories.has(cat)) {
            errors.push(
              `src/locales/${filename}: plural category "${cat}" in "${entryKey}" is not used by locale "${locale}" (expected: ${requiredCategories.join(', ')})`,
            );
          }
        } else if (!(entryKey in en)) {
          errors.push(`src/locales/${filename}: key "${entryKey}" does not exist in en.json`);
          continue;
        }
      } else if (!(entryKey in en)) {
        errors.push(`src/locales/${filename}: key "${entryKey}" does not exist in en.json`);
        continue;
      }

      // Placeholder parity against en.json (or base_other for extra plural categories, and for
      // _one in languages like Russian where CLDR `one` also covers 21, 31, 41, ...).
      const enReferenceKey = getEnReferenceKey(en, enPluralBases, entryKey);
      if (enReferenceKey && value !== '') {
        const expectedPh = extractPlaceholders(en[enReferenceKey]);
        const actualPh = extractPlaceholders(value);
        let matches = expectedPh.join(',') === actualPh.join(',');
        if (
          !matches &&
          oneIncludesMultiples &&
          pluralMatch &&
          pluralMatch[2] === 'one' &&
          enPluralBases.has(pluralMatch[1]) &&
          `${pluralMatch[1]}_other` in en
        ) {
          const otherPh = extractPlaceholders(en[`${pluralMatch[1]}_other`]);
          matches = otherPh.join(',') === actualPh.join(',');
        }
        if (!matches) {
          errors.push(
            `src/locales/${filename}: placeholder mismatch on "${entryKey}" (expected [${expectedPh.join(', ')}], got [${actualPh.join(', ')}])`,
          );
        }
      }
    }

    // Plural completeness for every plural family touched in this locale.
    for (const base of seenPluralBases) {
      for (const category of requiredCategories) {
        const needed = `${base}_${category}`;
        if (!(needed in localeCatalog) || !localeCatalog[needed]) {
          errors.push(
            `src/locales/${filename}: incomplete plural group "${base}" is missing "${needed}" for locale "${locale}"`,
          );
        }
      }
    }
  }

  // Check modelCatalog.<id>.* entries stay in exact sync with src-tauri/resources/model-catalog.json
  // and src-tauri/resources/edit-catalog.json.
  const modelCatalogPath = resolve(desktopRoot, 'src-tauri/resources/model-catalog.json');
  const editCatalogPath = resolve(desktopRoot, 'src-tauri/resources/edit-catalog.json');
  /** @type {Map<string, { value: string, context: string }> | null} */
  let expectedModelCopy = null;
  if (existsSync(modelCatalogPath)) {
    try {
      expectedModelCopy = readModelCatalogCopy(modelCatalogPath, editCatalogPath);
    } catch (error) {
      errors.push(`src-tauri/resources/model-catalog.json: could not parse (${errorMessage(error)})`);
    }
  } else if (enKeys.some(isPerModelCatalogKey)) {
    errors.push(
      'src-tauri/resources/model-catalog.json: missing model catalog required to validate modelCatalog.* keys',
    );
  }

  if (expectedModelCopy) {
    for (const [key, entry] of expectedModelCopy) {
      if (!(key in en)) {
        errors.push(
          `src/locales/en.json: missing model catalog key "${key}" (run node scripts/i18n-check.mjs --write)`,
        );
      } else if (en[key] !== entry.value) {
        errors.push(
          `src/locales/en.json: model catalog value for "${key}" differs from src-tauri/resources/model-catalog.json (run node scripts/i18n-check.mjs --write)`,
        );
      }
    }
    for (const key of enKeys) {
      if (isPerModelCatalogKey(key) && !expectedModelCopy.has(key)) {
        errors.push(
          `src/locales/en.json: stale model catalog key "${key}" not found in src-tauri/resources/model-catalog.json (run node scripts/i18n-check.mjs --write)`,
        );
      }
    }
  }

  // Check every key in en.json is referenced in desktop/src/.
  const sourceFiles = collectSourceFiles(srcDir);
  const allSource = sourceFiles.map((file) => readFileSync(file, 'utf8')).join('\n');
  const hasDynamicModelCopy = allSource.includes('modelCatalog.');
  for (const key of enKeys) {
    if (expectedModelCopy && expectedModelCopy.has(key) && hasDynamicModelCopy) {
      continue;
    }
    const pluralMatch = PLURAL_SUFFIX_RE.exec(key);
    const lookupKey = pluralMatch && enPluralBases.has(pluralMatch[1]) ? pluralMatch[1] : key;
    const single = `'${lookupKey}'`;
    const dbl = `"${lookupKey}"`;
    const exactSingle = `'${key}'`;
    const exactDbl = `"${key}"`;
    if (
      !allSource.includes(single) &&
      !allSource.includes(dbl) &&
      !allSource.includes(exactSingle) &&
      !allSource.includes(exactDbl)
    ) {
      errors.push(`src/locales/en.json: unused key "${key}" (no reference found in desktop/src/)`);
    }
  }

  // Check committed standalone translation page stays in sync with locale catalogs.
  const translatePagePath = resolve(desktopRoot, '../translate/LocalSR-translate.html');
  const hasPackageManifest = existsSync(resolve(desktopRoot, 'package.json'));
  if (existsSync(translatePagePath)) {
    const actualHtml = readFileSync(translatePagePath, 'utf8');
    const expectedHtml = generateTranslatePageHtml(desktopRoot);
    if (actualHtml !== expectedHtml) {
      errors.push(
        '../translate/LocalSR-translate.html: out of date with locale catalogs; run npm run i18n:translate-page',
      );
    }
  } else if (hasPackageManifest) {
    errors.push(
      '../translate/LocalSR-translate.html: missing generated translation page; run npm run i18n:translate-page',
    );
  }

  return { errors, locales: checkedLocales, keyCount: enKeys.length };
}

function main() {
  const scriptDir = fileURLToPath(new URL('.', import.meta.url));
  const desktopRoot = resolve(scriptDir, '..');
  const args = new Set(process.argv.slice(2));

  if (args.has('--write')) {
    const summary = syncModelCatalogCopy(desktopRoot);
    console.log(
      `Synced model catalog copy into en.json, en.context.json, and pseudo.json (${summary.updated} updated, ${summary.removed} removed, ${summary.totalKeys} total keys)`,
    );
    if (!args.has('--check')) return;
  } else if (args.has('--write-pseudo')) {
    const localesDir = resolve(desktopRoot, 'src/locales');
    const en = JSON.parse(readFileSync(join(localesDir, 'en.json'), 'utf8'));
    const pseudo = generatePseudoCatalog(en);
    writeFileSync(join(localesDir, 'pseudo.json'), formatSortedJson(pseudo), 'utf8');
    console.log(`Wrote src/locales/pseudo.json (${Object.keys(pseudo).length} keys)`);
    if (!args.has('--check')) return;
  }

  const result = checkI18nCatalogs(desktopRoot);
  if (result.errors.length > 0) {
    for (const error of result.errors) {
      console.error(`i18n:check FAIL: ${error}`);
    }
    process.exit(1);
  }
  console.log(
    `i18n:check OK: ${result.keyCount} keys across ${result.locales.join(', ')} (+ en.context.json, pseudo.json)`,
  );
}

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  main();
}
