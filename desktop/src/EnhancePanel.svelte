<script lang="ts">
  import { onDestroy } from 'svelte';
  import AdvancedSettings from './AdvancedSettings.svelte';
  import CreativityRow from './CreativityRow.svelte';
  import FinishList from './FinishList.svelte';
  import FixList from './FixList.svelte';
  import HelpTip from './HelpTip.svelte';
  import ModelCredit from './ModelCredit.svelte';
  import OutputSheet from './OutputSheet.svelte';
  import PlanSheet from './PlanSheet.svelte';
  import Popover from './Popover.svelte';
  import PromptExamples from './PromptExamples.svelte';
  import SuggestionRows from './SuggestionRows.svelte';
  import TargetSize from './TargetSize.svelte';
  import RecipesMenu from './RecipesMenu.svelte';
  import VideoMemory from './VideoMemory.svelte';
  import { customModels } from './lib/customModels';
  import { DEREFLECT_FAMILY } from './lib/dereflect';
  import { FIX_ROW_LABELS } from './lib/steps';
  import { chooseFixModel } from './lib/fixStages';
  import { pickerOptions } from './lib/modelPicker';
  import ModelPicker from './ModelPicker.svelte';
  import {
    EDIT_FIT_LABELS,
    EDIT_LIGHTNING_FEATURE,
    editExpert,
    editExpertChanges,
    editFamilyLabel,
    editVariantName,
  } from './lib/editing';
  import {
    mediaFacts,
    outputSummary,
    outputTitle,
    savedPhotoFormat,
    type EnhancePanelActions,
    type EnhancePanelView,
  } from './lib/enhancePanel';
  import { formatEta } from './lib/eta-display';
  import {
    bitDepthState,
    colourOutputValue,
    highDepthLock,
    isRawName,
    sdrToHdrOffered,
  } from './lib/outputFormats';
  import { formatBytes, formatDuration } from './lib/format';
  import {
    choosePresetModel,
    displayName,
    stagePrimaryTarget,
    stageTargets,
    fitFor,
    FIT_LABELS,
    libraryModelsForTask,
    photoModel,
    photoModelRunsAt1x,
    resultFps,
    slowMotionApplies,
    type PlanStage,
  } from './lib/plan';
  import { CREATIVITY_PARAM, creativityOf, photoModelNeeds } from './lib/photoBundles';
  import { planMarks } from './lib/jobSteps';
  import { planLine } from './lib/planLine';
  import {
    BACKGROUND_STEP,
    backgroundModel,
    backgroundRemoved,
    backgroundRowShown,
    SCAN_STEP,
    scanChoice,
    scanOptions,
    scanRate,
    scanRowShown,
    scanStage,
    sequenceRateOptions,
    withStepStage,
    type ScanChoice,
  } from './lib/stepRows';
  import { examplesFor } from './lib/promptExamples';
  import { firstTarget, resultFormatWarning, targetOnlyResizes } from './lib/targetSize';
  import type { InterpolationOrder, InterpolationTarget, TaskKind } from './lib/types';
  import { videoModelShortName } from './lib/videoEngines';
  import { WORKFLOWS as workflows, workflowMatches, workflowPlan } from './lib/workflows';

  export let view: EnhancePanelView;
  export let actions: EnhancePanelActions;
  export let editPrompt: string;
  let promptField: HTMLTextAreaElement | undefined;
  let examplesOpen = false;
  $: promptExamples = examplesFor(editModel?.family);
  export let recipeName: string;
  export let recipeEditorOpen: boolean;
  export let termsAccepted: Record<string, boolean>;
  export let inspectorScroll: HTMLDivElement | undefined = undefined;
  export let failureNote: HTMLElement | undefined = undefined;

  const lockedTitle = 'Finish or cancel the run to change settings.';
  let recipesOpen = false;
  let planOpen = false;
  const customTip =
    " Custom asks for an exact size: a long edge, a width or a height in pixels, or a print size at a PPI. The model works at its own scale and the result is resized to the exact pixels. A size less than 5 % above the photo's only resizes it, and no model runs. The photo is never cropped: a print size is a sheet the photo is fitted into. The PPI is written into the file.";
  let outputOpen = false;
  let moreFixesOpen = false;
  let moreFinishOpen = false;

  const {
    setTask,
    updateSettings,
    openRecipeEditor,
    openRecipesLibrary,
    applyPreset,
    applyRecipe,
    addRecipe,
    updateRecipe,
    applyWorkflow,
    setContent,
    radioGroupKeydown,
    toggleFix,
    seeFixOnPhoto,
    previewStepParams,
    showCropGuide,
    paintRepair,
    paintRemove,
    paintText,
    paintArea,
    clearArea,
    setSequenceRate,
    setSize,
    resetPicks,
    pickFixModel,
    pickUpscaler,
    openLibrary,
    moveFix,
    chooseCustomModel,
    changeCheckpointConsent,
    openAnyLicense,
    openAnySource,
    openCustomEdit,
    runDownload,
    retryPlan,
    chooseEditRuntime,
    retryOnCpu,
    chooseModelFolder,
    resetModelFolder,
    chooseInAdvanced,
    useDefaultsForSession,
    chooseOutput,
    openSettings,
    refreshCapabilities,
    checkPhoto,
    cancelCheckDownload,
    useSuggestion,
    undoSuggestion,
    previewSuggestion,
    loadSpeeds,
  } = actions;

  $: ({
    page,
    snapshot,
    settings,
    defaultSettings,
    selectedMedia,
    settingsLocked,
    movingModels,
    lockReason,
    activeQuality,
    restoring,
    usingTemporalVideo,
    selectedModel,
    selectedVideoModel,
    editModel,
    editFit,
    editSpeed,
    editAddon,
    editRuntime,
    editingDevice,
    editSupported,
    editBlockReason,
    preservingHdr,
    hdrPreservationAvailable,
    hdrModelCompatible,
    audioDisabled,
    audioModels,
    selectedAudioModel,
    quickDownload,
    bestDownload,
    activeRecipeIds,
    updatableRecipe,
    sizeResult,
    sizePhotos,
    sizeMaxScale,
    imageFixes,
    noRestoreModel,
    planState,
    plan,
    changedPicks,
    activeDevice,
    downloadMap,
    downloadFailures,
    canOpenTrials,
    canTryOthers,
    customModelNeedsOptIn,
    licenseReviewModel,
    preparing,
    hasNothingToRun,
    nothingToRunReason,
    temporalUnavailableReason,
    chosenPhotoModel,
    photoModelReason,
    fixPlanSupported,
    downloads,
    flashVideo,
    videoMemoryEngine,
    selectedMemory,
    outputDimensions,
    lastFailure,
    acceleratorFailure,
    interpolationSupported,
    patchLink,
    suggestionPreviewing,
    suggestionUseRefused,
    startSeconds,
    costCount,
    repairFacts,
    removeFacts,
    textFacts,
    areaFacts,
  } = view);

  $: if (!recipesOpen) {
    recipeEditorOpen = false;
  }
  $: if (!settings.task || settings.task === 'edit' || planState.status === 'error') {
    planOpen = false;
  }
  $: if (!settings.task || settings.task === 'edit') {
    outputOpen = false;
  }
  $: slowMotion = slowMotionApplies(settings, usingTemporalVideo);
  // DNG is for camera RAW photos: the open photo's name says what the line reads.
  $: photoName = selectedMedia?.kind === 'image' ? selectedMedia.name : undefined;
  $: rawQueued = snapshot.media.some((media) => media.kind === 'image' && isRawName(media.name));
  // 10-bit SDR: De-flicker, Colour and added frames are off, and the Output line says so.
  $: sourceHdr = Boolean(selectedMedia?.hdr_format);
  $: bitContext = { features: engineFeatures, usingTemporalVideo, preservingHdr, sourceHdr };
  // SDR to HDR chosen for an SDR video: the Output line names the HDR format.
  $: hdrOutput = sdrToHdrOffered(settings, {
    features: engineFeatures,
    usingTemporalVideo,
    sourceHdr,
    hasVideo: selectedMedia?.kind === 'video',
  })
    ? colourOutputValue(settings)
    : 'sdr';
  $: highDepth = highDepthLock(settings, bitContext);
  $: tenBit = (() => {
    const state = bitDepthState(settings, bitContext);
    return state.shown && state.value === 10;
  })();
  $: outputLineText = outputSummary(settings, {
    preservingHdr,
    audioDisabled,
    slowMotion,
    photoName,
    highDepth: tenBit,
    sdrToHdr: hdrOutput === 'sdr' ? null : hdrOutput,
  });
  $: outputLineTitle = outputTitle(settings, {
    preservingHdr,
    audioDisabled,
    slowMotion,
    photoName,
    highDepth: tenBit,
    sdrToHdr: hdrOutput === 'sdr' ? null : hdrOutput,
  });
  $: engineFeatures = snapshot.engine?.features ?? [];
  $: cutoutModel = backgroundModel(snapshot.catalog.models);
  $: cutoutRemoved = backgroundRemoved(settings);
  $: cutoutShown = backgroundRowShown({
    task: settings.task,
    features: engineFeatures,
    model: cutoutModel,
    removed: cutoutRemoved,
  });
  $: cutoutSupported = engineFeatures.includes('image_background_removal');
  $: cutoutDownload =
    cutoutModel && !cutoutModel.installed ? formatBytes(cutoutModel.size_bytes) : '';
  function setBackground(remove: boolean) {
    updateSettings({
      step_stages: withStepStage(
        settings.step_stages,
        BACKGROUND_STEP,
        remove && cutoutModel ? { step: BACKGROUND_STEP, model_id: cutoutModel.model_id } : null,
      ),
    });
  }
  // Text redraws lettering only when the photo is enlarged: a target that only resizes is not.
  $: enlarges =
    !restoring &&
    (settings.target_size
      ? !targetOnlyResizes(
          settings.target_size,
          selectedMedia && selectedMedia.width > 0 && selectedMedia.height > 0
            ? [[selectedMedia.width, selectedMedia.height]]
            : [],
        )
      : settings.output_scale > 1);
  // A factor or a print size that makes the open photo larger than the output format stores.
  $: formatWarning = resultFormatWarning(
    settings,
    savedPhotoFormat(settings),
    selectedMedia?.kind === 'image' && selectedMedia.width > 0 && selectedMedia.height > 0
      ? [selectedMedia.width, selectedMedia.height]
      : undefined,
  );
  // Custom: an exact size for a photo, in Upscale only (not Same size, a video or Edit).
  let customOpen = false;
  $: customOffered = settings.task === 'upscale' && !restoring;
  $: customOn = customOffered && Boolean(settings.target_size);
  $: if (!customOffered || settingsLocked) customOpen = false;
  // The first press writes the long edge the Result head shows now, within the output format.
  $: if (customOpen && !settings.target_size) {
    updateSettings({
      target_size: firstTarget(
        selectedMedia && selectedMedia.width > 0 && selectedMedia.height > 0
          ? Math.max(selectedMedia.width, selectedMedia.height) * settings.output_scale
          : 0,
        settings.output_format,
      ),
    });
  }
  $: fieldOrder = selectedMedia?.field_order;
  $: scanSelected = scanChoice(settings);
  $: scanShown = scanRowShown({
    task: settings.task,
    usingTemporalVideo,
    features: engineFeatures,
    fieldOrder,
    choice: scanSelected,
  });
  $: scanChoices = scanOptions(fieldOrder, selectedMedia?.fps ?? 0, scanSelected, engineFeatures);
  $: scanFilmListed = scanChoices.some(
    (option) => option.value === 'film:auto' || option.value === 'detect:auto',
  );
  $: scanSupported = engineFeatures.includes('video_deinterlace');
  $: scanTitle = !scanSupported
    ? 'This engine cannot deinterlace. Update LocalSR.'
    : scanSelected.endsWith(':auto') &&
        scanSelected !== 'frame:auto' &&
        fieldOrder === 'progressive'
      ? 'This file says it is not interlaced, so it is left as it is. To deinterlace it anyway, set the field order by hand.'
      : undefined;
  function setScan(choice: ScanChoice) {
    updateSettings({
      step_stages: withStepStage(settings.step_stages, SCAN_STEP, scanStage(choice)),
    });
  }
  $: expertChanges = editExpertChanges(
    editExpert(settings, editModel, editingDevice, snapshot.engine?.features ?? []),
  );
  $: facts = mediaFacts(selectedMedia);

  $: taskTip =
    selectedMedia?.kind === 'video' || settings.task === 'video'
      ? 'Upscale & restore enlarges videos, fixes them, or both. Edit is for photos.'
      : 'Upscale & restore enlarges photos and artwork, fixes them, or both. Edit changes a photo from a description in words.';

  let planDimmed = false;
  let planDimTimer: ReturnType<typeof setTimeout> | undefined;
  $: {
    clearTimeout(planDimTimer);
    planDimTimer = undefined;
    if (planState.status === 'loading' && !planState.first) {
      planDimTimer = setTimeout(() => {
        planDimmed = true;
      }, 400);
    } else {
      planDimmed = false;
    }
  }
  onDestroy(() => clearTimeout(planDimTimer));

  function stageName(stage: PlanStage): string {
    if (stage.model) return displayName(stage.model);
    if (stage.videoModel) return videoModelShortName(stage.videoModel);
    if (stage.photoModel) return videoModelShortName(stage.photoModel);
    if (stage.interpolationModel) return stage.interpolationModel.name.split(' — ')[0];
    if (stage.audioModel) return stage.audioModel.name.split(' — ')[0];
    if (stage.kind === 'dereflect') return DEREFLECT_FAMILY.label;
    if (stage.editModel) return editFamilyLabel(stage.editModel.family);
    if (stage.missing) return 'No model for this fix';
    if (stage.custom !== undefined) {
      return (
        customModels(settings).find((model) => model.path === settings.custom_model_path)?.name ??
        'Checkpoint'
      );
    }
    return '';
  }

  function needsYouStep(stage: PlanStage): string {
    const isVideo = selectedMedia?.kind === 'video' || settings.task === 'video';
    if (stage.role === 'fix' || (stage.role === 'primary' && stage.fix)) {
      if (stage.fix === 'blur') return 'Blur';
      if (stage.fix === 'jpeg') return isVideo ? 'Compression' : 'JPEG';
      if (stage.fix === 'noise') return 'Noise';
      if (stage.fix === 'colour') return 'Colour';
      return stage.label;
    }
    if (stage.kind === 'upscale' || stage.kind === 'video') return 'Upscale';
    if (stage.kind === 'restore') return 'Fix';
    if (stage.kind === 'edit') return 'Edit';
    if (stage.kind === 'interpolate') return 'Frames';
    if (stage.kind === 'audio_denoise') return 'Clean audio';
    return stage.label;
  }

  function stageNeedsUser(stage: PlanStage): boolean {
    if (stage.custom !== undefined) return true;
    const targets = stageTargets(stage);
    const target = stagePrimaryTarget(stage);
    if (targets.some((entry) => downloadMap.has(entry.model_id))) return false;
    if (stage.model && licenseReviewModel?.model_id === stage.model.model_id && !stage.installed) {
      return true;
    }
    if (stage.editModel?.model_id === '__custom__' && !stage.installed) return true;
    if (
      target &&
      !stage.installed &&
      (Boolean((stage.model ?? stage.editModel)?.terms_acceptance_required) || !stage.canDownload)
    ) {
      return true;
    }
    return Boolean(
      settings.task === 'edit' &&
      stage.kind === 'edit' &&
      stage.installed &&
      editModel?.terms_acceptance_required,
    );
  }

  $: needsYouStages =
    (void downloadMap,
    void licenseReviewModel,
    void editModel,
    void settings,
    plan.filter((stage) => stageNeedsUser(stage)));
  $: costBytes = (() => {
    const counted = new Set<string>();
    return downloads.stages.reduce((total, stage) => {
      const targets = stageTargets(stage);
      if (!targets.length) return total + stage.sizeBytes;
      let sum = 0;
      for (const target of targets) {
        if (counted.has(target.model_id)) continue;
        counted.add(target.model_id);
        if (downloadMap.has(target.model_id)) continue;
        sum += downloads.left[target.model_id] ?? 0;
      }
      return total + sum;
    }, 0);
  })();

  const qualityTipPhoto =
    "Quick and Best are starting points. They choose the upscaler, and the model of each ticked fix that has more than one; a fix with a single model uses it either way. Quick takes faster models, Best slower and more careful ones. You can change one step's model in its row: that holds for this job until you press Quick or Best again, and the row is marked. For a video, Quick and Best go back to a frame-by-frame model.";
  $: quickMissing = editSpeed === 'lightning' && editAddon && !editAddon.installed;
  $: addonDownload = quickMissing && editAddon ? formatBytes(editAddon.total_size_bytes) : '';
  $: bestSteps = settings.edit_steps || editModel?.default_steps || 40;
  $: qualityTip = [
    `Quick runs the edit in ${editAddon?.default_steps ?? 4} steps with Lightning, a small add-on for this model. Best runs the model's own ${editModel?.default_steps ?? 40} steps, or the number you set under Advanced, and takes several times as long.`,
    editingDevice?.id === 'mps'
      ? 'Measured on a 16 GB M1 Pro Mac at 512 px: 2.3 minutes with Quick, 20.6 with Best.'
      : editingDevice && !editingDevice.is_integrated
        ? 'Measured on a 16 GB graphics card: 24 seconds with Quick, 161 with Best.'
        : '',
    'Colour and look changes come out the same either way. Removing an object or replacing a background follows the instruction more reliably with Best. With Quick, another seed changes the result less.',
  ]
    .filter(Boolean)
    .join(' ');
  // Why Quick and Best cannot be chosen: your own model, an engine without Quick, a family
  // that has one setting.
  $: editQualityReason = !editModel
    ? 'Choose an edit model to see what Quick and Best do.'
    : editModel.model_id === '__custom__'
      ? 'Your own edit model runs the steps you set under Advanced, so there is nothing to choose here.'
      : (snapshot.edit.addons ?? []).some(
            (addon) =>
              addon.kind === 'speed_addon' &&
              addon.speed === 'lightning' &&
              addon.family === editModel.family,
          ) && !(snapshot.engine?.features ?? []).includes(EDIT_LIGHTNING_FEATURE)
        ? 'This engine cannot run Quick edits. Update LocalSR.'
        : `${editFamilyLabel(editModel.family)} always runs in ${editModel.default_steps} steps, so there is nothing to choose here.`;
  $: editQualityTipText = editSpeed
    ? `${qualityTip}${addonDownload ? ` The first Quick edit downloads ${addonDownload}.` : ''}`
    : editQualityReason;
  $: costTime = startSeconds === null ? null : formatEta(startSeconds);
  // An Edit is saved with its instruction and model; Enhance needs only a task.
  $: editInstructionReady = editPrompt.trim().length > 0 && editPrompt.length <= 4000;
  $: canSave =
    Boolean(settings.task) &&
    (settings.task !== 'edit' || (editInstructionReady && Boolean(editModel)));
  $: saveHint =
    settings.task === 'edit' && !editInstructionReady ? 'Write what to change first.' : '';
  $: planSteps = planLine(plan, settings, selectedMedia);
  $: activeJobMediaId = snapshot.runtime.active_job_id
    ? (snapshot.jobs.find((job) => job.id === snapshot.runtime.active_job_id)?.media_id ?? '')
    : '';
  $: jobForSelected =
    Boolean(snapshot.runtime.active_job_id) &&
    (!activeJobMediaId || selectedMedia?.id === activeJobMediaId);
  $: activePlanMarks =
    settingsLocked && jobForSelected && !(planState.status === 'loading' && planState.first)
      ? planMarks(snapshot.runtime.job_steps ?? [], planSteps)
      : [];
  $: planLineText =
    planState.status === 'loading' && planState.first
      ? 'Working out the plan…'
      : planSteps.length > 0
        ? planSteps.join(' → ')
        : 'Nothing to run';
  $: planLineTitle =
    planState.status === 'loading' && planState.first
      ? undefined
      : activePlanMarks.length > 0
        ? activePlanMarks
            .map((mark) => (mark.state === 'done' ? `✓ ${mark.name}` : mark.name))
            .join(' → ')
        : planLineText;
  $: planLineLabel =
    planState.status === 'loading' && planState.first
      ? 'Working out the plan…'
      : activePlanMarks.length > 0
        ? `Plan: ${activePlanMarks
            .map((mark) =>
              mark.state === 'done'
                ? `${mark.name} done`
                : mark.state === 'running'
                  ? `${mark.name} running`
                  : mark.state === 'skipped'
                    ? `${mark.name} skipped`
                    : mark.name,
            )
            .join(', ')}`
        : planSteps.length > 0
          ? `Plan: ${planSteps.join(', ')}`
          : 'Plan: Nothing to run';

  $: primaryStage = plan.find((stage) => stage.role === 'primary');
  // Models chosen by hand for this job (a pick), or the setup the segments do not describe.
  $: qualityName = activeQuality === 'quick' ? 'Quick' : activeQuality === 'best' ? 'Best' : '';
  $: upscalerPick = changedPicks.find((entry) => entry.key === 'upscaler');
  // The list under the Upscaler row: Photo and Illustration upscalers. A video model and Same
  // size's own file keep the library behind their button.
  $: upscalerListed =
    !restoring && !usingTemporalVideo && Boolean(settings.task) && settings.task !== 'edit';
  $: upscalerModels = upscalerListed
    ? libraryModelsForTask([...snapshot.catalog.models], settings.task, settings.content)
    : [];
  $: presetUpscalers = (['quick', 'best'] as const).map((quality) =>
    upscalerListed && settings.task
      ? choosePresetModel(
          snapshot,
          settings.task,
          quality,
          settings.content,
          settings.preset_pins,
          'upscale',
        )?.model_id
      : undefined,
  );
  $: upscalerOptions = upscalerListed
    ? pickerOptions({
        models: upscalerModels,
        quickId: presetUpscalers[0],
        bestId: presetUpscalers[1],
        chosenId:
          primaryStage?.model?.model_id ??
          (settings.selected_model_id === '__custom__'
            ? '__custom__'
            : (chosenPhotoModel?.model_id ?? '')),
        own:
          settings.selected_model_id === '__custom__'
            ? { id: '__custom__', name: primaryName, line: 'Your own file' }
            : chosenPhotoModel
              ? { id: chosenPhotoModel.model_id, name: primaryName, line: 'Labs' }
              : undefined,
        device: activeDevice,
        scale: settings.output_scale,
      })
    : [];
  $: upscalerTitle = upscalerPick
    ? `Chosen by you.${upscalerPick.preset ? ` ${qualityName} uses ${displayName(upscalerPick.preset)}.` : ''}`
    : activeQuality === 'custom'
      ? chosenTitle
      : undefined;
  $: changedTitle = changedPicks
    .map(
      (entry) =>
        `${entry.key === 'upscaler' ? 'Upscaler' : FIX_ROW_LABELS[entry.key]}: ${displayName(entry.model)}${
          entry.preset ? ` in place of ${displayName(entry.preset)}` : ''
        }`,
    )
    .join('\n');
  $: chosenTitle = usingTemporalVideo
    ? 'Chosen by you. Fix, Same size, De-flicker and Frame rate need a frame-by-frame model: pick Quick or Best to go back.'
    : 'Chosen by you. Pick Quick or Best to go back.';
  $: primaryName = primaryStage
    ? stageName(primaryStage)
    : usingTemporalVideo && selectedVideoModel
      ? videoModelShortName(selectedVideoModel)
      : selectedModel
        ? displayName(selectedModel)
        : '';
  $: primaryMeta = primaryStage?.model
    ? [
        primaryStage.model.support_tier === 'labs' ? 'Labs' : '',
        primaryStage.model.commercial_use_allowed === false ? 'Non-commercial' : '',
        ['heavy', 'too_heavy'].includes(fitFor(primaryStage.model, activeDevice))
          ? FIT_LABELS[fitFor(primaryStage.model, activeDevice)]
          : '',
      ]
        .filter(Boolean)
        .join(' · ')
    : primaryStage?.videoModel || primaryStage?.photoModel
      ? 'Labs'
      : '';
  // Kandinsky ImageSR: its one control, and what the popover says of where it runs.
  $: creativityShown =
    Boolean(primaryStage?.photoModel) &&
    Boolean(primaryStage?.photoModel?.parameters?.includes(CREATIVITY_PARAM));
  $: creativityFacts = primaryStage?.photoModel
    ? [
        'Labs',
        primaryStage.photoModel.installed
          ? ''
          : `${formatBytes(primaryStage.photoModel.total_size_bytes)} download`,
        photoModelNeeds(primaryStage.photoModel, settings.device_id),
      ]
        .filter(Boolean)
        .join(' · ')
    : '';
  $: fps = selectedMedia?.fps ?? 0;
  $: baseFps = scanRate(scanSelected, fieldOrder, fps);
  $: outputFps =
    settings.task === 'video' && !usingTemporalVideo
      ? !slowMotion && settings.video_interpolation && settings.video_interpolation !== 'off'
        ? resultFps(settings.video_interpolation, baseFps)
        : baseFps
      : null;
  // Slow motion keeps the rate after Scan and stretches the length, so the head names the length.
  $: slowSupported = engineFeatures.includes('video_slow_motion');
  $: slowLength =
    slowMotion && (selectedMedia?.duration_seconds ?? 0) > 0
      ? formatDuration(
          (selectedMedia?.duration_seconds ?? 0) * (settings.video_interpolation === 'x4' ? 4 : 2),
        )
      : '';
  function slowLabel(factor: 2 | 4): string {
    const seconds = selectedMedia?.duration_seconds ?? 0;
    return `${factor}× slower${seconds > 0 ? ` · ${formatDuration(seconds * factor)}` : ''}`;
  }
  function frameLabel(target: Exclude<InterpolationTarget, 'off'>, baseRate: number): string {
    if (target === 'fps60') return '60 fps';
    if (target === 'fps120') return '120 fps';
    const rate = resultFps(target, baseRate);
    return `${target === 'x2' ? '2×' : '4×'}${rate === null ? '' : ` · ${Number(rate.toFixed(3))} fps`}`;
  }
  function qualityBlurb(quality: 'quick' | 'best'): string {
    return quality === 'quick' ? 'Faster models' : 'Slower, more careful models';
  }
  function scrollCues(node: HTMLElement): { destroy(): void } {
    if (typeof CSS !== 'undefined' && CSS.supports?.('container-type', 'scroll-state')) {
      return { destroy() {} };
    }
    const update = (): void => {
      node.classList.toggle('more-start', node.scrollTop > 1);
      node.classList.toggle('more-end', node.scrollTop + node.clientHeight < node.scrollHeight - 1);
    };
    node.addEventListener('scroll', update, { passive: true });
    const ro = typeof ResizeObserver === 'undefined' ? undefined : new ResizeObserver(update);
    ro?.observe(node);
    if (node.firstElementChild) ro?.observe(node.firstElementChild);
    update();
    return {
      destroy() {
        node.removeEventListener('scroll', update);
        ro?.disconnect();
      },
    };
  }
</script>

<aside class="enhance-pane pane" class:compact-hidden={page !== 'enhance'}>
  <div class="pane-heading" data-tauri-drag-region>
    <h1 data-tauri-drag-region>Enhance</h1>
    {#if movingModels}
      <span data-tauri-drag-region>Moving models</span>
    {:else if settingsLocked}
      <span data-tauri-drag-region title={lockedTitle}>Locked while running</span>
    {:else}
      <Popover
        bind:open={recipesOpen}
        label="Recipes"
        width={260}
        triggerClass="link-button recipes-trigger"
        let:close
      >
        <svelte:fragment slot="trigger">
          Recipes<svg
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
        <RecipesMenu
          recipes={snapshot.recipes}
          catalog={snapshot.catalog}
          pins={settings.recipe_pins ?? []}
          recent={settings.recipe_recent ?? []}
          {activeRecipeIds}
          selectedMediaKind={selectedMedia?.kind}
          {canSave}
          {saveHint}
          bind:recipeName
          bind:recipeEditorOpen
          {openRecipeEditor}
          {openRecipesLibrary}
          {applyRecipe}
          {workflows}
          {applyWorkflow}
          workflowLine={(workflow) =>
            workflowPlan(workflow, snapshot, settings)
              .map((entry) => entry.step)
              .join(' → ')}
          workflowActive={(workflow) => workflowMatches(workflow, snapshot, settings)}
          {addRecipe}
          {updatableRecipe}
          {updateRecipe}
          onClose={() => close(false)}
        />
      </Popover>
    {/if}
  </div>
  <!-- Locked: the header says so once, and the dimmed controls show the rest. Screen readers
       hear the explanation when the lock starts, and it describes the settings region. -->
  {#if settingsLocked}<span id="settings-lock-reason" class="visually-hidden" role="status"
      >{lockReason}</span
    >{/if}
  <div
    bind:this={inspectorScroll}
    use:scrollCues
    class="inspector-scroll"
    role="region"
    aria-label="Enhancement settings"
    aria-describedby={settingsLocked ? 'settings-lock-reason' : undefined}
  >
    <fieldset
      class="processing-settings"
      disabled={settingsLocked}
      aria-label="Processing settings"
    >
      <section class="control-section">
        <div class="panel-row">
          <div class="panel-key">
            <span class="panel-label">Task</span><HelpTip label="Task" text={taskTip} />
          </div>
          <div class="seg-inline task-switch" role="group" aria-label="Task">
            <button
              aria-pressed={Boolean(settings.task) && settings.task !== 'edit'}
              class:active={Boolean(settings.task) && settings.task !== 'edit'}
              on:click={() => {
                // A video has this one task; pressing it again must not reset the setup.
                if (settings.task !== 'video')
                  setTask(
                    settings.output_scale === 1 &&
                      !photoModelRunsAt1x(photoModel(snapshot, settings.selected_model_id))
                      ? 'denoise'
                      : 'upscale',
                  );
              }}>Upscale & restore</button
            >
            <button
              aria-pressed={settings.task === 'edit'}
              disabled={selectedMedia?.kind === 'video'}
              class:active={settings.task === 'edit'}
              on:click={() => setTask('edit')}>Edit</button
            >
          </div>
        </div>
        <div class="panel-row">
          <div class="panel-key">
            <span class="panel-label">Quality</span><HelpTip
              label="Quality"
              text={settings.task === 'edit' ? editQualityTipText : qualityTipPhoto}
            />
          </div>
          {#if settings.task === 'edit'}
            <div class="seg-inline" role="radiogroup" aria-label="Quality">
              <button
                role="radio"
                aria-checked={editSpeed === 'lightning'}
                class:active={editSpeed === 'lightning'}
                disabled={!editSpeed}
                title={editSpeed
                  ? `${editAddon?.default_steps ?? 4} steps${addonDownload ? ` · ${addonDownload} download` : ''}`
                  : undefined}
                on:keydown={radioGroupKeydown}
                on:click={() => updateSettings({ edit_speed: 'lightning' })}>Quick</button
              >
              <button
                role="radio"
                aria-checked={editSpeed === 'full'}
                class:active={editSpeed === 'full'}
                disabled={!editSpeed}
                title={editSpeed ? `${bestSteps} steps` : undefined}
                on:keydown={radioGroupKeydown}
                on:click={() => updateSettings({ edit_speed: 'full' })}>Best</button
              >
            </div>
          {:else}
            <div class="seg-inline" role="group" aria-label="Quality">
              {#each ['quick', 'best'] as quality}<button
                  class:active={activeQuality === quality}
                  aria-pressed={activeQuality === quality}
                  disabled={!settings.task}
                  title={`${qualityBlurb(quality as 'quick' | 'best')}${(quality === 'quick' ? quickDownload : bestDownload) ? ` · ${quality === 'quick' ? quickDownload : bestDownload}` : ''}`}
                  on:click={() => applyPreset(quality as 'quick' | 'best')}
                  >{quality === 'quick' ? 'Quick' : 'Best'}</button
                >{/each}
            </div>
          {/if}
        </div>
        {#if settings.task && settings.task !== 'edit'}
          {#if activeQuality === 'custom' && primaryName}
            <div class="panel-row">
              <span></span>
              <div class="changed-line"><span title={chosenTitle}>Chosen by you</span></div>
            </div>
          {:else if changedPicks.length > 0}
            <div class="panel-row">
              <span></span>
              <div class="changed-line">
                <span title={changedTitle}>{changedPicks.length} changed by you</span><button
                  type="button"
                  class="link-button"
                  aria-label="Reset the models you changed"
                  title={`Back to ${qualityName}'s models`}
                  on:click={resetPicks}>Reset</button
                >
              </div>
            </div>
          {/if}
        {/if}
      </section>

      {#if settings.task}
        {#if settings.task === 'edit'}
          <section class="control-section" aria-label="Edit prompt">
            <div class="panel-head eyebrow-row">
              <span class="panel-head-title">What to change</span>
              {#if promptExamples.length > 0}
                <Popover
                  bind:open={examplesOpen}
                  label="Prompt examples"
                  width={260}
                  triggerClass="link-button recipes-trigger"
                  let:close
                >
                  <svelte:fragment slot="trigger">
                    Examples<svg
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
                  <PromptExamples
                    examples={promptExamples}
                    textarea={promptField}
                    value={editPrompt}
                    onClose={() => close(false)}
                  />
                </Popover>
              {/if}
            </div>
            <textarea
              bind:this={promptField}
              class="edit-prompt"
              aria-label="What to change"
              rows="4"
              maxlength="4000"
              placeholder="Replace the background with a sunset beach. Keep the person and their clothing unchanged."
              bind:value={editPrompt}></textarea>
          </section>
        {/if}

        {#if settings.task !== 'edit'}
          <section
            class="control-section"
            aria-label={settings.task === 'video' ? 'Your video' : 'Your photo'}
          >
            <div class="panel-head">
              <span class="panel-head-title"
                >{settings.task === 'video' ? 'Your video' : 'Your photo'}</span
              >
              {#if facts}<span class="panel-head-value">{facts}</span>{/if}
            </div>
            {#if settings.task === 'video' && selectedMedia?.image_sequence}<div
                class="panel-row source-rate-row"
              >
                <div class="panel-key">
                  <label class="panel-label" for="source-rate">Source rate</label><HelpTip
                    label="Source rate"
                    text="How fast the numbered pictures follow each other. LocalSR takes the rate from the sequence’s own sequence.json, or 24 fps without one. Choose another when you know the rate the pictures were made at."
                  />
                </div>
                <select
                  id="source-rate"
                  value={selectedMedia.sequence_fps == null
                    ? ''
                    : String(selectedMedia.sequence_fps)}
                  on:change={(event) =>
                    setSequenceRate(
                      selectedMedia.id,
                      event.currentTarget.value === '' ? null : Number(event.currentTarget.value),
                    )}
                  >{#each sequenceRateOptions(selectedMedia.fps, selectedMedia.sequence_fps) as option (option.value)}<option
                      value={option.value === null ? '' : String(option.value)}
                      >{option.label}</option
                    >{/each}</select
                >
              </div>{/if}
            {#if !usingTemporalVideo}<div
                class="panel-row"
                title={restoring
                  ? 'Content chooses the upscaler. Nothing is enlarged at Same size.'
                  : undefined}
              >
                <div class="panel-key">
                  <span class="panel-label" id="content-label">Content</span><HelpTip
                    label="Content"
                    text={settings.task === 'video'
                      ? 'Video picks models trained on camera footage: skin, foliage, fabric, buildings. Animation picks models for drawings, anime and cartoons, which keep lines clean and colours flat. Choose what the video is, not the look you want.'
                      : 'Photo picks models trained on camera pictures: skin, foliage, fabric, buildings. Illustration picks models for drawings, anime and comics, which keep lines clean and colours flat. Choose what the picture is, not the look you want.'}
                  />
                </div>
                <div
                  class="seg-inline"
                  role="radiogroup"
                  aria-labelledby="content-label"
                  title={restoring
                    ? 'Content chooses the upscaler. Nothing is enlarged at Same size.'
                    : undefined}
                >
                  <button
                    role="radio"
                    aria-checked={settings.content !== 'illustration'}
                    class:active={settings.content !== 'illustration'}
                    disabled={restoring}
                    title={restoring
                      ? 'Content chooses the upscaler. Nothing is enlarged at Same size.'
                      : settings.task === 'video'
                        ? 'Uses a model made for camera footage'
                        : 'Uses a model made for photographs'}
                    on:keydown={radioGroupKeydown}
                    on:click={() => setContent('photo')}
                    >{settings.task === 'video' ? 'Video' : 'Photo'}</button
                  >
                  <button
                    role="radio"
                    aria-checked={settings.content === 'illustration'}
                    class:active={settings.content === 'illustration'}
                    disabled={restoring}
                    title={restoring
                      ? 'Content chooses the upscaler. Nothing is enlarged at Same size.'
                      : 'Uses a model made for drawings and anime'}
                    on:keydown={radioGroupKeydown}
                    on:click={() => setContent('illustration')}
                    >{settings.task === 'video' ? 'Animation' : 'Illustration'}</button
                  >
                </div>
              </div>{/if}
            {#if scanShown}<div class="panel-row">
                <div class="panel-key">
                  <label class="panel-label" for="scan">Scan</label><HelpTip
                    label="Scan"
                    text={`Old camcorder, TV and DVD recordings are interlaced: each frame holds two half-pictures taken a moment apart, which shows as fine stripes on anything that moves. Automatic removes the stripes when the file says it is interlaced, and keeps the frame rate. Double rate makes a frame from every half-picture, so motion is as smooth as it was on a TV: 25 fps becomes 50. That is twice the frames to process, so it takes about twice as long. A file that says it is not interlaced is left as it is. Set the field order by hand when stripes remain, or when motion jumps back and forth at the doubled rate: then pick the other order. A hand-set order is applied to every file you start, interlaced or not.${scanFilmListed ? ' Film is for cinema material that was put on video: it carries each film frame in three and two halves, which shows as stripes on two frames out of five. Film puts the frames back together, and the video runs at 23.976 fps again. Find out when it starts looks at the first frames and chooses.' : ''}`}
                  />
                </div>
                <select
                  id="scan"
                  title={scanTitle}
                  value={scanSelected}
                  on:change={(event) => setScan(event.currentTarget.value as ScanChoice)}
                  >{#each scanChoices.filter((option) => option.group === '') as option}<option
                      value={option.value}
                      disabled={!scanSupported && option.value !== 'auto'}>{option.label}</option
                    >{/each}<optgroup label="Field order by hand"
                    >{#each scanChoices.filter((option) => option.group === 'hand') as option}<option
                        value={option.value}
                        disabled={!scanSupported}>{option.label}</option
                      >{/each}</optgroup
                  ></select
                >
              </div>{/if}
            {#if settings.suggestions}<SuggestionRows
                {snapshot}
                {settings}
                {selectedMedia}
                {qualityName}
                locked={settingsLocked}
                {lockedTitle}
                check={checkPhoto}
                download={async (modelId) => {
                  const target = snapshot.catalog.models.find((m) => m.model_id === modelId);
                  if (target) await runDownload(target);
                }}
                cancelDownload={cancelCheckDownload}
                downloads={downloadMap}
                {downloadFailures}
                use={useSuggestion}
                undo={undoSuggestion}
                previewOffered={patchLink === 'photo'}
                previewing={suggestionPreviewing}
                preview={previewSuggestion}
                useRefused={suggestionUseRefused}
                {loadSpeeds}
              />{/if}
          </section>

          {#if !usingTemporalVideo}<section class="control-section">
              <FixList
                {settings}
                mediaKind={settings.task === 'video' ? 'video' : 'image'}
                features={snapshot.engine?.features ?? []}
                {highDepth}
                {plan}
                models={snapshot.catalog.models}
                {downloadMap}
                {settingsLocked}
                {activeDevice}
                devices={snapshot.capabilities.devices}
                capabilities={snapshot.capabilities}
                stepModels={snapshot.edit.step_models ?? []}
                {openLibrary}
                {toggleFix}
                {seeFixOnPhoto}
                {previewStepParams}
                {showCropGuide}
                mediaFacts={repairFacts}
                repairDownload={downloads.stages.some((stage) => stage.kind === 'repair')}
                {paintRepair}
                {removeFacts}
                {paintRemove}
                areas={areaFacts}
                {paintArea}
                {clearArea}
                {radioGroupKeydown}
                {patchLink}
                {updateSettings}
                bind:moreOpen={moreFixesOpen}
                {changedPicks}
                {qualityName}
                {pickFixModel}
                presetFixModel={(fix, quality) =>
                  chooseFixModel(snapshot, fix, quality, settings.preset_pins)?.model_id}
              />
            </section>
          {/if}
          <section class="control-section" aria-label="Result">
            <div class="panel-head">
              <span class="panel-head-title">Result</span>{#if sizeResult}<span
                  class="panel-head-value field-value"
                  >{usingTemporalVideo
                    ? outputDimensions.split(' · ')[0]
                    : sizeResult}{outputFps !== null && outputFps !== fps
                    ? ` · ${Number(outputFps.toFixed(3))} fps`
                    : ''}{slowLength ? ` · ${slowLength}` : ''}</span
                >{/if}
            </div>
            <div class="panel-row">
              <div class="panel-key">
                <span class="panel-label" id="size-label">Size</span><HelpTip
                  label="Size"
                  text={usingTemporalVideo
                    ? `Smaller output takes less time and memory. For a first test, try 256 or 512 px.${flashVideo ? ' FlashVSR works best up to 4× the source: above that, it runs at 4× and resizes the rest.' : ''}`
                    : settings.task === 'video'
                      ? `Same size keeps the resolution and runs only the fixes you picked. With nothing picked, only De-flicker, Frame rate and Clean up audio run. 2× to 4× enlarges the result after the fixes. A 2× or 3× choice on a ${sizeMaxScale}× model resizes down afterwards.`
                      : `${
                          chosenPhotoModel
                            ? 'Same size redraws the photo with more detail and keeps its pixel size. 2× and 4× enlarge it; 3× is made at 4× and resized down, so it takes as long as 4×. The fixes you picked run first. For the fixes alone, press Quick or Best.'
                            : `Same size keeps the pixel size and runs only the fixes you picked. 2× to 4× enlarges the result after the fixes. The model always works at its own ${sizeMaxScale}× scale; a smaller choice resizes that result down afterwards, so it saves no time.`
                        }${customOffered ? customTip : ''}`}
                />
              </div>
              {#if usingTemporalVideo}
                <select
                  id="video-resolution"
                  aria-label="Output resolution"
                  value={settings.video_target_resolution
                    ? String(settings.video_target_resolution)
                    : `x${Math.min(4, Math.max(2, settings.output_scale))}`}
                  on:change={(event) => {
                    const chosen = event.currentTarget.value;
                    if (chosen.startsWith('x'))
                      updateSettings({
                        output_scale: Number(chosen.slice(1)),
                        video_target_resolution: 0,
                      });
                    else updateSettings({ video_target_resolution: Number(chosen) });
                  }}
                >
                  {#each [2, 3, 4] as scale}<option value={`x${scale}`}
                      >{selectedMedia && selectedMedia.width > 0 && selectedMedia.height > 0
                        ? `${scale}× · ${selectedMedia.width * scale} × ${selectedMedia.height * scale}`
                        : `${scale}×`}</option
                    >{/each}
                  {#each [256, 512, 720, 1080, 1440, 2160] as resolution}<option
                      value={String(resolution)}>{resolution} px · shorter edge</option
                    >{/each}
                </select>
              {:else}
                <div class="seg-inline size-switch" role="radiogroup" aria-labelledby="size-label">
                  {#each [1, 2, 3, 4] as const as scale (scale)}{@const active =
                      !customOn && (restoring ? 1 : settings.output_scale) === scale}<button
                      role="radio"
                      aria-label={scale === 1 ? 'Same size' : undefined}
                      aria-checked={active}
                      class:active
                      disabled={scale > sizeMaxScale}
                      title={scale === 1
                        ? 'Same size'
                        : scale > sizeMaxScale
                          ? `This model enlarges up to ${sizeMaxScale}×.`
                          : undefined}
                      on:keydown={radioGroupKeydown}
                      on:click={() => setSize(scale)}>{scale === 1 ? 'Same' : `${scale}×`}</button
                    >{/each}{#if customOffered}<Popover
                      label="Size"
                      width={308}
                      triggerClass={customOn ? 'active' : ''}
                      triggerTitle="An exact size in pixels, or a print size"
                      triggerRole="radio"
                      triggerChecked={customOn}
                      triggerKeydown={radioGroupKeydown}
                      bind:open={customOpen}
                    >
                      <svelte:fragment slot="trigger">Custom</svelte:fragment>
                      {#if settings.target_size}
                        <TargetSize
                          setting={settings.target_size}
                          format={settings.output_format}
                          photos={sizePhotos}
                          commit={(next) => updateSettings({ target_size: next })}
                        />
                      {/if}
                    </Popover>{/if}
                </div>
              {/if}
            </div>
            {#if (!restoring || primaryStage?.custom !== undefined) && primaryName}{@const upscalerLabel =
                restoring ? 'Restore model' : usingTemporalVideo ? 'Video model' : 'Upscaler'}
              <div class="panel-row upscaler-row">
                <div class="panel-key">
                  <span class="panel-label">{upscalerLabel}</span><HelpTip
                    label={upscalerLabel}
                    text="The model that enlarges the picture. Quality chooses it; the list under its name has others, with what each is good at."
                  />
                </div>
                <div class="result-model">
                  {#if upscalerListed}
                    <Popover
                      label="Upscaler options"
                      triggerClass="result-value"
                      triggerLabel="Change the upscaler"
                      triggerTitle={upscalerTitle}
                      width={280}
                      disabled={settingsLocked}
                      let:close
                    >
                      <svelte:fragment slot="trigger">
                        {#if upscalerPick}<span class="pick-mark" aria-hidden="true"
                          ></span>{/if}<span class="result-model-name"
                          >{primaryName}{primaryMeta ? ` · ${primaryMeta}` : ''}</span
                        >{#if upscalerPick}<span class="visually-hidden">, chosen by you</span>{/if}
                        <svg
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
                      <div class="fix-pop-head">Upscaler</div>
                      <ModelPicker
                        options={upscalerOptions}
                        menuName="Upscaler model"
                        choose={(modelId) => {
                          const chosen = snapshot.catalog.models.find(
                            (candidate) => candidate.model_id === modelId,
                          );
                          if (chosen) pickUpscaler(chosen);
                        }}
                      />
                      <div class="fix-pop-foot">
                        {#if patchLink}
                          {#if patchLink === 'photo' && primaryStage?.installed}
                            <button
                              class="link-button"
                              type="button"
                              on:click={() => {
                                close(true);
                                seeFixOnPhoto('upscale');
                              }}>See it on this photo</button
                            >
                          {:else}
                            <button
                              class="link-button"
                              type="button"
                              on:click={() => {
                                close(true);
                                openLibrary('primary', undefined, primaryStage?.model?.model_id);
                              }}>See an example</button
                            >
                          {/if}
                        {:else}<span></span>{/if}
                        <button
                          class="link-button"
                          type="button"
                          on:click={() => {
                            close(true);
                            openLibrary('primary');
                          }}>All {upscalerModels.length} models…</button
                        >
                      </div>
                    </Popover>
                  {:else}
                    <button
                      type="button"
                      class="result-value"
                      aria-label={restoring ? 'Change the restore model' : 'Change the upscaler'}
                      title={upscalerTitle}
                      on:click={() => openLibrary('primary')}
                      >{#if upscalerPick}<span class="pick-mark" aria-hidden="true"
                        ></span>{/if}<span class="result-model-name"
                        >{primaryName}{primaryMeta ? ` · ${primaryMeta}` : ''}</span
                      >{#if upscalerPick}<span class="visually-hidden">, chosen by you</span>{/if}
                      <svg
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
                    </button>
                  {/if}
                </div>
              </div>{/if}
            {#if creativityShown && primaryStage?.photoModel}<CreativityRow
                modelName={videoModelShortName(primaryStage.photoModel)}
                value={creativityOf(settings.primary_params)}
                disabled={settingsLocked || Boolean(photoModelReason)}
                facts={creativityFacts}
                canSee={patchLink === 'photo' && Boolean(primaryStage.installed)}
                onChange={(creativity) =>
                  updateSettings({
                    primary_params: { ...settings.primary_params, [CREATIVITY_PARAM]: creativity },
                  })}
                onSee={() => seeFixOnPhoto('upscale')}
                {radioGroupKeydown}
              />{/if}
            {#if settings.task === 'video' && !usingTemporalVideo}<div class="panel-row">
                <div class="panel-key">
                  <label class="panel-label" for="frame-rate">Frames</label><HelpTip
                    label="Frames"
                    text={`Adds in-between frames for smoother motion. 2× and 4× multiply the clip's own rate; 60 and 120 fps set a fixed rate and are skipped when the clip is already about that fast. Adding them after upscaling is faster; before upscaling can look smoother, but the added frames are upscaled too, which takes about twice as long at 2×.${slowSupported ? " Slow motion adds the same frames after upscaling and plays them at the clip's own rate, so the video becomes two or four times as long. It is saved without sound and subtitles." : ''} RIFE · Labs makes the frames: scene cuts stay cuts, very fast motion can smear. The first use downloads about 25 MB.`}
                  />
                </div>
                <select
                  id="frame-rate"
                  disabled={preservingHdr || !interpolationSupported}
                  title={preservingHdr
                    ? 'Not available while HDR is preserved.'
                    : !interpolationSupported
                      ? 'This engine cannot add frames.'
                      : highDepth
                        ? 'Not available with 10-bit output.'
                        : undefined}
                  value={(settings.video_interpolation ?? 'off') === 'off'
                    ? 'off'
                    : slowMotion
                      ? `slow:${settings.video_interpolation}`
                      : `${settings.video_interpolation}:${settings.video_interpolation_order ?? 'after_upscale'}`}
                  on:change={(event) => {
                    const [target, order] = event.currentTarget.value.split(':');
                    if (target === 'slow') {
                      updateSettings({
                        video_interpolation: order as InterpolationTarget,
                        video_interpolation_order: 'after_upscale',
                        video_slow_motion: true,
                      });
                      return;
                    }
                    updateSettings({
                      video_interpolation: target as InterpolationTarget,
                      video_interpolation_order: (order ||
                        settings.video_interpolation_order ||
                        'after_upscale') as InterpolationOrder,
                      video_slow_motion: false,
                    });
                  }}
                  ><option value="off">Original</option
                  >{#each ['after_upscale', 'before_upscale'] as order}<optgroup
                      label={order === 'after_upscale'
                        ? 'Add frames after upscaling'
                        : 'Add frames before upscaling (slower)'}
                      >{#each ['x2', 'x4', 'fps60', 'fps120'] as target}<option
                          value={`${target}:${order}`}
                          disabled={highDepth}
                          >{frameLabel(
                            target as Exclude<InterpolationTarget, 'off'>,
                            baseFps,
                          )}{order === 'before_upscale' ? ' · before upscaling' : ''}</option
                        >{/each}</optgroup
                    >{/each}{#if slowSupported || slowMotion}<optgroup
                      label="Slow motion (no sound)"
                      >{#each [2, 4].filter((factor) => slowSupported || settings.video_interpolation === `x${factor}`) as factor}<option
                          value={`slow:x${factor}`}
                          disabled={!slowSupported || highDepth}
                          >{slowLabel(factor as 2 | 4)}</option
                        >{/each}</optgroup
                    >{/if}</select
                >
              </div>{/if}
            {#if cutoutShown}<div class="panel-row">
                <div class="panel-key">
                  <span class="panel-label" title="Background">Backgr.</span><HelpTip
                    label="Background"
                    text={`Remove makes everything behind the main subject transparent. The subject is found after Dust & scratches, Reflections and Low light, before the other fixes and the upscale, and its outline is enlarged with the picture. The outline is worked out at 1024 × 1024 pixels, so single hairs and other very fine edges are not followed exactly. The result needs transparency: PNG, TIFF and WebP keep it, and a JPEG or HEIC choice is saved as PNG. BiRefNet does the work.${cutoutDownload ? ` The first use downloads ${cutoutDownload}.` : ''}`}
                  />
                </div>
                <div
                  class="seg-inline"
                  role="radiogroup"
                  aria-label="Background"
                  title={cutoutSupported
                    ? undefined
                    : 'This engine cannot remove backgrounds. Update LocalSR.'}
                >
                  <button
                    role="radio"
                    aria-checked={!cutoutRemoved}
                    class:active={!cutoutRemoved}
                    title="Leaves the background as it is"
                    on:keydown={radioGroupKeydown}
                    on:click={() => setBackground(false)}>Keep</button
                  >
                  <button
                    role="radio"
                    aria-checked={cutoutRemoved}
                    class:active={cutoutRemoved}
                    disabled={!cutoutSupported}
                    title={`Makes the background transparent${cutoutDownload ? ` · ${cutoutDownload} download` : ''}`}
                    on:keydown={radioGroupKeydown}
                    on:click={() => setBackground(true)}>Remove</button
                  >
                </div>
              </div>{/if}
            {#if !usingTemporalVideo}<FinishList
                {settings}
                mediaKind={settings.task === 'video' ? 'video' : 'image'}
                features={engineFeatures}
                {settingsLocked}
                {preservingHdr}
                {enlarges}
                hdrSource={Boolean(selectedMedia?.kind === 'video' && selectedMedia.hdr_format)}
                {seeFixOnPhoto}
                {previewStepParams}
                {patchLink}
                {updateSettings}
                {radioGroupKeydown}
                areas={areaFacts}
                {paintArea}
                {clearArea}
                {textFacts}
                {paintText}
                models={snapshot.catalog.models}
                {downloadMap}
                {activeDevice}
                bind:moreOpen={moreFinishOpen}
              />{/if}
            {#if usingTemporalVideo}
              {#if !(flashVideo && temporalUnavailableReason)}<VideoMemory
                  model={selectedVideoModel}
                  memoryEngine={videoMemoryEngine}
                  lowMemory={settings.video_low_memory ?? true}
                  device={snapshot.capabilities.devices.find(
                    (device) => device.id === settings.device_id,
                  )}
                  memory={selectedMemory}
                  running={Boolean(
                    selectedMemory && snapshot.runtime.active_job_id === selectedMemory.job_id,
                  )}
                  {outputDimensions}
                  disabled={Boolean(snapshot.runtime.active_job_id)}
                  on:change={(event) => updateSettings({ video_low_memory: event.detail })}
                />{/if}
              {#if selectedMedia && settings.video_target_resolution && settings.video_target_resolution < Math.min(selectedMedia.width, selectedMedia.height)}<p
                  class="notice"
                >
                  This setting reduces {selectedMedia.width} × {selectedMedia.height} to {outputDimensions}.
                  Fine detail will be lost. Choose a larger output for a quality comparison.
                </p>{/if}
            {/if}
          </section>
        {/if}

        {#if settings.task === 'edit'}
          <section class="control-section model-section" aria-label="Model plan">
            <div class="panel-head eyebrow-row">
              <span class="panel-head-title">Model</span>
              <span class="eyebrow-actions">
                {#if !noRestoreModel && !plan.some((stage) => stage.role === 'primary')}<button
                    class="link-button"
                    type="button"
                    on:click={() => openLibrary('edit')}>Change…</button
                  >{/if}
              </span>
            </div>
            <div
              class="plan"
              role="list"
              aria-label="Stages"
              aria-busy={planState.status === 'loading' && !planState.first ? 'true' : undefined}
            >
              {#each plan.filter((stage) => stage.kind !== 'edit_addon') as stage (`${stage.role}:${stage.fix ?? stage.kind}`)}
                {@const name = stage.editModel
                  ? editFamilyLabel(stage.editModel.family)
                  : stage.custom !== undefined
                    ? (customModels(settings).find(
                        (model) => model.path === settings.custom_model_path,
                      )?.name ?? 'Checkpoint')
                    : ''}
                {@const baseMeta = stage.editModel
                  ? `${editVariantName(stage.editModel)}${
                      editFit !== 'unknown' && editFit !== 'runs'
                        ? ` · ${EDIT_FIT_LABELS[editFit]}`
                        : ''
                    }`
                  : ''}
                {@const meta = baseMeta
                  ? `${baseMeta}${expertChanges.length ? ' · Expert settings' : ''}`
                  : ''}
                {@const metaTitle = baseMeta ? [baseMeta, ...expertChanges].join(' · ') : ''}
                <div class="plan-row" role="listitem">
                  <span class="stage">{stage.label}</span>
                  <div class="name" title={name || undefined}>{name}</div>
                  <div class="plan-end">
                    <span class="state" class:warn={stage.needsFile}
                      >{stage.needsFile && !stage.installed ? 'Needs your file' : ''}</span
                    >
                    {#if stage.editModel}<button
                        class="link-button"
                        type="button"
                        aria-label="Change the edit model"
                        on:click={() => openLibrary('edit')}>Change…</button
                      >{/if}
                  </div>
                  {#if meta || stage.custom !== undefined}<p
                      class="plan-note"
                      title={(stage.custom !== undefined
                        ? settings.custom_model_path
                        : metaTitle) || undefined}
                    >
                      {#if stage.custom !== undefined}<span class="path-text"
                          >{settings.custom_model_path ||
                            'Safetensors is strongly recommended.'}</span
                        >{:else}{meta}{/if}
                    </p>{/if}
                </div>
              {/each}
            </div>
          </section>
        {/if}

        {#if lastFailure}
          <section
            class="control-section failure-note"
            role="alert"
            aria-label="Last error"
            tabindex="-1"
            bind:this={failureNote}
          >
            <p>{lastFailure}</p>
            {#if acceleratorFailure}
              <button class="button" type="button" on:click={() => void retryOnCpu()}
                >Retry on CPU</button
              >
            {/if}
          </section>
        {/if}
        {#if snapshot.model_directory_missing}
          <section
            class="control-section failure-note"
            role="alert"
            aria-label="Model folder unavailable"
          >
            <p>
              Model folder not found: {settings.model_directory}. Reconnect the drive or choose
              another folder.
            </p>
            <div class="eyebrow-actions">
              <button type="button" class="button" on:click={() => void chooseModelFolder()}
                >Choose folder…</button
              >
              <button type="button" class="button" on:click={() => void resetModelFolder()}
                >Use default folder</button
              >
            </div>
          </section>
        {/if}
        {#if settings.task === 'edit'}
          <AdvancedSettings
            {settings}
            {editModel}
            speed={editSpeed}
            addon={editAddon}
            capabilities={snapshot.capabilities}
            features={snapshot.engine?.features ?? []}
            updateSettings={chooseInAdvanced}
            defaults={defaultSettings}
            onUseDefaults={useDefaultsForSession}
            {chooseOutput}
            {refreshCapabilities}
          />
        {/if}
      {/if}
    </fieldset>
  </div>
  {#if settings.task}
    <div class="panel-foot">
      {#each needsYouStages as stage (`${stage.role}:${stage.fix ?? stage.kind}`)}
        {@const target = stagePrimaryTarget(stage)}
        {@const name = stageName(stage)}
        {@const head = name ? `${needsYouStep(stage)} · ${name}` : needsYouStep(stage)}
        <div class="needs-you">
          <p class="needs-you-head">{head}</p>
          {#if stage.custom !== undefined}
            <button class="button full" disabled={settingsLocked} on:click={chooseCustomModel}
              >{settings.custom_model_path
                ? 'Choose another checkpoint…'
                : 'Choose checkpoint…'}</button
            >
            {#if customModelNeedsOptIn}
              <label class="terms"
                ><input
                  type="checkbox"
                  disabled={settingsLocked}
                  checked={settings.allow_unsafe_pickle_model}
                  on:change={(event) => void changeCheckpointConsent(event.currentTarget.checked)}
                /> Allow this pickle-based checkpoint. It may execute code inside the inference worker.</label
              >
            {/if}
          {:else if stage.model && licenseReviewModel?.model_id === stage.model.model_id && !stage.installed}
            <ModelCredit
              model={stage.model}
              openLicense={() => openAnyLicense(stage.model!.model_id)}
              openSource={() => openAnySource(stage.model!.model_id)}
            />
          {:else if stage.editModel?.model_id === '__custom__' && !stage.installed}
            <button
              class="button full"
              type="button"
              disabled={settingsLocked}
              on:click={openCustomEdit}>Choose edit model files…</button
            >
          {:else if target && !stage.installed}
            {#if (stage.model ?? stage.editModel)?.terms_acceptance_required}
              <label class="terms"
                ><input
                  type="checkbox"
                  disabled={settingsLocked}
                  bind:checked={termsAccepted[target.model_id]}
                /> I reviewed the model license and restrictions.</label
              >
            {/if}
            {#if !stage.canDownload}
              <button
                class="button full"
                disabled={settingsLocked ||
                  (stage.videoModel && Boolean(temporalUnavailableReason)) ||
                  preparing}
                on:click={() => runDownload(target)}
                >Choose externally downloaded checkpoint…</button
              >
            {/if}
          {:else if settings.task === 'edit' && stage.kind === 'edit' && stage.installed && editModel?.terms_acceptance_required}
            <label class="terms"
              ><input
                type="checkbox"
                disabled={settingsLocked}
                bind:checked={termsAccepted[editModel.model_id]}
              /> I reviewed the Qwen Research License and accept it for this edit.</label
            >
          {/if}
        </div>
      {/each}{#if hasNothingToRun}
        <p class="inline-warning" role="status">{nothingToRunReason}</p>
      {/if}{#if formatWarning}
        <p class="inline-warning" role="status">{formatWarning}</p>
      {/if}{#if usingTemporalVideo && temporalUnavailableReason}
        <p class="inline-warning" role="status">{temporalUnavailableReason}</p>
      {/if}{#if photoModelReason}
        <p class="inline-warning" role="status">{photoModelReason}</p>
      {/if}{#if settings.task === 'video' && !restoring && selectedMedia?.hdr_format && !hdrPreservationAvailable}
        <p class="inline-warning" role="status">
          SDR output selected. This model cannot preserve HDR.
        </p>
      {/if}{#if settings.task === 'video' && selectedMedia?.hdr_format && preservingHdr && !hdrModelCompatible}
        <p class="inline-warning" role="status">Choose a HAT model for HDR preservation.</p>
      {/if}{#if !fixPlanSupported && snapshot.engine}
        <p class="inline-warning" role="status">
          This engine runs one fix at a time. Update LocalSR to run several.
        </p>
      {/if}{#if settings.task === 'edit' && editBlockReason}
        <p class="inline-warning" role="status">
          {editBlockReason}
          {#if !editRuntime && editingDevice && editSupported}<button
              class="link-button"
              type="button"
              disabled={settingsLocked}
              on:click={chooseEditRuntime}>Choose runtime…</button
            >{/if}
        </p>
      {/if}{#if planState.status === 'error'}
        <p class="inline-warning" role="status" title={planState.message}>
          Could not work out the plan.
          <button class="link-button" type="button" on:click={retryPlan}>Try again</button>
        </p>
      {/if}{#if settings.task !== 'edit' && planState.status !== 'error'}
        <Popover
          bind:open={planOpen}
          placement="sheet"
          label="Plan"
          triggerClass={`foot-line foot-plan foot-trigger${
            planState.status === 'loading' && planState.first ? ' muted' : ''
          }${planDimmed ? ' dimmed' : ''}`}
          triggerLabel={planLineLabel}
          triggerTitle={planLineTitle}
          triggerBusy={planState.status === 'loading' && !planState.first}
          let:close
        >
          <svelte:fragment slot="trigger">
            <span class="foot-plan-text" class:marked={activePlanMarks.length > 0}
              >{#if activePlanMarks.length > 0}{#each activePlanMarks as mark, index (index)}{#if index > 0}{' → '}{/if}<span
                    class={`foot-plan-step ${mark.state}`}
                    >{mark.state === 'done' ? `✓ ${mark.name}` : mark.name}</span
                  >{/each}{:else}{planLineText}{/if}</span
            >
            <svg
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
              stroke-linejoin="round"><path d={planOpen ? 'm6 9 6 6 6-6' : 'm9 6 6 6-6 6'} /></svg
            >
          </svelte:fragment>
          <PlanSheet
            {snapshot}
            stepNames={planSteps}
            {settings}
            {defaultSettings}
            {settingsLocked}
            {restoring}
            {usingTemporalVideo}
            ownTiles={Boolean(chosenPhotoModel)}
            {selectedModel}
            {selectedMedia}
            {editFit}
            {imageFixes}
            {planState}
            {plan}
            {activeDevice}
            {downloadMap}
            {canOpenTrials}
            {canTryOthers}
            {updateSettings}
            {chooseInAdvanced}
            {useDefaultsForSession}
            {openLibrary}
            {moveFix}
            {refreshCapabilities}
          />
        </Popover>
      {/if}{#if settings.task !== 'edit'}
        <Popover
          bind:open={outputOpen}
          placement="sheet"
          label="Output"
          triggerClass="foot-line foot-output foot-trigger"
          triggerTitle={outputLineTitle}
          let:close
        >
          <svelte:fragment slot="trigger">
            <span class="foot-output-key">Output</span>
            <span class="foot-output-value">{outputLineText}</span>
            <svg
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
              stroke-linejoin="round"><path d={outputOpen ? 'm6 9 6 6 6-6' : 'm9 6 6 6-6 6'} /></svg
            >
          </svelte:fragment>
          <OutputSheet
            {settings}
            {selectedMedia}
            {rawQueued}
            features={engineFeatures}
            {radioGroupKeydown}
            capabilities={snapshot.capabilities}
            {usingTemporalVideo}
            {preservingHdr}
            {hdrPreservationAvailable}
            {audioDisabled}
            {slowMotion}
            {audioModels}
            {selectedAudioModel}
            disabled={settingsLocked}
            {updateSettings}
            {chooseOutput}
            onOpenFfmpegSettings={() => openSettings('storage', 'ffmpeg')}
          />
        </Popover>
      {/if}{#if costBytes > 0 || costTime}
        <div class="foot-line foot-cost">
          {#if costTime}<span class="foot-cost-time"
              >about {costTime}{costCount > 1 ? ` for ${costCount} edits` : ''}</span
            >{/if}
          {#if costBytes > 0}
            <span class="foot-cost-download"
              >{formatBytes(costBytes)} to download<HelpTip
                label="Downloads"
                text={`Models download once when you start and stay on this computer. Each file is checked before it is used. Your ${
                  settings.task === 'video' ? 'videos' : 'photos'
                } never leave it.`}
              /></span
            >
          {/if}
        </div>
      {/if}
    </div>
  {/if}
</aside>

<style>
  /* The label and its tip may be wider than the shared key column at a larger interface. */
  .upscaler-row,
  .source-rate-row {
    grid-template-columns: minmax(76px, max-content) minmax(0, 1fr);
  }
  .source-rate-row .panel-label {
    white-space: nowrap;
  }
  .changed-line {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
    min-width: 0;
    min-height: calc(24px * var(--ui-scale));
    color: var(--secondary);
    font-size: calc(12px * var(--ui-scale));
  }
  .result-model {
    display: flex;
    min-width: 0;
    min-height: calc(30px * var(--ui-scale));
    font-size: calc(12px * var(--ui-scale));
  }
  .result-model-name {
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
</style>
