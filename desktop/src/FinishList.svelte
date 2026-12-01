<script lang="ts">
  import { onDestroy } from 'svelte';
  import AmountSlider from './AmountSlider.svelte';
  import HelpTip from './HelpTip.svelte';
  import Popover from './Popover.svelte';
  import StepArea from './StepArea.svelte';
  import {
    finishBlock,
    finishDefault,
    finishRows,
    finishStrength,
    finishTip,
    finishValue,
    grainAmount,
    grainColour,
    grainSize,
    grainSizeLabel,
    GRAIN_STEP,
    splitFinishRows,
    type FinishRow,
    type FinishStep,
  } from './lib/finishRows';
  import { NO_AREAS, takesArea, type AreaFacts } from './lib/maskPaint';
  import { stepFeature } from './lib/steps';
  import { withStepStage } from './lib/stepRows';
  import type { EnhancePanelActions } from './lib/enhancePanel';
  import type { StepStageSelection, UiSettings } from './lib/types';

  export let settings: UiSettings;
  export let mediaKind: 'image' | 'video';
  export let features: readonly string[];
  export let settingsLocked = false;
  /** HDR is preserved (`video_hdr_mode`): the rows that cannot keep it are off. */
  export let preservingHdr = false;
  /** The result is larger than the photo (Text needs that). */
  export let enlarges = true;
  /** The open video has an HDR source. */
  export let hdrSource = false;
  export let seeFixOnPhoto: EnhancePanelActions['seeFixOnPhoto'];
  /** A slider that moves: the preview follows it, nothing is saved until release. */
  export let previewStepParams: EnhancePanelActions['previewStepParams'] = () => {};
  export let patchLink: 'photo' | 'example' | '' = '';
  export let updateSettings: EnhancePanelActions['updateSettings'];
  export let radioGroupKeydown: EnhancePanelActions['radioGroupKeydown'];
  /** The area line of a ticked row's popover (needs the host feature `step_areas`; photos only). */
  export let areas: AreaFacts = NO_AREAS;
  export let paintArea: EnhancePanelActions['paintArea'] = () => {};
  export let clearArea: EnhancePanelActions['clearArea'] = () => {};
  export let moreOpen = false;

  // The rows whose control this build of the window has.
  const BUILT: readonly FinishStep[] = ['text', 'dehalo', 'sharpen', 'grain'];

  $: areasShown = areas.offered && mediaKind === 'image';
  $: areaPainted = (step: string): boolean => areasShown && (areas.painted[step] ?? 0) > 0;
  $: stages = settings.step_stages ?? [];
  $: storedIds = stages.map((selection) => selection.step);
  $: rows = finishRows(mediaKind, features, storedIds).filter((row) => BUILT.includes(row.id));
  $: tip = finishTip(
    mediaKind,
    rows.map((row) => row.id),
  );

  function entryOf(row: FinishRow): StepStageSelection | undefined {
    return stages.find((selection) => selection.step === row.id);
  }

  function reason(row: FinishRow): string {
    return finishBlock(row, {
      media: mediaKind,
      preservingHdr,
      enlarges,
      hdrSource,
      listed: features.includes(stepFeature(row.id)),
    });
  }

  // A stored step that HDR preservation blocks reads unticked, as De-flicker does.
  function isTicked(
    row: FinishRow,
    current: readonly StepStageSelection[],
    media: 'image' | 'video',
    hdrPreserved: boolean,
  ): boolean {
    if (!current.some((selection) => selection.step === row.id)) return false;
    return !(
      media === 'video' &&
      hdrPreserved &&
      finishBlock(row, blockContext(media, hdrPreserved)) !== ''
    );
  }

  function blockContext(media: 'image' | 'video', hdrPreserved: boolean) {
    return { media, preservingHdr: hdrPreserved, enlarges: true, hdrSource: false };
  }

  $: ({ shown, hiddenCount } = splitFinishRows(
    rows,
    (row) => isTicked(row, stages, mediaKind, preservingHdr),
    moreOpen,
  ));

  // Film grain's sliders: what the pointer shows while one moves. Nothing is saved until release.
  let grainOpen = false;
  let grainDraft: { param: 'strength' | 'size'; value: number } | null = null;
  $: grainEntry = stages.find((selection) => selection.step === GRAIN_STEP);
  // A job that starts, a row that goes or an unticked step close the popover and end the draft.
  $: if (
    settingsLocked ||
    !grainEntry ||
    (mediaKind === 'video' && preservingHdr) ||
    !rows.some((row) => row.id === GRAIN_STEP)
  )
    grainOpen = false;
  $: if (!grainOpen) endGrainDraft();
  $: grainAmountShown =
    grainDraft?.param === 'strength' ? grainDraft.value : grainAmount(grainEntry);
  $: grainSizeShown = grainDraft?.param === 'size' ? grainDraft.value : grainSize(grainEntry);
  onDestroy(endGrainDraft);

  function endGrainDraft(): void {
    if (grainDraft === null) return;
    grainDraft = null;
    previewStepParams(GRAIN_STEP, null);
  }

  function dragGrain(param: 'strength' | 'size', value: number): void {
    grainDraft = { param, value };
    previewStepParams(GRAIN_STEP, { [param]: value });
  }

  function setGrain(change: Record<string, unknown>): void {
    updateSettings({
      step_stages: withStepStage(settings.step_stages, GRAIN_STEP, {
        step: GRAIN_STEP,
        params: {
          strength: grainAmount(grainEntry),
          size: grainSize(grainEntry),
          colour: grainColour(grainEntry),
          ...change,
        },
      }),
    });
    endGrainDraft();
  }

  function toggle(row: FinishRow, checked: boolean): void {
    updateSettings({
      step_stages: withStepStage(
        settings.step_stages,
        row.id,
        checked ? finishDefault(row.id) : null,
      ),
    });
  }

  function setStrength(row: FinishRow, value: number): void {
    const entry = entryOf(row) ?? finishDefault(row.id);
    updateSettings({
      step_stages: withStepStage(settings.step_stages, row.id, {
        ...entry,
        params: { ...entry.params, strength: value },
      }),
    });
  }
</script>

{#if rows.length > 0}
  <div class="panel-row finish-head">
    <div class="panel-key">
      <span class="panel-label" id="finish-label">Finish</span><HelpTip label="Finish" text={tip} />
    </div>
    {#if hiddenCount > 0}
      <button
        type="button"
        class="link-button fix-more finish-more"
        aria-expanded={moreOpen}
        on:click={() => (moreOpen = !moreOpen)}
      >
        {moreOpen ? 'Fewer' : `More (${hiddenCount})`}
      </button>
    {/if}
  </div>
  {#if shown.length > 0}
    <div class="fix-list" role="group" aria-label="Finish">
      {#each shown as row (row.id)}
        {@const ticked = isTicked(row, stages, mediaKind, preservingHdr)}
        {@const entry = entryOf(row)}
        {@const why = reason(row)}
        {@const rowDisabled = why !== '' && !ticked}
        {@const value = finishValue(row, entry)}
        <div
          class="fix-row"
          class:disabled={rowDisabled && !settingsLocked}
          data-step={row.id}
          title={why || row.title}
        >
          <label class="fix-check" class:disabled={rowDisabled && !settingsLocked}>
            <input
              type="checkbox"
              checked={ticked}
              disabled={rowDisabled}
              on:change={(event) => toggle(row, event.currentTarget.checked)}
            />
            <span class="fix-name">{row.label}</span>
          </label>
          {#if row.tag}
            <span class="fix-tag">{row.tag}</span>
          {/if}
          {#if ticked && row.choice}
            {@const current = finishStrength(row.id, entry)}
            <Popover
              label={`${row.label} options`}
              triggerLabel={`${row.label} options, ${value}${areaPainted(row.id) ? ', on a painted area' : ''}`}
              triggerClass="fix-value"
              triggerTitle={value}
              disabled={settingsLocked}
              let:close
            >
              <svelte:fragment slot="trigger">
                {#if areaPainted(row.id)}<span class="area-mark" aria-hidden="true"
                  ></span>{/if}<span class="fix-value-text">{value}</span><svg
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
              <div class="fix-pop-head">{row.label}</div>
              <div
                class="seg-inline strength-switch"
                role="radiogroup"
                aria-label={row.choice.name}
              >
                {#each row.choice.options as option (option.value)}
                  {@const active = Math.abs(Number(option.value) - current) <= 0.005}
                  <button
                    type="button"
                    role="radio"
                    aria-checked={active}
                    class:active
                    data-autofocus={active ? '' : undefined}
                    title={option.title}
                    on:keydown={radioGroupKeydown}
                    on:click={() => setStrength(row, Number(option.value))}>{option.label}</button
                  >
                {/each}
              </div>
              {#if areasShown && takesArea(row.id)}
                <StepArea
                  painted={areaPainted(row.id)}
                  photoOpen={areas.open}
                  paint={() => {
                    close(true);
                    paintArea(row.id, row.label);
                  }}
                  whole={() => clearArea(row.id)}
                />
              {/if}
              {#if patchLink === 'photo'}
                <div class="fix-pop-change">
                  <button
                    class="link-button"
                    type="button"
                    on:click={() => {
                      close(true);
                      seeFixOnPhoto(row.id);
                    }}>See it on this {mediaKind === 'video' ? 'frame' : 'photo'}</button
                  >
                </div>
              {/if}
            </Popover>
          {/if}
          {#if ticked && row.amount && row.size}
            {@const grainValue = `${grainAmountShown}%`}
            <Popover
              label={`${row.label} options`}
              triggerLabel={`${row.label} options, ${grainValue}${areaPainted(row.id) ? ', on a painted area' : ''}`}
              triggerClass="fix-value"
              triggerTitle={grainValue}
              disabled={settingsLocked}
              bind:open={grainOpen}
              let:close
            >
              <svelte:fragment slot="trigger">
                {#if areaPainted(row.id)}<span class="area-mark" aria-hidden="true"
                  ></span>{/if}<span class="fix-value-text">{grainValue}</span><svg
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
              <div class="fix-pop-head">{row.label}</div>
              <AmountSlider
                id="grain-amount"
                label={row.amount.name}
                value={grainAmountShown}
                min={row.amount.min}
                max={row.amount.max}
                step={row.amount.step}
                text={grainValue}
                valueText={`${grainAmountShown} %`}
                drag={(value) => dragGrain('strength', value)}
                commit={(value) => setGrain({ strength: value })}
                end={endGrainDraft}
              />
              <AmountSlider
                id="grain-size"
                label={row.size.name}
                value={grainSizeShown}
                min={row.size.min}
                max={row.size.max}
                step={row.size.step}
                text={grainSizeLabel(grainSizeShown)}
                drag={(value) => dragGrain('size', value)}
                commit={(value) => setGrain({ size: value })}
                end={endGrainDraft}
              />
              <label class="check-row" title="Grain in each colour channel instead of grey grain">
                <input
                  type="checkbox"
                  checked={grainColour(grainEntry)}
                  on:change={(event) => setGrain({ colour: event.currentTarget.checked })}
                />
                Colour
              </label>
              {#if areasShown && takesArea(row.id)}
                <StepArea
                  painted={areaPainted(row.id)}
                  photoOpen={areas.open}
                  paint={() => {
                    close(true);
                    paintArea(row.id, row.label);
                  }}
                  whole={() => clearArea(row.id)}
                />
              {/if}
              {#if patchLink === 'photo'}
                <div class="fix-pop-change">
                  <button
                    class="link-button"
                    type="button"
                    on:click={() => {
                      close(true);
                      seeFixOnPhoto(row.id);
                    }}>See it on this {mediaKind === 'video' ? 'frame' : 'photo'}</button
                  >
                </div>
              {/if}
            </Popover>
          {/if}
        </div>
      {/each}
    </div>
  {/if}
{/if}
