<script lang="ts">
  import Icon from './Icon.svelte';
  import { t } from './lib/i18n';
  import { modal, scrimDismissAllowed } from './lib/modal';

  /** Visual shell variant: compact message/task modal or workspace sheet. */
  export let variant: 'modal' | 'sheet' = 'modal';
  /** Extra classes added to `.modal-backdrop`. */
  export let backdropClass = '';
  /** Extra classes added to the dialog surface (`.modal` or `.sheet`). */
  export let dialogClass = '';
  /** Accessible title element ID referenced by `aria-labelledby`. */
  export let titleId: string;
  /** Optional `aria-describedby` element ID. */
  export let describedBy = '';
  /** Optional heading rendered inside a canonical `.sheet-head` (workspace dialogs). */
  export let title = '';
  /** Shows the canonical top-right `×` close button inside `.sheet-head`. */
  export let showCloseButton = false;
  /** Accessible name of the `×` close button. */
  export let closeLabel = '';
  /** Called when the user dismisses via Esc, `×`, or an allowed scrim click. */
  export let onClose: (() => void) | undefined = undefined;
  /** When false (e.g. while moving models or validating), blocks Esc, `×`, and scrim dismissal. */
  export let canClose = true;
  /** Opt-in scrim dismissal (U27: only Settings when empty, Engine manager, About, FFmpeg notice). */
  export let closeOnScrim = false;
  /** Extra dirty flag that blocks scrim dismissal even on scrim-enabled dialogs. */
  export let dirty = false;
  /** Optional keydown handler on the dialog element. */
  export let onKeydown: ((event: KeyboardEvent) => void) | undefined = undefined;
  /** Bindable reference to the dialog DOM element. */
  export let dialogEl: HTMLElement | undefined = undefined;

  // Require press and release outside the dialog so a text-selection drag ending on the scrim never dismisses.
  let pressedInside = false;

  function onBackdropPointerDown(event: PointerEvent): void {
    pressedInside = event.target !== event.currentTarget;
  }

  function onBackdropClick(event: MouseEvent): void {
    const fromInside = pressedInside;
    pressedInside = false;
    if (fromInside || event.target !== event.currentTarget) return;
    if (!onClose || !scrimDismissAllowed(dialogEl, closeOnScrim, !canClose || dirty)) return;
    onClose();
  }

  function requestClose(): void {
    if (canClose) onClose?.();
  }
</script>

<!-- svelte-ignore a11y_no_static_element_interactions a11y_click_events_have_key_events -->
<div
  class={['modal-backdrop', backdropClass].filter(Boolean).join(' ')}
  role="presentation"
  on:pointerdown={onBackdropPointerDown}
  on:click={onBackdropClick}
>
  <div
    class={[variant, dialogClass].filter(Boolean).join(' ')}
    role="dialog"
    aria-modal="true"
    aria-labelledby={titleId}
    aria-describedby={describedBy || undefined}
    tabindex="-1"
    bind:this={dialogEl}
    use:modal={onClose ? requestClose : undefined}
    on:keydown={(event) => onKeydown?.(event)}
  >
    {#if title && variant === 'sheet'}
      <header class="sheet-head">
        <h2 id={titleId}>{title}</h2>
        <slot name="header-extra" />
        {#if showCloseButton || $$slots['header-right']}
          <div class="sheet-right">
            <slot name="header-right" />
            {#if showCloseButton}
              <button
                class="close"
                type="button"
                aria-label={closeLabel || $t('common.close')}
                disabled={!canClose}
                on:click={requestClose}
              >
                <Icon name="close" size={16} />
              </button>
            {/if}
          </div>
        {/if}
      </header>
      <slot />
    {:else}
      <slot />
    {/if}
  </div>
</div>
