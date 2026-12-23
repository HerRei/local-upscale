// @vitest-environment jsdom

import { cleanup, fireEvent, render, screen } from '@testing-library/svelte';
import { afterEach, describe, expect, it, vi } from 'vitest';

import HelpTip from './HelpTip.svelte';
import RunSettings from './RunSettings.svelte';
import { demoSnapshot } from './lib/demo';

afterEach(() => {
  cleanup();
  vi.useRealTimers();
});

describe('setting hints', () => {
  it('stay out of Tab order, ignore focus, show on hover or click, and hide on Escape', async () => {
    vi.useFakeTimers();
    render(HelpTip, { label: 'Tile', text: 'How large a piece is processed at once.' });
    const button = screen.getByRole('button', { name: 'About Tile' });
    const hint = screen.getByText('How large a piece is processed at once.');
    expect(button.getAttribute('tabindex')).toBe('-1');
    expect(button.getAttribute('aria-describedby')).toBe(hint.id);
    expect(hint.hidden).toBe(true);
    await fireEvent.focus(button);
    expect(hint.hidden).toBe(true);
    await fireEvent.mouseEnter(button);
    await vi.advanceTimersByTimeAsync(250);
    expect(hint.hidden).toBe(false);
    await fireEvent.mouseLeave(button);
    await vi.advanceTimersByTimeAsync(100);
    expect(hint.hidden).toBe(true);
    await fireEvent.click(button);
    expect(hint.hidden).toBe(false);
    await fireEvent.keyDown(window, { key: 'Escape' });
    expect(hint.hidden).toBe(true);
  });

  it('stay usable inside a disabled fieldset, as while a job runs, and open with click or ?', async () => {
    const fieldset = document.body.appendChild(document.createElement('fieldset'));
    fieldset.disabled = true;
    render(HelpTip, {
      props: { label: 'Tile', text: 'How large a piece is processed at once.' },
      target: fieldset,
    });
    const tip = screen.getByRole('button', { name: 'About Tile' });
    const hint = screen.getByText('How large a piece is processed at once.');
    expect(tip.matches(':disabled')).toBe(false);
    expect(tip.getAttribute('tabindex')).toBe('-1');
    await fireEvent.click(tip);
    expect(hint.hidden).toBe(false);
    await fireEvent.keyDown(window, { key: 'Escape' });
    expect(hint.hidden).toBe(true);
    tip.focus();
    await fireEvent.keyDown(window, { key: '?' });
    expect(hint.hidden).toBe(false);
    fieldset.remove();
  });

  it('links aria-describedby to its control and opens on ? outside text fields', async () => {
    const snapshot = demoSnapshot();
    snapshot.settings.task = 'upscale';
    render(RunSettings, {
      settings: snapshot.settings,
      selectedModel: undefined,
      capabilities: snapshot.capabilities,
      usingTemporalVideo: false,
      updateSettings: () => undefined,
      refreshCapabilities: async () => true,
    });
    expect(screen.getByRole('button', { name: 'About Hardware' })).toBeTruthy();
    expect(screen.getByRole('button', { name: 'About Safe memory mode' })).toBeTruthy();
    for (const name of ['Tile', 'Tile overlap', 'Precision']) {
      const select = screen.getByLabelText(name);
      expect(select.tagName).toBe('SELECT');
      const tipTrigger = screen.getByRole('button', { name: `About ${name}` });
      expect(tipTrigger.getAttribute('tabindex')).toBe('-1');
      const hintId = tipTrigger.getAttribute('aria-describedby')!;
      expect((select.getAttribute('aria-describedby') ?? '').split(/\s+/)).toContain(hintId);
    }

    const tileSelect = screen.getByLabelText('Tile');
    const tileHint = document.getElementById('help-tile')!;
    expect(tileHint.hidden).toBe(true);
    tileSelect.focus();
    await fireEvent.keyDown(tileSelect, { key: '?' });
    expect(tileHint.hidden).toBe(false);
    await fireEvent.keyDown(window, { key: 'Escape' });
    expect(tileHint.hidden).toBe(true);

    const textInput = document.body.appendChild(document.createElement('input'));
    textInput.type = 'text';
    textInput.focus();
    await fireEvent.keyDown(textInput, { key: '?' });
    expect(tileHint.hidden).toBe(true);
    textInput.remove();
  });

  it('opens with ? on a named control that no label or row rule links (A-11)', async () => {
    const row = document.body.appendChild(document.createElement('div'));
    row.className = 'plan-row';
    const key = row.appendChild(document.createElement('div'));
    key.className = 'panel-key';
    const control = row
      .appendChild(document.createElement('div'))
      .appendChild(document.createElement('button'));
    control.className = 'fix-value upscale-model-trigger';
    render(HelpTip, {
      target: key,
      props: { label: 'Model', text: 'Which model upscales.', control: '.upscale-model-trigger' },
    });
    const hint = document.getElementById('help-model')!;
    expect(hint.hidden).toBe(true);
    control.focus();
    await fireEvent.keyDown(control, { key: '?' });
    expect(hint.hidden).toBe(false);
    expect((control.getAttribute('aria-describedby') ?? '').split(/\s+/)).toContain('help-model');
    row.remove();
  });

  it('opens above its trigger when room above is at least tip height plus 8 px', async () => {
    vi.useFakeTimers();
    const { container } = render(HelpTip, {
      label: 'Noise',
      text: 'Removes sensor noise and grain.',
    });
    const trigger = screen.getByRole('button', { name: 'About Noise' });
    const tip = container.querySelector('.help-tip-text') as HTMLElement;
    const rect = (top: number, height: number): DOMRect =>
      ({
        top,
        bottom: top + height,
        left: 0,
        right: 200,
        width: 200,
        height,
        x: 0,
        y: top,
        toJSON: () => ({}),
      }) as DOMRect;

    // Room above (100) >= tip height (40) + 8 -> opens above even though tip fits below too.
    trigger.getBoundingClientRect = () => rect(100, 14);
    tip.getBoundingClientRect = () => rect(120, 40);
    await fireEvent.mouseEnter(trigger);
    await vi.advanceTimersByTimeAsync(250);
    expect(tip.classList.contains('above')).toBe(true);

    // Room above (40) < tip height (40) + 8 -> falls back to below.
    await fireEvent.mouseLeave(trigger);
    await vi.advanceTimersByTimeAsync(100);
    trigger.getBoundingClientRect = () => rect(40, 14);
    tip.getBoundingClientRect = () => rect(60, 40);
    await fireEvent.mouseEnter(trigger);
    await vi.advanceTimersByTimeAsync(250);
    expect(tip.classList.contains('above')).toBe(false);
  });

  it('supports a warning tone with ! glyph, Warning accessible name, and two paragraphs', async () => {
    render(HelpTip, {
      label: 'Audio noise',
      tone: 'warning',
      text: 'Extra audio track will be omitted.\n\nRemoves background hum, wind, and hiss from speech.',
    });
    const trigger = screen.getByRole('button', { name: 'Warning: Audio noise' });
    expect(trigger.classList.contains('warning')).toBe(true);
    expect(trigger.textContent).toBe('!');
    await fireEvent.click(trigger);
    const tip = screen.getByRole('tooltip');
    const paras = tip.querySelectorAll('.help-tip-para');
    expect(paras).toHaveLength(2);
    expect(paras[0].textContent).toBe('Extra audio track will be omitted.');
    expect(paras[1].textContent).toBe('Removes background hum, wind, and hiss from speech.');
  });

  it('opens on hover after 250 ms and cancels if the pointer leaves early', async () => {
    vi.useFakeTimers();
    render(HelpTip, { label: 'Tile', text: 'Tile explanation.' });
    const trigger = screen.getByRole('button', { name: 'About Tile' });
    const hint = screen.getByText('Tile explanation.');

    await fireEvent.mouseEnter(trigger);
    expect(hint.hidden).toBe(true);
    await vi.advanceTimersByTimeAsync(249);
    expect(hint.hidden).toBe(true);
    await vi.advanceTimersByTimeAsync(1);
    expect(hint.hidden).toBe(false);
    expect(trigger.classList.contains('pinned')).toBe(false);

    // Close and verify early leave cancels opening.
    await fireEvent.keyDown(window, { key: 'Escape' });
    expect(hint.hidden).toBe(true);
    await vi.advanceTimersByTimeAsync(500);

    await fireEvent.mouseEnter(trigger);
    await vi.advanceTimersByTimeAsync(150);
    await fireEvent.mouseLeave(trigger);
    await vi.advanceTimersByTimeAsync(500);
    expect(hint.hidden).toBe(true);
  });

  it('skips the hover delay when another tip closed less than 400 ms ago', async () => {
    vi.useFakeTimers();
    render(HelpTip, { label: 'First', text: 'First tip.' });
    render(HelpTip, { label: 'Second', text: 'Second tip.' });
    const triggerA = screen.getByRole('button', { name: 'About First' });
    const triggerB = screen.getByRole('button', { name: 'About Second' });
    const hintA = screen.getByText('First tip.');
    const hintB = screen.getByText('Second tip.');

    // Open A via hover (250 ms), then leave: it closes at once.
    await fireEvent.mouseEnter(triggerA);
    await vi.advanceTimersByTimeAsync(250);
    expect(hintA.hidden).toBe(false);

    await fireEvent.mouseLeave(triggerA);
    expect(hintA.hidden).toBe(true);

    // 350 ms later (< 400 ms): hovering B opens B with no delay.
    await vi.advanceTimersByTimeAsync(350);
    await fireEvent.mouseEnter(triggerB);
    expect(hintB.hidden).toBe(false);

    // Close B and wait 400 ms: hovering A now waits the full 250 ms again.
    await fireEvent.mouseLeave(triggerB);
    expect(hintB.hidden).toBe(true);

    await vi.advanceTimersByTimeAsync(400);
    await fireEvent.mouseEnter(triggerA);
    expect(hintA.hidden).toBe(true);
    await vi.advanceTimersByTimeAsync(250);
    expect(hintA.hidden).toBe(false);
  });

  it('closes a hover tip the moment the pointer leaves its ?, lets the pointer through, and switches on another ?', async () => {
    vi.useFakeTimers();
    render(HelpTip, { label: 'Alpha', text: 'Alpha tip.' });
    render(HelpTip, { label: 'Beta', text: 'Beta tip.' });
    const triggerA = screen.getByRole('button', { name: 'About Alpha' });
    const triggerB = screen.getByRole('button', { name: 'About Beta' });
    const hintA = screen.getByText('Alpha tip.');
    const hintB = screen.getByText('Beta tip.');

    // Open A via hover: the tip does not take the pointer (it would cover the controls below).
    await fireEvent.mouseEnter(triggerA);
    await vi.advanceTimersByTimeAsync(250);
    expect(hintA.hidden).toBe(false);
    expect(hintA.classList.contains('hover-only')).toBe(true);

    // Leaving A closes it at once, with no grace period.
    await fireEvent.mouseLeave(triggerA);
    expect(hintA.hidden).toBe(true);

    // Open A again, then enter B directly: switches immediately.
    await vi.advanceTimersByTimeAsync(500);
    await fireEvent.mouseEnter(triggerA);
    await vi.advanceTimersByTimeAsync(250);
    expect(hintA.hidden).toBe(false);
    await fireEvent.mouseLeave(triggerA);
    await fireEvent.mouseEnter(triggerB);
    expect(hintA.hidden).toBe(true);
    expect(hintB.hidden).toBe(false);

    // A clicked (pinned) tip takes the pointer and stays after leaving.
    await fireEvent.mouseLeave(triggerB);
    await fireEvent.click(triggerA);
    expect(hintA.hidden).toBe(false);
    expect(hintA.classList.contains('hover-only')).toBe(false);
    await vi.advanceTimersByTimeAsync(1000);
    await fireEvent.mouseLeave(triggerA);
    expect(hintA.hidden).toBe(false);
  });

  it('pins on click or keyboard, toggles on second click, ignores mouseleave, and blocks hover from stealing a pin', async () => {
    vi.useFakeTimers();
    render(HelpTip, { label: 'One', text: 'One tip.' });
    render(HelpTip, { label: 'Two', text: 'Two tip.' });
    const triggerA = screen.getByRole('button', { name: 'About One' });
    const triggerB = screen.getByRole('button', { name: 'About Two' });
    const hintA = screen.getByText('One tip.');
    const hintB = screen.getByText('Two tip.');

    // Click during hover delay opens pinned at once.
    await fireEvent.mouseEnter(triggerA);
    await vi.advanceTimersByTimeAsync(100);
    expect(hintA.hidden).toBe(true);
    await fireEvent.click(triggerA);
    expect(hintA.hidden).toBe(false);
    expect(triggerA.classList.contains('pinned')).toBe(true);

    // Leaving trigger (including within 50 ms tap window and after) keeps pinned tip open.
    await fireEvent.mouseLeave(triggerA);
    await vi.advanceTimersByTimeAsync(500);
    expect(hintA.hidden).toBe(false);
    expect(triggerA.classList.contains('pinned')).toBe(true);

    // Hovering another ? does NOT steal a pin.
    await fireEvent.mouseEnter(triggerB);
    await vi.advanceTimersByTimeAsync(500);
    expect(hintA.hidden).toBe(false);
    expect(hintB.hidden).toBe(true);

    // Clicking another ? switches the pin to it.
    await fireEvent.click(triggerB);
    expect(hintA.hidden).toBe(true);
    expect(triggerA.classList.contains('pinned')).toBe(false);
    expect(hintB.hidden).toBe(false);
    expect(triggerB.classList.contains('pinned')).toBe(true);

    // Second click on the same ? unpins and closes it.
    await fireEvent.click(triggerB);
    expect(hintB.hidden).toBe(true);
    expect(triggerB.classList.contains('pinned')).toBe(false);

    // Enter and Space open pinned.
    await fireEvent.keyDown(triggerA, { key: 'Enter' });
    expect(hintA.hidden).toBe(false);
    expect(triggerA.classList.contains('pinned')).toBe(true);
    await fireEvent.keyDown(window, { key: 'Escape' });
    expect(hintA.hidden).toBe(true);

    await fireEvent.keyDown(triggerA, { key: ' ' });
    expect(hintA.hidden).toBe(false);
    expect(triggerA.classList.contains('pinned')).toBe(true);
    await fireEvent.click(document.body);
    expect(hintA.hidden).toBe(true);
  });

  it('closes a hover tip on any scroll and a pinned tip only when its ? leaves the scroll container', async () => {
    vi.useFakeTimers();
    const scroller = document.body.appendChild(document.createElement('div'));
    scroller.style.overflowY = 'auto';
    const rect = (top: number, height: number, left = 0, width = 24): DOMRect =>
      ({
        top,
        bottom: top + height,
        left,
        right: left + width,
        width,
        height,
        x: left,
        y: top,
        toJSON: () => ({}),
      }) as DOMRect;
    scroller.getBoundingClientRect = () => rect(0, 300, 0, 320);

    const addSpy = vi.spyOn(window, 'addEventListener');
    const removeSpy = vi.spyOn(window, 'removeEventListener');

    render(HelpTip, {
      props: { label: 'Scroll', text: 'Scroll tip.' },
      target: scroller,
    });
    const trigger = screen.getByRole('button', { name: 'About Scroll' });
    const hint = screen.getByText('Scroll tip.');
    trigger.getBoundingClientRect = () => rect(100, 24, 280, 24);

    // Scroll capture listener is NOT attached while closed.
    expect(
      addSpy.mock.calls.some(([type, , capture]) => type === 'scroll' && capture === true),
    ).toBe(false);

    // Hover tip closes on any scroll even while ? is still inside the visible rect.
    await fireEvent.mouseEnter(trigger);
    await vi.advanceTimersByTimeAsync(250);
    expect(hint.hidden).toBe(false);
    expect(
      addSpy.mock.calls.some(([type, , capture]) => type === 'scroll' && capture === true),
    ).toBe(true);

    await fireEvent.scroll(scroller);
    expect(hint.hidden).toBe(true);
    expect(
      removeSpy.mock.calls.some(([type, , capture]) => type === 'scroll' && capture === true),
    ).toBe(true);

    // Pinned tip stays open while ? stays inside scroll container's visible rect.
    await fireEvent.click(trigger);
    expect(hint.hidden).toBe(false);
    trigger.getBoundingClientRect = () => rect(20, 24, 280, 24);
    await fireEvent.scroll(scroller);
    expect(hint.hidden).toBe(false);

    // Pinned tip closes when ? scrolls out of the scroll container's visible rect.
    trigger.getBoundingClientRect = () => rect(-30, 24, 280, 24);
    await fireEvent.scroll(scroller);
    expect(hint.hidden).toBe(true);

    addSpy.mockRestore();
    removeSpy.mockRestore();
    scroller.remove();
  });

  it('insets a row-spanning tip away from the ? trigger on either side', async () => {
    vi.useFakeTimers();
    const row = document.body.appendChild(document.createElement('div'));
    row.style.position = 'relative';
    const rect = (left: number, width: number, top = 100, height = 24): DOMRect =>
      ({
        top,
        bottom: top + height,
        left,
        right: left + width,
        width,
        height,
        x: left,
        y: top,
        toJSON: () => ({}),
      }) as DOMRect;
    row.getBoundingClientRect = () => rect(0, 300, 100, 30);

    const { container } = render(HelpTip, {
      props: { label: 'Inset', text: 'Inset tip.' },
      target: row,
    });
    const trigger = screen.getByRole('button', { name: 'About Inset' });
    const tip = container.querySelector('.help-tip-text') as HTMLElement;
    Object.defineProperty(tip, 'offsetParent', { configurable: true, get: () => row });

    // Right-side ? (like .fix-row): trigger occupies 281..305 -> inset right >= 19 + 4 = 23 px.
    trigger.getBoundingClientRect = () => rect(281, 24, 103, 24);
    tip.getBoundingClientRect = () => rect(0, 300, 136, 40);
    await fireEvent.click(trigger);
    expect(parseFloat(tip.style.right)).toBeGreaterThanOrEqual(23);
    expect(tip.style.left).toBe('');

    // Left-side ? (like .panel-row): trigger occupies 51..75 -> inset left >= 75 + 4 = 79 px.
    await fireEvent.click(trigger);
    trigger.getBoundingClientRect = () => rect(51, 24, 103, 24);
    tip.getBoundingClientRect = () => rect(0, 300, 136, 40);
    await fireEvent.click(trigger);
    expect(parseFloat(tip.style.left)).toBeGreaterThanOrEqual(79);
    expect(tip.style.right).toBe('');

    row.remove();
  });
});
