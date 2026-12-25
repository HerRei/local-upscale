import { expect, test, type Locator, type Page } from '@playwright/test';
import { isCompactLayout, openApp, showPane } from './app';
import type { Scenario } from './fake-host';
import { qwenMac16, sectionClip } from './fixtures';

// T37 layout & reset regression checks across Chromium and WebKit:
// - B2-08: video picture stays clear of overlays at 4:3, portrait, and 880x640 (incl. de)
// - C2-08: Expand "New size" 5-digit fields (20000 px) do not clip digits
// - Zurücksetzen: German Expand Clear fits without overflow/clipping/shrinking inputs and resets state

const MP4_4X3 =
  'data:video/mp4;base64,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';

const MP4_PORTRAIT =
  'data:video/mp4;base64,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';

type Box = { x: number; y: number; width: number; height: number };

const box = async (locator: Locator): Promise<Box> => (await locator.boundingBox())!;

const overlap = (a: Box, b: Box, tol = 0.5): boolean =>
  a.x + tol < b.x + b.width &&
  b.x + tol < a.x + a.width &&
  a.y + tol < b.y + b.height &&
  b.y + tol < a.y + a.height;

const PLAYBACK_NOTE_EN =
  'Compatible playback copy (up to 1280 px per side), made 10 seconds at a time · Move the playhead to preview another part.';
const PLAYBACK_NOTE_DE =
  'Kompatible Wiedergabekopie (bis zu 1280 px pro Seite), jeweils 10 Sekunden am Stück · Bewege den Abspielkopf für einen anderen Ausschnitt.';

const expandScenario = (
  photoSize: { width: number; height: number },
  language: 'en' | 'de' = 'en',
): Scenario => ({
  ...qwenMac16,
  photoSize,
  installed: ['flux2_klein_4b_q4_0', 'flux2_klein_4b_expand', 'localsr_quick_x4_v1'],
  features: [...(qwenMac16.features ?? []), 'edit_mask', 'edit_references', 'edit_expand'],
  settings: {
    edit_model_id: 'flux2_klein_4b_q4_0',
    edit_max_dimension: 512,
    expand: true,
    language,
  },
});

async function showCompactTab(page: Page, index: number): Promise<void> {
  const tabs = page.locator('.compact-nav.pane-tabs button');
  if (await tabs.first().isVisible()) {
    await tabs.nth(index).click();
  }
}

async function openExpand(page: Page, scenario: Scenario): Promise<void> {
  await openApp(page, scenario);
  if (await isCompactLayout(page)) {
    await showCompactTab(page, 2);
  } else {
    await showPane(page, 'enhance');
  }
  const modeRadios = page.locator('[aria-labelledby="edit-mode-label"] button[role="radio"]');
  await expect(modeRadios).toHaveCount(2);
  await modeRadios.nth(1).click();
  await expect(page.locator('#expand-shape')).toBeVisible();
}

test.describe('T37 layout and reset checks (B2-08, C2-08, Zurücksetzen)', () => {
  const videoCases = [
    {
      name: '4:3 finished video at 1440x900 (en)',
      viewport: { width: 1440, height: 900 },
      videoSize: { width: 641, height: 479 },
      fixture: MP4_4X3,
      language: 'en' as const,
      playbackNote: PLAYBACK_NOTE_EN,
      finished: true,
    },
    {
      name: 'portrait finished video at 1440x900 (en)',
      viewport: { width: 1440, height: 900 },
      videoSize: { width: 180, height: 320 },
      fixture: MP4_PORTRAIT,
      language: 'en' as const,
      playbackNote: PLAYBACK_NOTE_EN,
      finished: true,
    },
    {
      name: '16:9 finished video at 880x640 (de)',
      viewport: { width: 880, height: 640 },
      videoSize: { width: 1920, height: 1080 },
      fixture: undefined,
      language: 'de' as const,
      playbackNote: PLAYBACK_NOTE_DE,
      finished: true,
    },
    {
      name: '4:3 finished video at 880x640 (de)',
      viewport: { width: 880, height: 640 },
      videoSize: { width: 641, height: 479 },
      fixture: MP4_4X3,
      language: 'de' as const,
      playbackNote: PLAYBACK_NOTE_DE,
      finished: true,
    },
    {
      name: 'portrait finished video at 880x640 (de)',
      viewport: { width: 880, height: 640 },
      videoSize: { width: 180, height: 320 },
      fixture: MP4_PORTRAIT,
      language: 'de' as const,
      playbackNote: PLAYBACK_NOTE_DE,
      finished: true,
    },
    {
      name: 'portrait source-only video with playback note at 880x640 (de)',
      viewport: { width: 880, height: 640 },
      videoSize: { width: 180, height: 320 },
      fixture: MP4_PORTRAIT,
      language: 'de' as const,
      playbackNote: PLAYBACK_NOTE_DE,
      finished: false,
    },
    {
      name: 'portrait source-only video with wrapped hud and playback note at 1024x700 (de)',
      viewport: { width: 1024, height: 700 },
      videoSize: { width: 180, height: 320 },
      fixture: MP4_PORTRAIT,
      language: 'de' as const,
      playbackNote: PLAYBACK_NOTE_DE,
      finished: false,
    },
  ];

  for (const c of videoCases) {
    test(`B2-08: ${c.name} fits video picture above switch, note, and video bar`, async ({
      page,
    }) => {
      await page.setViewportSize(c.viewport);
      const fixtureMap = c.fixture
        ? {
            original: c.fixture,
            'video-15': c.fixture,
            'video-60': c.fixture,
          }
        : undefined;
      await openApp(page, {
        photos: 0,
        video: true,
        videoSource: !c.finished,
        videoCompare: c.finished,
        videoResultSeconds: c.finished ? 4 : undefined,
        videoSize: c.videoSize,
        playbackFixtureMap: fixtureMap,
        task: 'video',
        playbackNote: c.playbackNote,
        settings: { language: c.language },
      });
      if (await isCompactLayout(page)) {
        await showCompactTab(page, 1);
      } else {
        await showPane(page, 'preview');
      }
      await expect(page.locator('.video-loading')).toHaveCount(0);
      const stage = page.locator('.canvas-well .video-stage');
      const note = page.locator('.canvas-well .playback-note').first();
      const hud = page.locator('.canvas-well .video-hud').first();
      await expect(stage).toBeVisible();
      await expect(note).toBeVisible();
      await expect(hud).toBeVisible();

      const stageBox = await box(stage);
      const noteBox = await box(note);
      const hudBox = await box(hud);
      expect(stageBox.width).toBeGreaterThan(20);
      expect(stageBox.height).toBeGreaterThan(20);
      // Picture must stay strictly above the playback note and the video bar.
      expect(
        overlap(stageBox, noteBox),
        `video stage ${JSON.stringify(stageBox)} overlaps playback note ${JSON.stringify(noteBox)}`,
      ).toBe(false);
      expect(
        stageBox.y + stageBox.height,
        `video stage bottom (${stageBox.y + stageBox.height}) should be <= note top (${noteBox.y})`,
      ).toBeLessThanOrEqual(noteBox.y + 0.5);
      expect(
        overlap(stageBox, hudBox),
        `video stage ${JSON.stringify(stageBox)} overlaps video hud ${JSON.stringify(hudBox)}`,
      ).toBe(false);
      expect(
        overlap(noteBox, hudBox),
        `playback note ${JSON.stringify(noteBox)} overlaps video hud ${JSON.stringify(hudBox)}`,
      ).toBe(false);

      if (c.finished) {
        const pill = page.locator('.canvas-well .comparison-view-pill');
        await expect(pill).toBeVisible();
        const pillBox = await box(pill);
        expect(
          overlap(stageBox, pillBox),
          `video stage ${JSON.stringify(stageBox)} overlaps view switch ${JSON.stringify(pillBox)}`,
        ).toBe(false);
        expect(
          overlap(noteBox, pillBox),
          `playback note ${JSON.stringify(noteBox)} overlaps view switch ${JSON.stringify(pillBox)}`,
        ).toBe(false);
        expect(
          overlap(pillBox, hudBox),
          `view switch ${JSON.stringify(pillBox)} overlaps video hud ${JSON.stringify(hudBox)}`,
        ).toBe(false);
      }
    });
  }

  const expandCases = [
    {
      name: '20000x200 panorama in English at 880x640',
      viewport: { width: 880, height: 640 },
      photoSize: { width: 20000, height: 200 },
      language: 'en' as const,
      clearText: 'Clear',
      targetWidth: '25000',
    },
    {
      name: '20000x200 panorama in German at 880x640',
      viewport: { width: 880, height: 640 },
      photoSize: { width: 20000, height: 200 },
      language: 'de' as const,
      clearText: 'Zurücksetzen',
      targetWidth: '25000',
    },
    {
      name: '20000x200 panorama in German at 1024x700',
      viewport: { width: 1024, height: 700 },
      photoSize: { width: 20000, height: 200 },
      language: 'de' as const,
      clearText: 'Zurücksetzen',
      targetWidth: '25000',
    },
    {
      name: '20000x200 panorama in German at 1440x900',
      viewport: { width: 1440, height: 900 },
      photoSize: { width: 20000, height: 200 },
      language: 'de' as const,
      clearText: 'Zurücksetzen',
      targetWidth: '25000',
    },
    {
      name: '200x20000 portrait panorama in German at 880x640',
      viewport: { width: 880, height: 640 },
      photoSize: { width: 200, height: 20000 },
      language: 'de' as const,
      clearText: 'Zurücksetzen',
      targetWidth: '260',
    },
    {
      name: '4:3 photo (1600x1200) in German at 880x640',
      viewport: { width: 880, height: 640 },
      photoSize: { width: 1600, height: 1200 },
      language: 'de' as const,
      clearText: 'Zurücksetzen',
      targetWidth: '2000',
    },
  ];

  for (const c of expandCases) {
    test(`C2-08 & Zurücksetzen: ${c.name}`, async ({ page }) => {
      await page.setViewportSize(c.viewport);
      await openExpand(page, expandScenario(c.photoSize, c.language));

      const pane = page.locator('.enhance-pane').first();
      const control = page.locator('.expand-row .expand-control').nth(1);
      const fields = control.locator('input.expand-field');
      const widthInput = fields.nth(0);
      const heightInput = fields.nth(1);
      const clearBtn = control.locator('button.expand-clear');

      await expect(widthInput).toHaveValue(String(c.photoSize.width));
      await expect(heightInput).toHaveValue(String(c.photoSize.height));
      await expect(clearBtn).toHaveText(c.clearText);
      await expect(clearBtn).toBeDisabled();

      const paneBox = await box(pane);
      const widthBox = await box(widthInput);
      const heightBox = await box(heightInput);
      const clearBox = await box(clearBtn);

      // Nothing clips outside the Enhance pane or viewport.
      expect(clearBox.x + clearBox.width).toBeLessThanOrEqual(paneBox.x + paneBox.width + 0.5);
      expect(clearBox.x + clearBox.width).toBeLessThanOrEqual(c.viewport.width + 0.5);
      expect(widthBox.x + widthBox.width).toBeLessThanOrEqual(paneBox.x + paneBox.width + 0.5);
      expect(heightBox.x + heightBox.width).toBeLessThanOrEqual(paneBox.x + paneBox.width + 0.5);

      // Controls do not overlap each other.
      expect(overlap(widthBox, heightBox)).toBe(false);
      expect(overlap(heightBox, clearBox)).toBe(false);
      expect(overlap(widthBox, clearBox)).toBe(false);

      // Clear button text does not clip horizontally.
      const clearFits = await clearBtn.evaluate((el) => el.scrollWidth <= el.clientWidth + 1);
      expect(clearFits, `"${c.clearText}" text clipped`).toBe(true);

      // Five-digit width/height fields must not clip their value text.
      for (const [label, input] of [
        ['width', widthInput],
        ['height', heightInput],
      ] as const) {
        const metrics = await input.evaluate((el: HTMLInputElement) => {
          const style = getComputedStyle(el);
          const canvas = document.createElement('canvas');
          const ctx = canvas.getContext('2d')!;
          ctx.font = `${style.fontWeight} ${style.fontSize} ${style.fontFamily}`;
          const textWidth = ctx.measureText(el.value).width;
          const pad = parseFloat(style.paddingLeft) + parseFloat(style.paddingRight);
          const border = parseFloat(style.borderLeftWidth) + parseFloat(style.borderRightWidth);
          const boxWidth = el.getBoundingClientRect().width;
          // Account for spin-button reservation (~18px in Chromium/WebKit number inputs).
          const spinReserve = el.value.length >= 5 ? 18 : 0;
          return {
            value: el.value,
            scrollWidth: el.scrollWidth,
            clientWidth: el.clientWidth,
            availableForText: boxWidth - border - pad - spinReserve,
            textWidth,
          };
        });
        expect(
          metrics.scrollWidth,
          `${label} input (${metrics.value}) scrollWidth ${metrics.scrollWidth} > clientWidth ${metrics.clientWidth}`,
        ).toBeLessThanOrEqual(metrics.clientWidth + 1);
        if (metrics.value.length >= 5) {
          expect(
            metrics.availableForText,
            `${label} 5-digit value "${metrics.value}" (${metrics.textWidth.toFixed(1)}px) does not fit inside clientWidth ${metrics.clientWidth}px (available ${metrics.availableForText.toFixed(1)}px)`,
          ).toBeGreaterThanOrEqual(metrics.textWidth);
        }
      }

      // Edit width, verify Zurücksetzen / Clear enables and resets cleanly back to original size.
      await widthInput.fill(c.targetWidth);
      await widthInput.press('Enter');
      await expect(widthInput).toHaveValue(c.targetWidth);
      await expect(clearBtn).toBeEnabled();
      await clearBtn.click();
      await expect(widthInput).toHaveValue(String(c.photoSize.width));
      await expect(heightInput).toHaveValue(String(c.photoSize.height));
      await expect(page.locator('#expand-shape')).toHaveValue('free');
      await expect(clearBtn).toBeDisabled();
    });
  }
});

test.describe('T30 section preview loading and seek reliability', () => {
  test('section handles land at section end and section comparison clears loading overlay', async ({
    page,
  }) => {
    await openApp(page, sectionClip);
    await showPane(page, 'enhance');
    await page.getByRole('button', { name: 'Not now' }).click();
    await expect(page.locator('.foot-cost .foot-cost-value')).toBeVisible();
    await page.getByRole('checkbox', { name: 'Temporal denoise', exact: true }).check();
    await showPane(page, 'preview');
    await expect(page.locator('.video-loading')).toHaveCount(0);

    const previewButton = page.locator('.status-bar .foot-preview-btn');
    await previewButton.click();
    await page.getByRole('slider', { name: 'Section start' }).focus();
    await page.keyboard.press('Shift+ArrowRight');
    await page.getByRole('slider', { name: 'Section end' }).focus();
    await page.keyboard.press('Shift+ArrowLeft');
    await expect(previewButton).toHaveAccessibleName(/^Preview · about \d+ s$/);

    // Wait for the source video seek to settle and confirm the playhead landed at section end (~3 s),
    // not stuck back at section start (1 s).
    await page.evaluate(
      () =>
        new Promise<void>((done, fail) => {
          const started = performance.now();
          const poll = () => {
            const videos = [...document.querySelectorAll<HTMLVideoElement>('video')];
            if (videos.length > 0 && videos.every((v) => v.paused && !v.seeking && v.readyState >= 2))
              done();
            else if (performance.now() - started > 10_000)
              fail(new Error('source video seek did not settle'));
            else setTimeout(poll, 50);
          };
          poll();
        }),
    );
    const scrubber = page.getByRole('slider', { name: 'Video position' });
    expect(Number(await scrubber.inputValue())).toBeGreaterThanOrEqual(2.5);

    // Run section preview and confirm comparison clears `.video-loading` cleanly.
    await previewButton.click();
    await expect(
      page
        .getByRole('radiogroup', { name: 'Comparison view' })
        .getByRole('radio', { name: 'Split' }),
    ).toBeEnabled();
    await expect(page.locator('.video-loading')).toHaveCount(0);
    await page.getByRole('button', { name: 'Pause comparison' }).click();
    await scrubber.fill('1');
    await expect.poll(async () => Number(await scrubber.inputValue())).toBeCloseTo(1, 1);
  });
});
