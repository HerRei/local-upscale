// @vitest-environment jsdom
import { readdirSync, readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { expect, it } from 'vitest';
import { themeColor } from './themeColor';

it('reads canvas colours from the active theme tokens', () => {
  const style = document.createElement('style');
  style.textContent = readFileSync(resolve(process.cwd(), 'src/styles.css'), 'utf8');
  document.head.append(style);
  expect(themeColor('--preview-grid-overlay-a')).toBe('#10172138');
  document.documentElement.dataset.theme = 'light';
  expect(themeColor('--preview-grid-overlay-a')).toBe('#ffffff38');
  delete document.documentElement.dataset.theme;
  style.remove();
});

it('every token a canvas reads is defined, in every theme', () => {
  // An empty value would make addColorStop throw and leave the canvas blank.
  const style = document.createElement('style');
  style.textContent = readFileSync(resolve(process.cwd(), 'src/styles.css'), 'utf8');
  document.head.append(style);
  const names = new Set<string>();
  for (const file of readdirSync(resolve(process.cwd(), 'src'), { recursive: true })) {
    if (!String(file).endsWith('.svelte')) continue;
    const text = readFileSync(resolve(process.cwd(), 'src', String(file)), 'utf8');
    for (const match of text.matchAll(/themeColor\('(--[a-z0-9-]+)'\)/g)) names.add(match[1]);
  }
  expect(names.size).toBeGreaterThan(5);
  for (const theme of [undefined, 'black', 'light', 'christmas']) {
    if (theme) document.documentElement.dataset.theme = theme;
    else delete document.documentElement.dataset.theme;
    for (const name of names) expect(themeColor(name), `${name} (${theme ?? 'dark'})`).not.toBe('');
  }
  delete document.documentElement.dataset.theme;
  style.remove();
});
