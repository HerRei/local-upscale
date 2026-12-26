// @vitest-environment jsdom
import { describe, expect, it, vi } from 'vitest';
import { hasTypedInput, modal, scrimDismissAllowed } from './modal';

describe('modal helpers (G-5)', () => {
  it('detects typed content in text inputs and textareas, ignoring checkboxes and readonly fields', () => {
    const box = document.createElement('div');
    box.innerHTML = `
      <input type="checkbox" checked value="on" />
      <input type="search" value="" />
      <textarea readonly>diagnostics</textarea>
    `;
    expect(hasTypedInput(box)).toBe(false);
    expect(scrimDismissAllowed(box, true)).toBe(true);

    const search = box.querySelector('input[type="search"]') as HTMLInputElement;
    search.value = 'M1 Pro';
    expect(hasTypedInput(box)).toBe(true);
    expect(scrimDismissAllowed(box, true)).toBe(false);

    search.value = '   ';
    expect(hasTypedInput(box)).toBe(false);
    expect(scrimDismissAllowed(box, false)).toBe(false);
    expect(scrimDismissAllowed(box, true, true)).toBe(false);
  });

  it('ignores Escape already handled by an inner popover or tip', () => {
    const dialog = document.createElement('div');
    dialog.tabIndex = -1;
    document.body.appendChild(dialog);
    const close = vi.fn();
    const action = modal(dialog, close);

    const handled = new KeyboardEvent('keydown', { key: 'Escape', cancelable: true });
    handled.preventDefault();
    document.dispatchEvent(handled);
    expect(close).not.toHaveBeenCalled();

    document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', cancelable: true }));
    expect(close).toHaveBeenCalledTimes(1);

    action.destroy();
    dialog.remove();
  });

  it('includes focusable summaries and skips collapsed, hidden, inert, and disabled targets', () => {
    const dialog = document.createElement('div');
    dialog.tabIndex = -1;
    dialog.innerHTML = `
      <textarea id="what"></textarea>
      <summary id="standalone-sum">Standalone</summary>
      <details id="details">
        <summary id="sum">Preview</summary>
        <summary id="second-sum">Second</summary>
        <textarea id="diag" readonly></textarea>
        <details open>
          <summary id="nested-sum">Nested</summary>
          <button id="nested-btn" type="button">Nested action</button>
        </details>
      </details>
      <div hidden><button id="hidden-btn" type="button">Hidden</button></div>
      <div inert><button id="inert-btn" type="button">Inert</button></div>
      <div style="display: none"><button id="display-none-btn" type="button">None</button></div>
      <button id="vis-hidden-btn" type="button" style="visibility: hidden">Invisible</button>
      <fieldset disabled>
        <legend><button id="legend-btn" type="button">Legend</button></legend>
        <button id="fieldset-btn" type="button">Fieldset</button>
      </fieldset>
      <button id="disabled-tab" type="button" disabled tabindex="0">Disabled</button>
      <button id="cancel" type="button">Cancel</button>
      <button id="open" type="button">Open</button>
    `;
    document.body.appendChild(dialog);
    const action = modal(dialog);

    const pressTab = (shiftKey = false) => {
      document.dispatchEvent(
        new KeyboardEvent('keydown', { key: 'Tab', shiftKey, cancelable: true }),
      );
      return (document.activeElement as HTMLElement)?.id;
    };

    expect(pressTab()).toBe('what');
    expect(pressTab()).toBe('sum');
    expect(pressTab()).toBe('legend-btn');
    expect(pressTab()).toBe('cancel');
    expect(pressTab()).toBe('open');
    expect(pressTab()).toBe('what');
    expect(pressTab(true)).toBe('open');

    const details = dialog.querySelector('#details') as HTMLDetailsElement;
    details.open = true;
    (dialog.querySelector('#sum') as HTMLElement).focus();
    expect(pressTab()).toBe('diag');
    expect(pressTab()).toBe('nested-sum');
    expect(pressTab()).toBe('nested-btn');
    expect(pressTab()).toBe('legend-btn');
    expect(pressTab(true)).toBe('nested-btn');

    action.destroy();
    dialog.remove();
  });

  it('advances past a candidate that rejects focus and falls back to the dialog if all fail', () => {
    const dialog = document.createElement('div');
    dialog.tabIndex = -1;
    dialog.innerHTML = `
      <button id="first" type="button">First</button>
      <button id="stuck" type="button">Stuck</button>
      <button id="last" type="button">Last</button>
    `;
    document.body.appendChild(dialog);
    const action = modal(dialog);

    const first = dialog.querySelector('#first') as HTMLButtonElement;
    const stuck = dialog.querySelector('#stuck') as HTMLButtonElement;
    const last = dialog.querySelector('#last') as HTMLButtonElement;
    const stuckFocus = vi.spyOn(stuck, 'focus').mockImplementation(() => {});

    first.focus();
    document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Tab', cancelable: true }));
    expect(stuckFocus).toHaveBeenCalledTimes(1);
    expect(document.activeElement).toBe(last);

    document.dispatchEvent(
      new KeyboardEvent('keydown', { key: 'Tab', shiftKey: true, cancelable: true }),
    );
    expect(stuckFocus).toHaveBeenCalledTimes(2);
    expect(document.activeElement).toBe(first);

    const firstFocus = vi.spyOn(first, 'focus').mockImplementation(() => {});
    const lastFocus = vi.spyOn(last, 'focus').mockImplementation(() => {});
    dialog.focus();
    stuckFocus.mockClear();
    document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Tab', cancelable: true }));
    expect(firstFocus).toHaveBeenCalledTimes(1);
    expect(stuckFocus).toHaveBeenCalledTimes(1);
    expect(lastFocus).toHaveBeenCalledTimes(1);
    expect(document.activeElement).toBe(dialog);

    action.destroy();
    dialog.remove();
  });
});
