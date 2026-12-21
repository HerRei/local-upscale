import { readFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { describe, expect, it } from 'vitest';

const srcDir = resolve(dirname(fileURLToPath(import.meta.url)), '..');

const AUDITED_FILES = [
  'App.svelte',
  'lib/hostNotices.ts',
  'lib/crashReports.ts',
  'lib/launchIntents.ts',
  'lib/modelDownloads.ts',
  'lib/paintSession.ts',
  'lib/sectionPreview.ts',
];

// Matches any `showModal(` call or `modalMessage =` assignment containing `String(` or `errorMessageText(`.
const RAW_SHOW_MODAL_RE =
  /(?:showModal\s*\(|modalMessage\s*=)[^;]*?(?:String\(|errorMessageText\()/g;

describe('G-4 raw error modal guard', () => {
  for (const relPath of AUDITED_FILES) {
    it(`${relPath} has zero raw showModal(...String(error)) or errorMessageText(error) calls`, () => {
      const source = readFileSync(resolve(srcDir, relPath), 'utf8');
      const matches = [...source.matchAll(RAW_SHOW_MODAL_RE)].map((match) => {
        const line = source.slice(0, match.index ?? 0).split('\n').length;
        return `${relPath}:${line}: ${match[0].replace(/\s+/g, ' ').trim()}`;
      });
      expect(matches).toEqual([]);
    });
  }
});
