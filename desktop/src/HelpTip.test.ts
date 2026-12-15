// @vitest-environment jsdom

import { cleanup, fireEvent, render, screen } from '@testing-library/svelte';
import { afterEach, describe, expect, it } from 'vitest';

import HelpTip from './HelpTip.svelte';
import RunSettings from './RunSettings.svelte';
import { demoSnapshot } from './lib/demo';

afterEach(cleanup);

describe('setting hints', () => {
  it('stay out of Tab order, ignore focus, show on hover or click, and hide on Escape', async () => {
    render(HelpTip, { label: 'Tile', text: 'How large a piece is processed at once.' });
    const button = screen.getByRole('button', { name: 'About Tile' });
    const hint = screen.getByText('How large a piece is processed at once.');
    expect(button.getAttribute('tabindex')).toBe('-1');
    expect(button.getAttribute('aria-describedby')).toBe(hint.id);
    expect(hint.hidden).toBe(true);
    await fireEvent.focus(button);
    expect(hint.hidden).toBe(true);
    await fireEvent.mouseEnter(button);
    expect(hint.hidden).toBe(false);
    await fireEvent.mouseLeave(button);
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
    for (const name of ['Tile', 'Halo', 'Precision']) {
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

  it('opens above its trigger when room above is at least tip height plus 8 px', async () => {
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
    expect(tip.classList.contains('above')).toBe(true);

    // Room above (40) < tip height (40) + 8 -> falls back to below.
    await fireEvent.mouseLeave(trigger);
    trigger.getBoundingClientRect = () => rect(40, 14);
    tip.getBoundingClientRect = () => rect(60, 40);
    await fireEvent.mouseEnter(trigger);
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
});
