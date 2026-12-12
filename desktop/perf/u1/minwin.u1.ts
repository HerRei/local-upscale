// The smallest window the app allows (tauri.conf.json minWidth 880, minHeight 640) at the
// largest text size it offers (125 %): screenshots and the geometry pass.
import { expect, test } from '@playwright/test';
import { geometry, open, saveJson, shot, themed } from './lib';
import { STATES, prepare, showPane } from './states';

const PICK = [
  '02-queue',
  '07-sheet-output',
  '09-popover-fix',
  '13-running',
  '15-errors',
  '19-tape-video',
  '04-compare-split',
];

test('min window covers every picked state', () => {
  expect(
    STATES.filter((s) => PICK.includes(s.id))
      .map((s) => s.id)
      .sort(),
  ).toEqual([...PICK].sort());
});

for (const spec of STATES.filter((s) => PICK.includes(s.id))) {
  test(`min window 880x640 at 125 % ${spec.id}`, async ({ page }) => {
    await page.setViewportSize({ width: 880, height: 640 });
    const errors = await open(
      page,
      themed(spec.scenario, 'dark', { ...(spec.settings ?? {}), interface_scale: 125 }),
    );
    const record: Record<string, unknown> = { state: spec.id, size: '880x640@125' };
    await prepare(page, spec);
    if (spec.pane) await showPane(page, spec.pane);
    record.shot = await shot(page, `min-${spec.id}__dark__880x640-125`);
    record.geometry = await geometry(page);
    saveJson(`min-${spec.id}`, record);
    expect(errors, 'page errors').toEqual([]);
  });
}
