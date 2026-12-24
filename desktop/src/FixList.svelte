<script lang="ts">
  import { backendDetail } from './lib/backendText';
  import { onDestroy, tick } from 'svelte';
  import AmountSlider from './AmountSlider.svelte';
  import HelpTip from './HelpTip.svelte';
  import Popover from './Popover.svelte';
  import StepArea from './StepArea.svelte';
  import StepModelSelect from './StepModelSelect.svelte';
  import { available } from './lib/comingSoon';
  import { revealInScroller } from './lib/revealInScroller';
  import { mayBeUnstable } from './lib/fixStages';
  import {
    DEREFLECT_FAMILY,
    DEREFLECT_FEATURE,
    DEREFLECT_STEP,
    dereflectChosen,
    dereflectDefault,
    dereflectDevice,
    dereflectDownload,
    dereflectMissing,
    dereflectFit,
    dereflectModels,
    dereflectNeed,
    dereflectNeeds,
    dereflectSizeFit,
    dereflectSizeName,
    dereflectStage,
    isDereflectSmall,
  } from './lib/dereflect';
  import { editFitLabel } from './lib/editing';
  import { formatNumber, t, type Translator } from './lib/i18n';
  import { modelRole, modelSummary } from './lib/modelCopy';
  import {
    displayName,
    fitFor,
    fitLabel,
    libraryModelsForTask,
    resolveAudioModel,
    rightsAllowPreset,
  } from './lib/plan';
  import type { FixStageKind } from './lib/steps';
  import type { EnhancePanelActions } from './lib/enhancePanel';
  import {
    amountOf,
    ANALOG_CLEANUP_DEFAULT,
    ANALOG_CLEANUP_STEP,
    analogCleanupModel,
    AUDIO_STEP,
    choiceShown,
    fixRowBlockedReason,
    fixRowFits,
    fixRows,
    fixRowValueParts,
    LOWLIGHT_FEATURE,
    LOWLIGHT_STEP,
    lowLightDevice,
    lowLightFits,
    lowLightModel,
    lowLightNeed,
    lowLightPercent,
    lowLightStage,
    lowLightStrength,
    lowLightUsesLighterAnalysis,
    areasTitle,
    areasValue,
    marksTitle,
    marksValue,
    RAW_DENOISE_STEP,
    rawDenoiseModel,
    REMOVE_FEATURE,
    REMOVE_STEP,
    REPAIR_STEP,
    SETTING_ROWS,
    smoothingOf,
    smoothingStop,
    splitFixRows,
    STABILISE_STEP,
    STRENGTH_FEATURE,
    strengthLabel,
    strengthOf,
    takesAmount,
    TEMPORAL_DEFAULT,
    TEMPORAL_FEATURE,
    TEMPORAL_STEP,
    withAmount,
    withStrength,
    type FixRow,
    type MediaFacts,
  } from './lib/fixRows';
  import { formatBytes } from './lib/format';
  import { NO_AREAS, takesArea, type AreaFacts } from './lib/maskPaint';
  import {
    recalledStepParams,
    rememberStepParams,
    repairModel,
    stepModelTip,
    stepModels as stepModelsFor,
    stepModelValue,
    withStepStage,
  } from './lib/stepRows';
  import type { PlanStage } from './lib/plan';
  import type { ChangedPick } from './lib/picks';
  import { pickerOptions } from './lib/modelPicker';
  import ModelPicker from './ModelPicker.svelte';
  import type {
    CapabilityInfo,
    CatalogModel,
    CatalogVideoModel,
    DeviceInfo,
    EditModel,
    FixKind,
    ModelDownloadStatus,
    StepStageSelection,
    UiSettings,
  } from './lib/types';

  export let settings: UiSettings;
  export let mediaKind: 'image' | 'video';
  export let rawInput = false;
  export let features: readonly string[];
  export let plan: readonly PlanStage[];
  export let models: readonly CatalogModel[];
  export let downloadMap: Map<string, ModelDownloadStatus>;
  export let settingsLocked: boolean;
  export let activeDevice: DeviceInfo | undefined;
  /** Every device the engine reports: Low light runs on the CPU for some of them. */
  export let devices: readonly DeviceInfo[] = [];
  /** Reflections' sizes (`snapshot.edit.step_models`) and the computer they have to fit. */
  export let stepModels: readonly EditModel[] = [];
  export let capabilities: CapabilityInfo;
  export let openLibrary: EnhancePanelActions['openLibrary'];
  export let toggleFix: EnhancePanelActions['toggleFix'];
  export let seeFixOnPhoto: EnhancePanelActions['seeFixOnPhoto'];
  export let previewStepParams: EnhancePanelActions['previewStepParams'] = () => {};
  /** The preview patch is on offer: `photo` when a photo is open, `example` otherwise, empty when off. */
  export let patchLink: 'photo' | 'example' | '' = '';
  export let updateSettings: EnhancePanelActions['updateSettings'];
  export let radioGroupKeydown: EnhancePanelActions['radioGroupKeydown'];
  /** The fraction the open Stabilise popover crops off each edge; null when none is open. */
  export let showCropGuide: EnhancePanelActions['showCropGuide'] = () => {};
  /** Dust & scratches: the open photo's marks and the queue's, and the action that paints. */
  export let mediaFacts: MediaFacts = { marks: 0, marked: 0, photos: 0, open: false };
  /** The next start downloads the Dust & scratches model (a photo of it has marks): the row's title says so. */
  export let repairDownload = false;
  export let paintRepair: EnhancePanelActions['paintRepair'] = () => {};
  /** Remove objects: the open photo's areas and the queue's, and the action that paints them. */
  export let removeFacts: MediaFacts = { marks: 0, marked: 0, photos: 0, open: false };
  export let paintRemove: EnhancePanelActions['paintRemove'] = () => {};
  /** The area line of a ticked row's popover (needs the host feature `step_areas`; photos only). */
  export let areas: AreaFacts = NO_AREAS;
  /** The open photo is the one a running job is processing: it takes no paint now. */
  export let paintClosed = false;
  export let paintArea: EnhancePanelActions['paintArea'] = () => {};
  export let clearArea: EnhancePanelActions['clearArea'] = () => {};
  export let moreOpen = false;
  /** The video is written in 10-bit: De-flicker and Colour work on 8-bit pictures and are off. */
  export let highDepth = false;
  export let highDepthReason = '';
  /** Keep HDR on an HDR source (the App's flag): the saved choice alone means nothing on SDR. */
  export let preservingHdr = false;
  /** A model chosen in a row's list for this job (a pick, nothing saved). */
  export let pickFixModel: EnhancePanelActions['pickFixModel'] = () => {};
  /** The model Quick or Best uses for a fix here, with the saved pins. */
  export let presetFixModel: (
    fix: Exclude<FixKind, 'faces'>,
    quality: 'quick' | 'best',
  ) => string | undefined = () => undefined;
  /** The models chosen for this job in a row's list that differ from the pressed preset's. */
  export let changedPicks: readonly ChangedPick[] = [];
  /** Optional subset/exclusion filter so video Motion & Clean up share the same row component. */
  export let onlyIds: readonly string[] | undefined = undefined;
  export let excludeIds: readonly string[] | undefined = undefined;
  /** Section heading shown above the rows; set `hideHead` when the parent draws the section head. */
  export let heading = '';
  export let hideHead = false;
  /** Show every row in this group without hiding behind `More`. */
  export let showAll = false;
  /** Retained for caller compatibility; options always open in a Popover (U28). */
  export let inlineExpand = false;
  $: void inlineExpand;
  /** The pressed preset's name (`Quick`, `Best`) for the marked rows' titles. */
  export let qualityName = '';
  export let audioDisabled = false;
  export let slowMotion = false;
  export let audioModels: readonly CatalogVideoModel[] = [];
  export let selectedAudioModel: CatalogVideoModel | undefined = undefined;
  export let audioWarning = '';

  $: resolvedAudioModel =
    selectedAudioModel ?? resolveAudioModel([...audioModels], settings.video_audio_model);
  $: audioShortName = resolvedAudioModel ? resolvedAudioModel.name.split(' — ')[0] : '';
  $: audioNeedsFile = Boolean(
    resolvedAudioModel &&
    !resolvedAudioModel.installed &&
    !resolvedAudioModel.automated_download_allowed &&
    !downloadMap.has(resolvedAudioModel.model_id),
  );
  $: audioMissingDownload = Boolean(
    resolvedAudioModel &&
    !resolvedAudioModel.installed &&
    resolvedAudioModel.automated_download_allowed &&
    !downloadMap.has(resolvedAudioModel.model_id),
  );

  const STABILISE_FEATURE = 'video_stabilise';
  const REPAIR_FEATURE = 'image_repair';
  $: stabiliseEntry = (settings.step_stages ?? []).find(
    (selection) => selection.step === STABILISE_STEP,
  );
  $: analogEntry = (settings.step_stages ?? []).find(
    (selection) => selection.step === ANALOG_CLEANUP_STEP,
  );
  $: storedSteps = (settings.step_stages ?? [])
    .map((selection) => selection.step)
    .filter(
      (step) =>
        step === STABILISE_STEP ||
        step === RAW_DENOISE_STEP ||
        step === REPAIR_STEP ||
        step === REMOVE_STEP ||
        step === DEREFLECT_STEP ||
        step === LOWLIGHT_STEP ||
        step === TEMPORAL_STEP ||
        step === ANALOG_CLEANUP_STEP,
    );
  $: repairFill = repairModel(models, features);
  $: lowModel = lowLightModel(models);
  $: rawModel = rawDenoiseModel(models);
  $: analogModel = analogCleanupModel(models);
  $: rawDownload = plan.find((stage) => stage.kind === RAW_DENOISE_STEP)?.sizeBytes ?? 0;
  $: lowEntry = (settings.step_stages ?? []).find((selection) => selection.step === LOWLIGHT_STEP);
  $: lowListed = features.includes(LOWLIGHT_FEATURE);
  $: lowDevice = lowLightDevice(activeDevice, devices);
  $: lowFits = lowLightFits(lowModel, lowDevice);
  $: lowLighter = lowFits && lowLightUsesLighterAnalysis(lowDevice, settings.safe_memory);
  $: resolvedHeading = heading || $t('recipes.plan.fix');
  $: resolvedHighDepthReason = highDepthReason || $t('enhance.fix.highDepthReason');
  $: lowNeed = lowLightNeed(lowModel, lowDevice, $t);
  $: lowMissing = Boolean(lowModel && !lowModel.installed && !downloadMap.has(lowModel.model_id));
  $: reflectionSizes = dereflectModels({ step_models: [...stepModels] });
  $: reflectionEntry = (settings.step_stages ?? []).find(
    (selection) => selection.step === DEREFLECT_STEP,
  );
  $: reflectionListed = features.includes(DEREFLECT_FEATURE);
  $: reflectionDevice = dereflectDevice(capabilities, settings.device_id);
  $: reflectionFits = dereflectFit(reflectionSizes, capabilities, reflectionDevice) === 'some';
  $: reflectionNeed = dereflectNeed(reflectionSizes, reflectionDevice, $t);
  $: reflectionChosen = dereflectChosen(reflectionSizes, reflectionEntry);
  $: reflectionChosenFit = reflectionChosen
    ? dereflectSizeFit(reflectionChosen, capabilities, reflectionDevice)
    : 'unknown';
  $: reflectionMissing = Boolean(
    reflectionChosen && !reflectionChosen.installed && !downloadMap.has(reflectionChosen.model_id),
  );
  $: allRows = fixRows(
    mediaKind,
    features,
    undefined,
    undefined,
    storedSteps,
    [
      ...(repairFill ? [REPAIR_STEP] : []),
      ...(reflectionSizes.length > 0 ? [DEREFLECT_STEP] : []),
      ...(lowModel ? [LOWLIGHT_STEP] : []),
      ...(rawModel ? [RAW_DENOISE_STEP] : []),
      ...(analogModel ? [ANALOG_CLEANUP_STEP] : []),
    ],
    settings.content,
    $t,
  );
  $: rows = allRows.filter(
    (row) =>
      (row.id !== RAW_DENOISE_STEP || rawInput) &&
      (!onlyIds || onlyIds.includes(row.id)) &&
      (!excludeIds || !excludeIds.includes(row.id)),
  );
  // Low light's slider: what the pointer shows while it moves. Nothing is saved until release.
  let lowOpen = false;
  let lowDraft: number | null = null;
  // A job that starts, a row that goes (Video) or an unticked step close the popover, and so end
  // the draft: a value not let go before a job starts is not saved and the row shows the saved
  // strength again, as every control is locked while a job runs.
  $: if (settingsLocked || !lowEntry || mediaKind !== 'image') lowOpen = false;
  $: if (!lowOpen) endLowDraft();
  $: lowPercent =
    lowDraft ?? Math.min(100, Math.max(10, Math.round(lowLightStrength(lowEntry) * 100)));

  function endLowDraft(): void {
    if (lowDraft === null) return;
    lowDraft = null;
    previewStepParams(LOWLIGHT_STEP, null);
  }

  /**
   * A drag on the slider may end outside the popover; the browser then reports the click on
   * a common ancestor, which the popover reads as a click away from it and closes. The first
   * click after the pointer is let go is kept from reaching it. A drag let go at the value it
   * started from fires no `change`: the draft ends here too, so the patch runs the whole plan
   * again (after a `change` the draft is already gone).
   */
  function keepPopoverThroughDrag(): void {
    const swallow = (event: MouseEvent): void => event.stopPropagation();
    const release = (): void => {
      window.removeEventListener('pointerup', release);
      window.removeEventListener('pointercancel', release);
      setTimeout(() => {
        window.removeEventListener('click', swallow, true);
        endLowDraft();
      }, 0);
    };
    window.addEventListener('click', swallow, { capture: true, once: true });
    window.addEventListener('pointerup', release);
    window.addEventListener('pointercancel', release);
  }

  function dragLowLight(value: number): void {
    lowDraft = value;
    previewStepParams(LOWLIGHT_STEP, { lowlight_strength: value / 100 });
  }

  function setLowLight(value: number): void {
    if (!lowModel) return;
    updateSettings({
      step_stages: withStepStage(
        settings.step_stages,
        LOWLIGHT_STEP,
        lowLightStage(lowModel, value / 100),
      ),
    });
    endLowDraft();
  }
  // Temporal denoise's slider: what the pointer shows while it moves. The preview leaves the step
  // out, so nothing follows it: the value is saved on release.
  let temporalOpen = false;
  let temporalDraft: number | null = null;
  $: temporalEntry = (settings.step_stages ?? []).find(
    (selection) => selection.step === TEMPORAL_STEP,
  );
  $: temporalListed = features.includes(TEMPORAL_FEATURE);
  $: if (settingsLocked || !temporalEntry || preservingHdr || mediaKind !== 'video') {
    temporalOpen = false;
  }
  $: if (!temporalOpen) temporalDraft = null;
  $: temporalSaved = temporalEntry?.params?.strength;
  $: temporalPercent =
    temporalDraft ??
    (typeof temporalSaved === 'number' && Number.isFinite(temporalSaved)
      ? Math.min(100, Math.max(5, Math.round(temporalSaved)))
      : TEMPORAL_DEFAULT);

  function setTemporal(value: number): void {
    updateSettings({
      step_stages: withStepStage(settings.step_stages, TEMPORAL_STEP, {
        ...temporalEntry,
        step: TEMPORAL_STEP,
        params: { ...temporalEntry?.params, strength: value },
      }),
    });
    temporalDraft = null;
  }

  let deflickerOpen = false;
  $: deflickerCandidates = stepModelsFor('deflicker', models);
  $: deflickerModelId =
    deflickerCandidates.length > 0 ? stepModelValue(settings, 'deflicker', models) : '';
  $: deflickerChosenModel = deflickerModelId
    ? deflickerCandidates.find((candidate) => candidate.model_id === deflickerModelId)
    : undefined;
  $: deflickerValue = deflickerChosenModel
    ? displayName(deflickerChosenModel)
    : $t('enhance.stepModel.standard');
  $: if (
    settingsLocked ||
    !settings.deflicker ||
    preservingHdr ||
    mediaKind !== 'video' ||
    deflickerCandidates.length === 0
  ) {
    deflickerOpen = false;
  }

  let stabiliseOpen = false;
  $: ownsStabilise =
    (!onlyIds || onlyIds.includes(STABILISE_STEP)) &&
    (!excludeIds || !excludeIds.includes(STABILISE_STEP));
  $: if (!stabiliseEntry || preservingHdr || mediaKind !== 'video') stabiliseOpen = false;
  $: if (ownsStabilise) {
    showCropGuide(stabiliseOpen ? smoothingStop(smoothingOf(stabiliseEntry)).crop : null);
  }
  onDestroy(() => {
    if (ownsStabilise) showCropGuide(null);
    endLowDraft();
    endBlurAmountDraft();
  });

  // Blur Amount slider (for parameterised blur models such as AstroDeconv).
  let blurAmountDraft: number | null = null;
  $: if (settingsLocked || !settings.fix_stages.some((selection) => selection.fix === 'blur')) {
    endBlurAmountDraft();
  }
  function endBlurAmountDraft(): void {
    if (blurAmountDraft === null) return;
    blurAmountDraft = null;
    previewStepParams('blur', null);
  }
  function dragBlurAmount(value: number): void {
    blurAmountDraft = value;
    previewStepParams('blur', { amount: value / 100 });
  }
  function setBlurAmount(value: number): void {
    updateSettings({
      fix_stages: settings.fix_stages.map((entry) =>
        entry.fix === 'blur' ? withAmount(entry, value / 100) : entry,
      ),
    });
    endBlurAmountDraft();
  }
  $: areasShown = areas.offered && mediaKind === 'image';
  $: areaPainted = (step: string): boolean => areasShown && (areas.painted[step] ?? 0) > 0;
  $: areaInverted = (step: string): boolean => areasShown && Boolean(areas.inverted?.[step]);

  function isRowTicked(
    row: FixRow,
    currentSettings: UiSettings,
    hdrPreserved: boolean,
    audioOff = audioDisabled,
    slow = slowMotion,
  ): boolean {
    if (row.id === AUDIO_STEP) {
      return !audioOff && !slow && Boolean(currentSettings.video_clean_audio);
    }
    if (row.source === 'fix_stage') {
      return currentSettings.fix_stages.some((selection) => selection.fix === row.id);
    }
    if (row.source === 'step_stage') {
      // Kept HDR turns Stabilise off; it says nothing about a photo's Dust & scratches.
      return (
        !(hdrPreserved && (row.id === STABILISE_STEP || row.id === TEMPORAL_STEP)) &&
        (currentSettings.step_stages ?? []).some((s) => s.step === row.id)
      );
    }
    if (row.id === 'deflicker' && hdrPreserved) return false;
    const field = SETTING_ROWS[row.id];
    return field ? Boolean(currentSettings[field]) : false;
  }

  /** De-flicker, Colour and Temporal denoise of a video, which high-bit-depth output turns off (a ticked one can still go). */
  function lockedByDepth(row: FixRow, ticked: boolean): boolean {
    return (
      highDepth &&
      !ticked &&
      mediaKind === 'video' &&
      (row.id === 'deflicker' || row.id === 'colour' || row.id === TEMPORAL_STEP)
    );
  }

  function isRowDisabled(row: FixRow, hdrPreserved: boolean, ticked: boolean): boolean {
    if (row.id === AUDIO_STEP) return audioDisabled || slowMotion;
    if (lockedByDepth(row, ticked)) return true;
    // A stored step stays tickable off, so it can still be removed.
    if (row.id === LOWLIGHT_STEP) return !ticked && !lowFits;
    if (row.id === DEREFLECT_STEP) return !ticked && !reflectionFits;
    if (row.source === 'fix_stage') {
      return !ticked && !fixRowFits(row.id as FixStageKind, models, activeDevice);
    }
    return (
      (row.id === 'deflicker' || row.id === STABILISE_STEP || row.id === TEMPORAL_STEP) &&
      hdrPreserved
    );
  }

  function rowTitle(row: FixRow, hdrPreserved: boolean, ticked: boolean, tr: Translator): string {
    if (row.id === AUDIO_STEP) {
      if (audioDisabled) return tr('enhance.fix.audio.noAudioTrackTitle');
      if (slowMotion) return tr('enhance.fix.audio.noSoundSlowMotionTitle');
      if (ticked && audioMissingDownload && resolvedAudioModel) {
        return `${row.title.replace(/\.$/, '')} · ${tr('enhance.fix.downloadSize', { size: formatBytes(resolvedAudioModel.total_size_bytes) })}`;
      }
      return row.title;
    }
    if (lockedByDepth(row, ticked)) return resolvedHighDepthReason;
    if (row.id === DEREFLECT_STEP) {
      if (!reflectionFits) {
        return tr('enhance.fix.dereflect.cannotRun', {
          where: reflectionNeed.where,
          need: reflectionNeed.need,
        });
      }
      if (!reflectionListed) return tr('enhance.fix.dereflect.engineUnsupported');
      if (ticked && reflectionChosen && reflectionChosenFit === 'too_heavy') {
        return tr('enhance.fix.dereflect.tooHeavyChooseSmaller', {
          size: dereflectSizeName(reflectionChosen, reflectionSizes, tr),
          needs: dereflectNeeds(reflectionChosen, reflectionDevice, tr),
        });
      }
      if (ticked && reflectionMissing && reflectionChosen) {
        return `${row.title.replace(/\.$/, '')} · ${tr('enhance.fix.downloadSize', { size: dereflectDownload(reflectionChosen) })}`;
      }
      return row.title;
    }
    if (row.id === LOWLIGHT_STEP) {
      if (!lowFits) {
        return tr('enhance.fix.lowlight.cannotRun', { where: lowNeed.where, need: lowNeed.need });
      }
      if (!lowListed) return tr('enhance.fix.lowlight.engineUnsupported');
      if (ticked && lowMissing && lowModel) {
        return `${row.title.replace(/\.$/, '')} · ${tr('enhance.fix.downloadSize', { size: formatBytes(lowModel.size_bytes) })}`;
      }
      return row.title;
    }
    if (
      (row.id === 'deflicker' || row.id === STABILISE_STEP || row.id === TEMPORAL_STEP) &&
      hdrPreserved
    ) {
      return tr('enhance.finish.hdrPreservedReason');
    }
    if (row.id === RAW_DENOISE_STEP && ticked && rawDownload) {
      return `${row.title.replace(/\.$/, '')} · ${tr('enhance.fix.downloadSize', { size: formatBytes(rawDownload) })}`;
    }
    if (row.id === TEMPORAL_STEP && !temporalListed) return tr('enhance.finish.engineReason');
    if (row.id === STABILISE_STEP && !features.includes(STABILISE_FEATURE)) {
      return tr('enhance.fix.stabilise.engineUnsupported');
    }
    if (row.id === REMOVE_STEP && !features.includes(REMOVE_FEATURE)) {
      return tr('enhance.fix.remove.engineUnsupported');
    }
    if (row.id === REPAIR_STEP && !features.includes(REPAIR_FEATURE)) {
      return tr('enhance.fix.repair.engineUnsupported');
    }
    if (row.id === REPAIR_STEP && repairDownload && repairFill) {
      return `${row.title.replace(/\.$/, '')} · ${tr('enhance.fix.downloadSize', { size: formatBytes(repairFill.size_bytes) })}`;
    }
    if (row.source === 'fix_stage' && !fixRowFits(row.id as FixStageKind, models, activeDevice)) {
      return fixRowBlockedReason(row.id as FixStageKind, activeDevice, tr);
    }
    return row.title;
  }

  function paintTitle(
    facts: MediaFacts,
    locked: boolean,
    objects: boolean,
    tr: Translator,
  ): string {
    if (locked) return tr('modelPicker.availableWhenFinished');
    if (paintClosed) return tr('paint.closed');
    if (!facts.open) return tr('modelLibrary.tryOn.openPhotoFirst');
    return objects ? areasTitle(facts, tr) : marksTitle(facts, tr);
  }

  function toggleRow(row: FixRow, checked: boolean): void {
    if (row.source === 'fix_stage') {
      toggleFix(row.id as FixKind);
      return;
    }
    if (row.source === 'step_stage') {
      if (!checked) {
        const current = (settings.step_stages ?? []).find((selection) => selection.step === row.id);
        rememberStepParams(row.id, current?.params);
      }
      const base: StepStageSelection | null = !checked
        ? null
        : row.id === TEMPORAL_STEP && row.amount
          ? { step: row.id, params: { [row.amount.param]: row.amount.fallback } }
          : row.id === REMOVE_STEP
            ? { step: row.id, params: { remove_method: 'auto' } }
            : row.id === RAW_DENOISE_STEP && rawModel
              ? { step: row.id, model_id: rawModel.model_id }
              : row.id === ANALOG_CLEANUP_STEP
                ? {
                    step: row.id,
                    ...(analogModel ? { model_id: analogModel.model_id } : {}),
                    params: { strength: ANALOG_CLEANUP_DEFAULT },
                  }
                : row.choice
                  ? { step: row.id, params: { [row.choice.param]: row.choice.fallback } }
                  : row.amount && lowModel
                    ? lowLightStage(lowModel, row.amount.fallback)
                    : row.sizes
                      ? reflectionTick()
                      : { step: row.id };
      const remembered = checked ? recalledStepParams(row.id) : undefined;
      const entry: StepStageSelection | null =
        base && remembered && base.params
          ? { ...base, params: { ...base.params, ...remembered } }
          : base;
      updateSettings({
        step_stages: withStepStage(settings.step_stages, row.id, entry),
      });
      // Ticking opens painting on an open photo that has no paint yet.
      if (row.id === REPAIR_STEP && checked && mediaFacts.open && mediaFacts.marks === 0) {
        paintRepair();
      }
      if (row.id === REMOVE_STEP && checked && removeFacts.open && removeFacts.marks === 0) {
        paintRemove();
      }
      return;
    }
    const field = SETTING_ROWS[row.id];
    if (field) updateSettings({ [field]: checked } as Partial<UiSettings>);
  }

  /** The size a tick stores; none fits only for a row that is disabled, so it is never null there. */
  function reflectionTick(): StepStageSelection {
    const size = dereflectDefault(reflectionSizes, capabilities, reflectionDevice);
    return size ? dereflectStage(size) : { step: DEREFLECT_STEP };
  }

  function setReflectionSize(size: EditModel): void {
    updateSettings({
      step_stages: withStepStage(settings.step_stages, DEREFLECT_STEP, dereflectStage(size)),
    });
  }

  /** The popover's facts line: Labs, the download while the size is missing, what it needs. */
  function sizeFacts(size: EditModel, missing: boolean, tr: Translator): string {
    const fit = dereflectSizeFit(size, capabilities, reflectionDevice);
    return [
      tr('common.labs'),
      missing ? tr('enhance.fix.downloadSize', { size: dereflectDownload(size) }) : '',
      fit === 'too_heavy'
        ? editFitLabel('too_heavy', tr)
        : dereflectNeeds(size, reflectionDevice, tr),
      fit === 'heavy' ? editFitLabel('heavy', tr) : '',
    ]
      .filter(Boolean)
      .join(' · ');
  }

  /** A size's `title`: its download or `Installed`, what it needs, and what Small gives up. */
  function sizeTitle(size: EditModel, tr: Translator): string {
    const fit = dereflectSizeFit(size, capabilities, reflectionDevice);
    if (fit === 'too_heavy' && size.model_id !== reflectionChosen?.model_id) {
      return `${dereflectMissing(size, reflectionDevice, tr)}.`;
    }
    return [
      size.installed
        ? tr('engine.meta.installed')
        : tr('enhance.fix.downloadSize', { size: dereflectDownload(size) }),
      dereflectNeeds(size, reflectionDevice, tr),
      isDereflectSmall(size, reflectionSizes) ? tr('enhance.fix.dereflect.smallCaveat') : '',
    ]
      .filter(Boolean)
      .join(' · ');
  }

  function setSmoothing(row: FixRow, value: number | string): void {
    updateSettings({
      step_stages: withStepStage(settings.step_stages, row.id, {
        step: row.id,
        params: { smoothing: value },
      }),
    });
  }

  function setAnalogStrength(value: number): void {
    const base: StepStageSelection = analogEntry ?? {
      step: ANALOG_CLEANUP_STEP,
      ...(analogModel ? { model_id: analogModel.model_id } : {}),
    };
    updateSettings({
      step_stages: withStepStage(
        settings.step_stages,
        ANALOG_CLEANUP_STEP,
        withStrength(base, value),
      ),
    });
  }

  $: ({ shown, hiddenCount } = showAll
    ? { shown: [...rows], hiddenCount: 0 }
    : splitFixRows(
        rows,
        (row) => isRowTicked(row, settings, preservingHdr, audioDisabled, slowMotion),
        moreOpen,
      ));

  function setStrength(row: FixRow, value: number): void {
    updateSettings({
      fix_stages: settings.fix_stages.map((entry) =>
        entry.fix === row.id ? withStrength(entry, value) : entry,
      ),
    });
  }

  $: strengthListed = features.includes(STRENGTH_FEATURE);
  $: fixTip =
    mediaKind === 'video' ? $t('enhance.fix.sectionTipVideo') : $t('enhance.fix.sectionTipPhoto');

  function inlineRowTip(row: FixRow, tr: Translator): string {
    const base = row.tip || row.title;
    if (row.id === AUDIO_STEP && audioWarning)
      return `${backendDetail(audioWarning, tr)}\n\n${base}`;
    if (row.id === LOWLIGHT_STEP && !lowFits) {
      return `${base} ${tr('enhance.fix.notAvailableBecauseNeeds', { where: lowNeed.where, need: lowNeed.need })}`;
    }
    if (row.id === DEREFLECT_STEP) {
      return `${base} ${
        reflectionFits
          ? reflectionDevice?.id === 'mps'
            ? tr('enhance.fix.dereflect.speedMac')
            : tr('enhance.fix.dereflect.speedGpu')
          : tr('enhance.fix.notAvailableBecauseNeeds', {
              where: reflectionNeed.where,
              need: reflectionNeed.need,
            })
      }`;
    }
    return base;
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

{#if !hideHead}
  <div class="panel-head fix-head" bind:this={headEl}>
    <span class="panel-head-title" id="fix-label">{resolvedHeading}</span><HelpTip
      label={resolvedHeading}
      text={fixTip}
    />
  </div>
{/if}
<div class="fix-list" role="group" aria-label={resolvedHeading} bind:this={listEl}>
  {#each shown as row (row.id)}
    {@const ticked = isRowTicked(row, settings, preservingHdr, audioDisabled, slowMotion)}
    {@const rowDisabled = isRowDisabled(row, preservingHdr, ticked)}
    {@const title = rowTitle(row, preservingHdr, ticked, $t)}
    {@const entry = settings.fix_stages.find((selection) => selection.fix === row.id)}
    {@const showStrength = ticked && choiceShown(row, features, entry)}
    {@const parts =
      ticked && row.source === 'fix_stage'
        ? fixRowValueParts(row, plan, settings, models, downloadMap, showStrength, $t)
        : undefined}
    {@const pick = changedPicks.find((entry) => entry.key === row.id)}
    {@const value = parts?.text ?? ''}
    {@const valueTitle = pick
      ? pick.preset
        ? $t('enhance.fix.chosenByYouWithPreset', {
            quality: qualityName,
            model: displayName(pick.preset),
          })
        : $t('enhance.fix.chosenByYou')
      : value}
    {@const stage = plan.find((candidate) => candidate.fix === row.id)}
    {@const model =
      stage?.model ??
      models.find(
        (entry) =>
          entry.model_id ===
          settings.fix_stages.find((selection) => selection.fix === row.id)?.model_id,
      )}
    {@const meta = model
      ? [
          stage?.remembered ? $t('enhance.fix.yourPick') : '',
          model.support_tier === 'labs' ? $t('common.labs') : '',
          !(stage?.installed ?? model.installed) &&
          !downloadMap.has(model.model_id) &&
          model.size_bytes > 0
            ? $t('enhance.fix.downloadSize', { size: formatBytes(model.size_bytes) })
            : '',
          model.commercial_use_allowed === false ? $t('modelLibrary.rights.nonCommercial') : '',
          ['heavy', 'too_heavy'].includes(fitFor(model, activeDevice))
            ? fitLabel(fitFor(model, activeDevice), $t)
            : '',
        ]
          .filter(Boolean)
          .join(' · ')
      : ''}
    {@const libraryList =
      row.id !== 'colour' && row.source === 'fix_stage'
        ? libraryModelsForTask(
            [...models],
            settings.task,
            settings.content,
            row.id as FixStageKind,
            'upscale',
            true,
          )
        : []}
    {@const availableLibraryCount = available(libraryList).length}
    {@const listed = availableLibraryCount > 1}
    {@const options = listed
      ? pickerOptions(
          {
            models: libraryList,
            quickId: presetFixModel(row.id as Exclude<FixKind, 'faces'>, 'quick'),
            bestId: presetFixModel(row.id as Exclude<FixKind, 'faces'>, 'best'),
            chosenId: model?.model_id ?? (stage?.custom !== undefined ? '__custom__' : ''),
            own:
              stage?.custom !== undefined
                ? {
                    id: '__custom__',
                    name: parts?.name ?? '',
                    line: $t('modelLibrary.own.label'),
                  }
                : undefined,
            device: activeDevice,
            scale: 1,
            blocked: (candidate) =>
              rightsAllowPreset(candidate) ? '' : $t('enhance.fix.notOfferedForPreset'),
            includeSoon: true,
          },
          $t,
        )
      : []}
    <div class="fix-item">
      <div
        class="fix-row"
        class:disabled={rowDisabled && !settingsLocked}
        data-step={row.id}
        title={title || undefined}
      >
        <label class="fix-check" class:disabled={rowDisabled && !settingsLocked}>
          <input
            type="checkbox"
            checked={ticked}
            disabled={rowDisabled}
            on:change={(event) => toggleRow(row, event.currentTarget.checked)}
          />
          <span class="fix-name">{row.label}</span>
        </label>
        {#if row.tag}
          <span class="fix-tag">{$t('common.labs')}</span>
        {/if}
        {#if row.tip || row.title}
          {@const isAudioWarn = row.id === AUDIO_STEP && Boolean(audioWarning)}
          <HelpTip
            label={row.label}
            tone={isAudioWarn ? 'warning' : 'help'}
            text={inlineRowTip(row, $t)}
          />
        {/if}
        {#if row.id === AUDIO_STEP}
          {#if audioDisabled}
            <span class="fix-value muted">
              <span class="fix-value-text">{$t('enhance.fix.audio.noAudioTrack')}</span>
            </span>
          {:else if slowMotion}
            <span class="fix-value muted">
              <span class="fix-value-text">{$t('enhance.fix.audio.noSoundSlowMotion')}</span>
            </span>
          {:else if ticked && (audioNeedsFile || audioShortName)}
            {@const audioValue = audioNeedsFile ? $t('recipes.step.needsFile') : audioShortName}
            {#if audioModels.length > 1}
              <Popover
                label={$t('enhance.fix.optionsAria', { row: row.label })}
                triggerLabel={$t('enhance.fix.optionsTriggerAria', {
                  row: row.label,
                  value: audioValue,
                  area: '',
                })}
                triggerClass={`fix-value${audioNeedsFile ? ' warn' : ''}`}
                triggerTitle={resolvedAudioModel?.name ?? audioValue}
                disabled={settingsLocked}
                width={260}
              >
                <svelte:fragment slot="trigger">
                  <span class="fix-value-text">{audioValue}</span><svg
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
                  class="tray-radio-list"
                  role="radiogroup"
                  aria-label={$t('enhance.fix.audio.modelAria')}
                >
                  {#each audioModels as model, index (model.model_id)}
                    {@const chosen = model.model_id === resolvedAudioModel?.model_id}
                    {@const audioModelSummary = modelSummary(model, $t)}
                    <button
                      type="button"
                      role="radio"
                      aria-checked={chosen}
                      tabindex={chosen || (!resolvedAudioModel && index === 0) ? 0 : -1}
                      class="tray-radio-option"
                      class:active={chosen}
                      on:keydown={radioGroupKeydown}
                      on:click={() => updateSettings({ video_audio_model: model.model_id })}
                    >
                      <span class="tray-radio-dot" aria-hidden="true"></span>
                      <span class="tray-radio-copy">
                        <span class="tray-radio-name">{model.name}</span>
                        {#if audioModelSummary}<span class="tray-radio-summary">
                            {audioModelSummary}
                          </span>{/if}
                      </span>
                    </button>
                  {/each}
                </div>
                {#if resolvedAudioModel && !resolvedAudioModel.installed && !downloadMap.has(resolvedAudioModel.model_id)}
                  <p class="fix-pop-note">
                    {resolvedAudioModel.automated_download_allowed
                      ? $t('enhance.fix.downloadSize', {
                          size: formatBytes(resolvedAudioModel.total_size_bytes),
                        })
                      : $t('recipes.step.needsFile')}
                  </p>
                {/if}
              </Popover>
            {:else}
              <span class={`fix-value${audioNeedsFile ? ' warn' : ''}`}>
                <span class="fix-value-text">{audioValue}</span>
              </span>
            {/if}
          {/if}
        {/if}
        {#if ticked && row.paints}
          {@const objects = row.id === REMOVE_STEP}
          {@const facts = objects ? removeFacts : mediaFacts}
          <button
            type="button"
            class="fix-value"
            data-paints={row.id}
            disabled={settingsLocked ||
              paintClosed ||
              !features.includes(objects ? REMOVE_FEATURE : REPAIR_FEATURE) ||
              !facts.open}
            title={paintTitle(facts, settingsLocked, objects, $t)}
            on:click={objects ? paintRemove : paintRepair}
          >
            <!-- Nothing painted yet reads Paint… on both rows: it is what pressing does, and
                 "Nothing to fix" sounded as if LocalSR had looked (GUI round 2, #11). -->
            <span class="fix-value-text">
              {facts.open && facts.marks > 0
                ? objects
                  ? areasValue(facts.marks, $t)
                  : marksValue(facts.marks, $t)
                : $t('paint.stepArea.paintEllipsis')}
            </span>
          </button>
        {/if}
        {#if ticked && row.source === 'step_stage' && row.choice && row.id === STABILISE_STEP}
          {@const listed = features.includes(STABILISE_FEATURE)}
          {@const current = smoothingOf(stabiliseEntry)}
          {@const currentStop = smoothingStop(current, $t)}
          <Popover
            label={$t('enhance.fix.optionsAria', { row: row.label })}
            triggerClass="fix-value"
            triggerTitle={currentStop.title}
            disabled={settingsLocked || !listed}
            bind:open={stabiliseOpen}
          >
            <svelte:fragment slot="trigger">
              <span class="fix-value-text">{currentStop.label}</span><svg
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
            <div class="seg-inline strength-switch" role="radiogroup" aria-label={row.choice.name}>
              {#each row.choice.options as option (option.value)}
                <button
                  type="button"
                  role="radio"
                  aria-checked={option.value === current}
                  tabindex={option.value === current ? 0 : -1}
                  class:active={option.value === current}
                  title={option.title}
                  on:keydown={radioGroupKeydown}
                  on:click={() => setSmoothing(row, option.value)}
                >
                  {option.label}
                </button>
              {/each}
            </div>
          </Popover>
        {/if}
        {#if ticked && row.source === 'step_stage' && row.choice && row.id === ANALOG_CLEANUP_STEP}
          {@const current = strengthOf(analogEntry)}
          {@const currentLabel = strengthLabel(current, $t)}
          <Popover
            label={$t('enhance.fix.optionsAria', { row: row.label })}
            triggerLabel={$t('enhance.fix.optionsTriggerAria', {
              row: row.label,
              value: currentLabel,
              area: '',
            })}
            triggerClass="fix-value"
            triggerTitle={currentLabel}
            disabled={settingsLocked}
          >
            <svelte:fragment slot="trigger">
              <span class="fix-value-text">{currentLabel}</span><svg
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
            <div class="seg-inline strength-switch" role="radiogroup" aria-label={row.choice.name}>
              {#each row.choice.options as option (option.value)}
                {@const active = Math.abs(Number(option.value) - current) <= 0.005}
                <button
                  type="button"
                  role="radio"
                  aria-checked={active}
                  tabindex={active ? 0 : -1}
                  class:active
                  title={option.title}
                  on:keydown={radioGroupKeydown}
                  on:click={() => setAnalogStrength(Number(option.value))}
                >
                  {option.label}
                </button>
              {/each}
            </div>
          </Popover>
        {/if}
        {#if ticked && row.source === 'step_stage' && row.id === LOWLIGHT_STEP && row.amount}
          {@const lowSize = lowMissing && lowModel ? ` · ${formatBytes(lowModel.size_bytes)}` : ''}
          {@const lowValue = `${lowLightPercent(lowPercent / 100)}${lowSize}`}
          <Popover
            label={$t('enhance.fix.optionsAria', { row: row.label })}
            triggerLabel={$t('enhance.fix.optionsTriggerAria', {
              row: row.label,
              value: lowValue,
              area: areaPainted(row.id) ? $t('enhance.fix.areaPaintedSuffix') : '',
            })}
            triggerClass="fix-value"
            triggerTitle={`${lowLightPercent(lowPercent / 100)}${lowModel ? ` · ${displayName(lowModel)}` : ''}${lowSize}`}
            disabled={settingsLocked || !lowListed || !lowFits || !lowModel}
            bind:open={lowOpen}
            let:close
          >
            <svelte:fragment slot="trigger">
              {#if areaPainted(row.id)}<span class="area-mark" aria-hidden="true"></span>{/if}<span
                class="fix-value-text"
              >
                {lowValue}
              </span><svg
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
            <div class="fix-pop-head">
              {lowLighter ? $t('enhance.fix.lowlight.lighterLabel') : row.label}
            </div>
            <div class="range-row">
              <div class="range-head">
                <label for="lowlight-strength">{row.amount.name}</label><b>{lowPercent}%</b>
              </div>
              <input
                id="lowlight-strength"
                type="range"
                min={row.amount.min}
                max={row.amount.max}
                step={row.amount.step}
                value={lowPercent}
                aria-valuetext={`${lowPercent} %`}
                on:pointerdown={keepPopoverThroughDrag}
                on:input={(event) => dragLowLight(Number(event.currentTarget.value))}
                on:change={(event) => setLowLight(Number(event.currentTarget.value))}
              />
            </div>
            <div class="fix-pop-model">
              <span>{$t('benchmark.task.defaultModel')}</span><strong>
                {lowModel ? displayName(lowModel) : ''}
              </strong>
            </div>
            {#if lowModel?.support_tier === 'labs'}<p class="fix-pop-note">
                {$t('common.labs')}
              </p>{/if}
            {#if lowLighter}<p class="fix-pop-note">
                {$t('enhance.fix.lowlight.lighterDetail')}
              </p>{/if}
            <p class="fix-pop-note">
              {$t('enhance.fix.lowlight.note')}
            </p>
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
                    seeFixOnPhoto(LOWLIGHT_STEP);
                  }}
                >
                  {$t('enhance.fix.seeOnPhoto')}
                </button>
              </div>
            {/if}
          </Popover>
        {/if}
        {#if ticked && row.id === TEMPORAL_STEP && row.amount}
          {@const temporalValue = `${temporalPercent}%`}
          <Popover
            label={$t('enhance.fix.optionsAria', { row: row.label })}
            triggerLabel={$t('enhance.fix.optionsTriggerAria', {
              row: row.label,
              value: temporalValue,
              area: '',
            })}
            triggerClass="fix-value"
            triggerTitle={temporalValue}
            disabled={settingsLocked || !temporalListed}
            bind:open={temporalOpen}
          >
            <svelte:fragment slot="trigger">
              <span class="fix-value-text">{temporalValue}</span><svg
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
              id="temporal-strength"
              label={row.amount.name}
              value={temporalPercent}
              min={row.amount.min}
              max={row.amount.max}
              step={row.amount.step}
              text={temporalValue}
              valueText={`${temporalPercent} %`}
              drag={(value) => (temporalDraft = value)}
              commit={setTemporal}
              end={() => (temporalDraft = null)}
            />
            <StepModelSelect
              step={TEMPORAL_STEP}
              {models}
              {settings}
              {updateSettings}
              label={$t('enhance.fix.method')}
              tip={stepModelTip('temporal_denoise', $t)}
              disabled={settingsLocked || !temporalListed}
              device={activeDevice}
            />
          </Popover>
        {/if}
        {#if ticked && row.id === 'deflicker' && deflickerCandidates.length > 0}
          <Popover
            label={$t('enhance.fix.optionsAria', { row: row.label })}
            triggerLabel={$t('enhance.fix.optionsTriggerAria', {
              row: row.label,
              value: deflickerValue,
              area: '',
            })}
            triggerClass="fix-value"
            triggerTitle={deflickerValue}
            disabled={settingsLocked}
            bind:open={deflickerOpen}
          >
            <svelte:fragment slot="trigger">
              <span class="fix-value-text">{deflickerValue}</span><svg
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
            <StepModelSelect
              step="deflicker"
              {models}
              {settings}
              {updateSettings}
              label={$t('enhance.fix.method')}
              tip={stepModelTip('deflicker', $t)}
              disabled={settingsLocked}
              device={activeDevice}
            />
          </Popover>
        {/if}
        {#if ticked && row.source === 'step_stage' && row.sizes}
          {@const reflectionSize =
            reflectionMissing && reflectionChosen
              ? ` · ${dereflectDownload(reflectionChosen)}`
              : ''}
          {@const reflectionValue = `${DEREFLECT_FAMILY.label}${reflectionSize}`}
          {@const reflectionDisplay = `${DEREFLECT_FAMILY.label}${reflectionChosen ? ` · ${dereflectSizeName(reflectionChosen, reflectionSizes, $t)}` : ''}${reflectionSize}`}
          <Popover
            label={$t('enhance.fix.optionsAria', { row: row.label })}
            triggerLabel={$t('enhance.fix.optionsTriggerAria', {
              row: row.label,
              value: reflectionDisplay,
              area: '',
            })}
            triggerClass="fix-value"
            triggerTitle={reflectionDisplay}
            disabled={settingsLocked || !reflectionListed || !reflectionFits}
            let:close
          >
            <svelte:fragment slot="trigger">
              <span class="fix-value-text">
                {reflectionChosen
                  ? `${dereflectSizeName(reflectionChosen, reflectionSizes, $t)}${reflectionSize}`
                  : reflectionValue}
              </span><svg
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
            <div class="fix-pop-model">
              <span>{$t('benchmark.task.defaultModel')}</span><strong>
                {DEREFLECT_FAMILY.label}
              </strong>
            </div>
            <div
              class="seg-inline strength-switch"
              role="radiogroup"
              aria-label={$t('enhance.fix.modelSize')}
            >
              {#each reflectionSizes as size, index (size.model_id)}
                {@const chosen = size.model_id === reflectionChosen?.model_id}
                <button
                  type="button"
                  role="radio"
                  aria-checked={chosen}
                  tabindex={chosen || (!reflectionChosen && index === 0) ? 0 : -1}
                  data-autofocus={chosen || (!reflectionChosen && index === 0) ? '' : undefined}
                  class:active={chosen}
                  disabled={!chosen &&
                    dereflectSizeFit(size, capabilities, reflectionDevice) === 'too_heavy'}
                  title={sizeTitle(size, $t)}
                  on:keydown={radioGroupKeydown}
                  on:click={() => setReflectionSize(size)}
                >
                  {dereflectSizeName(size, reflectionSizes, $t)}
                </button>
              {/each}
            </div>
            {#if reflectionChosen}<p class="fix-pop-note">
                {sizeFacts(reflectionChosen, reflectionMissing, $t)}
              </p>{/if}
            <p class="fix-pop-note">
              {$t(
                reflectionChosen && isDereflectSmall(reflectionChosen, reflectionSizes)
                  ? 'enhance.fix.dereflect.noteSmall'
                  : 'enhance.fix.dereflect.noteBase',
              )}
            </p>
            {#if patchLink === 'photo'}
              <div class="fix-pop-change">
                <button
                  class="link-button"
                  type="button"
                  on:click={() => {
                    close(true);
                    seeFixOnPhoto(DEREFLECT_STEP);
                  }}
                >
                  {$t('enhance.fix.seeOnPhoto')}
                </button>
              </div>
            {/if}
          </Popover>
        {/if}
        {#if ticked && row.source === 'fix_stage' && value}
          {@const blurHasAmount = row.id === 'blur' && takesAmount(model)}
          {@const blurAmountPct = blurHasAmount
            ? (blurAmountDraft ?? Math.round(amountOf(entry) * 100))
            : 0}
          {@const strengthPart = blurHasAmount ? `${blurAmountPct}%` : parts?.strength}
          {@const sizePart =
            model &&
            !(stage?.installed ?? model.installed) &&
            !downloadMap.has(model.model_id) &&
            model.size_bytes > 0
              ? formatBytes(model.size_bytes)
              : ''}
          {@const displayStrength = [strengthPart, sizePart].filter(Boolean).join(' · ')}
          {@const modelRoleText = model ? modelRole(model, $t) : ''}
          <!-- The strength part carries its own leading space: a flex row drops a bare space
               between its items. The spoken name starts with the row, as the other fix values'
               do, and says what the hidden ring and the pick mean (GUI round 2, #12). A model
               still to download names its size there, as Low light and Faces do (A-07). -->
          <Popover
            label={$t('enhance.fix.optionsAria', { row: row.label })}
            triggerLabel={$t('enhance.fix.optionsTriggerAria', {
              row: row.label,
              value: `${parts?.name ?? ''}${displayStrength ? ` · ${displayStrength}` : ''}${
                pick ? $t('enhance.fix.chosenByYouSr') : ''
              }`,
              area: areaPainted(row.id) ? $t('enhance.fix.areaPaintedSuffix') : '',
            })}
            triggerClass={`fix-value${parts?.warn ? ' warn' : ''}`}
            triggerTitle={valueTitle}
            disabled={settingsLocked}
            width={listed ? 308 : 230}
            let:close
          >
            <svelte:fragment slot="trigger">
              {#if areaPainted(row.id)}<span class="area-mark" aria-hidden="true"></span>{/if}<span
                class="fix-value-text fix-value-split"
              >
                <span class="fix-value-name">{parts?.name}</span>{#if displayStrength}<span
                    class="fix-value-strength"
                  >
                    {` · ${displayStrength}`}
                  </span>{/if}
              </span><svg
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
            {#if blurHasAmount}
              <AmountSlider
                id="blur-amount"
                label={$t('enhance.finish.amount')}
                value={blurAmountPct}
                min={0}
                max={100}
                step={1}
                text={`${blurAmountPct}%`}
                valueText={`${blurAmountPct} %`}
                drag={dragBlurAmount}
                commit={setBlurAmount}
                end={endBlurAmountDraft}
              />
            {:else if showStrength && row.choice}
              {@const current = strengthOf(entry)}
              <div
                class="seg-inline strength-switch"
                role="radiogroup"
                aria-label={row.choice.name}
                title={strengthListed ? undefined : $t('enhance.fix.strength.engineUnsupported')}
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
                    disabled={!strengthListed && Number(option.value) < 1 && !active}
                    title={option.title}
                    on:keydown={radioGroupKeydown}
                    on:click={() => setStrength(row, Number(option.value))}
                  >
                    {option.label}
                  </button>
                {/each}
              </div>
            {/if}
            {#if listed}
              <ModelPicker
                {options}
                menuName={$t('enhance.fix.modelFor', { row: row.label })}
                choose={(modelId) => {
                  const chosen = models.find((candidate) => candidate.model_id === modelId);
                  if (chosen) pickFixModel(chosen, row.id as Exclude<FixKind, 'faces'>);
                }}
              />
            {:else}
              <div class="fix-pop-model">
                <span>{$t('benchmark.task.defaultModel')}</span><strong>
                  {model ? displayName(model) : value}
                </strong>
              </div>
              {#if modelRoleText}<p class="fix-pop-note">{modelRoleText}</p>{/if}
              {#if meta}<p class="fix-pop-note">{meta}</p>{/if}
            {/if}
            {#if model && mayBeUnstable(model)}<p class="fix-pop-note">
                {$t('enhance.fix.unstableWarning')}
              </p>{/if}
            {#if row.id === 'colour'}<p class="fix-pop-note">
                {$t(
                  mediaKind === 'video'
                    ? 'enhance.fix.colour.noteVideo'
                    : 'enhance.fix.colour.notePhoto',
                )}
              </p>{/if}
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
            <div class="fix-pop-foot">
              {#if patchLink}
                {#if model && stage?.installed && patchLink === 'photo'}
                  <button
                    class="link-button"
                    type="button"
                    on:click={() => {
                      close(true);
                      seeFixOnPhoto(row.id as FixKind);
                    }}
                  >
                    {$t(
                      mediaKind === 'video' ? 'enhance.fix.seeOnFrame' : 'enhance.fix.seeOnPhoto',
                    )}
                  </button>
                {:else}
                  <button
                    class="link-button"
                    type="button"
                    on:click={() => {
                      close(true);
                      if (row.id === 'colour') openLibrary('browse', undefined, model?.model_id);
                      else
                        openLibrary(
                          stage?.role === 'primary' ? 'primary' : 'fix',
                          row.id as FixStageKind,
                          model?.model_id,
                        );
                    }}
                  >
                    {$t('enhance.fix.seeExample')}
                  </button>
                {/if}
              {:else}<span></span>{/if}
              <button
                class="link-button"
                type="button"
                disabled={settingsLocked}
                title={settingsLocked ? $t('shell.enhance.lockedTitle') : undefined}
                on:click={() => {
                  close(true);
                  if (row.id === 'colour') openLibrary('browse', undefined, model?.model_id);
                  else
                    openLibrary(
                      stage?.role === 'primary' ? 'primary' : 'fix',
                      row.id as FixStageKind,
                    );
                }}
              >
                {listed
                  ? $t('enhance.fix.allModelsEllipsis', {
                      count: formatNumber(availableLibraryCount, { useGrouping: false }),
                    })
                  : $t('enhance.fix.openInLibraryEllipsis')}
              </button>
            </div>
          </Popover>
        {/if}
      </div>
    </div>
  {/each}
  {#if hiddenCount > 0}
    <button
      type="button"
      class="link-button fix-more"
      aria-expanded={moreOpen}
      on:click={toggleMore}
    >
      {moreOpen
        ? $t('enhance.fix.fewerFixes')
        : $t('enhance.fix.moreFixesCount', {
            count: formatNumber(hiddenCount, { useGrouping: false }),
          })}
    </button>
  {/if}
</div>
