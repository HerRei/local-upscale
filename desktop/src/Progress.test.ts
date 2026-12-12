// @vitest-environment jsdom
import { readdirSync, readFileSync } from 'node:fs';
import { join } from 'node:path';
import { render, screen } from '@testing-library/svelte';
import { describe, expect, it } from 'vitest';
import Progress from './Progress.svelte';

describe('Progress', () => {
  it('is a progressbar with a 0 to 100 value for a fraction', () => {
    render(Progress, { value: 0.415, label: 'Job progress' });
    const bar = screen.getByRole('progressbar', { name: 'Job progress' });
    expect(bar.getAttribute('aria-valuemin')).toBe('0');
    expect(bar.getAttribute('aria-valuemax')).toBe('100');
    expect(bar.getAttribute('aria-valuenow')).toBe('42');
    expect(bar.querySelector('i')?.getAttribute('style')).toContain('scaleX(0.415)');
    expect(bar.querySelector('i')?.getAttribute('style')).not.toContain('width');
  });

  it('clamps the fraction and treats a bad number as empty', () => {
    const { rerender } = render(Progress, { value: 3, label: 'a' });
    const bar = screen.getByRole('progressbar');
    expect(bar.getAttribute('aria-valuenow')).toBe('100');
    expect(bar.querySelector('i')?.getAttribute('style')).toContain('scaleX(1)');
    rerender({ value: -1, label: 'a' });
    expect(bar.getAttribute('aria-valuenow')).toBe('0');
    rerender({ value: Number.NaN, label: 'a' });
    expect(bar.getAttribute('aria-valuenow')).toBe('0');
  });

  it('is indeterminate without a value: no aria-valuenow, a moving segment', () => {
    render(Progress, { label: 'Preview progress' });
    const bar = screen.getByRole('progressbar', { name: 'Preview progress' });
    expect(bar.hasAttribute('aria-valuenow')).toBe(false);
    expect(bar.classList.contains('indeterminate')).toBe(true);
  });

  it('treats null as indeterminate too', () => {
    render(Progress, { value: null, label: 'x' });
    expect(screen.getByRole('progressbar').classList.contains('indeterminate')).toBe(true);
  });

  it('speaks its text and carries the caller class and edge', () => {
    render(Progress, {
      value: 0.5,
      label: 'Download progress',
      valueText: '50%, 1 MB of 2 MB',
      class: 'status-line',
      edge: 'top',
    });
    const bar = screen.getByRole('progressbar');
    expect(bar.getAttribute('aria-valuetext')).toBe('50%, 1 MB of 2 MB');
    expect(bar.classList.contains('progress-line')).toBe(true);
    expect(bar.classList.contains('status-line')).toBe(true);
    expect(bar.classList.contains('edge-top')).toBe(true);
  });

  it('has the sheen only when asked for, and only with a known value', () => {
    const plain = render(Progress, { value: 0.5, label: 'a' });
    expect(plain.container.querySelector('.sheen')).toBeNull();
    const shiny = render(Progress, { value: 0.5, label: 'b', sheen: true });
    expect(shiny.container.querySelector('.sheen')).not.toBeNull();
    const unknown = render(Progress, { label: 'c', sheen: true });
    expect(unknown.container.querySelector('.sheen')).toBeNull();
  });

  it('moves only by transform and opacity, over --dur-2, linear', () => {
    const css = readFileSync(join(__dirname, 'Progress.svelte'), 'utf8');
    expect(css).toMatch(/transform-origin:\s*left/);
    expect(css).toMatch(/transition:\s*transform var\(--dur-2\) linear/);
    expect(css).not.toMatch(/transition:[^;]*width/);
    expect(css).not.toMatch(/\bwidth 200ms/);
  });

  it('under reduced motion: no transition, no sheen, a full-width line fading 45 % to 100 %', () => {
    const css = readFileSync(join(__dirname, 'Progress.svelte'), 'utf8');
    const block = css.slice(css.indexOf('@media (prefers-reduced-motion: reduce)'));
    expect(block).toMatch(/i \{\s*transition: none/);
    expect(block).toMatch(/\.sheen \{\s*display: none/);
    expect(block).toMatch(/\.indeterminate i \{\s*width: 100%;\s*animation: progress-fade 1\.6s/);
    expect(css).toMatch(/@keyframes progress-fade \{[^}]*opacity: 0\.45[\s\S]*opacity: 1/);
    expect(block).not.toMatch(/8s/);
  });

  it('is never red: no danger colour in the line', () => {
    const css = readFileSync(join(__dirname, 'Progress.svelte'), 'utf8');
    expect(css).not.toMatch(/danger|red\b|--error/);
  });

  it('never renders a native progress element', () => {
    const { container } = render(Progress, { value: 0.2, label: 'x' });
    expect(container.querySelector('progress')).toBeNull();
  });
});

function sources(dir: string): string[] {
  return readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
    const path = join(dir, entry.name);
    if (entry.isDirectory()) return sources(path);
    return /\.(svelte|ts)$/.test(entry.name) && !/\.test\.ts$/.test(entry.name) ? [path] : [];
  });
}

describe('one progress look', () => {
  it('has no native <progress element left in the window', () => {
    const hits = sources(join(__dirname))
      .filter((file) => readFileSync(file, 'utf8').includes('<progress'))
      .map((file) => file.slice(__dirname.length + 1));
    expect(hits).toEqual([]);
  });
});
