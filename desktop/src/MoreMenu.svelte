<script module lang="ts">
  let nextMenuId = 0;

  export interface MoreMenuItem {
    id: string;
    label: string;
    shortcut?: string;
    disabled?: boolean;
    busy?: boolean;
    title?: string;
    danger?: boolean;
    separatorBefore?: boolean;
    onSelect: () => void;
  }
</script>

<script lang="ts">
  import { tick } from 'svelte';
  import Icon from './Icon.svelte';

  interface Props {
    label: string;
    items: readonly MoreMenuItem[];
    align?: 'right' | 'left';
    title?: string;
    disabled?: boolean;
    triggerClass?: string;
  }

  let {
    label,
    items,
    align = 'right',
    title,
    disabled = false,
    triggerClass = '',
  }: Props = $props();

  const menuId = `more-menu-${++nextMenuId}`;
  let open = $state(false);
  let anchorEl: HTMLSpanElement | undefined = $state();
  let triggerEl: HTMLButtonElement | undefined = $state();
  let menuEl: HTMLDivElement | undefined = $state();
  let usedPointer = false;

  function enabledItems(): HTMLButtonElement[] {
    if (!menuEl) return [];
    return [...menuEl.querySelectorAll<HTMLButtonElement>('[role="menuitem"]:not(:disabled)')];
  }

  function close(returnFocus = false): void {
    if (!open) return;
    open = false;
    if (returnFocus) triggerEl?.focus();
  }

  async function openMenu(focusEdge: 'none' | 'first' | 'last'): Promise<void> {
    if (disabled || !items.length) return;
    open = true;
    await tick();
    if (focusEdge === 'none') return;
    const enabled = enabledItems();
    if (!enabled.length) return;
    (focusEdge === 'last' ? enabled[enabled.length - 1] : enabled[0]).focus();
  }

  function onTriggerClick(event: MouseEvent): void {
    if (disabled) return;
    const byKeyboard = !usedPointer && event.detail === 0;
    usedPointer = false;
    if (open) {
      close(false);
      return;
    }
    void openMenu(byKeyboard ? 'first' : 'none');
  }

  function onTriggerKeydown(event: KeyboardEvent): void {
    if (event.key === 'Enter' || event.key === ' ') {
      usedPointer = false;
      return;
    }
    if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
      event.preventDefault();
      if (!open) {
        void openMenu(event.key === 'ArrowUp' ? 'last' : 'first');
      } else {
        const enabled = enabledItems();
        if (enabled.length) {
          (event.key === 'ArrowUp' ? enabled[enabled.length - 1] : enabled[0]).focus();
        }
      }
    }
  }

  function onMenuKeydown(event: KeyboardEvent): void {
    if (event.key === 'Escape') {
      event.preventDefault();
      event.stopPropagation();
      close(true);
      return;
    }
    if (event.key === 'Tab') {
      close(false);
      return;
    }
    if (!['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(event.key)) return;
    const enabled = enabledItems();
    if (!enabled.length) return;
    event.preventDefault();
    const current = enabled.indexOf(document.activeElement as HTMLButtonElement);
    const next =
      event.key === 'Home'
        ? 0
        : event.key === 'End'
          ? enabled.length - 1
          : ((current < 0 ? 0 : current) + (event.key === 'ArrowUp' ? -1 : 1) + enabled.length) %
            enabled.length;
    enabled[next].focus();
  }

  function onWindowPointerDown(event: PointerEvent): void {
    if (!open || !anchorEl) return;
    if (event.target instanceof Node && anchorEl.contains(event.target)) return;
    close(false);
  }

  function onWindowKeydown(event: KeyboardEvent): void {
    if (!open || event.defaultPrevented || event.key !== 'Escape') return;
    event.preventDefault();
    event.stopPropagation();
    close(true);
  }

  function onWindowFocusIn(event: FocusEvent): void {
    if (!open || !anchorEl) return;
    if (event.target instanceof Node && anchorEl.contains(event.target)) return;
    close(false);
  }

  function selectItem(item: MoreMenuItem, event: MouseEvent): void {
    if (item.disabled) return;
    const byKeyboard = event.detail === 0;
    close(byKeyboard);
    item.onSelect();
  }
</script>

<svelte:window
  onpointerdown={onWindowPointerDown}
  onkeydown={onWindowKeydown}
  onfocusin={onWindowFocusIn}
/>

<span class="pop-anchor more-menu" bind:this={anchorEl}>
  <button
    bind:this={triggerEl}
    type="button"
    class={['button', 'more-trigger', triggerClass]}
    {disabled}
    aria-label={label}
    title={title ?? label}
    aria-haspopup="menu"
    aria-expanded={open}
    aria-controls={open ? menuId : undefined}
    onpointerdown={() => (usedPointer = true)}
    onkeydown={onTriggerKeydown}
    onclick={onTriggerClick}
  >
    <Icon name="more" size={16} />
  </button>
  {#if open}
    <div
      bind:this={menuEl}
      id={menuId}
      class="pop above preview-menu more-pop"
      class:align-left={align === 'left'}
      role="menu"
      tabindex="-1"
      aria-label={label}
      onkeydown={onMenuKeydown}
    >
      {#each items as item, index (item.id)}
        {#if item.separatorBefore && index > 0}
          <hr class="more-sep" />
        {/if}
        <button
          type="button"
          role="menuitem"
          class:danger={item.danger}
          disabled={item.disabled}
          aria-busy={item.busy ? 'true' : undefined}
          title={item.title || undefined}
          onclick={(event) => selectItem(item, event)}
        >
          <span>{item.label}</span>
          {#if item.shortcut}<kbd aria-hidden="true">{item.shortcut}</kbd>{/if}
        </button>
      {/each}
    </div>
  {/if}
</span>

<style>
  .more-menu {
    display: inline-flex;
    flex: none;
  }
  .more-trigger {
    display: inline-grid;
    place-items: center;
    padding: 0;
    min-width: var(--control-h, 30px);
    width: var(--control-h, 30px);
  }
  .more-pop {
    min-width: 168px;
  }
  .more-pop [role='menuitem'].danger:not(:disabled) {
    color: var(--danger-text);
  }
  .more-sep {
    margin: var(--space-1) var(--space-2);
    border: 0;
    border-top: 1px solid var(--divider);
  }
</style>
