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
});
