// @vitest-environment jsdom

import { expect, it, vi } from 'vitest';
import { radioGroupKeydown, tabFromKey } from './keyboard';

it('supports arrow, Home and End navigation between tabs', () => {
  expect(tabFromKey('ArrowRight', 0, 2)).toBe(1);
  expect(tabFromKey('ArrowLeft', 0, 2)).toBe(1);
  expect(tabFromKey('Home', 1, 2)).toBe(0);
  expect(tabFromKey('End', 0, 2)).toBe(1);
  expect(tabFromKey('Enter', 0, 2)).toBeNull();
  expect(tabFromKey('ArrowDown', 0, 5, 'vertical')).toBe(1);
  expect(tabFromKey('ArrowUp', 0, 5, 'vertical')).toBe(4);
  expect(tabFromKey('Home', 3, 5, 'vertical')).toBe(0);
  expect(tabFromKey('End', 1, 5, 'vertical')).toBe(4);
  expect(tabFromKey('ArrowRight', 0, 5, 'vertical')).toBeNull();
});

it('wraps across enabled radios, focusing and activating them', () => {
  const group = document.createElement('div');
  group.setAttribute('role', 'radiogroup');
  const buttons = [false, true, false].map((disabled) => {
    const button = document.createElement('button');
    button.setAttribute('role', 'radio');
    button.disabled = disabled;
    button.addEventListener('keydown', radioGroupKeydown);
    return button;
  });
  group.append(...buttons);
  document.body.append(group);
  try {
    const [first, disabled, last] = buttons;
    const clicked = vi.fn();
    disabled.addEventListener('click', clicked);
    last.addEventListener('click', clicked);
    const send = (button: HTMLButtonElement, key: string) =>
      button.dispatchEvent(new KeyboardEvent('keydown', { key, cancelable: true }));

    expect(send(first, 'ArrowRight')).toBe(false);
    expect(document.activeElement).toBe(last);
    expect(clicked).toHaveBeenCalledTimes(1);
    expect(send(last, 'ArrowDown')).toBe(false);
    expect(document.activeElement).toBe(first);
    expect(send(first, 'End')).toBe(false);
    expect(document.activeElement).toBe(last);
    expect(send(last, 'Home')).toBe(false);
    expect(document.activeElement).toBe(first);
    expect(send(first, 'Enter')).toBe(true);
    expect(clicked).toHaveBeenCalledTimes(2);
  } finally {
    group.remove();
  }
});
