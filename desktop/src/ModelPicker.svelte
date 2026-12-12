<script lang="ts">
  /**
   * The short list of models under a row (docs/design/gui-070-round.md, part 3): name first,
   * what it is good at below. A menu of radio items: the arrow keys move the focus and choose
   * nothing, Space or Enter chooses, Tab goes on to whatever follows the list.
   */
  import HelpTip from './HelpTip.svelte';
  import type { PickerOption } from './lib/modelPicker';

  /** The models to list, from `pickerOptions`. */
  export let options: readonly PickerOption[];
  /** The menu's accessible name: `Model for Noise`, `Upscaler model`. */
  export let menuName: string;
  export let tip =
    'Quick and Best mark what those presets use. Choosing a model here applies to this job, and All models opens the library with examples, speeds, and licences.';
  export let choose: (modelId: string) => void;

  let menu: HTMLDivElement | undefined;

  /** One stop for Tab: the chosen model, else the first one that can be chosen. */
  $: stopId =
    options.find((option) => option.chosen && !option.own)?.modelId ??
    options.find((option) => !option.disabled)?.modelId;

  function keydown(event: KeyboardEvent): void {
    const keys = ['ArrowDown', 'ArrowUp', 'ArrowLeft', 'ArrowRight', 'Home', 'End'];
    if (!keys.includes(event.key) || !menu) return;
    const items = Array.from(
      menu.querySelectorAll<HTMLButtonElement>('[role="menuitemradio"]:not(:disabled)'),
    );
    if (!items.length) return;
    event.preventDefault();
    const current = items.indexOf(event.target as HTMLButtonElement);
    const next =
      event.key === 'Home'
        ? 0
        : event.key === 'End'
          ? items.length - 1
          : (Math.max(current, 0) +
              (event.key === 'ArrowDown' || event.key === 'ArrowRight' ? 1 : -1) +
              items.length) %
            items.length;
    items[next].focus();
  }
</script>

<div class="picker-head">
  <span class="picker-label">Model</span><HelpTip label="Model" text={tip} />
</div>
<div
  class="picker"
  role="menu"
  tabindex="-1"
  aria-label={menuName}
  bind:this={menu}
  on:keydown={keydown}
>
  {#each options as option (option.modelId)}
    <button
      type="button"
      role="menuitemradio"
      class="picker-option"
      class:chosen={option.chosen}
      aria-checked={option.chosen}
      disabled={option.disabled || option.own}
      tabindex={option.modelId === stopId ? 0 : -1}
      data-autofocus={option.modelId === stopId ? '' : undefined}
      on:click={() => choose(option.modelId)}
    >
      <span class="picker-dot" aria-hidden="true">{option.chosen ? '✓' : ''}</span>
      <span class="picker-body">
        <span class="picker-line">
          <span class="picker-name">{option.name}</span>
          {#each option.presets as preset (preset)}<span class="pill {preset}"
              >{preset === 'quick' ? 'Quick' : 'Best'}</span
            >{/each}
        </span>
        <span class="picker-sub"
          >{[option.role, ...(option.disabledReason ? [option.disabledReason] : option.notes)]
            .filter(Boolean)
            .join(' · ')}</span
        >
      </span>
    </button>
  {/each}
</div>

<style>
  .picker-head {
    position: relative;
    display: flex;
    align-items: center;
    margin: var(--space-4) 0 var(--space-1);
  }
  .picker-label {
    color: var(--secondary);
    font-size: var(--text-md);
  }
  .picker {
    display: flex;
    flex-direction: column;
  }
  .picker-option {
    display: flex;
    align-items: flex-start;
    gap: 7px;
    width: 100%;
    padding: var(--space-3) 7px;
    border: 0;
    border-radius: var(--radius);
    background: transparent;
    color: var(--text);
    font: inherit;
    font-size: var(--text-md);
    text-align: left;
  }
  .picker-option.chosen {
    background: var(--row-selected);
  }
  .picker-option:hover:not(:disabled) {
    background: var(--hover);
  }
  .picker-option:disabled {
    cursor: default;
    opacity: 0.6;
  }
  .picker-option.chosen:disabled {
    opacity: 1;
  }
  .picker-dot {
    flex: none;
    width: 1em;
    color: var(--accent-text);
    font-weight: 600;
    line-height: 1.4;
  }
  .picker-body {
    display: flex;
    flex-direction: column;
    min-width: 0;
    flex: 1 1 auto;
  }
  .picker-line {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: space-between;
    gap: var(--space-1) var(--space-3);
  }
  .picker-name {
    min-width: 0;
    overflow-wrap: anywhere;
    font-weight: 500;
  }
  .picker-sub {
    color: var(--secondary);
    font-size: var(--text-sm);
    line-height: 1.4;
  }
</style>
