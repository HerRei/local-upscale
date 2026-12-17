<script lang="ts">
  import { onDestroy, tick } from 'svelte';
  import AmountSlider from './AmountSlider.svelte';
  import HelpTip from './HelpTip.svelte';
  import Popover from './Popover.svelte';
  import StepArea from './StepArea.svelte';
  import { revealInScroller } from './lib/revealInScroller';
  import {
    faceDetectors,
    faceFit,
    faceModel,
    faceNeed,
    FACES_STEP,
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
    TEXT_DETECT_FEATURE,
    TEXT_MASK_FEATURE,
    TEXT_STEP,
    textValue,
    textValueTitle,
    type FinishRow,
    type FinishStep,
  } from './lib/finishRows';
  import type { MediaFacts } from './lib/fixRows';
  import { formatBytes } from './lib/format';
  import { formatNumber, t, type Translator } from './lib/i18n';
  import { NO_AREAS, takesArea, type AreaFacts } from './lib/maskPaint';
  import { displayName } from './lib/plan';
  import { stepFeature } from './lib/steps';
  import { recalledStepParams, rememberStepParams, withStepStage } from './lib/stepRows';
  import type { EnhancePanelActions } from './lib/enhancePanel';
  import type {
    CatalogModel,
    DeviceInfo,
    ModelDownloadStatus,
    StepStageSelection,
    UiSettings,
  } from './lib/types';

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
  /** The open photo is the one a running job is processing: it takes no paint now. */
  export let paintClosed = false;
  export let paintArea: EnhancePanelActions['paintArea'] = () => {};
  export let clearArea: EnhancePanelActions['clearArea'] = () => {};
  export let textFacts: MediaFacts = { marks: 0, marked: 0, photos: 0, open: false };
  export let paintText: EnhancePanelActions['paintText'] = () => {};
  export let moreOpen = false;
  /** Section heading shown above the rows; set `hideHead` when folded into another section. */
  export let heading = '';
  export let hideHead = false;
  /** Show every row directly instead of collapsing behind `More`. */
  export let showAll = false;
  /** Retained for caller compatibility; options always open in a Popover (U28). */
  export let inlineExpand = false;
  $: void inlineExpand;
  /** The catalog: Faces is offered when it lists a model of purpose `face_recovery`. */
  export let models: readonly CatalogModel[] = [];
  /** Models being downloaded now (a model in it is not counted as missing). */
  export let downloadMap: Map<string, ModelDownloadStatus> = new Map();
  /** Step detector entries (`catalog.step_downloads`) so Faces matches the Start button total. */
  export let stepDownloads: readonly CatalogModel[] | undefined = undefined;
  /** The device a job runs on: Faces is not offered where its model is too heavy. */
  export let activeDevice: DeviceInfo | undefined = undefined;

  // The rows whose control this build of the window has.
  const BUILT: readonly FinishStep[] = ['faces', 'text', 'dehalo', 'sharpen', 'grain'];

  $: areasShown = areas.offered && mediaKind === 'image';
  $: areaPainted = (step: string): boolean => areasShown && (areas.painted[step] ?? 0) > 0;
  $: areaInverted = (step: string): boolean => areasShown && Boolean(areas.inverted?.[step]);
  $: stages = settings.step_stages ?? [];
  $: storedIds = stages.map((selection) => selection.step);
  $: facesModel = faceModel(models);
  $: resolvedHeading = heading || $t('enhance.finish.heading');
  $: facesFit = faceFit(facesModel, activeDevice);
  $: facesNeed = faceNeed(facesModel, activeDevice, $t);
  $: facesMissing = Boolean(
    facesModel && !facesModel.installed && !downloadMap.has(facesModel.model_id),
  );
  // What a tick still downloads before Start (the model and its detector, summed like pendingDownloads).
  $: facesDetectors = faceDetectors();
  $: facesDetectorMissing =
    facesModel && stepDownloads !== undefined
      ? facesDetectors.reduce((total, file) => {
          const entry = stepDownloads.find((item) => item.model_id === file.id);
          const ready = Boolean(entry?.installed) || downloadMap.has(file.id);
          return total + (ready ? 0 : file.size_bytes);
        }, 0)
      : facesMissing
        ? facesDetectors.reduce((total, file) => total + file.size_bytes, 0)
        : 0;
  $: facesBytes = (facesMissing && facesModel ? facesModel.size_bytes : 0) + facesDetectorMissing;
  $: rows = finishRows(
    mediaKind,
    features,
    storedIds,
    facesModel ? [FACES_STEP] : [],
    undefined,
    undefined,
    $t,
  ).filter((row) => BUILT.includes(row.id));
  $: textMaskOffered =
    mediaKind === 'image' &&
    features.includes(TEXT_MASK_FEATURE) &&
    features.includes(TEXT_DETECT_FEATURE);
  $: tip = finishTip(
    mediaKind,
    rows.map((row) => row.id),
    textMaskOffered,
    $t,
  );

  function textButtonTitle(
    facts: MediaFacts,
    locked: boolean,
    why: string,
    tr: Translator,
  ): string {
    if (locked) return tr('modelPicker.availableWhenFinished');
    if (why) return why;
    if (!facts.open) return tr('modelLibrary.tryOn.openPhotoFirst');
    return textValueTitle(facts, tr);
  }

  function entryOf(row: FinishRow): StepStageSelection | undefined {
    return stages.find((selection) => selection.step === row.id);
  }

  function reason(row: FinishRow, tr: Translator): string {
    return finishBlock(
      row,
      {
        media: mediaKind,
        preservingHdr,
        enlarges,
        hdrSource,
        listed: features.includes(stepFeature(row.id)),
        faceHeavy:
          facesFit === 'too_heavy'
            ? tr('enhance.finish.faceHeavy', { where: facesNeed.where, need: facesNeed.need })
            : '',
      },
      tr,
    );
  }

  /** The row's `title`: why it is off, or what it does and, while it is missing, what it downloads. */
  function titleOf(row: FinishRow, why: string, ticked: boolean, tr: Translator): string {
    if (why) return why;
    if (row.id === FACES_STEP && ticked && facesBytes > 0) {
      return `${row.title.replace(/\.$/, '')} · ${tr('enhance.fix.downloadSize', { size: formatBytes(facesBytes) })}`;
    }
    return row.title;
  }

  /** The value button: the amount, and for Faces ` · 72 MB` while its files are still to download. */
  function valueOf(row: FinishRow, entry: StepStageSelection | undefined, tr: Translator): string {
    const value = finishValue(row, entry, tr);
    return row.id === FACES_STEP && facesBytes > 0
      ? `${value} · ${formatBytes(facesBytes)}`
      : value;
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

  $: ({ shown, hiddenCount } = showAll
    ? { shown: [...rows], hiddenCount: 0 }
    : splitFinishRows(rows, (row) => isTicked(row, stages, mediaKind, preservingHdr), moreOpen));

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
    if (!checked) {
      rememberStepParams(row.id, entryOf(row)?.params);
      updateSettings({
        step_stages: withStepStage(settings.step_stages, row.id, null),
      });
      return;
    }
    const base = finishDefault(row.id, row.id === FACES_STEP ? facesModel : undefined);
    const remembered = recalledStepParams(row.id);
    const entry: StepStageSelection =
      remembered && base.params ? { ...base, params: { ...base.params, ...remembered } } : base;
    updateSettings({
      step_stages: withStepStage(settings.step_stages, row.id, entry),
    });
  }

  // Faces' slider, as Film grain's: the number follows the pointer, nothing is saved until release.
  let facesOpen = false;
  let facesDraft: number | null = null;
  $: facesEntry = stages.find((selection) => selection.step === FACES_STEP);
  $: if (settingsLocked || !facesEntry || !rows.some((row) => row.id === FACES_STEP))
    facesOpen = false;
  $: if (!facesOpen) endFacesDraft();
  $: facesPercent = facesDraft ?? Math.round(finishStrength(FACES_STEP, facesEntry) * 100);
  onDestroy(endFacesDraft);

  function endFacesDraft(): void {
    if (facesDraft === null) return;
    facesDraft = null;
    previewStepParams(FACES_STEP, null);
  }

  function dragFaces(value: number): void {
    facesDraft = value;
    previewStepParams(FACES_STEP, { strength: value / 100 });
  }

  function setFaces(value: number): void {
    setStrength(rows.find((row) => row.id === FACES_STEP) as FinishRow, value / 100);
    endFacesDraft();
  }

  function setStrength(row: FinishRow, value: number): void {
    const entry =
      entryOf(row) ?? finishDefault(row.id, row.id === FACES_STEP ? facesModel : undefined);
    updateSettings({
      step_stages: withStepStage(settings.step_stages, row.id, {
        ...entry,
        params: { ...entry.params, strength: value },
      }),
    });
  }
  let headEl: HTMLDivElement | undefined;
  let listEl: HTMLDivElement | undefined;

  async function toggleMore(): Promise<void> {
    moreOpen = !moreOpen;
    if (!moreOpen) return;
    await tick();
    if (headEl) revealInScroller(headEl, listEl ?? headEl);
  }
</script>

{#if rows.length > 0}
  {#if !hideHead}
    <div class="panel-head finish-head" bind:this={headEl}>
      <span class="panel-head-title" id="finish-label">{resolvedHeading}</span>
      <span class="finish-head-end">
        {#if hiddenCount > 0}
          <button
            type="button"
            class="link-button fix-more finish-more"
            aria-expanded={moreOpen}
            on:click={toggleMore}
          >
            {moreOpen
              ? $t('enhance.finish.fewer')
              : $t('enhance.finish.moreCount', {
                  count: formatNumber(hiddenCount, { useGrouping: false }),
                })}
          </button>
        {/if}
        <HelpTip label={resolvedHeading} text={tip} />
      </span>
    </div>
  {/if}
  {#if shown.length > 0}
    <div class="fix-list" role="group" aria-label={resolvedHeading} bind:this={listEl}>
      {#each shown as row (row.id)}
        {@const ticked = isTicked(row, stages, mediaKind, preservingHdr)}
        {@const entry = entryOf(row)}
        {@const why = reason(row, $t)}
        {@const rowDisabled = why !== '' && !ticked}
        {@const value = valueOf(row, entry, $t)}
        <div class="fix-item">
          <div
            class="fix-row"
            class:disabled={rowDisabled && !settingsLocked}
            data-step={row.id}
            title={titleOf(row, why, ticked, $t)}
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
              <span class="fix-tag">{$t('common.labs')}</span>
            {/if}
            {#if row.tip || row.title}
              <HelpTip label={row.label} text={row.tip || row.title} />
            {/if}
            {#if ticked && row.id === TEXT_STEP && textMaskOffered}
              <button
                type="button"
                class="fix-value"
                data-paints={TEXT_STEP}
                disabled={settingsLocked || why !== '' || !textFacts.open}
                title={textButtonTitle(textFacts, settingsLocked, why, $t)}
                on:click={paintText}
              >
                <span class="fix-value-text">
                  {textFacts.open
                    ? textValue(textFacts.marks, $t)
                    : $t('enhance.finish.checkEllipsis')}
                </span>
              </button>
            {/if}
            {#if ticked && row.choice}
              {@const current = finishStrength(row.id, entry)}
              {@const areaSuffix = areaPainted(row.id)
                ? areaInverted(row.id)
                  ? $t('enhance.fix.areaInvertedSuffix')
                  : $t('enhance.fix.areaPaintedSuffix')
                : ''}
              <Popover
                label={$t('enhance.fix.optionsAria', { row: row.label })}
                triggerLabel={$t('enhance.fix.optionsTriggerAria', {
                  row: row.label,
                  value,
                  area: areaSuffix,
                })}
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
                    stroke-linejoin="round"
                  >
                    <path d="m6 9 6 6 6-6" />
                  </svg>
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
                      tabindex={active ? 0 : -1}
                      class:active
                      data-autofocus={active ? '' : undefined}
                      title={option.title}
                      on:keydown={radioGroupKeydown}
                      on:click={() => setStrength(row, Number(option.value))}
                    >
                      {option.label}
                    </button>
                  {/each}
                </div>
                {#if areasShown && takesArea(row.id)}
                  <StepArea
                    painted={areaPainted(row.id)}
                    inverted={areaInverted(row.id)}
                    photoOpen={areas.open}
                    {paintClosed}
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
                      }}
                    >
                      {$t(
                        mediaKind === 'video' ? 'enhance.fix.seeOnFrame' : 'enhance.fix.seeOnPhoto',
                      )}
                    </button>
                  </div>
                {/if}
              </Popover>
            {/if}
            {#if ticked && row.id === FACES_STEP && row.amount}
              <Popover
                label={$t('enhance.fix.optionsAria', { row: row.label })}
                triggerLabel={$t('enhance.fix.optionsTriggerAria', {
                  row: row.label,
                  value,
                  area: '',
                })}
                triggerClass="fix-value"
                triggerTitle={`${value}${facesModel ? ` · ${displayName(facesModel)}` : ''}`}
                disabled={settingsLocked}
                bind:open={facesOpen}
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
                    stroke-linejoin="round"
                  >
                    <path d="m6 9 6 6 6-6" />
                  </svg>
                </svelte:fragment>
                <div class="fix-pop-head">{row.label}</div>
                <AmountSlider
                  id="faces-strength"
                  label={row.amount.name}
                  value={facesPercent}
                  min={row.amount.min}
                  max={row.amount.max}
                  step={row.amount.step}
                  text={`${facesPercent}%`}
                  valueText={`${facesPercent} %`}
                  drag={dragFaces}
                  commit={setFaces}
                  end={endFacesDraft}
                />
                <div class="fix-pop-model">
                  <span>{$t('benchmark.task.defaultModel')}</span><strong>
                    {facesModel ? displayName(facesModel) : ''}
                  </strong>
                </div>
                {#if facesModel?.support_tier === 'labs'}<p class="fix-pop-note">
                    {$t('common.labs')}
                  </p>{/if}
                <p class="fix-pop-note">
                  {$t('enhance.finish.faces.note')}
                </p>
                {#if patchLink === 'photo'}
                  <div class="fix-pop-change">
                    <button
                      class="link-button"
                      type="button"
                      on:click={() => {
                        close(true);
                        seeFixOnPhoto(row.id);
                      }}
                    >
                      {$t(
                        mediaKind === 'video' ? 'enhance.fix.seeOnFrame' : 'enhance.fix.seeOnPhoto',
                      )}
                    </button>
                  </div>
                {/if}
              </Popover>
            {/if}
            {#if ticked && row.amount && row.size}
              {@const grainValue = `${grainAmountShown}%`}
              {@const grainSummary = `${grainAmountShown}% · ${grainSizeLabel(grainSizeShown)}`}
              {@const grainAreaSuffix = areaPainted(row.id)
                ? areaInverted(row.id)
                  ? $t('enhance.fix.areaInvertedSuffix')
                  : $t('enhance.fix.areaPaintedSuffix')
                : ''}
              <Popover
                label={$t('enhance.fix.optionsAria', { row: row.label })}
                triggerLabel={$t('enhance.fix.optionsTriggerAria', {
                  row: row.label,
                  value: grainSummary,
                  area: grainAreaSuffix,
                })}
                triggerClass="fix-value"
                triggerTitle={grainSummary}
                disabled={settingsLocked}
                bind:open={grainOpen}
                let:close
              >
                <svelte:fragment slot="trigger">
                  {#if areaPainted(row.id)}<span class="area-mark" aria-hidden="true"
                    ></span>{/if}<span class="fix-value-text">{grainSummary}</span><svg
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
                    stroke-linejoin="round"
                  >
                    <path d="m6 9 6 6 6-6" />
                  </svg>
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
                <label class="check-row" title={$t('enhance.finish.grain.colourTitle')}>
                  <input
                    type="checkbox"
                    checked={grainColour(grainEntry)}
                    on:change={(event) => setGrain({ colour: event.currentTarget.checked })}
                  />
                  {$t('benchmark.role.colour')}
                </label>
                {#if areasShown && takesArea(row.id)}
                  <StepArea
                    painted={areaPainted(row.id)}
                    inverted={areaInverted(row.id)}
                    photoOpen={areas.open}
                    {paintClosed}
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
                      }}
                    >
                      {$t(
                        mediaKind === 'video' ? 'enhance.fix.seeOnFrame' : 'enhance.fix.seeOnPhoto',
                      )}
                    </button>
                  </div>
                {/if}
              </Popover>
            {/if}
          </div>
        </div>
      {/each}
    </div>
  {/if}
{/if}
