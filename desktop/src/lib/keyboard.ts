export function tabFromKey(
  key: string,
  index: number,
  count: number,
  orientation: 'horizontal' | 'vertical' = 'horizontal',
): number | null {
  if (key === 'Home') return 0;
  if (key === 'End') return count - 1;
  const next = orientation === 'vertical' ? 'ArrowDown' : 'ArrowRight';
  const prev = orientation === 'vertical' ? 'ArrowUp' : 'ArrowLeft';
  if (key === next) return (index + 1) % count;
  if (key === prev) return (index + count - 1) % count;
  return null;
}

export function radioGroupKeydown(event: KeyboardEvent): void {
  const step =
    event.key === 'ArrowRight' || event.key === 'ArrowDown'
      ? 1
      : event.key === 'ArrowLeft' || event.key === 'ArrowUp'
        ? -1
        : 0;
  if (!step && event.key !== 'Home' && event.key !== 'End') return;
  const button = event.currentTarget as HTMLButtonElement;
  const group = button.closest('[role="radiogroup"]');
  if (!group) return;
  const buttons = Array.from(
    group.querySelectorAll<HTMLButtonElement>('button[role="radio"]:not(:disabled)'),
  );
  if (!buttons.length) return;
  event.preventDefault();
  const current = buttons.indexOf(button);
  const nextIndex =
    event.key === 'Home'
      ? 0
      : event.key === 'End'
        ? buttons.length - 1
        : ((current < 0 ? 0 : current) + step + buttons.length) % buttons.length;
  buttons[nextIndex].focus();
  buttons[nextIndex].click();
}

const SHORTCUT_BLOCKED_SELECTOR =
  'input, textarea, select, [contenteditable], [aria-modal="true"], [role="dialog"], [role="alertdialog"], [role="listbox"], [role="combobox"], [role="menu"]';

const TEXT_FIELD_SELECTOR =
  'textarea, [contenteditable]:not([contenteditable="false"]), input:not([type="checkbox"]):not([type="radio"]):not([type="range"]):not([type="button"]):not([type="submit"]):not([type="reset"]):not([type="color"]):not([type="file"]):not([type="image"])';

const MODAL_SELECTOR = '[aria-modal="true"], [role="dialog"], [role="alertdialog"]';

export type UndoRedoAction = 'undo' | 'redo' | null;

/**
 * Maps a keydown event to Enhance panel Undo/Redo (W-09):
 * Undo: Ctrl+Z, ⌘Z · Redo: Ctrl+Shift+Z, ⇧⌘Z; also Ctrl+Y on Windows and Linux.
 */
export function undoRedoFromKey(
  event: Pick<KeyboardEvent, 'key' | 'ctrlKey' | 'metaKey' | 'shiftKey' | 'altKey'>,
  platform: 'macos' | 'windows' | 'linux' = 'linux',
): UndoRedoAction {
  if (event.altKey) return null;
  const key = event.key.toLowerCase();
  const command = event.ctrlKey || event.metaKey;
  if (command && key === 'z') {
    return event.shiftKey ? 'redo' : 'undo';
  }
  if (platform !== 'macos' && event.ctrlKey && !event.metaKey && !event.shiftKey && key === 'y') {
    return 'redo';
  }
  return null;
}

/** True when focus is in a text field that keeps the system's own Undo/Redo. */
export function isTextFieldTarget(target: EventTarget | null): boolean {
  const element = target instanceof Element ? target : null;
  return Boolean(element?.closest(TEXT_FIELD_SELECTOR));
}

/** True when a modal dialog is open and owns keyboard shortcuts. */
export function hasOpenModalDialog(): boolean {
  return typeof document !== 'undefined' && Boolean(document.querySelector(MODAL_SELECTOR));
}

/** True when a single-key viewer shortcut must yield to text entry, menus, or open dialogs. */
export function isShortcutBlockedTarget(target: EventTarget | null): boolean {
  const element = target instanceof Element ? target : null;
  if (element?.closest(SHORTCUT_BLOCKED_SELECTOR)) return true;
  if (hasOpenModalDialog()) return true;
  return false;
}
