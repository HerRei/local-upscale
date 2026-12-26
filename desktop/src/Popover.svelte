<script module lang="ts">
  let nextId = 0;
  let closeActiveRow: (() => void) | null = null;
  let closeActiveSheet: (() => void) | null = null;
</script>

<script lang="ts">
  import { onDestroy, tick } from 'svelte';
  import { findScroller, revealInScroller } from './lib/revealInScroller';

  export let placement: 'row' | 'sheet' = 'row';
  export let align: 'right' | 'left' = 'right';
  export let label: string;
  export let open = false;
  export let width = 230;
  export let disabled = false;
  export let triggerClass = '';
  export let triggerLabel: string | undefined = undefined;
  export let triggerDescribedBy: string | undefined = undefined;
  export let triggerTitle: string | undefined = undefined;
  export let triggerBusy: boolean | undefined = undefined;
  /** The trigger is a segment of a radio group (the Size row's Custom). */
  export let triggerRole: string | undefined = undefined;
  export let triggerChecked: boolean | undefined = undefined;
  export let triggerTabIndex: number | undefined = undefined;
  /** Called for every key pressed on the trigger, after the popover's own handling. */
  export let triggerKeydown: ((event: KeyboardEvent) => void) | undefined = undefined;

  const panelId = `pop-${++nextId}`;
  const FOCUSABLE =
    'button:not(:disabled), [href], input:not(:disabled), select:not(:disabled), textarea:not(:disabled), [tabindex]:not([tabindex="-1"])';

  let triggerEl: HTMLButtonElement | undefined;
  let surfaceEl: HTMLDivElement | undefined;
  let above = false;
  let maxHeight: number | undefined;
  let maxWidth: number | undefined;
  let shiftX = 0;
  let sheetBottom: number | undefined;
  let usedPointer = false;
  let pointerOnTrigger = false;

  function clearActive(): void {
    if (placement === 'sheet') {
      if (closeActiveSheet === closeSelf) closeActiveSheet = null;
    } else if (closeActiveRow === closeSelf) {
      closeActiveRow = null;
    }
  }

  function closeSelf(): void {
    if (placement === 'sheet' && closeActiveRow) closeActiveRow();
    open = false;
    clearActive();
  }

  export function close(returnFocus = false): void {
    if (!open) return;
    closeSelf();
    if (returnFocus) triggerEl?.focus();
  }

  function activateSelf(): void {
    if (placement === 'sheet') {
      if (closeActiveRow) closeActiveRow();
      if (closeActiveSheet && closeActiveSheet !== closeSelf) closeActiveSheet();
      closeActiveSheet = closeSelf;
    } else {
      if (closeActiveRow && closeActiveRow !== closeSelf) closeActiveRow();
      if (!triggerEl?.closest('.sheet') && closeActiveSheet) closeActiveSheet();
      closeActiveRow = closeSelf;
    }
    void positionSurface();
  }

  let wasOpen = false;
  $: if (disabled && open) closeSelf();
  $: if (open && !wasOpen) {
    wasOpen = true;
    activateSelf();
  } else if (!open && wasOpen) {
    wasOpen = false;
    clearActive();
  }

  onDestroy(clearActive);

  async function positionSurface(): Promise<void> {
    above = false;
    maxHeight = undefined;
    maxWidth = undefined;
    shiftX = 0;
    sheetBottom = undefined;
    await tick();
    if (!open || !surfaceEl || !triggerEl) return;

    if (placement === 'sheet') {
      const pane = surfaceEl.closest('.enhance-pane');
      if (!pane) return;
      const paneRect = pane.getBoundingClientRect();
      const footRect = pane.querySelector('.panel-foot')?.getBoundingClientRect();
      const bodyRect = pane.querySelector('.inspector-scroll')?.getBoundingClientRect();
      sheetBottom = footRect ? Math.max(0, Math.round(paneRect.bottom - footRect.top)) : 0;
      maxHeight = bodyRect
        ? Math.max(120, Math.floor(bodyRect.height))
        : Math.max(120, Math.floor(paneRect.height - sheetBottom));
      return;
    }

    const scroller = findScroller(surfaceEl);
    const scrollerRect = scroller ? scroller.getBoundingClientRect() : null;
    const clipTop = Math.max(8, scrollerRect ? scrollerRect.top : 0);
    const clipBottom = Math.min(
      window.innerHeight - 8,
      scrollerRect ? scrollerRect.bottom : window.innerHeight,
    );
    const clipLeft = Math.max(8, scrollerRect ? scrollerRect.left + 8 : 0);
    const clipRight = Math.min(
      window.innerWidth - 8,
      scrollerRect ? scrollerRect.right - 8 : window.innerWidth,
    );
    const availWidth = Math.max(160, Math.floor(clipRight - clipLeft));
    let box = surfaceEl.getBoundingClientRect();
    if (box.width > availWidth) {
      maxWidth = availWidth;
      await tick();
      if (!open || !surfaceEl || !triggerEl) return;
      box = surfaceEl.getBoundingClientRect();
    }
    const triggerBox = triggerEl.getBoundingClientRect();
    const roomAbove = triggerBox.top - clipTop - 8;
    const roomBelow = clipBottom - triggerBox.bottom - 8;

    // Keep the surface horizontally inside both the clipping scroller and the viewport.
    if (box.width > 0) {
      if (box.left < clipLeft) {
        shiftX = Math.ceil(clipLeft - box.left);
      } else if (box.right > clipRight) {
        shiftX = Math.floor(clipRight - box.right);
      }
    }

    if (box.bottom > clipBottom) {
      if (roomAbove >= box.height) {
        above = true;
      } else if (scroller) {
        // A scrolling panel scrolls to the surface (below) rather than cutting it short,
        // unless it is taller than the panel's visible part.
        const visible = Math.floor(clipBottom - clipTop - 16);
        if (box.height > visible) maxHeight = Math.max(80, visible);
      } else if (roomAbove > roomBelow) {
        above = true;
        maxHeight = Math.max(80, Math.floor(roomAbove));
      } else {
        maxHeight = Math.max(80, Math.floor(roomBelow));
      }
      await tick();
    }
    if (scroller && surfaceEl) {
      revealInScroller(surfaceEl, surfaceEl, scroller);
      // If scrolling still could not bring the entire surface into the viewport, fit it in place.
      const afterBox = surfaceEl.getBoundingClientRect();
      if (afterBox.bottom > window.innerHeight - 8 || afterBox.top < 8) {
        const currentTrigger = triggerEl.getBoundingClientRect();
        const afterAbove = currentTrigger.top - clipTop - 8;
        const afterBelow = clipBottom - currentTrigger.bottom - 8;
        if (afterAbove > afterBelow && afterAbove >= 80) {
          above = true;
          maxHeight = Math.max(80, Math.floor(afterAbove));
        } else {
          above = false;
          maxHeight = Math.max(80, Math.floor(afterBelow));
        }
        await tick();
      }
    }
  }

  async function handleTriggerClick(event: MouseEvent): Promise<void> {
    if (disabled) return;
    const byKeyboard = !usedPointer && event.detail === 0;
    usedPointer = false;
    pointerOnTrigger = false;
    if (open) {
      close(false);
      return;
    }
    open = true;
    await positionSurface();
    if (!open) return;
    if (byKeyboard) {
      // The first control that marks its chosen item (`data-autofocus`: the strength, else the
      // model list) takes the focus before a tip above it.
      (
        surfaceEl?.querySelector<HTMLElement>('[data-autofocus]:not(:disabled)') ??
        surfaceEl?.querySelector<HTMLElement>(FOCUSABLE) ??
        surfaceEl
      )?.focus();
    }
  }

  // An open surface is entered with the arrow keys from its trigger, as a menu button's menu is:
  // a pointer opens it with the focus left on the trigger (GUI campaign A-06).
  function enterOpenSurface(event: KeyboardEvent): void {
    if (!open || (event.key !== 'ArrowDown' && event.key !== 'ArrowUp')) return;
    const target =
      surfaceEl?.querySelector<HTMLElement>('[data-autofocus]:not(:disabled)') ??
      surfaceEl?.querySelector<HTMLElement>(FOCUSABLE);
    if (!target) return;
    event.preventDefault();
    target.focus();
  }

  function onWindowClick(event: MouseEvent): void {
    if (!open) return;
    const path = event.composedPath();
    if (event.target instanceof Node && inModal(event.target)) return;
    if ((surfaceEl && path.includes(surfaceEl)) || (triggerEl && path.includes(triggerEl))) return;
    close(false);
  }

  function onWindowKeydown(event: KeyboardEvent): void {
    if (!open || event.defaultPrevented || event.key !== 'Escape') return;
    // A row popover opened inside a sheet closes first on Escape, leaving the sheet open.
    if (placement === 'sheet' && closeActiveRow) return;
    // That Escape belongs to the dialog on top.
    if (event.target instanceof Node && inModal(event.target)) return;
    event.preventDefault();
    event.stopPropagation();
    close(true);
  }

  // A dialog opened from inside the surface (the model library from Change…) sits on
  // top of it; the surface stays so focus can return to its opener afterwards.
  function inModal(node: Node): boolean {
    const element = node instanceof Element ? node : node.parentElement;
    return Boolean(element?.closest('[aria-modal="true"]'));
  }

  function onWindowFocusIn(event: FocusEvent): void {
    if (!open || pointerOnTrigger) return;
    const target = event.target;
    if (!(target instanceof Node)) return;
    if (surfaceEl?.contains(target) || target === triggerEl || inModal(target)) return;
    close(false);
  }

  function onWindowPointerEnd(): void {
    if (!usedPointer && !pointerOnTrigger) return;
    setTimeout(() => {
      usedPointer = false;
      pointerOnTrigger = false;
    }, 0);
  }

  function onSurfaceFocusOut(event: FocusEvent): void {
    if (!open || pointerOnTrigger) return;
    const next = event.relatedTarget;
    if (!(next instanceof Node)) return;
    if (surfaceEl?.contains(next) || inModal(next)) return;
    close(false);
  }
</script>

<svelte:window
  on:click={onWindowClick}
  on:keydown={onWindowKeydown}
  on:focusin={onWindowFocusIn}
  on:pointerup={onWindowPointerEnd}
  on:pointercancel={onWindowPointerEnd}
/>

{#if placement === 'row'}
  <span class="pop-anchor">
    <button
      bind:this={triggerEl}
      type="button"
      class={triggerClass}
      {disabled}
      aria-expanded={triggerRole === 'radio' ? undefined : open}
      aria-haspopup={triggerRole === 'radio' ? 'dialog' : undefined}
      aria-controls={open ? panelId : undefined}
      aria-label={triggerLabel}
      aria-describedby={triggerDescribedBy}
      title={triggerTitle}
      aria-busy={triggerBusy ? 'true' : undefined}
      role={triggerRole}
      aria-checked={triggerChecked}
      tabindex={triggerTabIndex}
      on:pointerdown={() => {
        usedPointer = true;
        pointerOnTrigger = true;
      }}
      on:keydown={(event) => {
        if (event.key === 'Enter' || event.key === ' ') usedPointer = false;
        triggerKeydown?.(event);
        if (!event.defaultPrevented && triggerRole !== 'radio') enterOpenSurface(event);
      }}
      on:click={handleTriggerClick}
    >
      <slot name="trigger" />
    </button>
    {#if open}
      <div
        bind:this={surfaceEl}
        id={panelId}
        class="pop"
        class:above
        class:align-left={align === 'left'}
        role="group"
        tabindex="-1"
        aria-label={label}
        style:width={`calc(${width}px * var(--col-scale, 1))`}
        style:max-width={maxWidth ? `${maxWidth}px` : undefined}
        style:max-height={maxHeight ? `${maxHeight}px` : undefined}
        style:transform={shiftX ? `translateX(${shiftX}px)` : undefined}
        on:focusout={onSurfaceFocusOut}
      >
        <slot {close} />
      </div>
    {/if}
  </span>
{:else}
  <button
    bind:this={triggerEl}
    type="button"
    class={triggerClass}
    {disabled}
    aria-expanded={open}
    aria-controls={open ? panelId : undefined}
    aria-label={triggerLabel}
    aria-describedby={triggerDescribedBy}
    title={triggerTitle}
    aria-busy={triggerBusy ? 'true' : undefined}
    on:pointerdown={() => {
      usedPointer = true;
      pointerOnTrigger = true;
    }}
    on:keydown={(event) => {
      if (event.key === 'Enter' || event.key === ' ') usedPointer = false;
    }}
    on:click={handleTriggerClick}
  >
    <slot name="trigger" />
  </button>
  {#if open}
    <div
      bind:this={surfaceEl}
      id={panelId}
      class="sheet"
      role="group"
      aria-label={label}
      style:bottom={sheetBottom !== undefined ? `${sheetBottom}px` : undefined}
      style:max-height={maxHeight ? `${maxHeight}px` : undefined}
      on:focusout={onSurfaceFocusOut}
    >
      <slot {close} />
    </div>
  {/if}
{/if}
