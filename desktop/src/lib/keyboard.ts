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

/** True when a single-key viewer shortcut must yield to text entry, menus, or open dialogs. */
export function isShortcutBlockedTarget(target: EventTarget | null): boolean {
  const element = target instanceof Element ? target : null;
  if (element?.closest(SHORTCUT_BLOCKED_SELECTOR)) return true;
  if (
    typeof document !== 'undefined' &&
    document.querySelector('[aria-modal="true"], [role="dialog"], [role="alertdialog"]')
  ) {
    return true;
  }
  return false;
}
