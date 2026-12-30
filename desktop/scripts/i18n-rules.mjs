export const PLURAL_SUFFIX_RE = /^(.*)_(zero|one|two|few|many|other)$/;
export const PLACEHOLDER_RE = /\{\{(\w+)\}\}/g;
export const PLACEHOLDER_SPLIT_RE = /(\{\{\w+\}\})/g;

export const START_HERE_AREAS = /** @type {const} */ ([
  'app',
  'settings',
  'common',
  'statusBar',
  'launch',
  'setup',
  'shell',
  'errors',
  'queue',
  'download',
  'update',
]);

/**
 * @param {string} a
 * @param {string} b
 * @returns {number}
 */
export function compareKeys(a, b) {
  return a < b ? -1 : a > b ? 1 : 0;
}

/**
 * @param {string} value
 * @returns {string[]}
 */
export function extractPlaceholders(value) {
  /** @type {Set<string>} */
  const names = new Set();
  for (const match of value.matchAll(PLACEHOLDER_RE)) {
    names.add(match[1]);
  }
  return [...names].sort(compareKeys);
}

/**
 * @param {Record<string, string>} obj
 * @returns {string}
 */
export function formatSortedJson(obj) {
  /** @type {Record<string, string>} */
  const sorted = {};
  for (const key of Object.keys(obj).sort(compareKeys)) {
    sorted[key] = obj[key];
  }
  return `${JSON.stringify(sorted, null, 2)}\n`;
}

/**
 * @param {string} locale
 * @returns {string | null}
 */
export function canonicalizeLocaleTag(locale) {
  if (typeof locale !== 'string') return null;
  const trimmed = locale.trim();
  if (!trimmed) return null;
  try {
    const canonical = Intl.getCanonicalLocales(trimmed);
    if (!canonical.length) return null;
    new Intl.PluralRules(canonical[0]);
    return canonical[0];
  } catch (err) {
    if (err instanceof RangeError) return null;
    throw err;
  }
}

/**
 * @param {string} locale
 * @returns {string[] | null}
 */
export function getPluralCategories(locale) {
  const canonical = canonicalizeLocaleTag(locale);
  if (!canonical) return null;
  try {
    return [...new Intl.PluralRules(canonical).resolvedOptions().pluralCategories];
  } catch (err) {
    if (err instanceof RangeError) return null;
    throw err;
  }
}

/**
 * @param {Record<string, string>} en
 * @returns {Set<string>}
 */
export function collectPluralBases(en) {
  /** @type {Set<string>} */
  const bases = new Set();
  for (const key of Object.keys(en)) {
    const match = PLURAL_SUFFIX_RE.exec(key);
    if (match && match[2] === 'other') bases.add(match[1]);
  }
  return bases;
}

/**
 * @param {Record<string, string>} en
 * @param {Set<string>} enPluralBases
 * @param {Set<string>} allowedCategories
 * @param {string} key
 * @returns {boolean}
 */
export function isValidKeyForLocale(en, enPluralBases, allowedCategories, key) {
  const pluralMatch = PLURAL_SUFFIX_RE.exec(key);
  if (pluralMatch && enPluralBases.has(pluralMatch[1])) {
    return allowedCategories.has(pluralMatch[2]);
  }
  return Object.prototype.hasOwnProperty.call(en, key);
}

/**
 * @param {Record<string, string>} en
 * @param {Set<string>} enPluralBases
 * @param {string} key
 * @returns {string | null}
 */
export function getEnReferenceKey(en, enPluralBases, key) {
  if (Object.prototype.hasOwnProperty.call(en, key)) return key;
  const pluralMatch = PLURAL_SUFFIX_RE.exec(key);
  if (pluralMatch && enPluralBases.has(pluralMatch[1])) {
    const otherKey = `${pluralMatch[1]}_other`;
    if (Object.prototype.hasOwnProperty.call(en, otherKey)) return otherKey;
  }
  return null;
}

/**
 * @param {string} text
 * @returns {number}
 */
export function countNewlines(text) {
  const normalized = text.replace(/\r\n/g, '\n');
  let count = 0;
  for (let i = 0; i < normalized.length; i += 1) {
    if (normalized[i] === '\n') count += 1;
  }
  return count;
}

/**
 * @param {string} text
 * @returns {number}
 */
export function countWords(text) {
  const trimmed = text.trim();
  if (!trimmed) return 0;
  return trimmed.split(/\s+/).length;
}

/**
 * @param {Record<string, string>} en
 * @param {Set<string>} enPluralBases
 * @param {string} locale
 * @param {string} key
 * @param {string} value
 * @param {Record<string, string>} catalog
 * @returns {{ errors: string[], warnings: string[] }}
 */
export function checkTranslationEntry(en, enPluralBases, locale, key, value, catalog) {
  /** @type {string[]} */
  const errors = [];
  /** @type {string[]} */
  const warnings = [];
  const normalized = typeof value === 'string' ? value.replace(/\r\n/g, '\n') : '';
  const hasContent = normalized.trim().length > 0;
  const enRefKey = getEnReferenceKey(en, enPluralBases, key);

  if (hasContent && enRefKey) {
    const enVal = en[enRefKey];
    let expectedPh = extractPlaceholders(enVal);
    const actualPh = extractPlaceholders(normalized);
    const pluralMatch = PLURAL_SUFFIX_RE.exec(key);
    let oneIncludesMultiples = false;
    try {
      oneIncludesMultiples = Boolean(locale) && new Intl.PluralRules(locale).select(21) === 'one';
    } catch {
      oneIncludesMultiples = false;
    }
    if (
      expectedPh.join(',') !== actualPh.join(',') &&
      oneIncludesMultiples &&
      pluralMatch &&
      pluralMatch[2] === 'one' &&
      enPluralBases.has(pluralMatch[1]) &&
      `${pluralMatch[1]}_other` in en
    ) {
      const otherPh = extractPlaceholders(en[`${pluralMatch[1]}_other`]);
      if (otherPh.join(',') === actualPh.join(',')) {
        expectedPh = otherPh;
      }
    }
    const expectedSet = new Set(expectedPh);
    const actualSet = new Set(actualPh);

    for (const ph of expectedPh) {
      if (!actualSet.has(ph)) {
        errors.push(`Missing placeholder: {{${ph}}}`);
      }
    }
    for (const ph of actualPh) {
      if (!expectedSet.has(ph)) {
        errors.push(`Unknown placeholder: {{${ph}}}`);
      }
    }

    const enLead = /^\s/.test(enVal);
    const valLead = /^\s/.test(normalized);
    if (enLead !== valLead) {
      warnings.push(
        enLead
          ? 'Leading whitespace differs from English (English starts with whitespace).'
          : 'Leading whitespace differs from English (unexpected leading space).',
      );
    }

    const enTrail = /\s$/.test(enVal);
    const valTrail = /\s$/.test(normalized);
    if (enTrail !== valTrail) {
      warnings.push(
        enTrail
          ? 'Trailing whitespace differs from English (English ends with whitespace).'
          : 'Trailing whitespace differs from English (unexpected trailing space).',
      );
    }

    const enLines = countNewlines(enVal);
    const valLines = countNewlines(normalized);
    if (enLines !== valLines) {
      warnings.push(
        `Line break count differs from English (expected ${enLines}, got ${valLines}).`,
      );
    }
  } else if (normalized.length > 0 && !hasContent) {
    warnings.push('Translation contains only whitespace and will not be exported.');
  }

  const pluralMatch = PLURAL_SUFFIX_RE.exec(key);
  if (pluralMatch && enPluralBases.has(pluralMatch[1])) {
    const [, base, cat] = pluralMatch;
    const categories = getPluralCategories(locale);
    if (categories && categories.includes(cat)) {
      let anyFormTranslated = false;
      for (const reqCat of categories) {
        const siblingVal = catalog[`${base}_${reqCat}`];
        if (typeof siblingVal === 'string' && siblingVal.trim().length > 0) {
          anyFormTranslated = true;
          break;
        }
      }
      if (anyFormTranslated && !hasContent) {
        errors.push(
          `Plural form "${cat}" is required for ${locale} when other forms of "${base}" are translated.`,
        );
      }
    }
  }

  return { errors, warnings };
}

/**
 * @param {Record<string, string>} en
 * @param {string} locale
 * @param {Record<string, string>} translations
 * @returns {Record<string, string>}
 */
export function buildExportCatalog(en, locale, translations) {
  const categories = getPluralCategories(locale);
  const allowedCategories = new Set(categories ?? []);
  const enPluralBases = collectPluralBases(en);
  /** @type {Record<string, string>} */
  const out = {};
  const keys = Object.keys(translations).sort(compareKeys);
  for (const key of keys) {
    if (!isValidKeyForLocale(en, enPluralBases, allowedCategories, key)) continue;
    const rawVal = translations[key];
    if (typeof rawVal !== 'string') continue;
    const normalized = rawVal.replace(/\r\n/g, '\n');
    if (normalized.trim().length === 0) continue;
    out[key] = normalized;
  }
  return out;
}

/**
 * @param {Record<string, string>} en
 * @param {string} locale
 * @param {Record<string, string>} translations
 * @returns {string}
 */
export function formatExportCatalog(en, locale, translations) {
  return formatSortedJson(buildExportCatalog(en, locale, translations));
}

/**
 * @param {string} rawText
 * @param {Record<string, string>} en
 * @param {string} locale
 * @returns {{ ok: boolean, error?: string, accepted: Record<string, string>, unknownKeys: string[], invalidValues: string[] }}
 */
export function parseImportedCatalog(rawText, en, locale) {
  /** @type {unknown} */
  let parsed;
  try {
    parsed = JSON.parse(rawText);
  } catch (err) {
    return {
      ok: false,
      error: err instanceof Error ? err.message : 'Invalid JSON file.',
      accepted: {},
      unknownKeys: [],
      invalidValues: [],
    };
  }
  if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
    return {
      ok: false,
      error: 'Expected a flat JSON object of key/value pairs.',
      accepted: {},
      unknownKeys: [],
      invalidValues: [],
    };
  }
  const categories = getPluralCategories(locale);
  const allowedCategories = new Set(categories ?? []);
  const enPluralBases = collectPluralBases(en);
  /** @type {Record<string, string>} */
  const accepted = {};
  /** @type {string[]} */
  const unknownKeys = [];
  /** @type {string[]} */
  const invalidValues = [];

  for (const [key, value] of Object.entries(/** @type {Record<string, unknown>} */ (parsed))) {
    if (!isValidKeyForLocale(en, enPluralBases, allowedCategories, key)) {
      unknownKeys.push(key);
      continue;
    }
    if (typeof value !== 'string') {
      invalidValues.push(key);
      continue;
    }
    accepted[key] = value.replace(/\r\n/g, '\n');
  }

  unknownKeys.sort(compareKeys);
  invalidValues.sort(compareKeys);
  return { ok: true, accepted, unknownKeys, invalidValues };
}

/**
 * @param {Record<string, string>} translations
 * @param {Record<string, string>} previousEnSnapshot
 * @param {Record<string, string>} currentEn
 * @returns {string[]}
 */
export function detectChangedEnglishKeys(translations, previousEnSnapshot, currentEn) {
  const enPluralBases = collectPluralBases(currentEn);
  /** @type {string[]} */
  const changed = [];
  for (const key of Object.keys(translations).sort(compareKeys)) {
    const val = translations[key];
    if (typeof val !== 'string' || val.trim().length === 0) continue;
    const refKey = getEnReferenceKey(currentEn, enPluralBases, key);
    if (!refKey) continue;
    if (
      Object.prototype.hasOwnProperty.call(previousEnSnapshot, refKey) &&
      previousEnSnapshot[refKey] !== currentEn[refKey]
    ) {
      changed.push(key);
    }
  }
  return changed;
}
