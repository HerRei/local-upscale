import { createHash } from 'node:crypto';
import { existsSync, mkdirSync, readdirSync, readFileSync, writeFileSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { START_HERE_AREAS, compareKeys } from './i18n-rules.mjs';

/** @type {Record<string, string>} */
const LOCALE_LABELS = {
  'zh-CN': 'Simplified Chinese (简体中文, zh-CN)',
  de: 'German (Deutsch, de)',
  ja: 'Japanese (日本語, ja)',
  ru: 'Russian (Русский, ru)',
};

/**
 * Serialize JSON so it can never break out of a `<script type="application/json">` tag.
 * @param {unknown} value
 * @returns {string}
 */
function safeEmbedJson(value) {
  return JSON.stringify(value)
    .replace(/</g, '\\u003c')
    .replace(/\u2028/g, '\\u2028')
    .replace(/\u2029/g, '\\u2029');
}

/**
 * @param {Record<string, string>} obj
 * @returns {Record<string, string>}
 */
function sortRecord(obj) {
  /** @type {Record<string, string>} */
  const out = {};
  for (const key of Object.keys(obj).sort(compareKeys)) {
    out[key] = obj[key];
  }
  return out;
}

/**
 * Load the shared rule source without `export` keywords so the browser page runs
 * the exact same checking and export functions as `i18n-check.mjs`.
 * @param {string} desktopRoot
 * @returns {string}
 */
function readEmbeddedRulesSource(desktopRoot) {
  const localRulesPath = resolve(desktopRoot, 'scripts/i18n-rules.mjs');
  const rulesPath = existsSync(localRulesPath)
    ? localRulesPath
    : import.meta.url.startsWith('file:')
      ? fileURLToPath(new URL('./i18n-rules.mjs', import.meta.url))
      : resolve(process.cwd(), 'scripts/i18n-rules.mjs');
  const raw = readFileSync(rulesPath, 'utf8').replace(/\r\n/g, '\n');
  const stripped = raw.replace(/^export /gm, '');
  if (/<\/script/i.test(stripped)) {
    throw new Error('i18n-rules.mjs must not contain a closing script tag');
  }
  return stripped;
}

/**
 * @param {string} desktopRoot
 * @returns {{
 *   version: string,
 *   enSha256: string,
 *   startHereAreas: string[],
 *   locales: Array<{ id: string, label: string }>,
 *   en: Record<string, string>,
 *   context: Record<string, string>,
 *   catalogs: Record<string, Record<string, string>>,
 * }}
 */
function collectEmbeddedData(desktopRoot) {
  const localesDir = resolve(desktopRoot, 'src/locales');
  const pkgPath = resolve(desktopRoot, 'package.json');
  let version = '0.0.0';
  if (existsSync(pkgPath)) {
    const pkg = JSON.parse(readFileSync(pkgPath, 'utf8'));
    if (typeof pkg?.version === 'string' && pkg.version.trim()) {
      version = pkg.version.trim();
    }
  }

  const enRaw = readFileSync(join(localesDir, 'en.json'), 'utf8');
  const enSha256 = createHash('sha256').update(enRaw, 'utf8').digest('hex');
  /** @type {Record<string, string>} */
  const en = sortRecord(JSON.parse(enRaw));
  /** @type {Record<string, string>} */
  const context = sortRecord(JSON.parse(readFileSync(join(localesDir, 'en.context.json'), 'utf8')));

  const targetFiles = readdirSync(localesDir)
    .filter(
      (name) =>
        name.endsWith('.json') &&
        name !== 'en.json' &&
        name !== 'en.context.json' &&
        name !== 'pseudo.json',
    )
    .sort(compareKeys);

  // Order zh-CN first (default), then de, then ja, then any other shipped catalog A-Z.
  /** @type {string[]} */
  const localeOrder = [];
  for (const preferred of ['zh-CN', 'de', 'ja']) {
    if (targetFiles.includes(`${preferred}.json`)) {
      localeOrder.push(preferred);
    }
  }
  for (const file of targetFiles) {
    const id = file.slice(0, -'.json'.length);
    if (!localeOrder.includes(id)) {
      localeOrder.push(id);
    }
  }

  /** @type {Record<string, Record<string, string>>} */
  const catalogs = {};
  /** @type {Array<{ id: string, label: string }>} */
  const locales = [];
  for (const id of localeOrder) {
    const parsed = JSON.parse(readFileSync(join(localesDir, `${id}.json`), 'utf8'));
    catalogs[id] = sortRecord(parsed);
    locales.push({ id, label: LOCALE_LABELS[id] ?? id });
  }

  return {
    version,
    enSha256,
    startHereAreas: [...START_HERE_AREAS],
    locales,
    en,
    context,
    catalogs,
  };
}

/**
 * Render the standalone, zero-network HTML translation page deterministically.
 * @param {string} desktopRoot
 * @returns {string}
 */
export function generateTranslatePageHtml(desktopRoot) {
  const data = collectEmbeddedData(desktopRoot);
  const embeddedJson = safeEmbedJson(data);
  const embeddedRules = readEmbeddedRulesSource(desktopRoot);
  const shortSha = data.enSha256.slice(0, 12);

  return `<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta name="color-scheme" content="light dark">
  <meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:">
  <title>LocalSR Translation Editor</title>
  <style>
    :root {
      color-scheme: light dark;

      /* Palette derived from LocalSR desktop/src/styles.css light & dark tokens */
      --base-light: #f5f5f5;
      --panel-light: #ffffff;
      --chrome-light: #eeeeee;
      --hover-light: #e8e8e8;
      --border-light: #d0d0d0;
      --border-strong-light: #767676;
      --text-light: #202020;
      --secondary-light: #525252;
      --accent-light: #1d5bbf;
      --accent-hi-light: #184ea6;
      --accent-text-light: #184ea6;
      --chip-bg-light: #e7effc;
      --chip-border-light: #b8cef5;
      --danger-light: #a12830;
      --danger-bg-light: rgba(229, 72, 77, 0.09);
      --warning-light: #765000;
      --warning-bg-light: rgba(222, 153, 53, 0.12);
      --success-light: #146940;
      --success-bg-light: rgba(109, 176, 127, 0.1);
      --scroll-track-light: #eeeeee;
      --scroll-thumb-light: #6b6b6b;

      --base-dark: #161616;
      --panel-dark: #1d1d1d;
      --chrome-dark: #222222;
      --hover-dark: #2a2a2a;
      --border-dark: #383838;
      --border-strong-dark: #787878;
      --text-dark: #ececec;
      --secondary-dark: #a8a8a8;
      --accent-dark: #2968de;
      --accent-hi-dark: #3677f0;
      --accent-text-dark: #8ab8ff;
      --chip-bg-dark: #1d2b45;
      --chip-border-dark: #375485;
      --danger-dark: #ffacae;
      --danger-bg-dark: #2d1618;
      --warning-dark: #efbd66;
      --warning-bg-dark: #2b2313;
      --success-dark: #6db07f;
      --success-bg-dark: #15261b;
      --scroll-track-dark: #1d1d1d;
      --scroll-thumb-dark: #8a8a8a;

      --base: var(--base-light);
      --panel: var(--panel-light);
      --chrome: var(--chrome-light);
      --hover: var(--hover-light);
      --border: var(--border-light);
      --border-strong: var(--border-strong-light);
      --text: var(--text-light);
      --secondary: var(--secondary-light);
      --accent: var(--accent-light);
      --accent-hi: var(--accent-hi-light);
      --accent-text: var(--accent-text-light);
      --chip-bg: var(--chip-bg-light);
      --chip-border: var(--chip-border-light);
      --danger: var(--danger-light);
      --danger-bg: var(--danger-bg-light);
      --warning: var(--warning-light);
      --warning-bg: var(--warning-bg-light);
      --success: var(--success-light);
      --success-bg: var(--success-bg-light);
      --scroll-track: var(--scroll-track-light);
      --scroll-thumb: var(--scroll-thumb-light);

      --on-accent: #ffffff;
      --radius: 2px;
      --radius-surface: 4px;
      --font-ui: system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Microsoft YaHei", "Noto Sans CJK SC", sans-serif;
      --font-mono: ui-monospace, SFMono-Regular, Menlo, Consolas, "Liberation Mono", monospace;

      accent-color: var(--accent);
      scrollbar-color: var(--scroll-thumb) var(--scroll-track);
    }

    @media (prefers-color-scheme: dark) {
      :root {
        --base: var(--base-dark);
        --panel: var(--panel-dark);
        --chrome: var(--chrome-dark);
        --hover: var(--hover-dark);
        --border: var(--border-dark);
        --border-strong: var(--border-strong-dark);
        --text: var(--text-dark);
        --secondary: var(--secondary-dark);
        --accent: var(--accent-dark);
        --accent-hi: var(--accent-hi-dark);
        --accent-text: var(--accent-text-dark);
        --chip-bg: var(--chip-bg-dark);
        --chip-border: var(--chip-border-dark);
        --danger: var(--danger-dark);
        --danger-bg: var(--danger-bg-dark);
        --warning: var(--warning-dark);
        --warning-bg: var(--warning-bg-dark);
        --success: var(--success-dark);
        --success-bg: var(--success-bg-dark);
        --scroll-track: var(--scroll-track-dark);
        --scroll-thumb: var(--scroll-thumb-dark);
      }
    }

    @supports (color: light-dark(white, black)) {
      :root {
        --base: light-dark(var(--base-light), var(--base-dark));
        --panel: light-dark(var(--panel-light), var(--panel-dark));
        --chrome: light-dark(var(--chrome-light), var(--chrome-dark));
        --hover: light-dark(var(--hover-light), var(--hover-dark));
        --border: light-dark(var(--border-light), var(--border-dark));
        --border-strong: light-dark(var(--border-strong-light), var(--border-strong-dark));
        --text: light-dark(var(--text-light), var(--text-dark));
        --secondary: light-dark(var(--secondary-light), var(--secondary-dark));
        --accent: light-dark(var(--accent-light), var(--accent-dark));
        --accent-hi: light-dark(var(--accent-hi-light), var(--accent-hi-dark));
        --accent-text: light-dark(var(--accent-text-light), var(--accent-text-dark));
        --chip-bg: light-dark(var(--chip-bg-light), var(--chip-bg-dark));
        --chip-border: light-dark(var(--chip-border-light), var(--chip-border-dark));
        --danger: light-dark(var(--danger-light), var(--danger-dark));
        --danger-bg: light-dark(var(--danger-bg-light), var(--danger-bg-dark));
        --warning: light-dark(var(--warning-light), var(--warning-dark));
        --warning-bg: light-dark(var(--warning-bg-light), var(--warning-bg-dark));
        --success: light-dark(var(--success-light), var(--success-dark));
        --success-bg: light-dark(var(--success-bg-light), var(--success-bg-dark));
        --scroll-track: light-dark(var(--scroll-track-light), var(--scroll-track-dark));
        --scroll-thumb: light-dark(var(--scroll-thumb-light), var(--scroll-thumb-dark));
      }
    }

    *, *::before, *::after {
      box-sizing: border-box;
    }

    [hidden] {
      display: none !important;
    }

    html, body {
      margin: 0;
      padding: 0;
      background: var(--base);
      color: var(--text);
      font-family: var(--font-ui);
      font-size: 15px;
      line-height: 1.45;
    }

    .visually-hidden:where(:not(:focus-within, :active)) {
      position: absolute !important;
      clip-path: inset(50%) !important;
      overflow: hidden !important;
      width: 1px !important;
      height: 1px !important;
      margin: -1px !important;
      padding: 0 !important;
      border: 0 !important;
      white-space: nowrap !important;
    }

    .skip-link:focus-visible {
      position: fixed;
      inset-block-start: 8px;
      inset-inline-start: 8px;
      z-index: 100;
      background: var(--accent);
      color: var(--on-accent);
      padding: 8px 12px;
      border-radius: var(--radius);
      text-decoration: none;
      font-weight: 600;
    }

    :focus-visible {
      outline: 2px solid var(--accent);
      outline-offset: 2px;
    }

    a {
      color: var(--accent-text);
    }

    button, input, select, textarea {
      font: inherit;
      color: inherit;
    }

    button {
      background: var(--panel);
      border: 1px solid var(--border-strong);
      border-radius: var(--radius);
      padding: 6px 12px;
      min-block-size: 34px;
      cursor: pointer;
      line-height: 1.25;
    }

    button:hover {
      background: var(--hover);
    }

    button.btn-primary {
      background: var(--accent);
      border-color: var(--accent);
      color: var(--on-accent);
      font-weight: 600;
    }

    button.btn-primary:hover {
      background: var(--accent-hi);
      border-color: var(--accent-hi);
    }

    button:disabled {
      opacity: 0.55;
      cursor: not-allowed;
    }

    input[type="text"],
    input[type="search"],
    select,
    textarea {
      background: var(--panel);
      border: 1px solid var(--border-strong);
      border-radius: var(--radius);
      padding: 6px 9px;
      min-block-size: 34px;
    }

    textarea {
      width: 100%;
      resize: vertical;
      line-height: 1.45;
      min-block-size: 56px;
      font-size: max(1rem, 1em);
    }

    textarea[aria-invalid="true"] {
      border-color: var(--danger);
      background: var(--danger-bg);
    }

    kbd {
      font-family: var(--font-mono);
      font-size: 0.8em;
      padding: 1px 5px;
      border: 1px solid var(--border);
      border-radius: var(--radius);
      background: var(--chrome);
    }

    /* Sticky top bar */
    .topbar {
      position: sticky;
      inset-block-start: 0;
      z-index: 20;
      background: var(--panel);
      border-block-end: 1px solid var(--border);
      padding: 10px 16px;
    }

    .topbar-row {
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      gap: 10px 16px;
      justify-content: space-between;
    }

    .brand {
      display: flex;
      flex-wrap: wrap;
      align-items: baseline;
      gap: 4px 10px;
    }

    .brand h1 {
      margin: 0;
      font-size: 1.1rem;
      font-weight: 600;
      line-height: 1.2;
    }

    .meta-rev {
      font-size: 0.82rem;
      color: var(--secondary);
      font-family: var(--font-mono);
    }

    .topbar-controls {
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      gap: 8px 10px;
    }

    .inline-field {
      display: inline-flex;
      align-items: center;
      gap: 6px;
      flex-wrap: wrap;
    }

    .inline-field label {
      font-size: 0.88rem;
      color: var(--secondary);
      font-weight: 500;
    }

    .custom-lang-wrap {
      display: inline-flex;
      align-items: center;
      gap: 6px;
      flex-wrap: wrap;
    }

    .custom-lang-wrap[hidden] {
      display: none;
    }

    #custom-lang {
      width: 112px;
      font-family: var(--font-mono);
    }

    .custom-lang-error {
      color: var(--danger);
      font-size: 0.82rem;
      font-weight: 500;
    }

    .topbar-progress {
      margin-block-start: 8px;
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      gap: 8px 14px;
      font-size: 0.86rem;
      color: var(--secondary);
    }

    .topbar-progress progress {
      width: 160px;
      height: 10px;
      vertical-align: middle;
    }

    .status-pill-btn {
      font-size: 0.82rem;
      padding: 3px 8px;
      min-block-size: 26px;
      border-color: var(--danger);
      color: var(--danger);
      background: var(--danger-bg);
      font-weight: 600;
    }

    .status-pill-btn.is-warning {
      border-color: var(--warning);
      color: var(--warning);
      background: var(--warning-bg);
    }

    .status-pill-btn[hidden] {
      display: none;
    }

    .save-indicator {
      margin-inline-start: auto;
      font-size: 0.82rem;
      color: var(--secondary);
    }

    /* Two-column workspace */
    .workspace {
      display: grid;
      grid-template-columns: 260px minmax(0, 1fr);
      min-block-size: calc(100vh - 96px);
      align-items: start;
    }

    .sidebar {
      position: sticky;
      inset-block-start: 92px;
      max-block-size: calc(100vh - 92px);
      overflow-y: auto;
      background: var(--chrome);
      border-inline-end: 1px solid var(--border);
      padding: 10px 8px 16px;
    }

    .area-list {
      list-style: none;
      margin: 0;
      padding: 0;
    }

    .area-divider {
      font-size: 0.78rem;
      font-weight: 600;
      color: var(--secondary);
      padding: 10px 8px 4px;
      margin-block-start: 6px;
      border-block-start: 1px solid var(--border);
    }

    .area-btn {
      width: 100%;
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 8px;
      text-align: start;
      background: transparent;
      border: 1px solid transparent;
      border-radius: var(--radius);
      padding: 6px 8px;
      min-block-size: 32px;
      font-size: 0.88rem;
    }

    .area-btn:hover {
      background: var(--hover);
    }

    .area-btn[aria-current="true"] {
      background: var(--panel);
      border-color: var(--accent);
      font-weight: 600;
    }

    .area-name {
      overflow: hidden;
      text-overflow: ellipsis;
      white-space: nowrap;
    }

    .area-stats {
      display: inline-flex;
      align-items: center;
      gap: 5px;
      flex-shrink: 0;
      font-variant-numeric: tabular-nums;
      font-size: 0.8rem;
      color: var(--secondary);
    }

    .area-stats.is-complete {
      color: var(--success);
      font-weight: 600;
    }

    .area-err {
      color: var(--danger);
      font-weight: 600;
    }

    /* Main column */
    .main {
      padding: 14px 18px 48px;
      max-inline-size: 1040px;
      min-inline-size: 0;
    }

    .send-box {
      background: var(--panel);
      border: 1px solid var(--border);
      border-radius: var(--radius-surface);
      padding: 10px 14px;
      margin-block-end: 14px;
      font-size: 0.9rem;
    }

    .send-box summary {
      cursor: pointer;
      font-weight: 600;
      padding: 2px 0;
    }

    .send-box-body {
      margin-block-start: 8px;
      padding-block-start: 8px;
      border-block-start: 1px solid var(--border);
    }

    .send-box-body ol {
      margin: 0 0 8px;
      padding-inline-start: 20px;
    }

    .send-box-body li {
      margin-block-end: 4px;
    }

    .send-box-body p {
      margin: 0;
      color: var(--secondary);
    }

    .send-box code {
      font-family: var(--font-mono);
      font-size: 0.88em;
    }

    .banner {
      background: var(--panel);
      border: 1px solid var(--accent);
      border-radius: var(--radius-surface);
      padding: 10px 12px;
      margin-block-end: 14px;
      display: flex;
      align-items: flex-start;
      justify-content: space-between;
      gap: 12px;
      font-size: 0.9rem;
    }

    .banner[hidden] {
      display: none;
    }

    .banner.is-error {
      border-color: var(--danger);
      background: var(--danger-bg);
    }

    .banner.is-warning {
      border-color: var(--warning);
      background: var(--warning-bg);
    }

    .banner-text {
      min-inline-size: 0;
    }

    .banner-text p {
      margin: 0 0 4px;
    }

    .banner-text p:last-child {
      margin-block-end: 0;
    }

    .banner-keys {
      font-family: var(--font-mono);
      font-size: 0.82rem;
      color: var(--secondary);
      word-break: break-word;
    }

    .filter-bar {
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      gap: 10px 14px;
      background: var(--panel);
      border: 1px solid var(--border);
      border-radius: var(--radius-surface);
      padding: 10px 12px;
      margin-block-end: 14px;
    }

    .search-field {
      display: flex;
      align-items: center;
      gap: 6px;
      flex: 1 1 240px;
    }

    .search-field label {
      font-size: 0.88rem;
      color: var(--secondary);
      font-weight: 500;
      white-space: nowrap;
    }

    .search-field input {
      width: 100%;
    }

    .filter-checks {
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      gap: 8px 14px;
    }

    .check-item {
      display: inline-flex;
      align-items: center;
      gap: 6px;
      font-size: 0.88rem;
      cursor: pointer;
    }

    .check-item input[type="checkbox"] {
      width: 17px;
      height: 17px;
      margin: 0;
    }

    .filter-actions {
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      gap: 8px;
      margin-inline-start: auto;
    }

    .group-header {
      margin-block-end: 12px;
    }

    .group-header h2 {
      margin: 0 0 2px;
      font-size: 1.08rem;
      font-weight: 600;
    }

    .group-meta {
      margin: 0;
      font-size: 0.86rem;
      color: var(--secondary);
    }

    .cross-area-hint {
      margin: 6px 0 0;
      font-size: 0.86rem;
      color: var(--secondary);
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      gap: 8px;
    }

    .cross-area-hint[hidden] {
      display: none;
    }

    .rows-list {
      display: flex;
      flex-direction: column;
      gap: 10px;
    }

    .subarea-heading {
      margin: 12px 0 2px;
      font-size: 0.88rem;
      font-weight: 600;
      color: var(--secondary);
      padding-block-end: 4px;
      border-block-end: 1px solid var(--border);
    }

    .subarea-heading:first-child {
      margin-block-start: 0;
    }

    .row-card {
      background: var(--panel);
      border: 1px solid var(--border);
      border-radius: var(--radius-surface);
      padding: 12px 14px;
    }

    .row-card.has-error {
      border-color: var(--danger);
    }

    .row-card.has-warning:not(.has-error) {
      border-color: var(--warning);
    }

    .field-state {
      font-size: 0.78rem;
      font-weight: 600;
      margin-inline-start: auto;
    }

    .field-state.is-done {
      color: var(--success);
    }

    .field-state.is-err {
      color: var(--danger);
    }

    .field-state.is-warn {
      color: var(--warning);
    }

    .row-deferred {
      content-visibility: auto;
      contain-intrinsic-size: auto none auto 156px;
    }

    .field-block + .field-block {
      margin-block-start: 12px;
      padding-block-start: 12px;
      border-block-start: 1px solid var(--border);
    }

    .source-text {
      margin: 0 0 6px;
      font-size: 0.96rem;
      white-space: pre-wrap;
      word-break: break-word;
      line-height: 1.5;
    }

    .ph-chip {
      display: inline-block;
      font-family: var(--font-mono);
      font-size: 0.86em;
      background: var(--chip-bg);
      color: var(--accent-text);
      border: 1px solid var(--chip-border);
      border-radius: var(--radius);
      padding: 0 4px;
      margin: 0 1px;
      user-select: all;
    }

    .context-note {
      margin: 0 0 6px;
      font-size: 0.84rem;
      color: var(--secondary);
    }

    .field-label {
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      gap: 6px;
      margin-block-end: 4px;
      font-size: 0.8rem;
      color: var(--secondary);
    }

    .field-key {
      font-family: var(--font-mono);
      word-break: break-all;
    }

    .plural-tag {
      font-family: var(--font-mono);
      font-size: 0.78rem;
      padding: 1px 5px;
      border: 1px solid var(--border);
      border-radius: var(--radius);
      background: var(--chrome);
      color: var(--text);
    }

    .changed-note {
      margin: 6px 0;
      padding: 6px 8px;
      border: 1px solid var(--warning);
      border-radius: var(--radius);
      background: var(--warning-bg);
      color: var(--warning);
      font-size: 0.84rem;
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      justify-content: space-between;
      gap: 8px;
    }

    .changed-note button {
      min-block-size: 26px;
      padding: 3px 8px;
      font-size: 0.8rem;
    }

    .field-feedback {
      margin-block-start: 6px;
      display: flex;
      flex-direction: column;
      gap: 4px;
      font-size: 0.84rem;
    }

    .field-feedback:empty {
      display: none;
    }

    .msg-error {
      color: var(--danger);
      font-weight: 500;
    }

    .msg-warning {
      color: var(--warning);
    }

    .empty-state {
      background: var(--panel);
      border: 1px solid var(--border);
      border-radius: var(--radius-surface);
      padding: 20px;
      color: var(--secondary);
    }

    .load-more-bar {
      margin-block-start: 14px;
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      gap: 10px;
    }

    .load-more-bar[hidden] {
      display: none;
    }

    /* Native modal dialog for download problems */
    dialog {
      max-inline-size: 560px;
      width: calc(100% - 32px);
      background: var(--panel);
      color: var(--text);
      border: 1px solid var(--border-strong);
      border-radius: var(--radius-surface);
      padding: 18px 20px;
    }

    dialog:modal {
      overscroll-behavior: contain;
    }

    dialog::backdrop {
      background: rgba(0, 0, 0, 0.55);
      overflow: hidden;
      overscroll-behavior: contain;
    }

    dialog h1 {
      margin: 0 0 8px;
      font-size: 1.08rem;
    }

    .problems-list {
      max-block-size: 260px;
      overflow-y: auto;
      margin: 10px 0 14px;
      padding: 8px 12px 8px 26px;
      background: var(--base);
      border: 1px solid var(--border);
      border-radius: var(--radius);
      font-size: 0.86rem;
    }

    .problems-list li {
      margin-block-end: 6px;
    }

    .problems-list code {
      font-family: var(--font-mono);
      font-size: 0.88em;
    }

    .dialog-actions {
      display: flex;
      flex-wrap: wrap;
      justify-content: flex-end;
      gap: 8px;
    }

    @media (max-width: 820px) {
      .workspace {
        grid-template-columns: 1fr;
      }

      .sidebar {
        position: static;
        max-block-size: 210px;
        border-inline-end: 0;
        border-block-end: 1px solid var(--border);
      }

      .main {
        padding: 12px 12px 36px;
      }

      .save-indicator {
        margin-inline-start: 0;
      }
    }

    @media (pointer: coarse) {
      button, input[type="text"], input[type="search"], select {
        min-block-size: 44px;
      }
    }
  </style>
</head>
<body>
  <a href="#rows-heading" class="skip-link visually-hidden">Skip to translation strings</a>

  <header class="topbar">
    <div class="topbar-row">
      <div class="brand">
        <h1>LocalSR Translation Editor</h1>
        <span class="meta-rev">v${data.version} (en.json ${shortSha})</span>
      </div>

      <div class="topbar-controls">
        <div class="inline-field">
          <label for="lang-select">Language</label>
          <select id="lang-select" name="language"></select>
        </div>

        <div id="custom-lang-wrap" class="custom-lang-wrap" hidden>
          <label for="custom-lang">BCP 47 tag</label>
          <input id="custom-lang" name="customLang" type="text" placeholder="e.g. fr, ja, ru" autocorrect="off" autocapitalize="none" spellcheck="false" aria-describedby="custom-lang-status">
          <span id="custom-lang-status" class="custom-lang-error"></span>
        </div>

        <input id="import-file" type="file" accept=".json,application/json" class="visually-hidden" aria-label="Import translation JSON file">
        <button id="import-btn" type="button">Import a file</button>
        <button id="download-btn" type="button" class="btn-primary">Download zh-CN.json</button>
      </div>
    </div>

    <div class="topbar-progress">
      <progress id="total-progress" value="0" max="1"></progress>
      <span id="total-progress-text">0 / 0 strings (0%), 0 / 0 words</span>
      <button id="error-jump-btn" type="button" class="status-pill-btn" hidden>0 errors</button>
      <button id="warning-jump-btn" type="button" class="status-pill-btn is-warning" hidden>0 warnings</button>
      <span id="save-indicator" class="save-indicator">Autosaved in this browser</span>
    </div>
  </header>

  <div class="workspace">
    <aside class="sidebar">
      <nav aria-label="Translation areas">
        <ul id="area-list" class="area-list"></ul>
      </nav>
    </aside>

    <main class="main">
      <details open class="send-box">
        <summary>How to send your file</summary>
        <div class="send-box-body">
          <ol>
            <li><strong>Easiest:</strong> drag your downloaded file into a comment on a LocalSR issue on GitHub (for example the translation issue for your language, or a <a href="https://github.com/HerRei/local-upscale/issues/new" target="_blank" rel="noopener noreferrer">new issue</a>) and add the line <q>I agree to the LocalSR contributor licence agreement</q> (<a href="https://github.com/HerRei/local-upscale/blob/main/docs/legal/CLA.md" target="_blank" rel="noopener noreferrer"><code>docs/legal/CLA.md</code></a>; you keep your copyright). A maintainer adds it to the app and credits you.</li>
            <li><strong>Or as a pull request:</strong> open <a href="https://github.com/HerRei/local-upscale/tree/main/desktop/src/locales" target="_blank" rel="noopener noreferrer"><code>desktop/src/locales/</code></a>, click <strong>Add file</strong> &gt; <strong>Upload files</strong>, and upload your file. Your first pull request asks you to agree to the same agreement.</li>
          </ol>
          <p>Missing strings fall back to English automatically, so a partial file is fine. Work is autosaved in your browser per language; download your file regularly as a backup.</p>
        </div>
      </details>

      <div id="banner" class="banner" role="status" hidden>
        <div id="banner-text" class="banner-text"></div>
        <button id="banner-dismiss" type="button">Dismiss</button>
      </div>

      <search class="filter-bar">
        <div class="search-field">
          <label for="search-input">Search</label>
          <input id="search-input" name="search" type="search" placeholder="English, translation, or key" autocorrect="off" autocapitalize="none" spellcheck="false">
        </div>

        <div class="filter-checks">
          <span class="check-item">
            <input id="filter-untranslated" type="checkbox">
            <label for="filter-untranslated">Untranslated only</label>
          </span>
          <span class="check-item">
            <input id="filter-problems" type="checkbox">
            <label for="filter-problems">Has problems <span id="problems-count">(0)</span></label>
          </span>
        </div>

        <div class="filter-actions">
          <button id="next-untranslated-btn" type="button">Next untranslated <kbd id="next-shortcut-kbd">Ctrl+Enter</kbd></button>
          <button id="clear-filters-btn" type="button" hidden>Clear filters</button>
        </div>
      </search>

      <div class="group-header">
        <h2 id="rows-heading" tabindex="-1">Start here</h2>
        <p id="group-meta" class="group-meta"></p>
        <p id="cross-area-hint" class="cross-area-hint" hidden></p>
      </div>

      <div id="rows-list" class="rows-list"></div>

      <div id="load-more-bar" class="load-more-bar" hidden>
        <button id="load-more-btn" type="button">Show more</button>
        <button id="load-all-btn" type="button">Show all</button>
      </div>
    </main>
  </div>

  <div id="live-status" class="visually-hidden" role="status" aria-live="polite" aria-atomic="true"></div>

  <dialog id="download-problems-dialog" aria-labelledby="problems-dialog-title">
    <h1 id="problems-dialog-title">Problems found before download</h1>
    <p id="problems-dialog-summary"></p>
    <ul id="problems-dialog-list" class="problems-list"></ul>
    <form method="dialog" class="dialog-actions">
      <button value="review" autofocus>Review problems</button>
      <button value="download" class="btn-primary">Download anyway</button>
    </form>
  </dialog>

  <script type="application/json" id="localsr-i18n-data">${embeddedJson}</script>
  <script>
    (() => {
      'use strict';

      // Shared checking, plural, and export rules embedded directly from desktop/scripts/i18n-rules.mjs
${embeddedRules
  .split('\n')
  .map((line) => (line ? `      ${line}` : ''))
  .join('\n')}

      const DATA = JSON.parse(document.getElementById('localsr-i18n-data').textContent || '{}');
      const EN = DATA.en || {};
      const CONTEXT = DATA.context || {};
      const SHIPPED_CATALOGS = DATA.catalogs || {};
      const SHIPPED_LOCALES = DATA.locales || [];
      const EN_SHA = DATA.enSha256 || '';
      const VERSION = DATA.version || '';
      const START_HERE_SET = new Set(DATA.startHereAreas || START_HERE_AREAS);
      const EN_PLURAL_BASES = collectPluralBases(EN);
      const RTL_LANGS = new Set(['ar', 'ckb', 'dv', 'fa', 'he', 'ps', 'sd', 'ug', 'ur', 'yi']);
      const ALL_AREAS_ID = '__all__';
      const START_HERE_ID = '__start_here__';
      const ALL_AREAS_PAGE_SIZE = 300;
      const STORAGE_PREFIX = 'localsr.translate.v1';

      const dom = {
        langSelect: document.getElementById('lang-select'),
        customLangWrap: document.getElementById('custom-lang-wrap'),
        customLangInput: document.getElementById('custom-lang'),
        customLangStatus: document.getElementById('custom-lang-status'),
        importFile: document.getElementById('import-file'),
        importBtn: document.getElementById('import-btn'),
        downloadBtn: document.getElementById('download-btn'),
        totalProgress: document.getElementById('total-progress'),
        totalProgressText: document.getElementById('total-progress-text'),
        errorJumpBtn: document.getElementById('error-jump-btn'),
        warningJumpBtn: document.getElementById('warning-jump-btn'),
        saveIndicator: document.getElementById('save-indicator'),
        areaList: document.getElementById('area-list'),
        banner: document.getElementById('banner'),
        bannerText: document.getElementById('banner-text'),
        bannerDismiss: document.getElementById('banner-dismiss'),
        searchInput: document.getElementById('search-input'),
        filterUntranslated: document.getElementById('filter-untranslated'),
        filterProblems: document.getElementById('filter-problems'),
        problemsCount: document.getElementById('problems-count'),
        nextUntranslatedBtn: document.getElementById('next-untranslated-btn'),
        nextShortcutKbd: document.getElementById('next-shortcut-kbd'),
        clearFiltersBtn: document.getElementById('clear-filters-btn'),
        rowsHeading: document.getElementById('rows-heading'),
        groupMeta: document.getElementById('group-meta'),
        crossAreaHint: document.getElementById('cross-area-hint'),
        rowsList: document.getElementById('rows-list'),
        loadMoreBar: document.getElementById('load-more-bar'),
        loadMoreBtn: document.getElementById('load-more-btn'),
        loadAllBtn: document.getElementById('load-all-btn'),
        liveStatus: document.getElementById('live-status'),
        problemsDialog: document.getElementById('download-problems-dialog'),
        problemsDialogSummary: document.getElementById('problems-dialog-summary'),
        problemsDialogList: document.getElementById('problems-dialog-list'),
      };

      const isMac = /Mac|iPhone|iPad|iPod/i.test(navigator.platform || navigator.userAgent || '');
      dom.nextShortcutKbd.textContent = isMac ? 'Cmd+Enter' : 'Ctrl+Enter';

      // Pre-compute area -> ordered base entries (independent of language plural count).
      const allAreaNames = [];
      const baseEntriesByArea = new Map();
      {
        const seenBases = new Set();
        for (const key of Object.keys(EN).sort(compareKeys)) {
          const area = key.split('.')[0];
          if (!baseEntriesByArea.has(area)) {
            baseEntriesByArea.set(area, []);
            allAreaNames.push(area);
          }
          const pluralMatch = PLURAL_SUFFIX_RE.exec(key);
          if (pluralMatch && EN_PLURAL_BASES.has(pluralMatch[1])) {
            const base = pluralMatch[1];
            if (seenBases.has(base)) continue;
            seenBases.add(base);
            baseEntriesByArea.get(area).push({ type: 'plural', baseKey: base, area });
          } else {
            baseEntriesByArea.get(area).push({ type: 'single', baseKey: key, area });
          }
        }
        allAreaNames.sort(compareKeys);
      }

      const state = {
        activeLang: SHIPPED_LOCALES[0] ? SHIPPED_LOCALES[0].id : 'zh-CN',
        pluralCategories: ['other'],
        activeGroup: START_HERE_ID,
        search: '',
        untranslatedOnly: false,
        problemsOnly: false,
        renderedLimit: ALL_AREAS_PAGE_SIZE,
        storageAvailable: true,
        saveTimer: null,
        // Per-language state: Map<lang, { translations, enSnapshot, changedEnglish: Map<key, oldEn> }>
        sessions: new Map(),
        // Built for current activeLang:
        items: [],
        itemsByGroup: new Map(),
        fieldChecks: new Map(), // key -> { errors: string[], warnings: string[] }
        itemDomByBase: new Map(), // baseKey -> { card, fieldNodes: Map<key, { textarea, feedback, changedBox }> }
        sidebarNodes: new Map(), // groupId -> { btn, statsSpan, errSpan }
        filteredItems: [],
      };

      function announce(message) {
        dom.liveStatus.textContent = '';
        window.setTimeout(() => {
          dom.liveStatus.textContent = message;
        }, 20);
      }

      function storageKeyFor(lang, sha) {
        return STORAGE_PREFIX + ':' + lang + ':' + sha;
      }

      function latestStorageKeyFor(lang) {
        return STORAGE_PREFIX + ':' + lang + ':latest';
      }

      function safeReadStorage(key) {
        try {
          return window.localStorage.getItem(key);
        } catch {
          state.storageAvailable = false;
          return null;
        }
      }

      function safeWriteStorage(key, value) {
        try {
          window.localStorage.setItem(key, value);
          return true;
        } catch {
          state.storageAvailable = false;
          return false;
        }
      }

      function getDirectionForLang(lang) {
        const primary = String(lang || '').split('-')[0].toLowerCase();
        return RTL_LANGS.has(primary) ? 'rtl' : 'ltr';
      }

      function createSession(lang) {
        const shipped = SHIPPED_CATALOGS[lang] || {};
        const translations = {};
        const enSnapshot = {};
        const changedEnglish = new Map();

        for (const [k, v] of Object.entries(shipped)) {
          if (typeof v === 'string' && v.length > 0) {
            translations[k] = v;
            const refKey = getEnReferenceKey(EN, EN_PLURAL_BASES, k);
            if (refKey) enSnapshot[refKey] = EN[refKey];
          }
        }

        // Load autosave for exact (lang, EN_SHA) first.
        let migratedFromVersion = null;
        const exactRaw = safeReadStorage(storageKeyFor(lang, EN_SHA));
        if (exactRaw) {
          try {
            const saved = JSON.parse(exactRaw);
            if (saved && typeof saved === 'object' && saved.translations && typeof saved.translations === 'object') {
              for (const [k, v] of Object.entries(saved.translations)) {
                if (typeof v === 'string') translations[k] = v;
              }
            }
            if (saved && typeof saved.enSnapshot === 'object' && saved.enSnapshot) {
              for (const [k, v] of Object.entries(saved.enSnapshot)) {
                if (typeof v === 'string') enSnapshot[k] = v;
              }
            }
            if (saved && typeof saved.changedEnglish === 'object' && saved.changedEnglish) {
              for (const [k, v] of Object.entries(saved.changedEnglish)) {
                if (typeof v === 'string') changedEnglish.set(k, v);
              }
            }
          } catch {
            // Ignore malformed localStorage entry.
          }
        } else {
          // Check if the translator has work from an older en.json version and flag changed English keys.
          const latestRaw = safeReadStorage(latestStorageKeyFor(lang));
          if (latestRaw) {
            try {
              const latest = JSON.parse(latestRaw);
              if (
                latest &&
                typeof latest === 'object' &&
                latest.enSha256 &&
                latest.enSha256 !== EN_SHA &&
                latest.translations &&
                typeof latest.translations === 'object'
              ) {
                const parsed = parseImportedCatalog(JSON.stringify(latest.translations), EN, lang);
                if (parsed.ok) {
                  for (const [k, v] of Object.entries(parsed.accepted)) {
                    if (v.length > 0) translations[k] = v;
                  }
                  const prevSnap =
                    latest.enSnapshot && typeof latest.enSnapshot === 'object' ? latest.enSnapshot : {};
                  const changedKeys = detectChangedEnglishKeys(translations, prevSnap, EN);
                  for (const key of changedKeys) {
                    const refKey = getEnReferenceKey(EN, EN_PLURAL_BASES, key);
                    if (refKey && typeof prevSnap[refKey] === 'string') {
                      changedEnglish.set(key, prevSnap[refKey]);
                    }
                  }
                  for (const [k, v] of Object.entries(prevSnap)) {
                    if (typeof v === 'string' && !Object.prototype.hasOwnProperty.call(enSnapshot, k)) {
                      enSnapshot[k] = v;
                    }
                  }
                  migratedFromVersion = {
                    version: typeof latest.version === 'string' ? latest.version : 'an earlier version',
                    changedCount: changedKeys.length,
                    removedCount: parsed.unknownKeys.length,
                  };
                }
              }
            } catch {
              // Ignore malformed previous session.
            }
          }
        }

        const session = { translations, enSnapshot, changedEnglish, migratedFromVersion };
        state.sessions.set(lang, session);
        return session;
      }

      function currentSession() {
        let session = state.sessions.get(state.activeLang);
        if (!session) {
          session = createSession(state.activeLang);
        }
        return session;
      }

      function persistSessionNow() {
        if (!state.storageAvailable) {
          dom.saveIndicator.textContent = 'Autosave unavailable in this browser; download your file often';
          return;
        }
        const session = currentSession();
        const compactTranslations = {};
        const compactSnapshot = {};
        for (const [k, v] of Object.entries(session.translations)) {
          if (typeof v === 'string' && v.length > 0) {
            compactTranslations[k] = v;
            const refKey = getEnReferenceKey(EN, EN_PLURAL_BASES, k);
            if (refKey) {
              compactSnapshot[refKey] = session.changedEnglish.has(k)
                ? session.changedEnglish.get(k)
                : EN[refKey];
            }
          }
        }
        const changedObj = {};
        for (const [k, v] of session.changedEnglish.entries()) {
          changedObj[k] = v;
        }
        const payload = JSON.stringify({
          version: VERSION,
          enSha256: EN_SHA,
          translations: compactTranslations,
          enSnapshot: compactSnapshot,
          changedEnglish: changedObj,
        });
        const ok1 = safeWriteStorage(storageKeyFor(state.activeLang, EN_SHA), payload);
        const ok2 = safeWriteStorage(latestStorageKeyFor(state.activeLang), payload);
        if (ok1 && ok2) {
          dom.saveIndicator.textContent = 'Autosaved in browser (' + state.activeLang + ')';
        } else {
          dom.saveIndicator.textContent = 'Autosave unavailable in this browser; download your file often';
        }
      }

      function schedulePersist() {
        if (state.saveTimer !== null) {
          window.clearTimeout(state.saveTimer);
        }
        state.saveTimer = window.setTimeout(() => {
          state.saveTimer = null;
          persistSessionNow();
        }, 200);
      }

      function buildItemsForLanguage(lang) {
        const categories = getPluralCategories(lang) || ['other'];
        state.pluralCategories = categories;
        const items = [];
        const itemsByGroup = new Map();
        const startHereList = [];
        itemsByGroup.set(START_HERE_ID, startHereList);
        itemsByGroup.set(ALL_AREAS_ID, items);

        // Build individual areas first in A-Z order.
        for (const area of allAreaNames) {
          const areaItems = [];
          itemsByGroup.set(area, areaItems);
          for (const entry of baseEntriesByArea.get(area)) {
            const fields = [];
            if (entry.type === 'plural') {
              for (const cat of categories) {
                const key = entry.baseKey + '_' + cat;
                const enRefKey = getEnReferenceKey(EN, EN_PLURAL_BASES, key) || entry.baseKey + '_other';
                const enText = EN[enRefKey] || '';
                const ctxText = CONTEXT[key] || CONTEXT[enRefKey] || '';
                fields.push({
                  key,
                  category: cat,
                  enRefKey,
                  enText,
                  context: ctxText,
                  words: countWords(enText),
                });
              }
            } else {
              const enText = EN[entry.baseKey] || '';
              const ctxText = CONTEXT[entry.baseKey] || '';
              fields.push({
                key: entry.baseKey,
                category: null,
                enRefKey: entry.baseKey,
                enText,
                context: ctxText,
                words: countWords(enText),
              });
            }
            const item = {
              type: entry.type,
              baseKey: entry.baseKey,
              area,
              fields,
            };
            areaItems.push(item);
            items.push(item);
          }
        }

        // Start here keeps the priority area order from START_HERE_AREAS.
        const priorityOrder = DATA.startHereAreas || START_HERE_AREAS;
        for (const area of priorityOrder) {
          const list = itemsByGroup.get(area);
          if (list) {
            for (const item of list) {
              startHereList.push(item);
            }
          }
        }

        state.items = items;
        state.itemsByGroup = itemsByGroup;
      }

      function recomputeAllChecks() {
        const session = currentSession();
        state.fieldChecks.clear();
        for (const item of state.items) {
          for (const field of item.fields) {
            const val = session.translations[field.key] || '';
            const res = checkTranslationEntry(
              EN,
              EN_PLURAL_BASES,
              state.activeLang,
              field.key,
              val,
              session.translations,
            );
            state.fieldChecks.set(field.key, res);
          }
        }
      }

      function recomputeItemChecks(item) {
        const session = currentSession();
        for (const field of item.fields) {
          const val = session.translations[field.key] || '';
          const res = checkTranslationEntry(
            EN,
            EN_PLURAL_BASES,
            state.activeLang,
            field.key,
            val,
            session.translations,
          );
          state.fieldChecks.set(field.key, res);
        }
      }

      function getGroupStats(groupId) {
        const session = currentSession();
        const list = state.itemsByGroup.get(groupId) || [];
        let total = 0;
        let translated = 0;
        let totalWords = 0;
        let translatedWords = 0;
        let errorFields = 0;
        let warningFields = 0;
        let problemItems = 0;

        for (const item of list) {
          let itemHasProblem = false;
          for (const field of item.fields) {
            total += 1;
            totalWords += field.words;
            const val = session.translations[field.key] || '';
            if (val.trim().length > 0) {
              translated += 1;
              translatedWords += field.words;
            }
            const chk = state.fieldChecks.get(field.key) || { errors: [], warnings: [] };
            if (chk.errors.length > 0) {
              errorFields += 1;
              itemHasProblem = true;
            }
            if (chk.warnings.length > 0 || session.changedEnglish.has(field.key)) {
              warningFields += 1;
              itemHasProblem = true;
            }
          }
          if (itemHasProblem) problemItems += 1;
        }
        return { total, translated, totalWords, translatedWords, errorFields, warningFields, problemItems };
      }

      function formatInt(n) {
        return Number(n).toLocaleString('en-US');
      }

      function updateProgressUi() {
        const totalStats = getGroupStats(ALL_AREAS_ID);
        const pct = totalStats.total > 0 ? Math.floor((totalStats.translated / totalStats.total) * 100) : 0;
        dom.totalProgress.max = Math.max(1, totalStats.total);
        dom.totalProgress.value = totalStats.translated;
        dom.totalProgressText.textContent =
          formatInt(totalStats.translated) +
          ' / ' +
          formatInt(totalStats.total) +
          ' strings (' +
          pct +
          '%), ' +
          formatInt(totalStats.translatedWords) +
          ' / ' +
          formatInt(totalStats.totalWords) +
          ' words';

        dom.problemsCount.textContent = '(' + formatInt(totalStats.problemItems) + ')';

        if (totalStats.errorFields > 0) {
          dom.errorJumpBtn.hidden = false;
          dom.errorJumpBtn.textContent =
            formatInt(totalStats.errorFields) +
            (totalStats.errorFields === 1 ? ' error' : ' errors');
        } else {
          dom.errorJumpBtn.hidden = true;
        }

        if (totalStats.warningFields > 0) {
          dom.warningJumpBtn.hidden = false;
          dom.warningJumpBtn.textContent =
            formatInt(totalStats.warningFields) +
            (totalStats.warningFields === 1 ? ' warning' : ' warnings');
        } else {
          dom.warningJumpBtn.hidden = true;
        }

        // Update sidebar counts.
        for (const [groupId, nodes] of state.sidebarNodes.entries()) {
          const stats = getGroupStats(groupId);
          nodes.statsSpan.textContent = formatInt(stats.translated) + '/' + formatInt(stats.total);
          nodes.statsSpan.classList.toggle('is-complete', stats.total > 0 && stats.translated === stats.total);
          if (stats.errorFields > 0) {
            nodes.errSpan.textContent = '!' + stats.errorFields;
            nodes.errSpan.hidden = false;
          } else {
            nodes.errSpan.textContent = '';
            nodes.errSpan.hidden = true;
          }
          nodes.btn.setAttribute('aria-current', groupId === state.activeGroup ? 'true' : 'false');
        }

        // Update active group header stats.
        const activeStats = getGroupStats(state.activeGroup);
        const groupPct =
          activeStats.total > 0 ? Math.floor((activeStats.translated / activeStats.total) * 100) : 0;
        let headingText = state.activeGroup;
        let extraDesc = '';
        if (state.activeGroup === START_HERE_ID) {
          headingText = 'Start here';
          extraDesc = 'Main window, Settings, first launch, queue, downloads, updates, and errors. ';
        } else if (state.activeGroup === ALL_AREAS_ID) {
          headingText = 'All areas';
        }
        dom.rowsHeading.textContent = headingText;
        dom.groupMeta.textContent =
          extraDesc +
          formatInt(activeStats.translated) +
          ' / ' +
          formatInt(activeStats.total) +
          ' strings (' +
          groupPct +
          '%), ' +
          formatInt(activeStats.translatedWords) +
          ' / ' +
          formatInt(activeStats.totalWords) +
          ' words. Plural forms for ' +
          state.activeLang +
          ': ' +
          state.pluralCategories.join(', ') +
          '.';
      }

      function renderSidebar() {
        dom.areaList.textContent = '';
        state.sidebarNodes.clear();
        const frag = document.createDocumentFragment();

        function addAreaItem(groupId, label) {
          const li = document.createElement('li');
          const btn = document.createElement('button');
          btn.type = 'button';
          btn.className = 'area-btn';
          btn.dataset.group = groupId;
          btn.setAttribute('aria-current', groupId === state.activeGroup ? 'true' : 'false');

          const nameSpan = document.createElement('span');
          nameSpan.className = 'area-name';
          nameSpan.textContent = label;

          const rightWrap = document.createElement('span');
          rightWrap.className = 'area-stats';

          const errSpan = document.createElement('span');
          errSpan.className = 'area-err';
          errSpan.hidden = true;

          const statsSpan = document.createElement('span');
          rightWrap.appendChild(errSpan);
          rightWrap.appendChild(statsSpan);

          btn.appendChild(nameSpan);
          btn.appendChild(rightWrap);
          btn.addEventListener('click', () => {
            if (state.activeGroup !== groupId) {
              state.activeGroup = groupId;
              state.renderedLimit = ALL_AREAS_PAGE_SIZE;
              renderRows();
              updateProgressUi();
              dom.rowsHeading.focus();
            }
          });
          li.appendChild(btn);
          frag.appendChild(li);
          state.sidebarNodes.set(groupId, { btn, statsSpan, errSpan });
        }

        addAreaItem(START_HERE_ID, 'Start here');
        addAreaItem(ALL_AREAS_ID, 'All areas');

        const divider = document.createElement('li');
        divider.className = 'area-divider';
        divider.setAttribute('aria-hidden', 'true');
        divider.textContent = 'Areas (A-Z)';
        frag.appendChild(divider);

        for (const area of allAreaNames) {
          addAreaItem(area, area);
        }

        dom.areaList.appendChild(frag);
      }

      function itemMatchesFilters(item, queryLower) {
        const session = currentSession();
        if (state.untranslatedOnly) {
          const hasUntranslated = item.fields.some(
            (f) => (session.translations[f.key] || '').trim().length === 0,
          );
          if (!hasUntranslated) return false;
        }
        if (state.problemsOnly) {
          const hasProblem = item.fields.some((f) => {
            const chk = state.fieldChecks.get(f.key);
            return (
              (chk && (chk.errors.length > 0 || chk.warnings.length > 0)) ||
              session.changedEnglish.has(f.key)
            );
          });
          if (!hasProblem) return false;
        }
        if (queryLower) {
          let hit = item.baseKey.toLowerCase().includes(queryLower);
          if (!hit) {
            for (const f of item.fields) {
              const val = session.translations[f.key] || '';
              if (
                f.key.toLowerCase().includes(queryLower) ||
                f.enText.toLowerCase().includes(queryLower) ||
                f.context.toLowerCase().includes(queryLower) ||
                val.toLowerCase().includes(queryLower)
              ) {
                hit = true;
                break;
              }
            }
          }
          if (!hit) return false;
        }
        return true;
      }

      function renderEnglishWithChips(container, text) {
        container.textContent = '';
        const parts = text.split(PLACEHOLDER_SPLIT_RE);
        for (const part of parts) {
          if (!part) continue;
          if (part.startsWith('{{') && part.endsWith('}}')) {
            const chip = document.createElement('code');
            chip.className = 'ph-chip';
            chip.textContent = part;
            container.appendChild(chip);
          } else {
            container.appendChild(document.createTextNode(part));
          }
        }
      }

      function updateRowCardFeedback(item) {
        const refs = state.itemDomByBase.get(item.baseKey);
        if (!refs) return;
        const session = currentSession();
        let anyError = false;
        let anyWarning = false;
        let allTranslated = true;

        for (const field of item.fields) {
          const fRef = refs.fieldNodes.get(field.key);
          if (!fRef) continue;
          const val = session.translations[field.key] || '';
          if (val.trim().length === 0) allTranslated = false;

          const chk = state.fieldChecks.get(field.key) || { errors: [], warnings: [] };
          const hasChangedEn = session.changedEnglish.has(field.key);
          if (chk.errors.length > 0) anyError = true;
          if (chk.warnings.length > 0 || hasChangedEn) anyWarning = true;

          if (chk.errors.length > 0) {
            fRef.textarea.setAttribute('aria-invalid', 'true');
            fRef.stateSpan.className = 'field-state is-err';
            fRef.stateSpan.textContent = 'Error';
          } else {
            fRef.textarea.removeAttribute('aria-invalid');
            if (chk.warnings.length > 0 || hasChangedEn) {
              fRef.stateSpan.className = 'field-state is-warn';
              fRef.stateSpan.textContent = 'Check';
            } else if (val.trim().length > 0) {
              fRef.stateSpan.className = 'field-state is-done';
              fRef.stateSpan.textContent = 'Translated';
            } else {
              fRef.stateSpan.className = 'field-state';
              fRef.stateSpan.textContent = '';
            }
          }

          fRef.feedback.textContent = '';
          for (const err of chk.errors) {
            const div = document.createElement('div');
            div.className = 'msg-error';
            div.textContent = 'Error: ' + err;
            fRef.feedback.appendChild(div);
          }
          for (const warn of chk.warnings) {
            const div = document.createElement('div');
            div.className = 'msg-warning';
            div.textContent = 'Warning: ' + warn;
            fRef.feedback.appendChild(div);
          }

          if (fRef.changedBox) {
            if (hasChangedEn) {
              fRef.changedBox.hidden = false;
              fRef.changedText.textContent =
                'English changed since your earlier save (was: "' +
                session.changedEnglish.get(field.key) +
                '").';
            } else {
              fRef.changedBox.hidden = true;
            }
          }
        }

        refs.card.classList.toggle('has-error', anyError);
        refs.card.classList.toggle('has-warning', anyWarning);
        refs.card.classList.toggle('is-translated', allTranslated);
      }

      function createRowCard(item, index) {
        const session = currentSession();
        const dir = getDirectionForLang(state.activeLang);
        const card = document.createElement('article');
        card.className = index >= 12 ? 'row-card row-deferred' : 'row-card';
        card.dataset.baseKey = item.baseKey;
        const fieldNodes = new Map();

        for (const field of item.fields) {
          const block = document.createElement('div');
          block.className = 'field-block';
          const safeId = 'tr-' + field.key.replace(/[^a-zA-Z0-9_-]/g, '_');
          const sourceId = safeId + '-src';
          const ctxId = safeId + '-ctx';
          const fbId = safeId + '-fb';

          const sourceEl = document.createElement('p');
          sourceEl.className = 'source-text';
          sourceEl.id = sourceId;
          sourceEl.lang = 'en';
          sourceEl.dir = 'ltr';
          renderEnglishWithChips(sourceEl, field.enText);
          block.appendChild(sourceEl);

          if (field.context) {
            const ctxEl = document.createElement('p');
            ctxEl.className = 'context-note';
            ctxEl.id = ctxId;
            ctxEl.textContent = field.context;
            block.appendChild(ctxEl);
          }

          const changedBox = document.createElement('div');
          changedBox.className = 'changed-note';
          changedBox.hidden = !session.changedEnglish.has(field.key);
          const changedText = document.createElement('span');
          const markReviewedBtn = document.createElement('button');
          markReviewedBtn.type = 'button';
          markReviewedBtn.textContent = 'Mark reviewed';
          markReviewedBtn.addEventListener('click', () => {
            session.changedEnglish.delete(field.key);
            session.enSnapshot[field.enRefKey] = EN[field.enRefKey];
            updateRowCardFeedback(item);
            updateProgressUi();
            schedulePersist();
          });
          changedBox.appendChild(changedText);
          changedBox.appendChild(markReviewedBtn);
          block.appendChild(changedBox);

          const label = document.createElement('label');
          label.className = 'field-label';
          label.htmlFor = safeId;

          const keySpan = document.createElement('span');
          keySpan.className = 'field-key';
          keySpan.textContent = field.key;
          label.appendChild(keySpan);

          if (field.category) {
            const pluralTag = document.createElement('span');
            pluralTag.className = 'plural-tag';
            pluralTag.textContent = 'plural: ' + field.category;
            label.appendChild(pluralTag);
          }

          const stateSpan = document.createElement('span');
          stateSpan.className = 'field-state';
          label.appendChild(stateSpan);
          block.appendChild(label);

          const textarea = document.createElement('textarea');
          textarea.id = safeId;
          textarea.name = field.key;
          textarea.dataset.key = field.key;
          textarea.lang = state.activeLang;
          textarea.dir = dir;
          textarea.rows = field.enText.includes('\\n') || field.enText.length > 140 ? 4 : 2;
          textarea.value = session.translations[field.key] || '';
          textarea.setAttribute(
            'aria-describedby',
            field.context ? sourceId + ' ' + ctxId + ' ' + fbId : sourceId + ' ' + fbId,
          );

          textarea.addEventListener('input', () => {
            session.translations[field.key] = textarea.value;
            if (textarea.value.trim().length > 0) {
              session.enSnapshot[field.enRefKey] = EN[field.enRefKey];
              session.changedEnglish.delete(field.key);
            }
            recomputeItemChecks(item);
            updateRowCardFeedback(item);
            updateProgressUi();
            schedulePersist();
          });

          textarea.addEventListener('blur', () => {
            persistSessionNow();
          });

          block.appendChild(textarea);

          const feedback = document.createElement('div');
          feedback.className = 'field-feedback';
          feedback.id = fbId;
          block.appendChild(feedback);

          card.appendChild(block);
          fieldNodes.set(field.key, { textarea, feedback, changedBox, changedText, stateSpan });
        }

        state.itemDomByBase.set(item.baseKey, { card, fieldNodes });
        updateRowCardFeedback(item);
        return card;
      }

      function renderRows() {
        const queryLower = state.search.trim().toLowerCase();
        const groupItems = state.itemsByGroup.get(state.activeGroup) || [];
        const filtered = [];
        for (const item of groupItems) {
          if (itemMatchesFilters(item, queryLower)) {
            filtered.push(item);
          }
        }
        state.filteredItems = filtered;

        const hasFilter = Boolean(queryLower || state.untranslatedOnly || state.problemsOnly);
        dom.clearFiltersBtn.hidden = !hasFilter;

        // Show cross-area search hint when searching inside a single group.
        if (queryLower && state.activeGroup !== ALL_AREAS_ID) {
          let totalMatches = 0;
          for (const item of state.items) {
            if (itemMatchesFilters(item, queryLower)) totalMatches += 1;
          }
          if (totalMatches > filtered.length) {
            dom.crossAreaHint.hidden = false;
            dom.crossAreaHint.textContent = '';
            dom.crossAreaHint.appendChild(
              document.createTextNode(
                'Showing ' +
                  formatInt(filtered.length) +
                  ' matches here (' +
                  formatInt(totalMatches) +
                  ' across all areas). ',
              ),
            );
            const switchBtn = document.createElement('button');
            switchBtn.type = 'button';
            switchBtn.textContent = 'Search all areas';
            switchBtn.addEventListener('click', () => {
              state.activeGroup = ALL_AREAS_ID;
              state.renderedLimit = ALL_AREAS_PAGE_SIZE;
              renderRows();
              updateProgressUi();
            });
            dom.crossAreaHint.appendChild(switchBtn);
          } else {
            dom.crossAreaHint.hidden = true;
          }
        } else {
          dom.crossAreaHint.hidden = true;
        }

        dom.rowsList.textContent = '';
        state.itemDomByBase.clear();

        if (filtered.length === 0) {
          const empty = document.createElement('div');
          empty.className = 'empty-state';
          empty.textContent = hasFilter
            ? 'No strings match the current filters in this group.'
            : 'No strings in this group.';
          dom.rowsList.appendChild(empty);
          dom.loadMoreBar.hidden = true;
          return;
        }

        const shouldSlice = state.activeGroup === ALL_AREAS_ID && filtered.length > state.renderedLimit;
        const limit = shouldSlice ? state.renderedLimit : filtered.length;
        const showSubHeadings =
          state.activeGroup === START_HERE_ID || state.activeGroup === ALL_AREAS_ID;
        let lastArea = '';
        const frag = document.createDocumentFragment();

        for (let i = 0; i < limit; i += 1) {
          const item = filtered[i];
          if (showSubHeadings && item.area !== lastArea) {
            lastArea = item.area;
            const h3 = document.createElement('h3');
            h3.className = 'subarea-heading';
            h3.textContent = item.area;
            frag.appendChild(h3);
          }
          frag.appendChild(createRowCard(item, i));
        }

        dom.rowsList.appendChild(frag);

        if (limit < filtered.length) {
          const remaining = filtered.length - limit;
          dom.loadMoreBar.hidden = false;
          dom.loadMoreBtn.textContent =
            'Show ' + Math.min(ALL_AREAS_PAGE_SIZE, remaining) + ' more (' + formatInt(remaining) + ' remaining)';
          dom.loadAllBtn.textContent = 'Show all ' + formatInt(filtered.length);
        } else {
          dom.loadMoreBar.hidden = true;
        }
      }

      function showBanner(kind, lines, keysList) {
        dom.banner.hidden = false;
        dom.banner.classList.remove('is-error', 'is-warning');
        if (kind === 'error') dom.banner.classList.add('is-error');
        if (kind === 'warning') dom.banner.classList.add('is-warning');
        dom.bannerText.textContent = '';
        for (const line of lines) {
          const p = document.createElement('p');
          p.textContent = line;
          dom.bannerText.appendChild(p);
        }
        if (keysList && keysList.length > 0) {
          const p = document.createElement('p');
          p.className = 'banner-keys';
          const preview = keysList.slice(0, 12).join(', ');
          p.textContent =
            keysList.length > 12
              ? preview + ' (+' + (keysList.length - 12) + ' more)'
              : preview;
          dom.bannerText.appendChild(p);
        }
      }

      function hideBanner() {
        dom.banner.hidden = true;
      }

      function focusNextUntranslated() {
        const session = currentSession();
        const activeEl = document.activeElement;
        const currentKey =
          activeEl && activeEl.tagName === 'TEXTAREA' ? activeEl.dataset.key || null : null;

        // Flatten all fields in current filtered view.
        const flat = [];
        for (let i = 0; i < state.filteredItems.length; i += 1) {
          const item = state.filteredItems[i];
          for (const field of item.fields) {
            flat.push({ itemIndex: i, baseKey: item.baseKey, key: field.key });
          }
        }
        if (flat.length === 0) {
          announce('No strings in this view.');
          return;
        }

        const startIdx = currentKey
          ? flat.findIndex((entry) => entry.key === currentKey) + 1
          : 0;

        let target = null;
        for (let offset = 0; offset < flat.length; offset += 1) {
          const entry = flat[(startIdx + offset) % flat.length];
          if ((session.translations[entry.key] || '').trim().length === 0) {
            target = entry;
            break;
          }
        }

        if (!target) {
          announce('All strings in this view are translated.');
          return;
        }

        if (target.itemIndex >= state.renderedLimit && state.activeGroup === ALL_AREAS_ID) {
          state.renderedLimit = target.itemIndex + ALL_AREAS_PAGE_SIZE;
          renderRows();
        }

        const refs = state.itemDomByBase.get(target.baseKey);
        const fRef = refs && refs.fieldNodes.get(target.key);
        if (fRef) {
          fRef.textarea.focus();
          fRef.textarea.scrollIntoView({ block: 'center' });
        }
      }

      function collectAllErrors() {
        /** @type {Array<{ key: string, message: string }>} */
        const problems = [];
        for (const item of state.items) {
          for (const field of item.fields) {
            const chk = state.fieldChecks.get(field.key);
            if (chk && chk.errors.length > 0) {
              for (const err of chk.errors) {
                problems.push({ key: field.key, message: err });
              }
            }
          }
        }
        return problems;
      }

      function triggerDownload() {
        const session = currentSession();
        const jsonText = formatExportCatalog(EN, state.activeLang, session.translations);
        const filename = state.activeLang + '.json';
        const blob = new Blob([jsonText], { type: 'application/json;charset=utf-8' });
        const url = URL.createObjectURL(blob);
        const link = document.createElement('a');
        link.href = url;
        link.download = filename;
        document.body.appendChild(link);
        link.click();
        link.remove();
        window.setTimeout(() => URL.revokeObjectURL(url), 1000);
        announce('Downloaded ' + filename);
      }

      function showProblemsFilter() {
        state.activeGroup = ALL_AREAS_ID;
        state.problemsOnly = true;
        state.untranslatedOnly = false;
        dom.filterProblems.checked = true;
        dom.filterUntranslated.checked = false;
        state.renderedLimit = ALL_AREAS_PAGE_SIZE;
        renderRows();
        updateProgressUi();
        dom.rowsHeading.focus();
      }

      function handleDownloadClick() {
        const problems = collectAllErrors();
        if (problems.length === 0) {
          triggerDownload();
          return;
        }
        dom.problemsDialogSummary.textContent =
          problems.length +
          (problems.length === 1
            ? ' error was found. LocalSR will reject this file until it is fixed, or you can download your draft anyway:'
            : ' errors were found. LocalSR will reject this file until they are fixed, or you can download your draft anyway:');
        dom.problemsDialogList.textContent = '';
        const shown = problems.slice(0, 50);
        for (const p of shown) {
          const li = document.createElement('li');
          const code = document.createElement('code');
          code.textContent = p.key;
          li.appendChild(code);
          li.appendChild(document.createTextNode(': ' + p.message));
          dom.problemsDialogList.appendChild(li);
        }
        if (problems.length > shown.length) {
          const li = document.createElement('li');
          li.textContent = '...and ' + (problems.length - shown.length) + ' more errors.';
          dom.problemsDialogList.appendChild(li);
        }
        dom.problemsDialog.showModal();
      }

      function handleImportFile(file) {
        if (!file) return;
        const reader = new FileReader();
        reader.onload = () => {
          const text = typeof reader.result === 'string' ? reader.result : '';
          const parsed = parseImportedCatalog(text, EN, state.activeLang);
          if (!parsed.ok) {
            showBanner('error', ['Could not import "' + file.name + '": ' + (parsed.error || 'Invalid JSON.')]);
            return;
          }
          const session = currentSession();
          const importedKeys = Object.keys(parsed.accepted);
          for (const key of importedKeys) {
            session.translations[key] = parsed.accepted[key];
          }

          // Check whether any imported keys had an older English snapshot from an earlier version.
          let changedCount = 0;
          const prevRaw = safeReadStorage(latestStorageKeyFor(state.activeLang));
          if (prevRaw) {
            try {
              const prev = JSON.parse(prevRaw);
              if (prev && prev.enSha256 && prev.enSha256 !== EN_SHA && prev.enSnapshot) {
                const changed = detectChangedEnglishKeys(parsed.accepted, prev.enSnapshot, EN);
                changedCount = changed.length;
                for (const key of changed) {
                  const refKey = getEnReferenceKey(EN, EN_PLURAL_BASES, key);
                  if (refKey && typeof prev.enSnapshot[refKey] === 'string') {
                    session.changedEnglish.set(key, prev.enSnapshot[refKey]);
                  }
                }
              }
            } catch {
              // Ignore invalid snapshot.
            }
          }

          recomputeAllChecks();
          renderRows();
          updateProgressUi();
          persistSessionNow();

          const lines = [
            'Imported ' +
              formatInt(importedKeys.length) +
              ' strings from "' +
              file.name +
              '" into ' +
              state.activeLang +
              '.',
          ];
          const extraKeys = [];
          if (parsed.unknownKeys.length > 0) {
            lines.push(
              'Ignored ' +
                formatInt(parsed.unknownKeys.length) +
                ' unknown or unused keys (not in en.json or not a plural category for ' +
                state.activeLang +
                '):',
            );
            for (const k of parsed.unknownKeys) extraKeys.push(k);
          }
          if (parsed.invalidValues.length > 0) {
            lines.push(
              'Ignored ' +
                formatInt(parsed.invalidValues.length) +
                ' non-string values.',
            );
          }
          if (changedCount > 0) {
            lines.push(
              formatInt(changedCount) +
                ' imported strings have English text that changed since your earlier session and are marked for review.',
            );
          }
          const kind =
            parsed.unknownKeys.length > 0 || parsed.invalidValues.length > 0 || changedCount > 0
              ? 'warning'
              : 'info';
          showBanner(kind, lines, extraKeys);
        };
        reader.onerror = () => {
          showBanner('error', ['Could not read "' + file.name + '".']);
        };
        reader.readAsText(file, 'utf-8');
      }

      function activateLanguage(lang) {
        state.activeLang = lang;
        dom.downloadBtn.textContent = 'Download ' + lang + '.json';
        buildItemsForLanguage(lang);
        const session = currentSession();
        recomputeAllChecks();
        renderSidebar();
        renderRows();
        updateProgressUi();

        if (session.migratedFromVersion) {
          const info = session.migratedFromVersion;
          session.migratedFromVersion = null;
          const lines = [
            'Loaded your autosaved ' +
              lang +
              ' work from v' +
              info.version +
              '.',
          ];
          if (info.changedCount > 0) {
            lines.push(
              formatInt(info.changedCount) +
                ' translated strings have updated English text and are flagged for review under "Has problems".',
            );
          }
          if (info.removedCount > 0) {
            lines.push(formatInt(info.removedCount) + ' removed keys were skipped.');
          }
          showBanner(info.changedCount > 0 ? 'warning' : 'info', lines);
          persistSessionNow();
        } else {
          dom.saveIndicator.textContent = state.storageAvailable
            ? 'Autosaved in browser (' + lang + ')'
            : 'Autosave unavailable in this browser; download your file often';
        }
      }

      function initLanguagePicker() {
        dom.langSelect.textContent = '';
        for (const loc of SHIPPED_LOCALES) {
          const opt = document.createElement('option');
          opt.value = loc.id;
          opt.textContent = loc.label;
          dom.langSelect.appendChild(opt);
        }
        const otherOpt = document.createElement('option');
        otherOpt.value = '__other__';
        otherOpt.textContent = 'Other language (BCP 47 tag)...';
        dom.langSelect.appendChild(otherOpt);
        dom.langSelect.value = state.activeLang;
      }

      // Wire events
      dom.langSelect.addEventListener('change', () => {
        persistSessionNow();
        hideBanner();
        if (dom.langSelect.value === '__other__') {
          dom.customLangWrap.hidden = false;
          dom.customLangInput.focus();
          const currentCustom = canonicalizeLocaleTag(dom.customLangInput.value);
          if (currentCustom && currentCustom !== 'en' && currentCustom !== 'pseudo') {
            dom.customLangStatus.textContent = '';
            dom.customLangInput.removeAttribute('aria-invalid');
            activateLanguage(currentCustom);
          }
        } else {
          dom.customLangWrap.hidden = true;
          dom.customLangStatus.textContent = '';
          dom.customLangInput.removeAttribute('aria-invalid');
          activateLanguage(dom.langSelect.value);
        }
      });

      function applyCustomLanguage(showErrors) {
        const raw = dom.customLangInput.value.trim();
        if (!raw) {
          if (showErrors) {
            dom.customLangStatus.textContent = 'Enter a BCP 47 tag (e.g. fr, ja, ru, pt-BR).';
            dom.customLangInput.setAttribute('aria-invalid', 'true');
          }
          return;
        }
        const canonical = canonicalizeLocaleTag(raw);
        if (!canonical || canonical.toLowerCase() === 'en' || canonical.toLowerCase() === 'pseudo') {
          if (showErrors) {
            dom.customLangStatus.textContent = 'Enter a valid target BCP 47 tag (not en).';
            dom.customLangInput.setAttribute('aria-invalid', 'true');
          }
          return;
        }
        dom.customLangStatus.textContent = '';
        dom.customLangInput.removeAttribute('aria-invalid');
        if (showErrors) {
          dom.customLangInput.value = canonical;
        }
        if (state.activeLang !== canonical) {
          activateLanguage(canonical);
        }
      }

      dom.customLangInput.addEventListener('input', () => {
        applyCustomLanguage(false);
      });

      dom.customLangInput.addEventListener('change', () => {
        applyCustomLanguage(true);
      });

      dom.customLangInput.addEventListener('keydown', (event) => {
        if (event.isComposing || event.keyCode === 229) return;
        if (event.key === 'Enter') {
          event.preventDefault();
          applyCustomLanguage(true);
        }
      });

      dom.importBtn.addEventListener('click', () => {
        dom.importFile.value = '';
        dom.importFile.click();
      });

      dom.importFile.addEventListener('change', () => {
        const file = dom.importFile.files && dom.importFile.files[0];
        if (file) handleImportFile(file);
      });

      dom.downloadBtn.addEventListener('click', handleDownloadClick);

      dom.problemsDialog.addEventListener('close', () => {
        const action = dom.problemsDialog.returnValue;
        dom.problemsDialog.returnValue = '';
        if (action === 'download') {
          triggerDownload();
        } else if (action === 'review') {
          showProblemsFilter();
        }
      });

      dom.errorJumpBtn.addEventListener('click', showProblemsFilter);
      dom.warningJumpBtn.addEventListener('click', showProblemsFilter);
      dom.bannerDismiss.addEventListener('click', hideBanner);

      dom.searchInput.addEventListener('input', () => {
        state.search = dom.searchInput.value;
        state.renderedLimit = ALL_AREAS_PAGE_SIZE;
        renderRows();
      });

      dom.filterUntranslated.addEventListener('change', () => {
        state.untranslatedOnly = dom.filterUntranslated.checked;
        state.renderedLimit = ALL_AREAS_PAGE_SIZE;
        renderRows();
      });

      dom.filterProblems.addEventListener('change', () => {
        state.problemsOnly = dom.filterProblems.checked;
        state.renderedLimit = ALL_AREAS_PAGE_SIZE;
        renderRows();
      });

      dom.clearFiltersBtn.addEventListener('click', () => {
        state.search = '';
        state.untranslatedOnly = false;
        state.problemsOnly = false;
        dom.searchInput.value = '';
        dom.filterUntranslated.checked = false;
        dom.filterProblems.checked = false;
        state.renderedLimit = ALL_AREAS_PAGE_SIZE;
        renderRows();
      });

      dom.nextUntranslatedBtn.addEventListener('click', focusNextUntranslated);

      dom.loadMoreBtn.addEventListener('click', () => {
        state.renderedLimit += ALL_AREAS_PAGE_SIZE;
        renderRows();
      });

      dom.loadAllBtn.addEventListener('click', () => {
        state.renderedLimit = state.filteredItems.length;
        renderRows();
      });

      document.addEventListener('keydown', (event) => {
        if (event.isComposing || event.keyCode === 229) return;
        if (event.key === 'Enter' && (event.ctrlKey || event.metaKey) && !event.altKey) {
          if (dom.problemsDialog.open) return;
          event.preventDefault();
          focusNextUntranslated();
        }
      });

      window.addEventListener('beforeunload', () => {
        persistSessionNow();
      });

      initLanguagePicker();
      activateLanguage(state.activeLang);
    })();
  </script>
</body>
</html>
`;
}

/**
 * Write `translate/LocalSR-translate.html` at the repo root (parent of `desktopRoot`).
 * @param {string} desktopRoot
 * @returns {{ outputPath: string, bytes: number, keyCount: number, enSha256: string }}
 */
export function writeTranslatePage(desktopRoot) {
  const html = generateTranslatePageHtml(desktopRoot);
  const outputPath = resolve(desktopRoot, '../translate/LocalSR-translate.html');
  mkdirSync(dirname(outputPath), { recursive: true });
  writeFileSync(outputPath, html, 'utf8');
  const enRaw = readFileSync(resolve(desktopRoot, 'src/locales/en.json'), 'utf8');
  const enSha256 = createHash('sha256').update(enRaw, 'utf8').digest('hex');
  return {
    outputPath,
    bytes: Buffer.byteLength(html, 'utf8'),
    keyCount: Object.keys(JSON.parse(enRaw)).length,
    enSha256,
  };
}

function main() {
  const scriptDir = fileURLToPath(new URL('.', import.meta.url));
  const desktopRoot = resolve(scriptDir, '..');
  const result = writeTranslatePage(desktopRoot);
  console.log(
    `Wrote ${result.outputPath} (${result.keyCount} keys, ${(result.bytes / 1024).toFixed(1)} KB, en.json sha256 ${result.enSha256.slice(0, 12)})`,
  );
}

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  main();
}
