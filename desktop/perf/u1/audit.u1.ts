// For every state: screenshots (1280x800 dark+light, 1024x700 dark, 1920x1080 dark), axe at
// 1280x800 in both themes, and the geometry pass at 1024x700 and 1920x1080.
import AxeBuilder from '@axe-core/playwright';
import { expect, test } from '@playwright/test';
import { geometry, open, saveJson, shot, themed, type Theme } from './lib';
import { STATES, prepare, showPane } from './states';

const RUNS: {
  size: string;
  width: number;
  height: number;
  theme: Theme;
  axe: boolean;
  geo: boolean;
}[] = [
  { size: '1280x800', width: 1280, height: 800, theme: 'dark', axe: true, geo: false },
  { size: '1280x800', width: 1280, height: 800, theme: 'light', axe: true, geo: false },
  { size: '1024x700', width: 1024, height: 700, theme: 'dark', axe: false, geo: true },
  { size: '1920x1080', width: 1920, height: 1080, theme: 'dark', axe: false, geo: true },
];

// The harness covers 29 states; axe runs in two themes at 1280x800: 29 x 2 = 58 cases. A state
// that goes missing or a run that stops being generated changes these numbers and fails here.
const EXPECTED_STATES = 29;
const EXPECTED_AXE_CASES = 58;
const BLOCKING_IMPACTS = new Set(['critical', 'serious']);
const ZERO_VIOLATION_RULES = new Set([
  'aria-allowed-attr',
  'aria-allowed-role',
  'label-content-name-mismatch',
  'aria-required-children',
  'aria-prohibited-attr',
  'landmark-unique',
  'landmark-no-duplicate-contentinfo',
  'scrollable-region-focusable',
]);

test('the audit covers every state and runs 58 axe cases', () => {
  const ids = STATES.map((s) => s.id);
  expect(new Set(ids).size).toBe(ids.length);
  expect(ids).toHaveLength(EXPECTED_STATES);
  expect(STATES.length * RUNS.filter((r) => r.axe).length).toBe(EXPECTED_AXE_CASES);
  if (process.env.CI) expect(only, 'U1_ONLY must not filter CI audit runs').toBeNull();
});

const only = process.env.U1_ONLY ? new RegExp(process.env.U1_ONLY) : null;

for (const spec of STATES) {
  if (only && !only.test(spec.id)) continue;
  for (const run of RUNS) {
    test(`${spec.id} ${run.theme} ${run.size}`, async ({ page }) => {
      await page.setViewportSize({ width: run.width, height: run.height });
      await page.emulateMedia({ colorScheme: run.theme, reducedMotion: 'reduce' });
      const record: Record<string, unknown> = { state: spec.id, theme: run.theme, size: run.size };
      const errors = await open(page, themed(spec.scenario, run.theme, spec.settings));
      let setupError: unknown;
      try {
        await prepare(page, spec);
        if (run.width < 1280 && spec.pane) await showPane(page, spec.pane);
      } catch (error) {
        setupError = error;
        record.setupError = String(error).slice(0, 400);
      }
      record.pageErrors = errors;
      record.shot = await shot(page, `${spec.id}__${run.theme}__${run.size}`);
      if (run.geo) record.geometry = await geometry(page);
      if (run.axe) {
        const result = await new AxeBuilder({ page })
          .withTags(['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa', 'wcag22aa', 'best-practice'])
          .analyze();
        record.axe = {
          violations: result.violations.map((v) => ({
            id: v.id,
            impact: v.impact,
            help: v.help,
            tags: v.tags.filter((t) => t.startsWith('wcag')),
            count: v.nodes.length,
            nodes: v.nodes.slice(0, 12).map((n) => ({
              target: n.target.join(' '),
              html: n.html.slice(0, 160),
              summary: (n.failureSummary ?? '').slice(0, 300),
            })),
          })),
          incomplete: result.incomplete.map((v) => ({ id: v.id, count: v.nodes.length })),
          passes: result.passes.length,
        };
      }
      saveJson(`${spec.id}__${run.theme}__${run.size}`, record);
      // The record is saved first so a failing case can still be inspected.
      expect(setupError, 'state setup').toBeUndefined();
      expect(errors, 'page errors').toEqual([]);
      if (run.axe) {
        const axe = record.axe as {
          passes: number;
          violations: Array<{
            id: string;
            impact: string | null;
            count: number;
            nodes: Array<{ target: string }>;
          }>;
        };
        expect(axe.passes, 'axe ran').toBeGreaterThan(0);
        const failures = axe.violations.filter(
          (v) => BLOCKING_IMPACTS.has(v.impact ?? '') || ZERO_VIOLATION_RULES.has(v.id),
        );
        expect(
          failures.map(
            (v) =>
              `${v.impact ?? 'unknown'}:${v.id} (${v.count}): ${v.nodes.map((n) => n.target).join(', ')}`,
          ),
          `axe violations in ${spec.id} (${run.theme})`,
        ).toEqual([]);
        const regionCheck = await page.evaluate(() => {
          const nameOf = (el: Element): string => {
            const direct = el.getAttribute('aria-label')?.trim();
            if (direct) return direct;
            const labelledBy = el.getAttribute('aria-labelledby');
            if (labelledBy) {
              return labelledBy
                .split(/\s+/)
                .map((id) => document.getElementById(id)?.textContent?.trim() ?? '')
                .filter(Boolean)
                .join(' ');
            }
            return '';
          };
          const unnamed = Array.from(document.querySelectorAll('[role="region"]'))
            .filter((el) => !nameOf(el))
            .map((el) => `${el.tagName.toLowerCase()}.${el.className}`);
          const panes = [
            ['.media-pane', 'Media'],
            ['.main-area', 'Viewer'],
            ['.enhance-pane', 'Enhance'],
            ['.status-bar', 'Actions'],
          ].map(([selector, expected]) => {
            const el = document.querySelector(selector);
            return {
              selector,
              expected,
              role: el?.getAttribute('role') ?? null,
              name: el ? nameOf(el) : null,
            };
          });
          return { unnamed, panes };
        });
        expect(
          regionCheck.unnamed,
          `unnamed role="region" elements in ${spec.id} (${run.theme})`,
        ).toEqual([]);
        for (const pane of regionCheck.panes) {
          expect(pane.role, `${pane.selector} role in ${spec.id}`).toBe('region');
          expect(pane.name, `${pane.selector} accessible name in ${spec.id}`).toBe(pane.expected);
        }
      }
    });
  }
}
