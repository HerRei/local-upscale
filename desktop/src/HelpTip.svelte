<script module lang="ts">
  interface ActiveTip {
    pinned: boolean;
    close: () => void;
  }

  let active: ActiveTip | null = null;
  let lastClosedAt = -Infinity;
  let lastClosedBy: (() => void) | null = null;
</script>

<script lang="ts">
  /**
   * A "?" next to a setting that explains it on hover (after a short delay), click (pinned), or
   * "?" while its control has focus; Escape closes it. It stays out of the Tab order and wires its
   * text as aria-describedby on the control it explains.
   */
  import { onDestroy, onMount, tick } from 'svelte';
  import { t } from './lib/i18n';

  const HOVER_DELAY_MS = 250;
  const FAST_SCAN_MS = 400;
  const LEAVE_GRACE_MS = 100;
  const CLICK_LEAVE_IGNORE_MS = 50;
  const TRIGGER_GAP_PX = 4;
  const MIN_INSET_WIDTH_PX = 120;

  export let label: string;
  export let text: string;
  export let tone: 'help' | 'warning' = 'help';
  /** CSS selector of the control this tip explains, looked up in the tip's own row, for rows
   * whose control is not a plain input or labelled element (a menu button). */
  export let control = '';

  $: paragraphs = text.split('\n\n').filter(Boolean);

  let open = false;
  let pinned = false;
  let above = false;
  let insetLeft = '';
  let insetRight = '';
  let trigger: HTMLSpanElement;
  let tip: HTMLSpanElement;
  let controls: HTMLElement[] = [];
  let hoverTimer: ReturnType<typeof setTimeout> | null = null;
  let graceTimer: ReturnType<typeof setTimeout> | null = null;
  let lastClickAt = -Infinity;
  let scrollListening = false;
  const id = `help-${label.toLowerCase().replace(/[^a-z0-9]+/g, '-')}`;

  const NON_TEXT_INPUT_TYPES = new Set([
    'checkbox',
    'radio',
    'button',
    'submit',
    'reset',
    'range',
    'color',
    'file',
  ]);

  function isTextField(target: EventTarget | null): boolean {
    if (!(target instanceof HTMLElement)) return false;
    if (target.isContentEditable) return true;
    if (target.tagName === 'TEXTAREA') return true;
    if (target.tagName === 'INPUT') {
      return !NON_TEXT_INPUT_TYPES.has((target as HTMLInputElement).type.toLowerCase());
    }
    return false;
  }

  function findDescribedControls(el: HTMLElement | undefined): HTMLElement[] {
    if (!el) return [];
    const found: HTMLElement[] = [];
    const add = (node: Element | null | undefined) => {
      if (node instanceof HTMLElement && node !== el && !found.includes(node)) found.push(node);
    };
    if (control) {
      const row = el.closest('.plan-row, .panel-row, .field-row, .setting-row, .expert-row');
      add(row?.querySelector(control));
      if (found.length > 0) return found;
    }
    const prev = el.previousElementSibling;
    if (prev instanceof HTMLLabelElement) {
      if (prev.htmlFor) add(document.getElementById(prev.htmlFor));
      else add(prev.querySelector('input, select, textarea'));
    } else if (prev && /^(BUTTON|INPUT|SELECT|TEXTAREA)$/.test(prev.tagName)) {
      add(prev);
    } else if (prev?.id) {
      const scope =
        el.closest('.panel-row, .field-row, .setting-row, .creativity-row, .expert-row') ??
        el.parentElement?.parentElement;
      if (scope) {
        for (const node of scope.querySelectorAll(`[aria-labelledby~="${CSS.escape(prev.id)}"]`)) {
          add(node);
        }
      }
    }
    // A plan row (the Model and Size rows of the Enhance pane) can hold several label and
    // control pairs: the tip describes the control after its own label.
    const planStage = el.closest('.plan-row .stage, .plan-row .panel-key');
    if (found.length === 0 && planStage) {
      add(planStage.nextElementSibling?.querySelector('button:not(.help-tip)'));
    }
    if (found.length === 0) {
      const row = el.closest('.panel-row, .field-row, .setting-row, .expert-row');
      if (row) {
        add(
          row.querySelector('input, select, textarea, [role="radiogroup"], button:not(.help-tip)'),
        );
      }
    }
    return found;
  }

  function linkControls(): void {
    const next = findDescribedControls(trigger);
    for (const ctrl of next) {
      const tokens = (ctrl.getAttribute('aria-describedby') ?? '').split(/\s+/).filter(Boolean);
      if (!tokens.includes(id)) {
        ctrl.setAttribute('aria-describedby', [...tokens, id].join(' '));
      }
    }
    controls = next;
  }

  function unlinkControls(): void {
    for (const ctrl of controls) {
      const tokens = (ctrl.getAttribute('aria-describedby') ?? '')
        .split(/\s+/)
        .filter((token) => token && token !== id);
      if (tokens.length > 0) ctrl.setAttribute('aria-describedby', tokens.join(' '));
      else ctrl.removeAttribute('aria-describedby');
    }
    controls = [];
  }

  function clearHoverTimer(): void {
    if (hoverTimer !== null) {
      clearTimeout(hoverTimer);
      hoverTimer = null;
    }
  }

  function clearGraceTimer(): void {
    if (graceTimer !== null) {
      clearTimeout(graceTimer);
      graceTimer = null;
    }
  }

  function attachScrollListener(): void {
    if (scrollListening) return;
    window.addEventListener('scroll', onScroll, true);
    scrollListening = true;
  }

  function detachScrollListener(): void {
    if (!scrollListening) return;
    window.removeEventListener('scroll', onScroll, true);
    scrollListening = false;
  }

  function clearActive(): void {
    if (active?.close === closeSelf) active = null;
  }

  function closeSelf(recordClose = true): void {
    clearHoverTimer();
    clearGraceTimer();
    const wasOpen = open;
    open = false;
    pinned = false;
    insetLeft = '';
    insetRight = '';
    detachScrollListener();
    clearActive();
    if (wasOpen && recordClose) {
      lastClosedAt = Date.now();
      lastClosedBy = closeSelf;
    }
  }

  function getClipRect(el: HTMLElement): {
    top: number;
    bottom: number;
    left: number;
    right: number;
  } {
    for (let node = el.parentElement; node; node = node.parentElement) {
      const overflowY = getComputedStyle(node).overflowY;
      if (overflowY !== 'visible' && overflowY !== '') {
        const rect = node.getBoundingClientRect();
        return { top: rect.top, bottom: rect.bottom, left: rect.left, right: rect.right };
      }
    }
    return { top: 0, bottom: window.innerHeight, left: 0, right: window.innerWidth };
  }

  onMount(() => {
    linkControls();
    // Capture phase so an open tip takes Escape before Popover/sheet/dialog window listeners.
    window.addEventListener('keydown', onWindowKeydown, true);
  });

  onDestroy(() => {
    window.removeEventListener('keydown', onWindowKeydown, true);
    closeSelf(false);
    if (lastClosedBy === closeSelf) {
      lastClosedAt = -Infinity;
      lastClosedBy = null;
    }
    unlinkControls();
  });

  /** Opens above its trigger whenever room above >= tip height + 8 px; otherwise below. */
  async function openTip(asPinned: boolean): Promise<void> {
    clearHoverTimer();
    clearGraceTimer();
    if (open) {
      if (asPinned && !pinned) {
        pinned = true;
        if (active?.close === closeSelf) active.pinned = true;
      }
      return;
    }
    if (active && active.close !== closeSelf) {
      if (active.pinned && !asPinned) return;
      active.close();
    }
    active = { pinned: asPinned, close: closeSelf };
    open = true;
    pinned = asPinned;
    above = false;
    insetLeft = '';
    insetRight = '';
    attachScrollListener();
    await tick();
    if (!tip || !open) return;

    const anchorEl =
      tip.offsetParent && tip.offsetParent !== document.body ? tip.offsetParent : trigger;
    const anchor = anchorEl?.getBoundingClientRect();
    const trig = trigger?.getBoundingClientRect();
    const rawBox = tip.getBoundingClientRect();

    // Inset a row-spanning tip on the trigger's side so moving straight up/down a column of "?"
    // triggers never crosses an open tip.
    if (
      anchor &&
      trig &&
      anchor.width > 0 &&
      trig.width > 0 &&
      rawBox.left >= anchor.left - 1 &&
      rawBox.right <= anchor.right + 1 &&
      Math.abs(rawBox.width - anchor.width) <= 36 &&
      rawBox.left < trig.right &&
      rawBox.right > trig.left
    ) {
      const leftRoom = trig.left - anchor.left;
      const rightRoom = anchor.right - trig.right;
      if (rightRoom >= leftRoom) {
        if (rightRoom - TRIGGER_GAP_PX >= MIN_INSET_WIDTH_PX) {
          insetLeft = `${Math.max(0, Math.ceil(trig.right - anchor.left) + TRIGGER_GAP_PX)}px`;
        }
      } else if (leftRoom - TRIGGER_GAP_PX >= MIN_INSET_WIDTH_PX) {
        insetRight = `${Math.max(0, Math.ceil(anchor.right - trig.left) + TRIGGER_GAP_PX)}px`;
      }
    }

    if (insetLeft || insetRight) {
      await tick();
      if (!tip || !open) return;
    }

    const box = tip.getBoundingClientRect();
    const clip = getClipRect(tip);
    const roomAbove = (anchor ? anchor.top : box.top) - clip.top;
    above = roomAbove >= box.height + 8;
  }

  function onTriggerMouseEnter(): void {
    clearGraceTimer();
    if (active?.pinned) return;
    if (open) return;
    const anotherHoverOpen = Boolean(active && !active.pinned && active.close !== closeSelf);
    const fastScan = lastClosedBy !== closeSelf && Date.now() - lastClosedAt < FAST_SCAN_MS;
    if (anotherHoverOpen || fastScan) {
      void openTip(false);
      return;
    }
    clearHoverTimer();
    hoverTimer = setTimeout(() => {
      hoverTimer = null;
      if (!active?.pinned) void openTip(false);
    }, HOVER_DELAY_MS);
  }

  function onTriggerMouseLeave(): void {
    // A hover tip closes the moment the pointer leaves its "?": it never holds the pointer, so
    // moving down a column of controls is not blocked (owner, 20 Dec). Click pins a tip instead.
    clearHoverTimer();
    if (!open || pinned) return;
    if (Date.now() - lastClickAt < CLICK_LEAVE_IGNORE_MS) return;
    clearGraceTimer();
    closeSelf();
  }

  function onTipMouseEnter(): void {
    clearGraceTimer();
  }

  function onTipMouseLeave(event: MouseEvent): void {
    if (!open || pinned) return;
    if (Date.now() - lastClickAt < CLICK_LEAVE_IGNORE_MS) return;
    const next = event.relatedTarget as Node | null;
    if (
      next &&
      (next === trigger || trigger?.contains(next) || next === tip || tip?.contains(next))
    ) {
      return;
    }
    closeSelf();
  }

  function onTriggerClick(): void {
    lastClickAt = Date.now();
    clearHoverTimer();
    clearGraceTimer();
    if (open && pinned) {
      closeSelf();
    } else {
      void openTip(true);
    }
  }

  function onScroll(): void {
    if (!open) return;
    if (!pinned) {
      closeSelf();
      return;
    }
    if (!trigger) return;
    const clip = getClipRect(trigger);
    const rect = trigger.getBoundingClientRect();
    if (
      rect.bottom <= clip.top ||
      rect.top >= clip.bottom ||
      rect.right <= clip.left ||
      rect.left >= clip.right
    ) {
      closeSelf();
    }
  }

  function onWindowKeydown(event: KeyboardEvent): void {
    if (event.key === 'Escape' && open) {
      closeSelf();
      event.preventDefault();
      event.stopImmediatePropagation();
      return;
    }
    if (event.key === '?' && !event.ctrlKey && !event.metaKey && !event.altKey) {
      if (isTextField(event.target)) return;
      if (controls.length === 0) linkControls();
      const focused = document.activeElement;
      const owned =
        focused === trigger ||
        (focused instanceof Node &&
          controls.some((ctrl) => ctrl === focused || ctrl.contains(focused)));
      if (owned) {
        event.preventDefault();
        if (open && pinned) closeSelf();
        else void openTip(true);
      }
    }
  }

  function onWindowFocusIn(event: FocusEvent): void {
    if (!open) return;
    const target = event.target;
    if (!(target instanceof Node)) return;
    if (
      target === trigger ||
      trigger?.contains(target) ||
      target === tip ||
      tip?.contains(target) ||
      controls.some((ctrl) => ctrl === target || ctrl.contains(target))
    ) {
      return;
    }
    closeSelf();
  }

  function onWindowClick(event: MouseEvent): void {
    if (!open) return;
    const path = event.composedPath();
    if ((trigger && path.includes(trigger)) || (tip && path.includes(tip))) return;
    closeSelf();
  }
</script>

<svelte:window on:focusin={onWindowFocusIn} on:click={onWindowClick} />

<!-- Not a <button>: a button inside a disabled fieldset (settings while a job runs) is
     disabled too, and reading help stays allowed then. -->
<span
  bind:this={trigger}
  role="button"
  tabindex="-1"
  class="help-tip"
  class:warning={tone === 'warning'}
  class:pinned={open && pinned}
  aria-label={tone === 'warning'
    ? $t('common.helpTip.warning', { label })
    : $t('common.helpTip.about', { label })}
  aria-describedby={id}
  on:mouseenter={onTriggerMouseEnter}
  on:mouseleave={onTriggerMouseLeave}
  on:click={onTriggerClick}
  on:keydown={(event) => {
    if (event.key === 'Enter' || event.key === ' ') {
      event.preventDefault();
      if (open && pinned) closeSelf();
      else void openTip(true);
    }
  }}
>
  {tone === 'warning' ? '!' : '?'}
</span><span
  bind:this={tip}
  class="help-tip-text"
  class:above
  class:hover-only={open && !pinned}
  style:left={insetLeft || undefined}
  style:right={insetRight || undefined}
  role="tooltip"
  {id}
  hidden={!open}
  on:mouseenter={onTipMouseEnter}
  on:mouseleave={onTipMouseLeave}
>
  {#if paragraphs.length > 1}{#each paragraphs as part, index (index)}<span class="help-tip-para">
        {part}
      </span>{/each}{:else}{text}{/if}
</span>
