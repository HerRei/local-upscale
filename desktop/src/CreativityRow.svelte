<script lang="ts">
  import HelpTip from './HelpTip.svelte';
  import { formatNumber, t } from './lib/i18n';
  import { CREATIVITY_MAX, creativityStops } from './lib/photoBundles';

  /** The model's short name (kept for prop compatibility). */
  export let modelName = '';
  /** The saved creativity, 0 to 8. */
  export let value: number;
  /** A locked panel, or a model that cannot run here: the boxes stay readable and disabled. */
  export let disabled = false;
  /** Model facts line (kept for prop compatibility). */
  export let facts = '';
  /** Whether the preview patch is on offer, so the row can link to it. */
  export let canSee = false;
  export let onChange: (value: number) => void;
  export let onSee: () => void = () => {};
  export let radioGroupKeydown: (event: KeyboardEvent) => void;

  $: void modelName;
  $: void facts;
  $: stops = creativityStops($t);
  $: betweenStops = !stops.some((stop) => stop.value === value);
</script>

<div class="panel-row creativity-row">
  <div class="panel-key creativity-key">
    <span class="panel-label" id="creativity-label">{$t('enhance.creativity.label')}</span><HelpTip
      label={$t('enhance.creativity.label')}
      text={$t('enhance.creativity.tip')}
    />
  </div>
  <div class="seg-inline creativity-switch" role="radiogroup" aria-labelledby="creativity-label">
    {#each stops as stop (stop.value)}
      <button
        type="button"
        role="radio"
        aria-checked={value === stop.value}
        tabindex={value === stop.value ? 0 : -1}
        class:active={value === stop.value}
        {disabled}
        title={$t('enhance.creativity.optionTitle', {
          title: stop.title,
          value: formatNumber(stop.value, { useGrouping: false }),
          max: formatNumber(CREATIVITY_MAX, { useGrouping: false }),
        })}
        on:keydown={radioGroupKeydown}
        on:click={() => onChange(stop.value)}
      >
        {stop.label}
      </button>
    {/each}
  </div>
  {#if betweenStops}
    <p class="creativity-note">
      {$t('enhance.creativity.betweenStops', {
        value: formatNumber(value, { useGrouping: false }),
        max: formatNumber(CREATIVITY_MAX, { useGrouping: false }),
      })}
    </p>
  {/if}
  {#if canSee}
    <div class="creativity-see">
      <button class="link-button" type="button" {disabled} on:click={onSee}>
        {$t('enhance.fix.seeOnPhoto')}
      </button>
    </div>
  {/if}
</div>

<style>
  .creativity-row {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: var(--space-2) 0;
    margin-top: var(--space-3);
  }
  .creativity-key {
    flex: 0 0 76px;
    min-width: max-content;
  }
  .creativity-switch {
    flex: 1 1 176px;
    min-width: 0;
    grid-template-columns: repeat(3, minmax(0, 1fr));
  }
  .creativity-switch button {
    padding: 0 var(--space-2);
    font-size: calc(11.5px * var(--ui-scale));
    white-space: nowrap;
  }
  .creativity-note,
  .creativity-see {
    flex: 1 0 100%;
    padding-left: 76px;
    margin: var(--space-1) 0 0;
    color: var(--secondary);
    font-size: calc(11.5px * var(--ui-scale));
    line-height: 1.35;
  }
</style>
