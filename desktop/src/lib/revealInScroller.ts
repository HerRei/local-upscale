/** Finds the nearest scrollable ancestor along the vertical axis. */
export function findScroller(node: HTMLElement | null | undefined): HTMLElement | undefined {
  for (let parent = node?.parentElement ?? null; parent; parent = parent.parentElement) {
    if (getComputedStyle(parent).overflowY !== 'visible') return parent;
  }
  return undefined;
}

/**
 * Scrolls `scroller` just enough (an instant jump, so reduced motion needs no special case)
 * so the box from `topEl` to `bottomEl` fits inside `scroller`; one taller than `scroller`
 * is aligned at `topEl`. Does nothing when already in view.
 */
export function revealInScroller(
  topEl: HTMLElement,
  bottomEl: HTMLElement = topEl,
  scroller: HTMLElement | undefined = findScroller(topEl),
): void {
  if (!scroller) return;
  const view = scroller.getBoundingClientRect();
  const top = topEl.getBoundingClientRect().top;
  const bottom = bottomEl.getBoundingClientRect().bottom;
  let delta = 0;
  if (bottom - top > view.height || top < view.top) delta = top - view.top;
  else if (bottom > view.bottom) delta = Math.ceil(bottom - view.bottom) + 8;
  if (Math.abs(delta) >= 1) scroller.scrollTop += delta;
}
