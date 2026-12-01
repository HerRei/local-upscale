<script lang="ts">
  import HelpTip from './HelpTip.svelte';
  import Popover from './Popover.svelte';
  import {
    finishBlock,
    finishDefault,
    finishRows,
    finishStrength,
    finishTip,
    finishValue,
    splitFinishRows,
    type FinishRow,
    type FinishStep,
  } from './lib/finishRows';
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
  export let patchLink: 'photo' | 'example' | '' = '';
  export let updateSettings: EnhancePanelActions['updateSettings'];
  export let radioGroupKeydown: EnhancePanelActions['radioGroupKeydown'];
  export let moreOpen = false;

  // The rows whose control this build of the window has.
  const BUILT: readonly FinishStep[] = ['dehalo', 'sharpen'];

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
              triggerLabel={`${row.label} options, ${value}`}
              triggerClass="fix-value"
              triggerTitle={value}
              disabled={settingsLocked}
              let:close
            >
              <svelte:fragment slot="trigger">
                <span class="fix-value-text">{value}</span><svg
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
