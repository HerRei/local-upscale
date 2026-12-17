<script module lang="ts">
  let closeActive: (() => void) | null = null;
</script>

<script lang="ts">
  /**
   * A "?" next to a setting that explains it on hover, click, or "?" while its control has focus;
   * Escape closes it. It stays out of the Tab order and wires its text as aria-describedby on the
   * control it explains.
   */
  import { onDestroy, onMount, tick } from 'svelte';
  import { t } from './lib/i18n';

  export let label: string;
  export let text: string;
  export let tone: 'help' | 'warning' = 'help';

  $: paragraphs = text.split('\n\n').filter(Boolean);

  let open = false;
  let above = false;
  let trigger: HTMLSpanElement;
  let tip: HTMLSpanElement;
  let controls: HTMLElement[] = [];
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

  function clearActive(): void {
    if (closeActive === closeSelf) closeActive = null;
  }

  function closeSelf(): void {
    open = false;
    clearActive();
  }

  onMount(() => {
    linkControls();
    // Capture phase so an open tip takes Escape before Popover/sheet/dialog window listeners.
    window.addEventListener('keydown', onWindowKeydown, true);
  });

  onDestroy(() => {
    window.removeEventListener('keydown', onWindowKeydown, true);
    clearActive();
    unlinkControls();
  });

  /** Opens above its trigger whenever room above >= tip height + 8 px; otherwise below. */
  async function show(): Promise<void> {
    if (open) return;
    if (closeActive && closeActive !== closeSelf) closeActive();
    closeActive = closeSelf;
    open = true;
    above = false;
    await tick();
    if (!tip || !open) return;
    const box = tip.getBoundingClientRect();
    let clip = { top: 0, bottom: window.innerHeight };
    for (let node = tip.parentElement; node; node = node.parentElement) {
      const overflowY = getComputedStyle(node).overflowY;
      if (overflowY !== 'visible' && overflowY !== '') {
        clip = node.getBoundingClientRect();
        break;
      }
    }
    const anchorEl =
      tip.offsetParent && tip.offsetParent !== document.body ? tip.offsetParent : trigger;
    const anchor = anchorEl?.getBoundingClientRect();
    const roomAbove = (anchor ? anchor.top : box.top) - clip.top;
    above = roomAbove >= box.height + 8;
  }

  function leave(event: MouseEvent): void {
    const next = event.relatedTarget as Node | null;
    if (
      next &&
      (next === tip || tip?.contains(next) || next === trigger || trigger?.contains(next))
    ) {
      return;
    }
    closeSelf();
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
      const active = document.activeElement;
      const owned =
        active === trigger ||
        (active instanceof Node &&
          controls.some((ctrl) => ctrl === active || ctrl.contains(active)));
      if (owned) {
        event.preventDefault();
        if (open) closeSelf();
        else void show();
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
  aria-label={tone === 'warning'
    ? $t('common.helpTip.warning', { label })
    : $t('common.helpTip.about', { label })}
  aria-describedby={id}
  on:mouseenter={show}
  on:mouseleave={leave}
  on:click={show}
  on:keydown={(event) => {
    if (event.key === 'Enter' || event.key === ' ') {
      event.preventDefault();
      void show();
    }
  }}
>
  {tone === 'warning' ? '!' : '?'}
</span><span
  bind:this={tip}
  class="help-tip-text"
  class:above
  role="tooltip"
  {id}
  hidden={!open}
  on:mouseleave={leave}
>
  {#if paragraphs.length > 1}{#each paragraphs as part, index (index)}<span class="help-tip-para">
        {part}
      </span>{/each}{:else}{text}{/if}
</span>
