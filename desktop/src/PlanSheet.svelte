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
  import { EDIT_FIT_LABELS, editFamilyLabel, editFitLabel, editVariantName } from './lib/editing';
  import type { EnhancePanelActions } from './lib/enhancePanel';
  import { fixShortName, mayBeUnstable } from './lib/fixStages';
  import { t, type Translator } from './lib/i18n';
  import type { PlanState } from './lib/jobPlanClient';
  import {
    displayName,
    fitLabel,
    frameRateChange,
    libraryModelsForTask,
    rightsAllowPreset,
    stageTargets,
    temporalDenoiseDetail,
    type PlanStage,
  } from './lib/plan';
  import { slowMotionName } from './lib/planLine';
  import { formatBytes, keepSizeTogether } from './lib/format';
  import { fixLabel } from './lib/modelCopy';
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
  import type { FixStageKind } from './lib/steps';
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
  import {
    frameByFrameTip,
    isLiveVideo,
    videoModelShortName,
    videoModelTip,
  } from './lib/videoEngines';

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
  function reflectionNote(model: NonNullable<PlanStage['editModel']>, tr: Translator): string {
    const fit = dereflectSizeFit(
      model,
      snapshot.capabilities,
      dereflectDevice(snapshot.capabilities, settings.device_id),
    );
    return [
      dereflectSizeName(model, reflectionSizes, tr),
      tr('common.labs'),
      fit === 'heavy' || fit === 'too_heavy' ? editFitLabel(fit, tr) : '',
    ]
      .filter(Boolean)
      .join(' · ');
  }

  $: scanSelected = scanChoice(settings);
  $: scanNote =
    scanOptions(
      selectedMedia?.field_order,
      selectedMedia?.fps ?? 0,
      scanSelected,
      undefined,
      $t,
    ).find((option) => option.value === scanSelected)?.label ?? '';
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
    <span class="eyebrow">{$t('enhance.panel.model.upscaleHeading')}</span>
    {#if hasCustomModels && onResetModels}
      <button
        type="button"
        class="link-button"
        disabled={settingsLocked}
        title={settingsLocked ? $t('shell.enhance.lockedTitle') : undefined}
        on:click={onResetModels}
      >
        {$t('plan.sheet.resetToAuto')}
      </button>
    {/if}
  </div>
  <div class="sheet-model-row">
    <Popover
      label={$t('enhance.panel.model.upscaleOptionsAria')}
      width={308}
      align="left"
      triggerClass="button compact sheet-model-trigger"
      triggerLabel={$t('enhance.panel.model.upscaleTriggerAria', { name: resolvedUpscaleName })}
      triggerTitle={settingsLocked
        ? $t('shell.enhance.lockedTitle')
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
      <div class="fix-pop-head">{$t('enhance.panel.model.upscaleHeading')}</div>
      <ModelPicker
        showHead={false}
        options={upscalePickerOptions}
        menuName={$t('enhance.panel.model.upscaleHeading')}
        disabled={settingsLocked}
        allModelsLabel={$t('enhance.fix.allModelsEllipsis', { count: upscaleModelCount })}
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
<span class="eyebrow">{$t('viewer.patch.plan')}</span>
<div
  class="plan"
  class:movable={imageFixes.length > 1}
  role="list"
  aria-label={$t('plan.sheet.stagesAria')}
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
        ? marksValue(marksCount(selectedMedia), $t)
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
                        ? $t('recipes.step.noModelForFix')
                        : stage.custom !== undefined
                          ? (customModels(settings).find(
                              (model) => model.path === settings.custom_model_path,
                            )?.name ?? $t('enhance.fix.checkpointFallback'))
                          : ''}
    <!-- Licenses live in the model library; only exceptions show here. -->
    {@const modelMeta =
      stage.kind === 'dereflect' && stage.editModel
        ? reflectionNote(stage.editModel, $t)
        : stage.editModel
          ? `${editVariantName(stage.editModel, $t)}${
              editFit !== 'unknown' && editFit !== 'runs' ? ` · ${editFitLabel(editFit, $t)}` : ''
            }`
          : stage.model
            ? [
                stage.kind === 'temporal_denoise'
                  ? (stage.detail ??
                    temporalDenoiseDetail(
                      settings.step_stages?.find((s) => s.step === 'temporal_denoise'),
                      stage.model,
                      $t,
                    ))
                  : stage.kind === 'lowlight'
                    ? lowLightPercent(
                        lowLightStrength(settings.step_stages?.find((s) => s.step === 'lowlight')),
                      )
                    : '',
                stage.remembered ? $t('enhance.fix.yourPick') : '',
                stage.model.support_tier === 'labs' ? $t('common.labs') : '',
                stage.model.commercial_use_allowed === false
                  ? $t('modelLibrary.rights.nonCommercial')
                  : '',
                ['heavy', 'too_heavy'].includes(
                  shownFit(stage.model, activeDevice, snapshot.capabilities.devices),
                )
                  ? fitLabel(shownFit(stage.model, activeDevice, snapshot.capabilities.devices), $t)
                  : '',
              ]
                .filter(Boolean)
                .join(' · ')
            : stage.videoModel
              ? isLiveVideo(stage.videoModel)
                ? $t('plan.sheet.liveMeta')
                : $t('plan.sheet.severalFramesMeta')
              : stage.photoModel
                ? stage.photoModel.parameters?.includes('creativity')
                  ? $t('plan.sheet.creativityMeta', {
                      level: creativityLabel(creativityOf(settings.primary_params)),
                    })
                  : $t('common.labs')
                : stage.interpolationModel
                  ? [
                      slowMotionName(settings, $t)
                        ? $t('plan.sheet.slowerScale', {
                            scale: settings.video_interpolation === 'x4' ? 4 : 2,
                          })
                        : settings.video_interpolation && settings.video_interpolation !== 'off'
                          ? frameRateChange(settings.video_interpolation, baseFps, $t)
                          : '',
                      settings.video_interpolation_order === 'before_upscale'
                        ? $t('plan.sheet.beforeUpscaling')
                        : $t('plan.sheet.afterUpscaling'),
                      $t('common.labs'),
                    ]
                      .filter(Boolean)
                      .join(' · ')
                  : stage.audioModel
                    ? stage.audioModel.summary || $t('workerStage.audioDenoise')
                    : stage.kind === 'deinterlace'
                      ? scanNote
                      : stage.kind === 'stabilise'
                        ? smoothingNote(
                            smoothingOf(settings.step_stages?.find((s) => s.step === 'stabilise')),
                            $t,
                          )
                        : stage.kind === 'temporal_denoise'
                          ? (stage.detail ??
                            temporalDenoiseDetail(
                              settings.step_stages?.find((s) => s.step === 'temporal_denoise'),
                              undefined,
                              $t,
                            ))
                          : (stage.detail ?? '')}
    <!-- The marks are what the user did; the model is a detail, said on the note line. -->
    {@const meta =
      stage.kind === 'repair' ? (stage.model ? displayName(stage.model) : '') : modelMeta}
    {@const warning =
      stage.model && mayBeUnstable(stage.model)
        ? stage.role === 'fix'
          ? $t('enhance.fix.unstableWarning')
          : $t('enhance.panel.model.unstableShort')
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
            {keepSizeTogether(stepNames[index] ?? stage.label)}<HelpTip
              label={$t('benchmark.role.colour')}
              text={settings.task === 'video'
                ? $t('plan.sheet.colourVideoTip')
                : $t('enhance.fix.colour.notePhoto')}
            />
          </span>{:else}{keepSizeTogether(stepNames[index] ?? stage.label)}{/if}
      </span>
      <div class="name" title={name || undefined}>{name}</div>
      <div class="plan-end">
        <span class="state" class:warn={stage.needsFile}>
          {!stageDownload && stage.needsFile && !stage.installed
            ? $t('recipes.step.needsFile')
            : ''}
        </span>
        {#if movable}
          <!-- Only the moves this fix can make, directly left of Change…. -->
          <span class="plan-moves">
            {#if fixIndex > 0}<button
                class="move-button"
                type="button"
                disabled={settingsLocked}
                title={$t('plan.sheet.moveEarlier')}
                aria-label={$t('plan.sheet.moveFixEarlierAria', {
                  fix: fixShortName(stage.fix!, $t),
                })}
                on:click={() => void moveFix(stage.fix!, -1)}
              >
                ↑
              </button>{/if}
            {#if fixIndex >= 0 && fixIndex < imageFixes.length - 1}<button
                class="move-button"
                type="button"
                disabled={settingsLocked}
                title={$t('plan.sheet.moveLater')}
                aria-label={$t('plan.sheet.moveFixLaterAria', {
                  fix: fixShortName(stage.fix!, $t),
                })}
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
                disabled={settingsLocked || Boolean(selectedMedia?.own_settings)}
                title={$t('plan.sheet.interpAfterTitle')}
                aria-label={$t('plan.sheet.interpAfterAria')}
                on:click={() => updateSettings({ video_interpolation_order: 'after_upscale' })}
              >
                ↓
              </button>{:else}<button
                class="move-button"
                type="button"
                disabled={settingsLocked || Boolean(selectedMedia?.own_settings)}
                title={$t('plan.sheet.interpBeforeTitle')}
                aria-label={$t('plan.sheet.interpBeforeAria')}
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
          {@const fixName = fixLabel(stage.fix, $t)}
          {#if fixCount > 1 && pickFixModel}
            {@const fixPickerOptions = pickerOptions(
              {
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
                    ? { id: '__custom__', name, line: $t('modelLibrary.own.label') }
                    : undefined,
                device: activeDevice,
                scale: 1,
                blocked: (candidate) =>
                  rightsAllowPreset(candidate) ? '' : $t('enhance.fix.notOfferedForPreset'),
                includeSoon: true,
              },
              $t,
            )}
            <Popover
              label={$t('plan.sheet.fixOptionsAria', { fix: fixName })}
              width={280}
              triggerClass="link-button"
              triggerTitle={settingsLocked ? $t('shell.enhance.lockedTitle') : undefined}
              disabled={settingsLocked}
              let:close
            >
              <svelte:fragment slot="trigger">
                {$t('enhance.fix.allModelsEllipsis', { count: fixCount })}
              </svelte:fragment>
              <div class="fix-pop-head">{fixName}</div>
              <ModelPicker
                showHead={false}
                options={fixPickerOptions}
                menuName={$t('plan.sheet.modelForFixAria', { fix: fixName })}
                disabled={settingsLocked}
                allModelsLabel={$t('enhance.fix.allModelsEllipsis', { count: fixCount })}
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
              title={settingsLocked ? $t('shell.enhance.lockedTitle') : undefined}
              on:click={() => openFromSheet('fix', stage.fix)}
            >
              {fixCount > 1
                ? $t('enhance.fix.allModelsEllipsis', { count: fixCount })
                : $t('enhance.fix.openInLibraryEllipsis')}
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
                ? $t('plan.sheet.tryOthersRestoreAria')
                : $t('plan.sheet.tryOthersUpscaleAria')}
              disabled={settingsLocked || !canOpenTrials}
              title={settingsLocked ? $t('shell.enhance.lockedTitle') : undefined}
              on:click={() => openFromSheet('try', stage.fix)}
            >
              {$t('enhance.panel.model.tryOthers')}
            </button><HelpTip
              label={$t('plan.sheet.tryOthersTipLabel')}
              text={$t('plan.sheet.tryOthersTip')}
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
                />{:else}{$t('enhance.panel.needsYou.safetensorsRecommended')}{/if}
            </span>{:else}{#if stage.videoModel}<span class="label-with-tip">
                {meta}<HelpTip
                  label={$t('plan.sheet.videoModelsTipLabel')}
                  text={`${videoModelTip(stage.videoModel, $t)} ${frameByFrameTip($t)}`}
                />
              </span>{:else}{meta}{/if}{#if meta && warning}{' · '}{/if}{#if warning}<span>
                {warning}
              </span>{/if}{/if}
        </p>{/if}
    </div>
  {/each}
</div>
<hr class="sheet-sep" />
<span class="eyebrow">{$t('recipes.field.thisRun')}</span>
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
