// @vitest-environment jsdom

import { describe, expect, it, vi } from 'vitest';
import {
  isTextFieldTarget,
  nextWorkspacePane,
  paneCycleDirectionFromKey,
  radioGroupKeydown,
  tabFromKey,
  undoRedoFromKey,
} from './keyboard';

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

it('maps Undo/Redo keys across macOS, Windows, and Linux', () => {
  const key = (init: Partial<KeyboardEvent> & { key: string }) => ({
    ctrlKey: false,
    metaKey: false,
    shiftKey: false,
    altKey: false,
    ...init,
  });

  expect(undoRedoFromKey(key({ key: 'z', ctrlKey: true }), 'linux')).toBe('undo');
  expect(undoRedoFromKey(key({ key: 'z', metaKey: true }), 'macos')).toBe('undo');
  expect(undoRedoFromKey(key({ key: 'Z', ctrlKey: true, shiftKey: true }), 'windows')).toBe('redo');
  expect(undoRedoFromKey(key({ key: 'z', metaKey: true, shiftKey: true }), 'macos')).toBe('redo');
  expect(undoRedoFromKey(key({ key: 'y', ctrlKey: true }), 'windows')).toBe('redo');
  expect(undoRedoFromKey(key({ key: 'y', ctrlKey: true }), 'linux')).toBe('redo');
  expect(undoRedoFromKey(key({ key: 'y', ctrlKey: true }), 'macos')).toBeNull();
  expect(undoRedoFromKey(key({ key: 'z', ctrlKey: true, altKey: true }), 'linux')).toBeNull();
});

it('identifies text fields while allowing checkboxes and sliders', () => {
  const text = document.createElement('input');
  text.type = 'text';
  const number = document.createElement('input');
  number.type = 'number';
  const area = document.createElement('textarea');
  const editable = document.createElement('div');
  editable.setAttribute('contenteditable', 'true');
  const checkbox = document.createElement('input');
  checkbox.type = 'checkbox';
  const range = document.createElement('input');
  range.type = 'range';
  const button = document.createElement('button');

  expect(isTextFieldTarget(text)).toBe(true);
  expect(isTextFieldTarget(number)).toBe(true);
  expect(isTextFieldTarget(area)).toBe(true);
  expect(isTextFieldTarget(editable)).toBe(true);
  expect(isTextFieldTarget(checkbox)).toBe(false);
  expect(isTextFieldTarget(range)).toBe(false);
  expect(isTextFieldTarget(button)).toBe(false);
});

it('maps F6 and Shift+F6 to pane cycling while ignoring Ctrl+F6 and other modifiers', () => {
  const key = (init: Partial<KeyboardEvent> & { key: string }) => ({
    ctrlKey: false,
    metaKey: false,
    shiftKey: false,
    altKey: false,
    ...init,
  });

  expect(paneCycleDirectionFromKey(key({ key: 'F6' }))).toBe(1);
  expect(paneCycleDirectionFromKey(key({ key: 'F6', shiftKey: true }))).toBe(-1);
  expect(paneCycleDirectionFromKey(key({ key: 'F6', ctrlKey: true }))).toBeNull();
  expect(paneCycleDirectionFromKey(key({ key: 'F6', metaKey: true }))).toBeNull();
  expect(paneCycleDirectionFromKey(key({ key: 'F6', altKey: true }))).toBeNull();
  expect(paneCycleDirectionFromKey(key({ key: 'F5' }))).toBeNull();
});

it('cycles workspace panes in Media -> Viewer -> Enhance -> Actions order and wraps', () => {
  expect(nextWorkspacePane(null, 1)).toBe('media');
  expect(nextWorkspacePane(null, -1)).toBe('actions');
  expect(nextWorkspacePane('media', 1)).toBe('viewer');
  expect(nextWorkspacePane('viewer', 1)).toBe('enhance');
  expect(nextWorkspacePane('enhance', 1)).toBe('actions');
  expect(nextWorkspacePane('actions', 1)).toBe('media');
  expect(nextWorkspacePane('media', -1)).toBe('actions');
  expect(nextWorkspacePane('actions', -1)).toBe('enhance');
  expect(nextWorkspacePane('enhance', -1)).toBe('viewer');
  expect(nextWorkspacePane('viewer', -1)).toBe('media');
});

describe('isStraySelectAll (GUI campaign A-17)', () => {
  it('blocks Cmd/Ctrl+A on buttons and the page, not in text fields or copyable text', async () => {
    const { isStraySelectAll } = await import('./keyboard');
    const press = (target: Element, init: KeyboardEventInit) => {
      const event = new KeyboardEvent('keydown', { key: 'a', bubbles: true, ...init });
      Object.defineProperty(event, 'target', { value: target });
      return isStraySelectAll(event);
    };
    const button = document.createElement('button');
    const input = document.createElement('input');
    const pre = document.createElement('pre');
    expect(press(button, { ctrlKey: true })).toBe(true);
    expect(press(document.body, { metaKey: true })).toBe(true);
    expect(press(input, { ctrlKey: true })).toBe(false);
    expect(press(pre, { metaKey: true })).toBe(false);
    expect(press(button, {})).toBe(false);
    expect(press(button, { ctrlKey: true, shiftKey: true })).toBe(false);
  });
});
