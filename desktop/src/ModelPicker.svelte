<script lang="ts">
  /**
   * The short list of models under a row (docs/design/gui-070-round.md, part 3): name first,
   * what it is good at below. A menu of radio items: the arrow keys move the focus and choose
   * nothing, Space or Enter chooses, Tab goes on to whatever follows the list.
   */
  import HelpTip from './HelpTip.svelte';
  import Icon from './Icon.svelte';
  import { keepUnits } from './lib/format';
  import { t } from './lib/i18n';
  import { tabFromKey } from './lib/keyboard';
  import type { PickerOption } from './lib/modelPicker';

  /** The models to list, from `pickerOptions` or `StepModelSelect`. */
  export let options: readonly PickerOption[];
  /** The menu's accessible name: `Model for Noise`, `Upscaler model`, `Method`. */
  export let menuName: string;
  /** Visible heading above the menu. */
  export let label: string | undefined = undefined;
  export let showHead = true;
  export let tip: string | undefined = undefined;
  export let disabled = false;
  export let compact = false;
  export let choose: (modelId: string) => void;
  /** Optional footer link label (`All {n} models…`) and handler to open the library. */
  export let allModelsLabel = '';
  export let onAllModels: (() => void) | undefined = undefined;

  let menu: HTMLDivElement | undefined;

  $: resolvedLabel = label ?? $t('benchmark.task.defaultModel');
  $: resolvedTip = tip ?? $t('modelPicker.tip');

  function optionDisabled(option: PickerOption): boolean {
    return disabled || option.disabled || option.own || Boolean(option.soon);
  }

  function optionSub(option: PickerOption): string {
    return [option.role, ...(option.disabledReason ? [option.disabledReason] : option.notes)]
      .filter(Boolean)
      .join(' · ');
  }

  $: optionTitle = (option: PickerOption): string | undefined => {
    if (option.title) return option.title;
    if (option.soon) return $t('modelPicker.comingInUpdate');
    if (disabled) return $t('modelPicker.availableWhenFinished');
    return undefined;
  };

  /** One stop for Tab: the chosen enabled model, else the first one that can be chosen. */
  $: stopId = disabled
    ? undefined
    : (options.find((option) => option.chosen && !optionDisabled(option))?.modelId ??
      options.find((option) => !optionDisabled(option))?.modelId);

  function select(option: PickerOption): void {
    if (optionDisabled(option)) return;
    choose(option.modelId);
  }

  function keydown(event: KeyboardEvent): void {
    if (disabled || !menu) return;
    const items = Array.from(
      menu.querySelectorAll<HTMLButtonElement>('[role="menuitemradio"]:not(:disabled)'),
    );
    if (!items.length) return;
    const current = Math.max(0, items.indexOf(event.target as HTMLButtonElement));
    const next =
      tabFromKey(event.key, current, items.length, 'vertical') ??
      tabFromKey(event.key, current, items.length, 'horizontal');
    if (next !== null) {
      event.preventDefault();
      items[next].focus();
      return;
    }
    if (
      event.key.length === 1 &&
      !event.ctrlKey &&
      !event.metaKey &&
      !event.altKey &&
      event.key !== ' '
    ) {
      const ch = event.key.toLowerCase();
      for (let offset = 1; offset <= items.length; offset++) {
        const candidate = items[(current + offset) % items.length];
        const name =
          candidate.querySelector('.picker-name')?.textContent?.trim().toLowerCase() ?? '';
        if (name.startsWith(ch)) {
          event.preventDefault();
          candidate.focus();
          return;
        }
      }
    }
  }
</script>

{#if showHead}
  <div class="picker-head">
    <span class="picker-label">{resolvedLabel}</span><HelpTip
      label={resolvedLabel}
      text={resolvedTip}
    />
  </div>
{/if}
<div
  class="picker"
  class:compact
  role="menu"
  tabindex="-1"
  aria-label={menuName}
  aria-disabled={disabled ? 'true' : undefined}
  bind:this={menu}
  on:keydown={keydown}
>
  {#each options as option (option.modelId)}
    {@const isChosen = option.chosen && !option.soon}
    {@const isDisabled = optionDisabled(option)}
    {@const sub = optionSub(option)}
    <button
      type="button"
      role="menuitemradio"
      class="picker-option"
      class:chosen={isChosen}
      class:soon={Boolean(option.soon)}
      aria-checked={isChosen}
      disabled={isDisabled}
      title={optionTitle(option)}
      tabindex={option.modelId === stopId ? 0 : -1}
      data-autofocus={option.modelId === stopId ? '' : undefined}
      on:click={() => select(option)}
    >
      <span class="picker-dot" aria-hidden="true">
        {#if isChosen}<Icon name="check" size={12} />{/if}
      </span>
      <span class="picker-body">
        <span class="picker-line">
          <span class="picker-name">
            {option.name}{#if option.suffix}{' '}<span class="picker-suffix">
                {option.suffix.trimStart()}
              </span>{:else if option.soon && !option.name.endsWith(` ${$t('modelPicker.suffixSoon')}`)}{' '}<span
                class="picker-suffix"
              >
                {$t('modelPicker.suffixSoon')}
              </span>{/if}
          </span>
          {#each option.presets as preset (preset)}<span class="pill {preset}">
              {preset === 'quick' ? $t('benchmark.role.quick') : $t('benchmark.role.best')}
            </span>{/each}
        </span>
        {#if sub}<span class="picker-sub">{keepUnits(sub)}</span>{/if}
      </span>
    </button>
  {/each}
</div>
{#if allModelsLabel && onAllModels}
  <div class="picker-foot">
    <button
      type="button"
      class="link-button"
      {disabled}
      title={disabled ? $t('shell.enhance.lockedTitle') : undefined}
      on:click={onAllModels}
    >
      {allModelsLabel}
    </button>
  </div>
{/if}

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
  .picker.compact .picker-option {
    padding-block: var(--space-2);
  }
  .picker-option.chosen {
    background: var(--row-selected);
  }
  /* On the selected row the muted preset pills need the full text colour to stay readable. */
  .picker-option.chosen .pill {
    color: var(--text);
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
  .picker-option.soon .picker-name {
    color: var(--secondary);
  }
  .picker-suffix {
    color: var(--secondary);
    font-weight: 400;
  }
  .picker-dot {
    flex: none;
    display: inline-flex;
    align-items: center;
    justify-content: center;
    width: 14px;
    height: 17px;
    color: var(--accent-text);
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
  .picker-foot {
    display: flex;
    justify-content: flex-end;
    margin-top: var(--space-3);
    padding-top: var(--space-3);
    border-top: 1px solid var(--divider);
  }
</style>
