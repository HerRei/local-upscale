<script lang="ts">
  import { onDestroy } from 'svelte';
  import HelpTip from './HelpTip.svelte';
  import {
    VSR_TUNING_SLIDERS,
    vsrAmountOf,
    vsrAutoOf,
    type VsrTuningParam,
  } from './lib/videoEngines';

  /** Stored `primary_params` holding `vsr_auto` and the four 0..1 tuning amounts. */
  export let primaryParams: Record<string, number | boolean> | undefined = undefined;
  /** A locked panel or an unavailable model keeps the controls readable and disabled. */
  export let disabled = false;
  /** Commits the merged `primary_params` object on mode switch or slider `change`. */
  export let onChange: (next: Record<string, number | boolean>) => void;
  /** Live preview params while dragging a slider (`input`), or `null` when released. */
  export let onPreview: (params: Record<string, number | boolean> | null) => void = () => {};
  export let radioGroupKeydown: (event: KeyboardEvent) => void = () => {};

  const TUNING_TIP =
    'Automatic measures the clip and sets the four amounts scene by scene. By hand fixes them for the whole clip: Compression removes blocks, Detail brings back texture, Sharpen firms edges, Noise removes grain.';

  let drafts: Partial<Record<VsrTuningParam, number>> = {};

  $: isAuto = vsrAutoOf(primaryParams);
  $: if (disabled || isAuto) clearDrafts();

  function clearDrafts(): void {
    if (Object.keys(drafts).length === 0) return;
    drafts = {};
    onPreview(null);
  }

  onDestroy(clearDrafts);

  function percentFor(
    params: Record<string, number | boolean> | undefined,
    currentDrafts: Partial<Record<VsrTuningParam, number>>,
    key: VsrTuningParam,
  ): number {
    const draft = currentDrafts[key];
    return draft !== undefined ? draft : Math.round(vsrAmountOf(params, key) * 100);
  }

  function setMode(auto: boolean): void {
    if (disabled || auto === isAuto) return;
    clearDrafts();
    onChange({ ...primaryParams, vsr_auto: auto });
  }

  function dragSlider(key: VsrTuningParam, percent: number): void {
    if (disabled) return;
    drafts = { ...drafts, [key]: percent };
    const nextPreview: Record<string, number | boolean> = {
      ...primaryParams,
      vsr_auto: false,
    };
    for (const slider of VSR_TUNING_SLIDERS) {
      const value = drafts[slider.key];
      if (value !== undefined) nextPreview[slider.key] = Math.round(value) / 100;
    }
    onPreview(nextPreview);
  }

  function commitSlider(key: VsrTuningParam, percent: number): void {
    if (disabled) return;
    const { [key]: _dropped, ...rest } = drafts;
    void _dropped;
    drafts = rest;
    onChange({
      ...primaryParams,
      vsr_auto: false,
      [key]: Math.min(1, Math.max(0, Math.round(percent) / 100)),
    });
    onPreview(null);
  }
</script>

<div class="panel-row tuning-row">
  <div class="panel-key tuning-key">
    <span class="panel-label" id="video-tuning-label">Tuning</span><HelpTip
      label="Tuning"
      text={TUNING_TIP}
    />
  </div>
  <div class="seg-inline tuning-switch" role="radiogroup" aria-labelledby="video-tuning-label">
    <button
      type="button"
      role="radio"
      aria-checked={isAuto}
      tabindex={isAuto ? 0 : -1}
      class:active={isAuto}
      {disabled}
      on:keydown={radioGroupKeydown}
      on:click={() => setMode(true)}
    >
      Automatic
    </button><button
      type="button"
      role="radio"
      aria-checked={!isAuto}
      tabindex={!isAuto ? 0 : -1}
      class:active={!isAuto}
      {disabled}
      on:keydown={radioGroupKeydown}
      on:click={() => setMode(false)}
    >
      By hand
    </button>
  </div>
  {#if !isAuto}
    <div class="tuning-sliders">
      {#each VSR_TUNING_SLIDERS as slider (slider.key)}
        {@const pct = percentFor(primaryParams, drafts, slider.key)}
        <div class="range-row">
          <div class="range-head">
            <label for={slider.id}>{slider.label}</label><b>{pct}%</b>
          </div>
          <input
            id={slider.id}
            type="range"
            min="0"
            max="100"
            step="1"
            {disabled}
            value={pct}
            aria-valuetext={`${pct} %`}
            on:input={(event) => dragSlider(slider.key, Number(event.currentTarget.value))}
            on:change={(event) => commitSlider(slider.key, Number(event.currentTarget.value))}
          />
        </div>
      {/each}
    </div>
  {/if}
</div>

<style>
  .tuning-row {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: var(--space-2) 0;
    margin-top: var(--space-3);
  }
  .tuning-key {
    flex: 0 0 76px;
    min-width: max-content;
  }
  .tuning-switch {
    flex: 1 1 176px;
    min-width: 0;
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
  .tuning-switch button {
    padding: 0 var(--space-2);
    font-size: calc(11.5px * var(--ui-scale));
    white-space: nowrap;
  }
  .tuning-sliders {
    flex: 1 0 100%;
    display: flex;
    flex-direction: column;
    gap: var(--space-2);
    padding-left: 76px;
    margin-top: var(--space-1);
  }
</style>
