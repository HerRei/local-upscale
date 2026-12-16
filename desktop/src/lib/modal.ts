/**
 * Keyboard behaviour of a modal dialog, as a Svelte action: `<div role="dialog" tabindex="-1"
 * use:modal={close}>`. Focus moves into the dialog when it opens (to the element marked
 * data-autofocus, else the dialog itself), Tab and Shift+Tab stay inside, Escape calls `close`,
 * and focus returns to where it was when the dialog goes away. Of several open dialogs only the
 * newest answers the keys.
 */
// Elements with tabindex="-1" (such as inactive tabs or radios in a roving-tabindex group, where
// arrow keys move inside) are excluded from the Tab order.
const FOCUSABLE =
  'a[href]:not([tabindex="-1"]), button:not([disabled]):not([tabindex="-1"]), input:not([disabled]):not([type="hidden"]):not([tabindex="-1"]), select:not([disabled]):not([tabindex="-1"]), textarea:not([disabled]):not([tabindex="-1"]), [tabindex]:not([tabindex="-1"])';

const open: HTMLElement[] = [];

const NON_TEXT_INPUT_TYPES = new Set([
  'checkbox',
  'radio',
  'range',
  'button',
  'submit',
  'reset',
  'hidden',
  'file',
  'color',
]);

/** Whether any editable text field inside a dialog currently holds non-empty typed input. */
export function hasTypedInput(node: HTMLElement | null | undefined): boolean {
  if (!node) return false;
  for (const el of node.querySelectorAll<HTMLInputElement | HTMLTextAreaElement>(
    'input:not([disabled]):not([readonly]), textarea:not([disabled]):not([readonly])',
  )) {
    if (el instanceof HTMLInputElement && NON_TEXT_INPUT_TYPES.has(el.type.toLowerCase())) {
      continue;
    }
    if (el.value.trim().length > 0) return true;
  }
  return false;
}

/** Whether clicking the dialog scrim is allowed to dismiss this dialog (U27). */
export function scrimDismissAllowed(
  node: HTMLElement | null | undefined,
  allowScrim: boolean,
  blocked = false,
): boolean {
  return allowScrim && !blocked && !hasTypedInput(node);
}

export function modal(node: HTMLElement, close?: () => void) {
  let onEscape = close;
  const opener = document.activeElement instanceof HTMLElement ? document.activeElement : null;
  open.push(node);
  const initial = node.querySelector<HTMLElement>('[data-autofocus]');
  if (initial) initial.focus({ focusVisible: true } as FocusOptions);
  else node.focus();

  function onKeydown(event: KeyboardEvent): void {
    if (open[open.length - 1] !== node) return;
    if (event.key === 'Escape') {
      if (event.defaultPrevented) return;
      event.preventDefault();
      onEscape?.();
      return;
    }
    if (event.key !== 'Tab') return;
    // WebKit's Tab skips buttons by default, which would let it leave the dialog: move by hand.
    const items = [...node.querySelectorAll<HTMLElement>(FOCUSABLE)];
    event.preventDefault();
    if (!items.length) return node.focus();
    const at = items.indexOf(document.activeElement as HTMLElement);
    const next = event.shiftKey ? (at <= 0 ? items.length - 1 : at - 1) : (at + 1) % items.length;
    items[next].focus({ focusVisible: true } as FocusOptions);
  }
  document.addEventListener('keydown', onKeydown);

  return {
    update(next?: () => void) {
      onEscape = next;
    },
    destroy() {
      document.removeEventListener('keydown', onKeydown);
      open.splice(open.indexOf(node), 1);
      if (opener?.isConnected) opener.focus();
    },
  };
}
