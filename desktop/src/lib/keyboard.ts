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

export type PaneCycleDirection = 1 | -1;

export const PANE_ORDER = ['media', 'viewer', 'enhance', 'actions'] as const;
export type WorkspacePane = (typeof PANE_ORDER)[number];

/**
 * Maps a keydown event to F6 / Shift+F6 pane cycling.
 * Ctrl+F6 is intentionally excluded because macOS reserves it.
 */
export function paneCycleDirectionFromKey(
  event: Pick<KeyboardEvent, 'key' | 'ctrlKey' | 'metaKey' | 'shiftKey' | 'altKey'>,
): PaneCycleDirection | null {
  if (event.key !== 'F6' || event.ctrlKey || event.metaKey || event.altKey) return null;
  return event.shiftKey ? -1 : 1;
}

/** Returns the next pane in Media -> Viewer -> Enhance -> Actions cycle order. */
export function nextWorkspacePane(
  current: WorkspacePane | null,
  direction: PaneCycleDirection,
): WorkspacePane {
  if (current === null) {
    return direction === 1 ? PANE_ORDER[0] : PANE_ORDER[PANE_ORDER.length - 1];
  }
  const index = PANE_ORDER.indexOf(current);
  return PANE_ORDER[(index + direction + PANE_ORDER.length) % PANE_ORDER.length];
}

/**
 * True for Cmd/Ctrl+A outside a text field: the window has no select-all of its own (no
 * multi-select in the media list), so the web view's select-all would only paint every label of
 * the interface blue. Text fields and copyable text (`pre`, details) keep it.
 */
export function isStraySelectAll(event: KeyboardEvent): boolean {
  if (event.altKey || event.shiftKey || !(event.ctrlKey || event.metaKey)) return false;
  if (event.key.toLowerCase() !== 'a') return false;
  const element = event.target instanceof Element ? event.target : null;
  if (isTextFieldTarget(element)) return false;
  return !element?.closest('pre, [data-selectable]');
}
