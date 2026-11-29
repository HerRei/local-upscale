<script lang="ts">
  import Popover from './Popover.svelte';
  import { CREATIVITY_MAX, CREATIVITY_STOPS, creativityLabel } from './lib/photoBundles';

  /** The model's short name, the head of the popover. */
  export let modelName: string;
  /** The saved creativity, 0 to 8. */
  export let value: number;
  /** A locked panel, or a model that cannot run here: the value stays readable and does not open. */
  export let disabled = false;
  /** `Labs · 4.4 GB download · needs 10 GB of GPU memory`. */
  export let facts: string;
  /** Whether the preview patch is on offer, so the popover can link to it. */
  export let canSee = false;
  export let onChange: (value: number) => void;
  export let onSee: () => void;
  export let radioGroupKeydown: (event: KeyboardEvent) => void;

  $: label = creativityLabel(value);
</script>

<div class="panel-row creativity-row">
  <span></span>
  <div class="creativity-line">
    <span class="creativity-name">Creativity</span>
    <Popover
      label="Creativity options"
      width={250}
      triggerClass="fix-value"
      triggerLabel={`Creativity options, ${label}`}
      triggerTitle={`Creativity ${value} of ${CREATIVITY_MAX}`}
      {disabled}
    >
      <svelte:fragment slot="trigger">
        <span class="fix-value-text">{label}</span><svg
          class="pop-chevron"
          aria-hidden="true"
          xmlns="http://www.w3.org/2000/svg"
          width="12"
          height="12"
          viewBox="0 0 24 24"
          fill="none"
          stroke="currentColor"
          stroke-width="2.25"
          stroke-linecap="round"
          stroke-linejoin="round"><path d="m6 9 6 6 6-6" /></svg
        >
      </svelte:fragment>
      <div class="fix-pop-head">{modelName}</div>
      <div class="seg-inline strength-switch" role="radiogroup" aria-label="Creativity">
        {#each CREATIVITY_STOPS as stop (stop.value)}
          <button
            type="button"
            role="radio"
            aria-checked={value === stop.value}
            class:active={value === stop.value}
            title={`${stop.title} (${stop.value} of ${CREATIVITY_MAX})`}
            on:keydown={radioGroupKeydown}
            on:click={() => onChange(stop.value)}>{stop.label}</button
          >
        {/each}
      </div>
      {#if !CREATIVITY_STOPS.some((stop) => stop.value === value)}<p class="fix-pop-note">
          This recipe set creativity {value} of {CREATIVITY_MAX}, between the stops.
        </p>{/if}
      <p class="fix-pop-note creativity-facts">{facts}</p>
      <p class="fix-pop-note">
        Faithful stays closest to the photo; Creative adds the most detail of its own, and more of
        it is made up. At 4× the model redraws faces at every level, so they are not the real
        people, and at Creative they look older. Clear lettering stays exact; at Creative, damaged
        lettering can turn into other letters.
      </p>
      {#if canSee}
        <div class="fix-pop-change">
          <button class="link-button" type="button" on:click={onSee}>See it on this photo</button>
        </div>
      {/if}
    </Popover>
  </div>
</div>

<style>
  .creativity-line {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 6px;
    min-width: 0;
    min-height: calc(30px * var(--ui-scale));
    font-size: calc(12px * var(--ui-scale));
  }
  .creativity-line > :global(.pop-anchor) {
    flex: 1 1 0;
    min-width: 0;
    justify-content: flex-end;
  }
  .creativity-line :global(.fix-value) {
    max-width: 100%;
  }
  .creativity-name {
    flex: none;
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
</style>
