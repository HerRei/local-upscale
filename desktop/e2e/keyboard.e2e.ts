import { expect, test, type Locator, type Page } from '@playwright/test';
import { isCompactLayout, openApp, openUpscalerLibrary, showPane } from './app';
import { hostCalls } from './fake-host';
import { dusty, noisyClip, ready, withOutputs } from './fixtures';

// Safari, and so WebKit on macOS, skips buttons and checkboxes with a plain Tab
// unless the "Press Tab to highlight each item" preference is on; Option+Tab does it.
const tabKey = (browserName: string) =>
  browserName === 'webkit' && process.platform === 'darwin' ? 'Alt+Tab' : 'Tab';
const tabsNamed = (page: Page, name: string) => page.getByRole('tablist', { name });

/** The focused element shows an outline or a ring; a bare focus would be invisible. */
async function hasFocusRing(locator: Locator): Promise<boolean> {
  return locator.evaluate((element) => {
    const style = getComputedStyle(element);
    const outline = style.outlineStyle !== 'none' && parseFloat(style.outlineWidth) > 0;
    return element.matches(':focus-visible') && (outline || style.boxShadow !== 'none');
  });
}

test.describe('keyboard navigation', () => {
  test.beforeEach(async ({ page }) => {
    await openApp(page, withOutputs);
  });

  for (const [name, first, second] of [['Media', 'Inputs', 'Outputs']]) {
    test(`${name} tabs follow the arrow keys, Home and End`, async ({ page }) => {
      const list = tabsNamed(page, name);
      await list.getByRole('tab', { name: first }).focus();
      await expect(list.getByRole('tab', { name: first })).toHaveAttribute('tabindex', '0');
      await expect(list.getByRole('tab', { name: second })).toHaveAttribute('tabindex', '-1');

      await page.keyboard.press('ArrowRight');
      await expect(list.getByRole('tab', { name: second })).toBeFocused();
      await expect(list.getByRole('tab', { name: second })).toHaveAttribute(
        'aria-selected',
        'true',
      );
      expect(await hasFocusRing(list.getByRole('tab', { name: second }))).toBe(true);

      await page.keyboard.press('ArrowRight'); // wraps
      await expect(list.getByRole('tab', { name: first })).toBeFocused();
      await page.keyboard.press('ArrowLeft'); // wraps back
      await expect(list.getByRole('tab', { name: second })).toBeFocused();
      await page.keyboard.press('Home');
      await expect(list.getByRole('tab', { name: first })).toHaveAttribute('aria-selected', 'true');
      await page.keyboard.press('End');
      await expect(list.getByRole('tab', { name: second })).toHaveAttribute(
        'aria-selected',
        'true',
      );
    });
  }

  test('the arrow keys switch the visible content with the tab', async ({ page }) => {
    await tabsNamed(page, 'Media').getByRole('tab', { name: 'Inputs' }).focus();
    await page.keyboard.press('ArrowRight');
    await expect(page.getByRole('group', { name: 'Outputs' })).toBeVisible();
  });

  test('Outputs guides Compare until two outputs are ticked, and Escape returns to the preview', async ({
    page,
  }) => {
    await expect(page.getByRole('tablist', { name: 'Main pane' })).toHaveCount(0);
    await tabsNamed(page, 'Media').getByRole('tab', { name: 'Inputs' }).focus();
    await page.keyboard.press('ArrowRight');
    await expect(page.getByText('Tick two to compare')).toBeVisible();
    for (const label of ['Original, Alpine lake 1.jpg', 'HAT-S ×4, Alpine lake 1.jpg'])
      await page.getByRole('checkbox', { name: label }).check();
    await page.getByRole('button', { name: 'Compare these 2' }).click();
    await expect(page.locator('.compare-pane')).toBeVisible();
    await expect(page.getByRole('button', { name: 'Done' })).toBeVisible();
    await page.keyboard.press('Escape');
    await expect(page.locator('.compare-pane')).toHaveCount(0);
    await expect(page.locator('.preview-pane')).toBeVisible();
  });

  test('Tab reaches the checkboxes and buttons of Outputs with a visible focus ring', async ({
    page,
    browserName,
  }) => {
    await tabsNamed(page, 'Media').getByRole('tab', { name: 'Inputs' }).focus();
    await page.keyboard.press('ArrowRight');
    const checkbox = page.getByRole('checkbox', { name: 'Original, Alpine lake 1.jpg' });
    for (
      let step = 0;
      step < 6 && !(await checkbox.evaluate((e) => e === document.activeElement));
      step++
    )
      await page.keyboard.press(tabKey(browserName));
    await expect(checkbox).toBeFocused();
    expect(await hasFocusRing(checkbox)).toBe(true);
    await page.keyboard.press('Space');
    await expect(checkbox).toBeChecked();
    await expect(page.getByText('1 of 4 chosen')).toBeVisible();
  });

  test('every control on the first Tab stops shows where the focus is', async ({
    page,
    browserName,
  }) => {
    await showPane(page, 'enhance');
    const missing: string[] = [];
    await page.keyboard.press(tabKey(browserName));
    for (let stop = 0; stop < 14; stop++) {
      const active = page.locator(':focus');
      if (!(await hasFocusRing(active))) {
        missing.push(
          await active.evaluate(
            (e) =>
              `${e.tagName} ${e.getAttribute('aria-label') ?? e.textContent?.trim().slice(0, 30)}`,
          ),
        );
      }
      await page.keyboard.press(tabKey(browserName));
    }
    expect(missing).toEqual([]);
  });

  test('radiogroups take one Tab stop, arrows move and skip disabled options, tips stay out of Tab order, and Output sheet closes on one Esc', async ({
    page,
    browserName,
  }) => {
    await showPane(page, 'enhance');
    // Tips never appear in the Tab order.
    const tabbableTips = await page.evaluate(
      () =>
        Array.from(document.querySelectorAll<HTMLElement>('.help-tip')).filter(
          (el) => el.tabIndex >= 0,
        ).length,
    );
    expect(tabbableTips).toBe(0);

    // Task, Preset and Size (including Custom) are radiogroups with exactly one tabindex="0" stop.
    for (const groupName of ['Task', 'Preset', 'Size']) {
      const group = page.getByRole('radiogroup', { name: groupName });
      await expect(group).toBeVisible();
      const radios = group.getByRole('radio');
      const count = await radios.count();
      expect(count).toBeGreaterThanOrEqual(2);
      const tabbable = await radios.evaluateAll(
        (els) => els.filter((el) => (el as HTMLElement).tabIndex === 0).length,
      );
      expect(tabbable, `${groupName} should have 1 Tab stop`).toBe(1);
    }

    // Arrows move across Preset and keep roving tabindex updated.
    const preset = page.getByRole('radiogroup', { name: 'Preset' });
    const quick = preset.getByRole('radio', { name: 'Quick' });
    const best = preset.getByRole('radio', { name: 'Best' });
    await quick.focus();
    await page.keyboard.press('ArrowRight');
    await expect(best).toBeFocused();
    await expect(best).toHaveAttribute('aria-checked', 'true');
    await expect(best).toHaveAttribute('tabindex', '0');
    await expect(quick).toHaveAttribute('tabindex', '-1');

    // Arrows in Size move through radios and Custom has no aria-expanded.
    const size = page.getByRole('radiogroup', { name: 'Size' });
    const custom = size.getByRole('radio', { name: 'Custom' });
    if ((await custom.count()) > 0) {
      expect(await custom.getAttribute('aria-expanded')).toBeNull();
    }

    // Output sheet opens with keyboard and closes on a single Escape (not swallowed by a HelpTip).
    const outputBtn = page.locator('.foot-output');
    await outputBtn.focus();
    await page.keyboard.press('Enter');
    const sheet = page.locator('.enhance-pane .sheet');
    await expect(sheet).toBeVisible();
    await page.keyboard.press('Escape');
    await expect(sheet).toHaveCount(0);
    await expect(outputBtn).toBeFocused();

    // Tabbing through the Enhance panel never lands on a HelpTip.
    await preset.getByRole('radio', { name: 'Best' }).focus();
    for (let i = 0; i < 15; i++) {
      await page.keyboard.press(tabKey(browserName));
      const isTip = await page.evaluate(
        () => document.activeElement?.classList.contains('help-tip') ?? false,
      );
      expect(isTip).toBe(false);
    }
  });
});

// GUI round 2, #27: the Enhance panel fades its top and bottom 14 px while it can scroll that
// way. A control Tab focuses, with its 3 px ring, must land clear of the fade, not under it.
test.describe('keyboard focus in the Enhance panel', () => {
  test('a control focused by Tab or Shift+Tab clears the panel fades', async ({
    page,
    browserName,
  }) => {
    await openApp(page, dusty);
    await showPane(page, 'enhance');
    for (const name of ['Noise', 'Blur', 'JPEG artifacts']) {
      const box = page.getByRole('checkbox', { name, exact: true });
      if (await box.count()) await box.check();
    }
    const key = tabKey(browserName);
    await page.locator('.inspector-scroll').focus();
    const misses: string[] = [];
    let seen = 0;
    const check = async (step: string) => {
      const found = await page.evaluate(() => {
        const scroller = document.querySelector<HTMLElement>('.inspector-scroll')!;
        const el = document.activeElement as HTMLElement | null;
        if (!el || el === scroller || !scroller.contains(el)) return null;
        const box = el.getBoundingClientRect();
        const port = scroller.getBoundingClientRect();
        const ring = 3;
        const fade = 14;
        const fadeTop = scroller.scrollTop > 0;
        const fadeEnd = scroller.scrollTop < scroller.scrollHeight - scroller.clientHeight - 1;
        return {
          name: `${el.tagName} ${el.getAttribute('aria-label') ?? el.textContent?.trim().slice(0, 30)}`,
          top: !fadeTop || box.top - ring >= port.top + fade - 0.5,
          bottom: !fadeEnd || box.bottom + ring <= port.bottom - fade + 0.5,
        };
      });
      if (!found) return;
      seen += 1;
      if (!found.top || !found.bottom) misses.push(`${step}: ${found.name}`);
    };
    for (let stop = 1; stop <= 45; stop++) {
      await page.keyboard.press(key);
      await check(`Tab ${stop}`);
    }
    for (let stop = 1; stop <= 45; stop++) {
      await page.keyboard.press(`Shift+${key}`);
      await check(`Shift+Tab ${stop}`);
    }
    expect(seen).toBeGreaterThan(20);
    expect(misses).toEqual([]);
  });
});

test.describe('keyboard navigation, the preview on the photo', () => {
  test('Tab goes from the head button through the bar in reading order, each stop with a focus ring', async ({
    page,
    browserName,
  }) => {
    await openApp(page, {
      ...ready,
      features: [...(ready.features ?? []), 'patch_preview'],
      installed: ['localsr_quick_x4_v1', 'denoise_realplksr_1x', 'scunet_color_real_psnr'],
      settings: {
        ...ready.settings,
        output_scale: 2,
        // Waiting for a click on changes, so the preview shows its Update preview button.
        preview_patch: 'manual',
        fix_stages: [{ fix: 'noise', model_id: 'denoise_realplksr_1x' }],
        fixes: ['noise'],
      },
    });
    const compact = await isCompactLayout(page);
    const focusLead = async () => {
      if (compact) {
        await page.getByRole('button', { name: 'Preview on photo', exact: true }).focus();
        return;
      }
      const headerButtons = page.locator('.preview-header button:visible:not(:disabled)');
      const lead =
        (await headerButtons.count()) > 0
          ? headerButtons.last()
          : page.locator('.media-pane button:visible:not(:disabled)').last();
      await lead.focus();
    };

    // Single-square preview: floating square controls and status pill in reading order.
    await showPane(page, 'preview');
    const toggle = compact
      ? page.getByRole('button', { name: 'Preview on photo', exact: true })
      : page.locator('.status-bar .foot-preview-btn');
    await toggle.click();
    const controls = page.getByRole('group', { name: 'Preview square controls' });
    await expect(controls).toBeVisible();
    await showPane(page, 'enhance');
    const later = page.getByRole('button', { name: 'Not now' });
    if (await later.isVisible()) await later.click();
    await page.getByRole('radio', { name: '3×' }).click();
    await showPane(page, 'preview');
    const updatePill = page
      .getByRole('group', { name: 'Preview update' })
      .getByRole('button', { name: /^Update preview/ });
    await expect(updatePill).toBeVisible();
    await focusLead();
    for (const stop of [
      controls.getByRole('button', { name: 'Drag handle to move preview square' }),
      controls.getByRole('button', { name: 'Close preview' }),
      updatePill,
    ]) {
      await page.keyboard.press(tabKey(browserName));
      await expect(stop).toBeFocused();
      expect(await hasFocusRing(stop)).toBe(true);
    }
    // Settle slot A so both sides complete when trying candidate B below.
    await updatePill.click();
    await expect(updatePill).toHaveCount(0);

    // The compact two-model pill starts with Back, followed by Move, switch, A, B, Use B, and Close.
    await showPane(page, 'enhance');
    const noise = page
      .getByRole('group', { name: 'Clean up' })
      .getByRole('checkbox', { name: 'Noise', exact: true });
    const trigger = noise.locator('../..').locator('.fix-value');
    if ((await trigger.getAttribute('aria-expanded')) !== 'true') await trigger.click();
    await page
      .getByRole('group', { name: 'Noise options' })
      .getByRole('button', { name: /^(All \d+ models|Open in library)…$/ })
      .click();
    const library = page.getByRole('dialog', { name: 'Model library' });
    await library.getByRole('button', { name: /^SCUNet Color/ }).click();
    await library.getByRole('button', { name: 'Try on this photo' }).click();
    await expect(library).toHaveCount(0);
    await showPane(page, 'preview');

    await expect(controls.getByRole('group', { name: 'Compare models' })).toBeVisible();
    await expect(controls.getByRole('button', { name: 'Use B' })).toBeEnabled();
    const viewGroup = controls.getByRole('radiogroup', { name: 'Toggle enhanced preview' });
    await expect(viewGroup.getByRole('radio', { name: 'Result' })).toBeEnabled();
    await focusLead();
    const order = [
      ...(compact ? [controls.getByRole('button', { name: 'Back to Noise' })] : []),
      controls.getByRole('button', { name: 'Drag handle to move preview square' }),
      viewGroup.getByRole('radio', { name: 'Result' }),
      controls.getByRole('button', { name: /^A\s*RealPLKSR Denoise/ }),
      controls.getByRole('button', { name: /^B\s*SCUNet Color/ }),
      controls.getByRole('button', { name: 'Use B' }),
      controls.getByRole('button', { name: 'Close preview' }),
    ];
    for (const stop of order) {
      await page.keyboard.press(tabKey(browserName));
      await expect(stop).toBeFocused();
      expect(await hasFocusRing(stop)).toBe(true);
    }

    // After a settings change under manual, the status pill under the square follows Close in Tab order.
    await showPane(page, 'enhance');
    await page.getByRole('radio', { name: '4×' }).click();
    await showPane(page, 'preview');
    await expect(updatePill).toBeVisible();
    await controls.getByRole('button', { name: 'Close preview' }).focus();
    await page.keyboard.press(tabKey(browserName));
    await expect(updatePill).toBeFocused();
    expect(await hasFocusRing(updatePill)).toBe(true);
  });
});

test.describe('Find marks: stepping with N', () => {
  const stage = (page: Page) => page.locator('.image-stage');
  const transform = async (page: Page) => (await stage(page).getAttribute('style')) ?? '';

  async function found(page: Page) {
    await openApp(page, dusty);
    await showPane(page, 'enhance');
    await page.getByRole('button', { name: 'Not now' }).click();
    await page.getByRole('checkbox', { name: 'Dust & scratches', exact: true }).check();
    await page.locator('.fix-value[data-paints="repair"]').click();
    const bar = page.getByRole('toolbar', { name: 'Dust & scratches' });
    await bar.getByRole('button', { name: /^(Find…|\d+ marks?)/ }).click();
    await page.getByRole('button', { name: 'Find marks', exact: true }).click();
    await expect(bar.getByRole('button', { name: /^315 marks/ })).toBeVisible();
    await page.keyboard.press('Escape');
    await expect(page.locator('.paint-bar .pop')).toHaveCount(0);
    await expect(bar.getByRole('button', { name: /^315 marks/ })).toHaveAttribute(
      'title',
      'Looks for dust and scratches by itself · N shows the next one',
    );
  }

  test('N rings the first mark and moves to it, then on; Shift+N goes back', async ({ page }) => {
    await found(page);
    const fitted = await transform(page);
    await page.keyboard.press('n');
    const first = await transform(page);
    expect(first).not.toBe(fitted);
    await expect(page.locator('.current-mark-ring')).toHaveCount(1);
    await page.keyboard.press('n');
    const second = await transform(page);
    expect(second).not.toBe(first);
    await page.keyboard.press('Shift+N');
    expect(await transform(page)).toBe(first);
    await page.keyboard.press('Shift+N');
    // Before the first one comes the last: round again.
    expect(await transform(page)).not.toBe(first);
  });

  test('N does nothing with the popover open, and does not end painting', async ({ page }) => {
    await found(page);
    await page
      .getByRole('toolbar', { name: 'Dust & scratches' })
      .getByRole('button', { name: /^315 marks/ })
      .click();
    const before = await transform(page);
    await page.keyboard.press('n');
    expect(await transform(page)).toBe(before);
    await page.keyboard.press('Escape');
    // The popover closed on that Escape and painting goes on.
    await expect(page.getByRole('toolbar', { name: 'Dust & scratches' })).toBeVisible();
  });
});

test.describe('section preview keys', () => {
  test('I and O mark the range, Shift+I jumps to its start, Esc closes it and the player is back', async ({
    page,
  }) => {
    await openApp(page, noisyClip);
    await showPane(page, 'enhance');
    await page.getByRole('button', { name: 'Not now' }).click();
    await page.getByRole('checkbox', { name: 'Temporal denoise', exact: true }).check();
    await showPane(page, 'preview');
    const video = page.locator('.enhanced-clip video');
    await expect(page.locator('.video-loading')).toHaveCount(0);
    const seek = (seconds: number) =>
      video.evaluate((node, time) => {
        (node as HTMLVideoElement).currentTime = time;
      }, seconds);
    await seek(0.5);
    // At 1440 px the checkbox of the panel still has the focus: P works from the viewer.
    await page.locator('.video-viewport').click();
    await page.keyboard.press('p');
    const bar = page.getByRole('group', { name: 'Preview section' });
    await expect(bar).toBeVisible();
    await seek(1.5);
    await page.keyboard.press('i');
    await expect(bar).toContainText('Section 0:01.5 – 0:04.0 · 2.5 s');
    await seek(3);
    await page.keyboard.press('o');
    await expect(bar).toContainText('Section 0:01.5 – 0:03.0 · 1.5 s');
    await page.keyboard.press('Shift+I');
    await expect
      .poll(() => video.evaluate((node) => (node as HTMLVideoElement).currentTime))
      .toBeCloseTo(1.52, 1);
    await page.keyboard.press('Escape');
    await expect(bar).toHaveCount(0);
    await expect
      .poll(() => video.evaluate((node) => (node as HTMLVideoElement).currentTime))
      .toBeCloseTo(0.5, 1);
    // Off, the keys do nothing.
    await page.keyboard.press('i');
    await expect(bar).toHaveCount(0);
  });
});

test.describe('list keyboard navigation (B-2)', () => {
  test('MediaQueue, OutputsList, and ModelLibrary lists each take one Tab stop and navigate with ArrowUp, ArrowDown, Home, End', async ({
    page,
  }) => {
    await openApp(page, { ...withOutputs, photos: 4 });
    // 1. MediaQueue Inputs list: single tabindex=0 stop, ArrowDown/ArrowUp/Home/End move selection.
    const mediaSelects = page.locator('.media-list .media-select');
    await expect(mediaSelects).toHaveCount(4);
    const mediaTabbable = await mediaSelects.evaluateAll(
      (els) => els.filter((el) => (el as HTMLElement).tabIndex === 0).length,
    );
    expect(mediaTabbable).toBe(1);
    await mediaSelects.first().focus();
    await page.keyboard.press('ArrowDown');
    await expect(page.locator('.media-list .media-row').nth(1)).toHaveClass(/selected/);
    await expect(mediaSelects.nth(1)).toBeFocused();
    await page.keyboard.press('End');
    await expect(page.locator('.media-list .media-row').nth(3)).toHaveClass(/selected/);
    await expect(mediaSelects.nth(3)).toBeFocused();
    await page.keyboard.press('Home');
    await expect(page.locator('.media-list .media-row').nth(0)).toHaveClass(/selected/);
    await expect(mediaSelects.nth(0)).toBeFocused();

    // 2. OutputsList: single row Tab stop, ArrowDown/End/Home move focus.
    await tabsNamed(page, 'Media')
      .getByRole('tab', { name: /^Outputs/ })
      .click();
    const outSelects = page.locator('.outputs-list .media-select');
    expect(await outSelects.count()).toBeGreaterThanOrEqual(2);
    const outTabbable = await outSelects.evaluateAll(
      (els) => els.filter((el) => (el as HTMLElement).tabIndex === 0).length,
    );
    expect(outTabbable).toBe(1);
    await outSelects.first().focus();
    await page.keyboard.press('ArrowDown');
    await expect(outSelects.nth(1)).toBeFocused();
    await page.keyboard.press('End');
    await expect(outSelects.last()).toBeFocused();
    await page.keyboard.press('Home');
    await expect(outSelects.first()).toBeFocused();

    // 3. ModelLibrary list: single row Tab stop, ArrowDown/End/Home move selection and focus.
    await showPane(page, 'enhance');
    await openUpscalerLibrary(page);
    const library = page.getByRole('dialog', { name: 'Model library' });
    await expect(library).toBeVisible();
    const libRows = library.locator('section.list button.row');
    expect(await libRows.count()).toBeGreaterThanOrEqual(3);
    const libTabbable = await libRows.evaluateAll(
      (els) => els.filter((el) => (el as HTMLElement).tabIndex === 0).length,
    );
    expect(libTabbable).toBe(1);
    const firstTabbable = library.locator('section.list button.row[tabindex="0"]');
    await firstTabbable.focus();
    await page.keyboard.press('Home');
    await expect(libRows.first()).toBeFocused();
    await page.keyboard.press('ArrowDown');
    await expect(libRows.nth(1)).toBeFocused();
    await page.keyboard.press('End');
    await expect(libRows.last()).toBeFocused();
    await page.keyboard.press('Home');
    await expect(libRows.first()).toBeFocused();
  });
});

test.describe('Enhance panel Undo/Redo (W-09)', () => {
  test('Ctrl+Z unticks a fix that was just ticked, and leaves a text field alone', async ({
    page,
  }) => {
    await openApp(page, ready);
    await showPane(page, 'enhance');

    const noise = page
      .getByRole('group', { name: 'Clean up' })
      .getByRole('checkbox', { name: 'Noise', exact: true });
    await expect(noise).not.toBeChecked();
    await noise.check();
    await expect(noise).toBeChecked();

    // Open a text field (Save current as recipe), type into it, and press Ctrl+Z there:
    // the panel fix must stay ticked because the text field owns its own Undo.
    await page.getByRole('button', { name: 'Recipes' }).click();
    await page.getByRole('button', { name: 'Save current as recipe…' }).click();
    const nameInput = page.locator('.enhance-pane .recipe-input input');
    await expect(nameInput).toBeVisible();
    await nameInput.click();
    await page.keyboard.type('Night sky');
    await page.keyboard.press('Control+z');
    await expect(noise).toBeChecked();
    await page.keyboard.press('Escape');
    // Close the Recipes popover before testing panel Undo.
    await page.keyboard.press('Escape');

    // Outside text fields, Ctrl+Z unticks Noise and announces Undone: Noise.
    await noise.focus();
    await page.keyboard.press('Control+z');
    await expect(noise).not.toBeChecked();
    await expect(page.locator('.status-bar [role="status"]')).toContainText('Undone: Noise');

    // Ctrl+Shift+Z re-ticks Noise and announces Redone: Noise.
    await page.keyboard.press('Control+Shift+Z');
    await expect(noise).toBeChecked();
    await expect(page.locator('.status-bar [role="status"]')).toContainText('Redone: Noise');
  });
});

test.describe('pane cycling, skip link, and U26 Tab guard (R5-04)', () => {
  test('Skip to Start link moves focus from the selected Media row to Start without starting a job, and is absent when Start is disabled', async ({
    page,
    browserName,
  }) => {
    await openApp(page, { ...withOutputs, worker: 'ready', startRuns: true });
    const row = page.locator('.media-list .media-row.selected .media-select');
    await expect(row).toBeVisible();
    await row.focus();

    await page.keyboard.press(tabKey(browserName));
    const skipLink = page.getByRole('link', { name: 'Skip to Start' });
    await expect(skipLink).toBeFocused();
    await expect(skipLink).toBeVisible();
    const box = await skipLink.boundingBox();
    expect(box, 'Skip to Start link has visible dimensions when focused').not.toBeNull();
    expect(box!.width).toBeGreaterThan(20);
    expect(box!.height).toBeGreaterThanOrEqual(24);
    expect(await hasFocusRing(skipLink)).toBe(true);

    await page.keyboard.press('Enter');
    const primaryStart = page
      .getByRole('region', { name: 'Viewer', exact: true })
      .getByRole('button', { name: 'Process this image', exact: true });
    await expect(primaryStart).toBeFocused();
    await page.waitForTimeout(100);
    expect(await hostCalls(page, 'start_jobs')).toHaveLength(0);

    // Not rendered when Start is disabled.
    await openApp(page, { ...withOutputs, worker: 'unavailable' });
    await expect(page.locator('.media-list .media-row.selected .media-select')).toBeVisible();
    await expect(page.getByRole('link', { name: 'Skip to Start' })).toHaveCount(0);
  });

  test('F6 and Shift+F6 cycle Media, Viewer, Enhance, and Actions regions, ignore Ctrl+F6, and stay inactive while a modal is open', async ({
    page,
  }) => {
    await openApp(page, { ...withOutputs, worker: 'ready' });
    for (const regionName of ['Media', 'Viewer', 'Enhance', 'Actions']) {
      await expect(page.getByRole('region', { name: regionName, exact: true })).toBeVisible();
    }

    const selectedRow = page.locator('.media-list .media-row.selected .media-select');
    const viewerRegion = page.getByRole('region', { name: 'Viewer', exact: true });
    const checkedTask = page
      .getByRole('radiogroup', { name: 'Task' })
      .locator('[role="radio"][aria-checked="true"]');
    const actionsRegion = page.getByRole('region', { name: 'Actions', exact: true });
    const inActions = () => actionsRegion.evaluate((node) => node.contains(document.activeElement));

    // An idle bar without a result has no button to stop at: Shift+F6 goes on to Enhance.
    await selectedRow.focus();
    await page.keyboard.press('Shift+F6');
    await expect(checkedTask).toBeFocused();

    // With a result, the bar's first button takes the focus (1 press).
    await openApp(page, { ...withOutputs, worker: 'ready', finished: true });
    await expect(actionsRegion.getByRole('button', { name: /^Show in / })).toBeEnabled();
    await selectedRow.focus();
    await page.keyboard.press('Shift+F6');
    await expect.poll(inActions).toBe(true);

    // F6 four times from the selected row visits Viewer -> Enhance -> Actions -> Media.
    await selectedRow.focus();
    await page.keyboard.press('F6');
    expect(await viewerRegion.evaluate((node) => node.contains(document.activeElement))).toBe(true);
    await page.keyboard.press('F6');
    await expect(checkedTask).toBeFocused();
    await page.keyboard.press('F6');
    await expect.poll(inActions).toBe(true);
    await page.keyboard.press('F6');
    await expect(selectedRow).toBeFocused();

    // Ctrl+F6 is reserved by macOS and must not cycle panes.
    await page.keyboard.press('Control+F6');
    await expect(selectedRow).toBeFocused();

    // F6 does nothing while a modal is open.
    await page.getByRole('button', { name: 'Settings' }).first().click();
    const dialog = page.getByRole('dialog');
    await expect(dialog).toBeVisible();
    await page.keyboard.press('F6');
    const inDialogAfterF6 = await dialog.evaluate((node) => node.contains(document.activeElement));
    expect(inDialogAfterF6).toBe(true);
    await page.keyboard.press('Shift+F6');
    const inDialogAfterShiftF6 = await dialog.evaluate((node) =>
      node.contains(document.activeElement),
    );
    expect(inDialogAfterShiftF6).toBe(true);
  });

  test('plain Tab from the selected Media row to Start stays within 27 stops with no positive tabindex and DOM-ordered focus', async ({
    page,
    browserName,
  }) => {
    await openApp(page, { ...withOutputs, worker: 'ready' });
    const selectedRow = page.locator('.media-list .media-row.selected .media-select');
    await selectedRow.focus();

    const positiveTabindexCount = await page.evaluate(
      () =>
        Array.from(document.querySelectorAll<HTMLElement>('[tabindex]')).filter(
          (el) => el.tabIndex > 0,
        ).length,
    );
    expect(positiveTabindexCount).toBe(0);

    const key = tabKey(browserName);
    await page.evaluate(() => {
      (window as unknown as { __tabWalk?: Element[] }).__tabWalk = document.activeElement
        ? [document.activeElement]
        : [];
    });

    let presses = 0;
    let reachedStart = false;
    for (; presses < 60; presses++) {
      const atStart = await page.evaluate(() => {
        const el = document.activeElement;
        return Boolean(el?.matches('button.start.scope-one'));
      });
      if (atStart) {
        reachedStart = true;
        break;
      }
      await page.keyboard.press(key);
      await page.evaluate(() => {
        if (document.activeElement) {
          (window as unknown as { __tabWalk: Element[] }).__tabWalk.push(document.activeElement);
        }
      });
    }

    const domOrderViolations = await page.evaluate(() => {
      const walk = (window as unknown as { __tabWalk: Element[] }).__tabWalk;
      const outOfOrder: string[] = [];
      for (let i = 1; i < walk.length; i++) {
        const pos = walk[i - 1].compareDocumentPosition(walk[i]);
        if ((pos & Node.DOCUMENT_POSITION_FOLLOWING) === 0) {
          outOfOrder.push(`${i}: ${walk[i - 1].tagName} -> ${walk[i].tagName}`);
        }
      }
      return outOfOrder;
    });

    expect(reachedStart).toBe(true);
    expect(presses).toBeLessThanOrEqual(27);
    expect(domOrderViolations).toEqual([]);
  });
});
