<script lang="ts">
  import FileName from './FileName.svelte';
  import HelpTip from './HelpTip.svelte';
  import ModelPicker from './ModelPicker.svelte';
  import Popover from './Popover.svelte';
  import RunSettings from './RunSettings.svelte';
  import { available, isComingSoon } from './lib/comingSoon';
  import { customModels } from './lib/customModels';
  import { pathFileName } from './lib/fileName';
  import {
    DEREFLECT_FAMILY,
    dereflectModels,
    dereflectDevice,
    dereflectSizeFit,
    dereflectSizeName,
  } from './lib/dereflect';
  import { EDIT_FIT_LABELS, editFamilyLabel, editVariantName } from './lib/editing';
  import type { EnhancePanelActions } from './lib/enhancePanel';
  import { mayBeUnstable } from './lib/fixStages';
  import type { PlanState } from './lib/jobPlanClient';
  import {
    FIT_LABELS,
    displayName,
    frameRateChange,
    libraryModelsForTask,
    rightsAllowPreset,
    stageTargets,
    temporalDenoiseDetail,
    type PlanStage,
  } from './lib/plan';
  import { slowMotionName } from './lib/planLine';
  import { formatBytes } from './lib/format';
  import { pickerOptions, type PickerOption } from './lib/modelPicker';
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
  import { FIX_NAMES, type FixStageKind } from './lib/steps';
  import { marksCount } from './lib/foundMarks';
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
  export let upscalePickerOptions: PickerOption[] = [];
  export let upscaleModelCount = 0;
  export let upscaleModelName = '';
  export let videoBundleList: import('./lib/types').CatalogVideoModel[] = [];
  export let videoAvailable: Record<string, VideoUnavailable | undefined> = {};
  export let photoBundleList: import('./lib/types').CatalogVideoModel[] = [];
  export let chosenPhotoModel: import('./lib/types').CatalogVideoModel | undefined = undefined;
  export let upscalerTitle: string | undefined = undefined;
  export let hasCustomModels = false;
  export let onChooseUpscaleModel: ((modelId: string) => void) | undefined = undefined;
  export let onSelectUpscaleModel: ((event: Event) => void) | undefined = undefined;
  export let pickFixModel: EnhancePanelActions['pickFixModel'] | undefined = undefined;
  export let presetFixModel:
    | ((
        fix: Exclude<import('./lib/types').FixKind, 'faces'>,
        quality: 'quick' | 'best',
      ) => string | undefined)
    | undefined = undefined;
  export let onResetModels: (() => void) | undefined = undefined;
  $: (void activeUpscaleModelValue,
    activeUpscalePrimaryOptions,
    activeUpscaleLegacyOptions,
    videoBundleList,
    videoAvailable,
    photoBundleList,
    chosenPhotoModel,
    onSelectUpscaleModel,
    formatBytes,
    photoModelUnavailable);
  $: resolvedUpscaleName =
    upscaleModelName ||
    upscalePickerOptions.find((option) => option.chosen)?.name ||
    (selectedModel ? displayName(selectedModel) : '');

  $: reflectionSizes = dereflectModels(snapshot.edit);
  /** Reflections' note: its size and Labs, with the fit label when the size is heavy for this computer. */
  function reflectionNote(model: NonNullable<PlanStage['editModel']>): string {
    const fit = dereflectSizeFit(
      model,
      snapshot.capabilities,
      dereflectDevice(snapshot.capabilities, settings.device_id),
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

{#if upscalerListed && (onChooseUpscaleModel || onSelectUpscaleModel)}
  <div class="sheet-model-head">
    <span class="eyebrow">Upscale model</span>
    {#if hasCustomModels && onResetModels}
      <button
        type="button"
        class="link-button"
        disabled={settingsLocked}
        title={settingsLocked ? 'Finish or cancel the run to change settings.' : undefined}
        on:click={onResetModels}
      >
        Reset to Auto
      </button>
    {/if}
  </div>
  <div class="sheet-model-row">
    <Popover
      label="Upscale model options"
      width={308}
      align="left"
      triggerClass="button compact sheet-model-trigger"
      triggerLabel={`Upscale model, ${resolvedUpscaleName}`}
      triggerTitle={settingsLocked
        ? 'Finish or cancel the run to change settings.'
        : (upscalerTitle ?? resolvedUpscaleName)}
      disabled={settingsLocked}
      let:close
    >
      <svelte:fragment slot="trigger">
        <span class="sheet-model-value">{resolvedUpscaleName}</span><svg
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
      <div class="fix-pop-head">Upscale model</div>
      <ModelPicker
        showHead={false}
        options={upscalePickerOptions}
        menuName="Upscale model"
        disabled={settingsLocked}
        allModelsLabel={`All ${upscaleModelCount} models…`}
        onAllModels={() => {
          close(true);
          openFromSheet('primary');
        }}
        choose={(modelId) => {
          onChooseUpscaleModel?.(modelId);
          close(true);
        }}
      />
    </Popover>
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
        ? marksValue(marksCount(selectedMedia))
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
                stage.kind === 'temporal_denoise'
                  ? (stage.detail ??
                    temporalDenoiseDetail(
                      settings.step_stages?.find((s) => s.step === 'temporal_denoise'),
                      stage.model,
                    ))
                  : stage.kind === 'lowlight'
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
                        : stage.kind === 'temporal_denoise'
                          ? (stage.detail ??
                            temporalDenoiseDetail(
                              settings.step_stages?.find((s) => s.step === 'temporal_denoise'),
                            ))
                          : (stage.detail ?? '')}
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
      <span class="stage">
        {#if stage.fix === 'colour' || stage.model?.purposes.includes('colorize')}<span
            class="label-with-tip"
          >
            {stepNames[index] ?? stage.label}<HelpTip
              label="Colour"
              text={settings.task === 'video'
                ? "Adds colour to black-and-white videos. Colours are the model's guess and carry from frame to frame so they stay steady."
                : 'Adds guessed colour to black-and-white or near-grey photos. Do not use on faded colour photos: it replaces any remaining colour.'}
            />
          </span>{:else}{stepNames[index] ?? stage.label}{/if}
      </span>
      <div class="name" title={name || undefined}>{name}</div>
      <div class="plan-end">
        <span class="state" class:warn={stage.needsFile}>
          {!stageDownload && stage.needsFile && !stage.installed ? 'Needs your file' : ''}
        </span>
        {#if movable}
          <!-- Only the moves this fix can make, directly left of Change…. -->
          <span class="plan-moves">
            {#if fixIndex > 0}<button
                class="move-button"
                type="button"
                disabled={settingsLocked}
                title="Move earlier"
                aria-label={`Move the ${FIX_NAMES[stage.fix!]} fix earlier`}
                on:click={() => void moveFix(stage.fix!, -1)}
              >
                ↑
              </button>{/if}
            {#if fixIndex >= 0 && fixIndex < imageFixes.length - 1}<button
                class="move-button"
                type="button"
                disabled={settingsLocked}
                title="Move later"
                aria-label={`Move the ${FIX_NAMES[stage.fix!]} fix later`}
                on:click={() => void moveFix(stage.fix!, 1)}
              >
                ↓
              </button>{/if}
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
              >
                ↓
              </button>{:else}<button
                class="move-button"
                type="button"
                disabled={settingsLocked}
                title="Interpolate before upscaling (smoother, slower)"
                aria-label="Interpolate before upscaling"
                on:click={() => updateSettings({ video_interpolation_order: 'before_upscale' })}
              >
                ↑
              </button>{/if}
          </span>
        {:else if stage.role === 'fix' && stage.fix}
          {@const fixLibrary =
            stage.fix !== 'colour'
              ? libraryModelsForTask(
                  [...snapshot.catalog.models],
                  settings.task,
                  settings.content,
                  stage.fix as FixStageKind,
                  'upscale',
                  true,
                )
              : []}
          {@const fixCount = available(fixLibrary).length}
          {#if fixCount > 1 && pickFixModel}
            {@const fixPickerOptions = pickerOptions({
              models: fixLibrary,
              quickId: presetFixModel?.(
                stage.fix as Exclude<import('./lib/types').FixKind, 'faces'>,
                'quick',
              ),
              bestId: presetFixModel?.(
                stage.fix as Exclude<import('./lib/types').FixKind, 'faces'>,
                'best',
              ),
              chosenId: stage.model?.model_id ?? (stage.custom !== undefined ? '__custom__' : ''),
              own:
                stage.custom !== undefined
                  ? { id: '__custom__', name, line: 'Your own file' }
                  : undefined,
              device: activeDevice,
              scale: 1,
              blocked: (candidate) =>
                rightsAllowPreset(candidate) ? '' : 'Not offered for a preset',
              includeSoon: true,
            })}
            <Popover
              label={`${FIX_NAMES[stage.fix]} model options`}
              width={280}
              triggerClass="link-button"
              triggerTitle={settingsLocked
                ? 'Finish or cancel the run to change settings.'
                : undefined}
              disabled={settingsLocked}
              let:close
            >
              <svelte:fragment slot="trigger">{`All ${fixCount} models…`}</svelte:fragment>
              <div class="fix-pop-head">{FIX_NAMES[stage.fix]}</div>
              <ModelPicker
                showHead={false}
                options={fixPickerOptions}
                menuName={`Model for ${FIX_NAMES[stage.fix]}`}
                disabled={settingsLocked}
                allModelsLabel={`All ${fixCount} models…`}
                onAllModels={() => {
                  close(true);
                  openFromSheet('fix', stage.fix);
                }}
                choose={(modelId) => {
                  const chosen = snapshot.catalog.models.find(
                    (candidate) => candidate.model_id === modelId,
                  );
                  if (chosen && !isComingSoon(chosen)) {
                    pickFixModel(
                      chosen,
                      stage.fix as Exclude<import('./lib/types').FixKind, 'faces'>,
                    );
                  }
                  close(true);
                }}
              />
            </Popover>
          {:else}
            <button
              type="button"
              class="link-button"
              disabled={settingsLocked}
              title={settingsLocked ? 'Finish or cancel the run to change settings.' : undefined}
              on:click={() => openFromSheet('fix', stage.fix)}
            >
              {fixCount > 0 ? `All ${fixCount} models…` : 'Open in the library…'}
            </button>
          {/if}
        {/if}
      </div>
      {#if tryOthers}<div class="plan-links">
          <span class="try-others">
            <button
              class="link-button"
              type="button"
              aria-label={restoring
                ? 'Try others on this photo (restoration models)'
                : 'Try others on this photo (upscalers)'}
              disabled={settingsLocked || !canOpenTrials}
              title={settingsLocked ? 'Finish or cancel the run to change settings.' : undefined}
              on:click={() => openFromSheet('try', stage.fix)}
            >
              Try others on this photo
            </button><HelpTip
              label="Try others"
              text="Runs this photo once for each model you pick with the same settings. Each result saves to its own file, and Showing lets you flip between them."
            />
          </span>
        </div>{/if}
      {#if meta || warning || stage.custom !== undefined}<p
          class="plan-note"
          title={(stage.custom !== undefined
            ? settings.custom_model_path
            : [meta, warning].filter(Boolean).join(' · ')) || undefined}
        >
          {#if stage.custom !== undefined}<span class="path-text">
              {#if settings.custom_model_path}<FileName
                  name={pathFileName(settings.custom_model_path)}
                  title={settings.custom_model_path}
                />{:else}Safetensors is strongly recommended.{/if}
            </span>{:else}{#if stage.videoModel}<span class="label-with-tip">
                {meta}<HelpTip
                  label="Video models"
                  text={`${SEVERAL_FRAMES_TIP} ${FRAME_BY_FRAME_TIP}`}
                />
              </span>{:else}{meta}{/if}{#if meta && warning}{' · '}{/if}{#if warning}<span>
                {warning}
              </span>{/if}{/if}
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
  build={snapshot.build}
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
  .sheet-model-row :global(.pop-anchor) {
    flex: 1 1 auto;
    min-width: 0;
    display: flex;
  }
  .sheet-model-row :global(.sheet-model-trigger) {
    width: 100%;
    display: inline-flex;
    align-items: center;
    justify-content: space-between;
    gap: var(--space-3);
    text-align: left;
  }
  .sheet-model-value {
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
</style>
