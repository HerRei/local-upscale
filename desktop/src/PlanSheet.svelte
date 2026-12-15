<script lang="ts">
  import FileName from './FileName.svelte';
  import HelpTip from './HelpTip.svelte';
  import RunSettings from './RunSettings.svelte';
  import { customModels } from './lib/customModels';
  import { pathFileName } from './lib/fileName';
  import {
    DEREFLECT_FAMILY,
    dereflectModels,
    dereflectSizeFit,
    dereflectSizeName,
  } from './lib/dereflect';
  import { EDIT_FIT_LABELS, editDevice, editFamilyLabel, editVariantName } from './lib/editing';
  import type { EnhancePanelActions } from './lib/enhancePanel';
  import { mayBeUnstable } from './lib/fixStages';
  import type { PlanState } from './lib/jobPlanClient';
  import {
    FIT_LABELS,
    displayName,
    frameRateChange,
    stageTargets,
    type PlanStage,
  } from './lib/plan';
  import { slowMotionName } from './lib/planLine';
  import { formatBytes } from './lib/format';
  import type { PickerOption } from './lib/modelPicker';
  import { creativityLabel, creativityOf, photoModelUnavailable } from './lib/photoBundles';
  import type { VideoUnavailable } from './lib/videoEngines';
  import {
    lowLightPercent,
    lowLightStrength,
    marksValue,
    shownFit,
    smoothingNote,
    smoothingOf,
  } from './lib/fixRows';
  import { FIX_NAMES } from './lib/steps';
  import { scanChoice, scanOptions, scanRate } from './lib/stepRows';
  import type {
    AppSnapshot,
    CatalogModel,
    DeviceInfo,
    FixStageSelection,
    MediaItem,
    ModelDownloadStatus,
    UiSettings,
  } from './lib/types';
  import { FRAME_BY_FRAME_TIP, SEVERAL_FRAMES_TIP, videoModelShortName } from './lib/videoEngines';

  export let snapshot: AppSnapshot;
  /** Row names as the plan line writes them; falls back to the host label. */
  export let stepNames: string[] = [];
  export let settings: UiSettings;
  export let defaultSettings: UiSettings;
  export let settingsLocked: boolean;
  export let restoring: boolean;
  export let usingTemporalVideo: boolean;
  export let ownTiles = false;
  export let selectedModel: CatalogModel | undefined;
  export let selectedMedia: MediaItem | undefined;
  export let editFit: keyof typeof EDIT_FIT_LABELS;
  export let imageFixes: FixStageSelection[];
  export let planState: PlanState;
  export let plan: PlanStage[];
  export let activeDevice: DeviceInfo | undefined;
  export let downloadMap: Map<string, ModelDownloadStatus>;
  export let canOpenTrials: boolean;
  export let canTryOthers: boolean;
  export let updateSettings: EnhancePanelActions['updateSettings'];
  export let chooseInAdvanced: EnhancePanelActions['chooseInAdvanced'];
  export let useDefaultsForSession: EnhancePanelActions['useDefaultsForSession'];
  export let openLibrary: EnhancePanelActions['openLibrary'];
  export let moveFix: EnhancePanelActions['moveFix'];
  export let refreshCapabilities: EnhancePanelActions['refreshCapabilities'];
  export let upscalerListed = false;
  export let activeUpscaleModelValue = '';
  export let activeUpscalePrimaryOptions: PickerOption[] = [];
  export let activeUpscaleLegacyOptions: PickerOption[] = [];
  export let videoBundleList: import('./lib/types').CatalogVideoModel[] = [];
  export let videoAvailable: Record<string, VideoUnavailable | undefined> = {};
  export let photoBundleList: import('./lib/types').CatalogVideoModel[] = [];
  export let chosenPhotoModel: import('./lib/types').CatalogVideoModel | undefined = undefined;
  export let upscalerTitle: string | undefined = undefined;
  export let hasCustomModels = false;
  export let onSelectUpscaleModel: ((event: Event) => void) | undefined = undefined;
  export let onResetModels: (() => void) | undefined = undefined;

  $: reflectionSizes = dereflectModels(snapshot.edit);
  /** Reflections' note: its size and Labs, with the fit label when the size is heavy for this computer. */
  function reflectionNote(model: NonNullable<PlanStage['editModel']>): string {
    const fit = dereflectSizeFit(
      model,
      snapshot.capabilities,
      editDevice(snapshot.capabilities, settings),
    );
    return [
      dereflectSizeName(model, reflectionSizes),
      'Labs',
      fit === 'heavy' || fit === 'too_heavy' ? EDIT_FIT_LABELS[fit] : '',
    ]
      .filter(Boolean)
      .join(' · ');
  }

  $: scanSelected = scanChoice(settings);
  $: scanNote =
    scanOptions(selectedMedia?.field_order, selectedMedia?.fps ?? 0, scanSelected).find(
      (option) => option.value === scanSelected,
    )?.label ?? '';
  $: baseFps = scanRate(scanSelected, selectedMedia?.field_order, selectedMedia?.fps ?? 0);

  function openFromSheet(
    slot: Parameters<EnhancePanelActions['openLibrary']>[0],
    fix?: Parameters<EnhancePanelActions['openLibrary']>[1],
    select?: Parameters<EnhancePanelActions['openLibrary']>[2],
  ): void {
    // The sheet stays under the library, so Escape there returns to this Change….
    openLibrary(slot, fix, select);
  }
</script>

{#if upscalerListed && onSelectUpscaleModel}
  <div class="sheet-model-head">
    <span class="eyebrow">Upscale model</span>
    {#if hasCustomModels && onResetModels}
      <button type="button" class="link-button" disabled={settingsLocked} on:click={onResetModels}
        >Reset to Auto</button
      >
    {/if}
  </div>
  <div class="sheet-model-row">
    <select
      id="advanced-upscale-model"
      class="sheet-model-select"
      aria-label="Upscale model"
      value={activeUpscaleModelValue}
      title={upscalerTitle}
      disabled={settingsLocked}
      on:change={onSelectUpscaleModel}
    >
      {#if usingTemporalVideo}
        {#each videoBundleList as bundle (bundle.model_id)}
          {@const unavail = videoAvailable[bundle.model_id]}
          <option value={bundle.model_id} disabled={Boolean(unavail)}>
            {videoModelShortName(bundle)}{unavail
              ? ` · ${unavail.tag}`
              : bundle.installed
                ? ' · Installed'
                : ` · ${formatBytes(bundle.total_size_bytes)}`}
          </option>
        {/each}
      {:else if chosenPhotoModel}
        {#each photoBundleList as bundle (bundle.model_id)}
          {@const unavail = photoModelUnavailable(
            bundle,
            snapshot.engine,
            snapshot.capabilities,
            settings.device_id,
          )}
          <option value={bundle.model_id} disabled={Boolean(unavail)}>
            {videoModelShortName(bundle)}{unavail
              ? ` · ${unavail.tag}`
              : bundle.installed
                ? ' · Installed'
                : ` · ${formatBytes(bundle.total_size_bytes)}`}
          </option>
        {/each}
      {:else}
        {#each activeUpscalePrimaryOptions as option (option.modelId)}
          {@const compactNotes = option.notes.map((note) => note.replace(/\s+download$/i, ''))}
          {@const tags = [
            ...option.presets.map((p) => (p === 'quick' ? 'Quick' : 'Best')),
            ...compactNotes,
          ]}
          <option value={option.modelId} disabled={option.disabled}>
            {option.name}{tags.length ? ` · ${tags.join(' · ')}` : ''}
          </option>
        {/each}
        {#if activeUpscaleLegacyOptions.length > 0}
          <optgroup label="Legacy">
            {#each activeUpscaleLegacyOptions as option (option.modelId)}
              <option value={option.modelId} disabled={option.disabled}>
                {option.name} · Legacy
              </option>
            {/each}
          </optgroup>
        {/if}
      {/if}
      <option value="__library__">Choose others…</option>
    </select>
    <button
      type="button"
      class="button compact"
      disabled={settingsLocked}
      on:click={() => openFromSheet('primary')}>Library…</button
    >
  </div>
  <hr class="sheet-sep" />
{/if}
<span class="eyebrow">Plan</span>
<div
  class="plan"
  class:movable={imageFixes.length > 1}
  role="list"
  aria-label="Stages"
  aria-busy={planState.status === 'loading' && !planState.first ? 'true' : undefined}
>
  {#each plan as stage, index (`${stage.role}:${stage.fix ?? stage.kind}`)}
    {@const target =
      stage.model ??
      stage.videoModel ??
      stage.photoModel ??
      stage.editModel ??
      stage.interpolationModel ??
      stage.audioModel}
    {@const tryOthers = stage.role === 'primary' && canTryOthers}
    {@const name =
      stage.kind === 'repair'
        ? marksValue(selectedMedia?.repair_marks ?? 0)
        : stage.model
          ? displayName(stage.model)
          : stage.videoModel
            ? videoModelShortName(stage.videoModel)
            : stage.photoModel
              ? videoModelShortName(stage.photoModel)
              : stage.interpolationModel
                ? stage.interpolationModel.name.split(' — ')[0]
                : stage.audioModel
                  ? stage.audioModel.name.split(' — ')[0]
                  : stage.kind === 'dereflect' && stage.editModel
                    ? DEREFLECT_FAMILY.label
                    : stage.editModel
                      ? editFamilyLabel(stage.editModel.family)
                      : stage.missing
                        ? 'No model for this fix'
                        : stage.custom !== undefined
                          ? (customModels(settings).find(
                              (model) => model.path === settings.custom_model_path,
                            )?.name ?? 'Checkpoint')
                          : ''}
    <!-- Licenses live in the model library; only exceptions show here. -->
    {@const modelMeta =
      stage.kind === 'dereflect' && stage.editModel
        ? reflectionNote(stage.editModel)
        : stage.editModel
          ? `${editVariantName(stage.editModel)}${
              editFit !== 'unknown' && editFit !== 'runs' ? ` · ${EDIT_FIT_LABELS[editFit]}` : ''
            }`
          : stage.model
            ? [
                stage.kind === 'lowlight'
                  ? lowLightPercent(
                      lowLightStrength(settings.step_stages?.find((s) => s.step === 'lowlight')),
                    )
                  : '',
                stage.remembered ? 'Your pick' : '',
                stage.model.support_tier === 'labs' ? 'Labs' : '',
                stage.model.commercial_use_allowed === false ? 'Non-commercial' : '',
                ['heavy', 'too_heavy'].includes(
                  shownFit(stage.model, activeDevice, snapshot.capabilities.devices),
                )
                  ? FIT_LABELS[shownFit(stage.model, activeDevice, snapshot.capabilities.devices)]
                  : '',
              ]
                .filter(Boolean)
                .join(' · ')
            : stage.videoModel
              ? 'Labs · several frames at once'
              : stage.photoModel
                ? stage.photoModel.parameters?.includes('creativity')
                  ? `Creativity ${creativityLabel(creativityOf(settings.primary_params))} · Labs`
                  : 'Labs'
                : stage.interpolationModel
                  ? [
                      slowMotionName(settings)
                        ? `${settings.video_interpolation === 'x4' ? 4 : 2}× slower`
                        : settings.video_interpolation && settings.video_interpolation !== 'off'
                          ? frameRateChange(settings.video_interpolation, baseFps)
                          : '',
                      settings.video_interpolation_order === 'before_upscale'
                        ? 'before upscaling'
                        : 'after upscaling',
                      'Labs',
                    ]
                      .filter(Boolean)
                      .join(' · ')
                  : stage.audioModel
                    ? stage.audioModel.summary || 'Audio cleanup'
                    : stage.kind === 'deinterlace'
                      ? scanNote
                      : stage.kind === 'stabilise'
                        ? smoothingNote(
                            smoothingOf(settings.step_stages?.find((s) => s.step === 'stabilise')),
                          )
                        : ''}
    <!-- The marks are what the user did; the model is a detail, said on the note line. -->
    {@const meta =
      stage.kind === 'repair' ? (stage.model ? displayName(stage.model) : '') : modelMeta}
    {@const warning =
      stage.model && mayBeUnstable(stage.model)
        ? stage.role === 'fix'
          ? 'Can add artifacts to sharp pictures and line art. Skipped if the result is unstable.'
          : 'Can add artifacts to sharp pictures and line art.'
        : ''}
    {@const movable = stage.fix && imageFixes.length > 1}
    {@const fixIndex = stage.fix
      ? imageFixes.findIndex((selection) => selection.fix === stage.fix)
      : -1}
    {@const stageDownload = stageTargets(stage)
      .map((entry) => downloadMap.get(entry.model_id))
      .find(Boolean)}
    <!-- Line 1: role, name, arrows and Change…; line 2 the library links; line 3 the note. -->
    <div class="plan-row" role="listitem">
      <span class="stage"
        >{#if stage.fix === 'colour' || stage.model?.purposes.includes('colorize')}<span
            class="label-with-tip"
            >{stepNames[index] ?? stage.label}<HelpTip
              label="Colour"
              text={settings.task === 'video'
                ? "Adds colour to black-and-white videos. Colours are the model's guess and carry from frame to frame so they stay steady."
                : 'Adds guessed colour to black-and-white or near-grey photos. Do not use on faded colour photos: it replaces any remaining colour.'}
            /></span
          >{:else}{stepNames[index] ?? stage.label}{/if}</span
      >
      <div class="name" title={name || undefined}>{name}</div>
      <div class="plan-end">
        <span class="state" class:warn={stage.needsFile}
          >{!stageDownload && stage.needsFile && !stage.installed ? 'Needs your file' : ''}</span
        >
        {#if movable}
          <!-- Only the moves this fix can make, directly left of Change…. -->
          <span class="plan-moves">
            {#if fixIndex > 0}<button
                class="move-button"
                type="button"
                disabled={settingsLocked}
                title="Move earlier"
                aria-label={`Move the ${FIX_NAMES[stage.fix!]} fix earlier`}
                on:click={() => void moveFix(stage.fix!, -1)}>↑</button
              >{/if}
            {#if fixIndex >= 0 && fixIndex < imageFixes.length - 1}<button
                class="move-button"
                type="button"
                disabled={settingsLocked}
                title="Move later"
                aria-label={`Move the ${FIX_NAMES[stage.fix!]} fix later`}
                on:click={() => void moveFix(stage.fix!, 1)}>↓</button
              >{/if}
          </span>
        {:else if stage.kind === 'interpolate'}
          <!-- Interpolation runs first (before upscaling) or last (after it). -->
          <span class="plan-moves">
            {#if settings.video_interpolation_order === 'before_upscale'}<button
                class="move-button"
                type="button"
                disabled={settingsLocked}
                title="Interpolate after upscaling (faster)"
                aria-label="Interpolate after upscaling"
                on:click={() => updateSettings({ video_interpolation_order: 'after_upscale' })}
                >↓</button
              >{:else}<button
                class="move-button"
                type="button"
                disabled={settingsLocked}
                title="Interpolate before upscaling (smoother, slower)"
                aria-label="Interpolate before upscaling"
                on:click={() => updateSettings({ video_interpolation_order: 'before_upscale' })}
                >↑</button
              >{/if}
          </span>
        {:else if stage.role === 'fix' && stage.fix}
          <button
            type="button"
            class="link-button"
            disabled={settingsLocked}
            on:click={() => openFromSheet('fix', stage.fix)}>Change…</button
          >
        {/if}
      </div>
      {#if tryOthers}<div class="plan-links">
          <span class="try-others"
            ><button
              class="link-button"
              type="button"
              aria-label={restoring
                ? 'Try others: restoration models on this photo'
                : 'Try others: upscalers on this photo'}
              disabled={settingsLocked || !canOpenTrials}
              on:click={() => openFromSheet('try', stage.fix)}>Try others…</button
            ><HelpTip
              label="Try others"
              text="Runs this photo once for each model you pick with the same settings. Each result saves to its own file, and Showing lets you flip between them."
            /></span
          >
        </div>{/if}
      {#if meta || warning || stage.custom !== undefined}<p
          class="plan-note"
          title={(stage.custom !== undefined
            ? settings.custom_model_path
            : [meta, warning].filter(Boolean).join(' · ')) || undefined}
        >
          {#if stage.custom !== undefined}<span class="path-text"
              >{#if settings.custom_model_path}<FileName
                  name={pathFileName(settings.custom_model_path)}
                  title={settings.custom_model_path}
                />{:else}Safetensors is strongly recommended.{/if}</span
            >{:else}{#if stage.videoModel}<span class="label-with-tip"
                >{meta}<HelpTip
                  label="Video models"
                  text={`${SEVERAL_FRAMES_TIP} ${FRAME_BY_FRAME_TIP}`}
                /></span
              >{:else}{meta}{/if}{#if meta && warning}{' · '}{/if}{#if warning}<span>{warning}</span
              >{/if}{/if}
        </p>{/if}
    </div>
  {/each}
</div>
<hr class="sheet-sep" />
<span class="eyebrow">This run</span>
<RunSettings
  {settings}
  {selectedModel}
  capabilities={snapshot.capabilities}
  {usingTemporalVideo}
  {ownTiles}
  updateSettings={chooseInAdvanced}
  defaults={defaultSettings}
  onUseDefaults={useDefaultsForSession}
  {refreshCapabilities}
  disabled={settingsLocked}
/>

<style>
  .sheet-model-head {
    display: flex;
    align-items: baseline;
    justify-content: space-between;
    gap: var(--space-4);
    margin-bottom: var(--space-3);
  }
  .sheet-model-head .eyebrow {
    margin: 0;
  }
  .sheet-model-row {
    display: flex;
    align-items: center;
    gap: var(--space-3);
  }
  .sheet-model-select {
    flex: 1 1 0;
    min-width: 0;
  }
</style>
