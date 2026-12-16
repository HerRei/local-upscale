<script lang="ts">
  import { onDestroy } from 'svelte';
  import AdvancedSettings from './AdvancedSettings.svelte';
  import CreativityRow from './CreativityRow.svelte';
  import EditComposer from './EditComposer.svelte';
  import FileName from './FileName.svelte';
  import FinishList from './FinishList.svelte';
  import FixList from './FixList.svelte';
  import HelpTip from './HelpTip.svelte';
  import ImproveEstimate from './ImproveEstimate.svelte';
  import InlineMessage from './InlineMessage.svelte';
  import ModelCredit from './ModelCredit.svelte';
  import ModelPicker from './ModelPicker.svelte';
  import OutputSheet from './OutputSheet.svelte';
  import PlanSheet from './PlanSheet.svelte';
  import Popover from './Popover.svelte';
  import PromptExamples from './PromptExamples.svelte';
  import StepModelSelect from './StepModelSelect.svelte';
  import SuggestionRows from './SuggestionRows.svelte';
  import TargetSize from './TargetSize.svelte';
  import RecipesMenu from './RecipesMenu.svelte';
  import VideoMemory from './VideoMemory.svelte';
  import VideoTuning from './VideoTuning.svelte';
  import { available, isComingSoon } from './lib/comingSoon';
  import { hasAnyAstroModel, hasAvailableAstroModel } from './lib/contentGuess';
  import { customModels } from './lib/customModels';
  import { pathFileName } from './lib/fileName';
  import { DEREFLECT_FAMILY } from './lib/dereflect';
  import { FIX_ROW_LABELS } from './lib/steps';
  import { paintedSteps, shownFit } from './lib/fixRows';
  import { chooseFixModel, mayBeUnstable } from './lib/fixStages';
  import { bundlePickerOptions, editModelPickerOptions, pickerOptions } from './lib/modelPicker';
  import { editHint } from './lib/editKind';
  import {
    EDIT_FIT_LABELS,
    editExpert,
    editExpertChanges,
    editFamilyLabel,
    editFitFor,
    editRecommendedSize,
    editRunsQuick,
    editSizeFor,
    editStartNote,
    editSystemMemoryState,
    editVariantName,
    FREE_MEMORY_UNKNOWN,
  } from './lib/editing';
  import {
    choosePhotoBundleForPreset,
    chooseVideoBundleForPreset,
    planHardwareDetails,
  } from './lib/hardwarePreset';
  import { isLegacyModel } from './lib/legacyModels';
  import {
    mediaFacts,
    outputSummary,
    outputTitle,
    savedPhotoFormat,
    type EnhancePanelActions,
    type EnhancePanelView,
  } from './lib/enhancePanel';
  import { timeText } from './lib/timeText';
  import { modelDisplayName } from './lib/modelNames';
  import { measurement, measurementOutcome, partialMeasurement } from './lib/improveEstimate';
  import {
    bitDepthState,
    colourOutputValue,
    highDepthLock,
    highDepthLockReason,
    isFitsMedia,
    isRawName,
    photoDepthRow,
    sdrToHdrOffered,
  } from './lib/outputFormats';
  import { formatBytes, formatDuration } from './lib/format';
  import { t } from './lib/i18n';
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
  import {
    CREATIVITY_PARAM,
    CREATIVITY_STOPS,
    creativityLabel,
    creativityOf,
    listedPhotoModels,
    photoModelNeeds,
    photoModelPlanNote,
    photoModelUnavailable,
  } from './lib/photoBundles';
  import { planMarks } from './lib/jobSteps';
  import {
    multiFramePhotoNote,
    planLine,
    unpaintedStepsNote,
    withAutoDeinterlace,
  } from './lib/planLine';
  import {
    BACKGROUND_STEP,
    backgroundModel,
    backgroundRemoved,
    backgroundRowShown,
    deinterlaceApplies,
    SCAN_STEP,
    scanChoice,
    scanOptions,
    scanRate,
    scanRowShown,
    scanStage,
    sequenceRateOptions,
    STEP_MODEL_TIPS,
    stepModels as stepModelsFor,
    stepModelValue,
    withStepStage,
    type ScanChoice,
  } from './lib/stepRows';
  import { EDIT_MASK_SOFTER_RATIO } from './lib/maskPaint';
  import { examplesFor } from './lib/promptExamples';
  import { detectPlatform } from './lib/platform';
  import { firstTarget, resultFormatWarning, targetOnlyResizes } from './lib/targetSize';
  import type { InterpolationOrder, InterpolationTarget, TaskKind } from './lib/types';
  import {
    hidesVideoSteps,
    keepsSteps,
    SEVERAL_FRAMES_TIP,
    takesTuning,
    videoModelShortName,
    videoModelsForJob,
    videoUnavailableSummary,
  } from './lib/videoEngines';
  import {
    dropOwnSettingsTitle,
    isMixedMedia,
    scopeHelpText,
    scopeLabel,
    showScopeSwitch,
  } from './lib/ownSettings';
  import { WORKFLOWS as workflows, workflowMatches, workflowPlan } from './lib/workflows';

  export let view: EnhancePanelView;
  export let actions: EnhancePanelActions;
  export let editPrompt: string;
  let promptField: HTMLTextAreaElement | undefined;
  let examplesOpen = false;
  $: scopeSwitchShown = showScopeSwitch(settings.task, snapshot.media, selectedMedia);
  $: scopeLabels = scopeLabel(selectedMedia?.kind, isMixedMedia(snapshot.media));
  $: hasOwnSettings = Boolean(selectedMedia?.own_settings);
  $: scopeTip = scopeHelpText(scopeLabels);
  $: dropOwnTitle = hasOwnSettings ? dropOwnSettingsTitle(scopeLabels) : undefined;
  $: promptExamples = examplesFor(editModel?.family, hasEditRefs && editRefModelLimit > 0);
  export let recipeName: string;
  export let recipeEditorOpen: boolean;
  export let termsAccepted: Record<string, boolean>;
  let inspectorScroll: HTMLDivElement | undefined = undefined;
  let failureNote: HTMLElement | undefined = undefined;

  $: lockedTitle = $t('shell.enhance.lockedTitle');
  let lockLineShown = false;
  let lockLineTimer: ReturnType<typeof setTimeout> | undefined;
  function clearLockLineTimer(): void {
    if (lockLineTimer !== undefined) {
      clearTimeout(lockLineTimer);
      lockLineTimer = undefined;
    }
  }
  $: if (settingsLocked) {
    if (!lockLineShown && lockLineTimer === undefined) {
      lockLineTimer = setTimeout(() => {
        lockLineTimer = undefined;
        lockLineShown = true;
      }, 500);
    }
  } else {
    clearLockLineTimer();
    lockLineShown = false;
  }
  onDestroy(clearLockLineTimer);
  let suggestionRows: SuggestionRows | undefined;
  let recipesOpen = false;
  let planOpen = false;
  const customTip =
    ' Custom sets an exact pixel edge or a print sheet size with PPI, fitting the photo without cropping.';
  let outputOpen = false;
  let moreFixesOpen = false;
  let moreFinishOpen = false;

  const {
    setTask,
    setMediaScope,
    updateSettings,
    openRecipeEditor,
    openRecipesLibrary,
    applyPreset,
    applyRecipe,
    addRecipe,
    updateRecipe,
    applyWorkflow,
    setContent,
    setUpscaleMethod,
    radioGroupKeydown,
    toggleFix,
    seeFixOnPhoto,
    previewStepParams,
    showCropGuide,
    paintRepair,
    paintRemove,
    useRemoveMiGan = () => {},
    paintText,
    paintArea,
    clearArea,
    paintEditMask,
    clearEditMask,
    showEditMask,
    addEditReferences,
    removeEditReferences,
    setSequenceRate,
    setSize,
    resetPicks,
    pickFixModel,
    pickUpscaler,
    pickPhotoModel,
    pickVideoModel,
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
    checkEditMemory,
    useEditAlternative,
    useRecommendedEdit,
    retryOnCpu,
    retryWithSafeMemory,
    retryAt2x,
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
    suggestionCost,
    previewSuggestion,
    dismissSuggestion,
    loadSpeeds,
  } = actions;

  $: ({
    page,
    snapshot,
    settings,
    defaultSettings,
    selectedMedia,
    settingsLocked,
    runBusy,
    paintClosedHere,
    movingModels,
    lockReason,
    activeQuality,
    restoring,
    usingTemporalVideo,
    videoTask,
    selectedModel,
    selectedVideoModel,
    editModel,
    editFit,
    editOverMinimum,
    editSpeed,
    editAddon,
    editRuntime,
    editingDevice,
    editSupported,
    editBlockReason,
    editPlanNote,
    editAlternativeText,
    editPreviews,
    editMemoryPreview,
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
    videoAvailable,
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
    disabledStartReason = '',
    temporalUnavailableReason,
    removeGenerativeNote = '',
    chosenPhotoModel,
    photoModelReason,
    photoPlans = {},
    fixPlanSupported,
    downloads,
    flashVideo,
    videoMemoryEngine,
    selectedMemory,
    outputDimensions,
    lastFailure,
    lastFailureRaw = '',
    acceleratorFailure,
    safeMemoryFixOffered = false,
    upscaleAt2xFixOffered = false,
    interpolationSupported,
    patchLink,
    suggestionPreviewing,
    startAnswer,
    estimateScope,
    costCount,
    repairFacts,
    removeFacts,
    textFacts,
    areaFacts,
    editMasked,
    editMaskPainting,
    editMaskBounds,
    editSeveral,
    editBatchCount,
    editPaintedCount,
    editReferences,
    editDropCount,
    editDropping,
    contentAuto,
    contentAutoReason,
    compactLayout,
  } = view);

  $: if (!recipesOpen && !examplesOpen) {
    recipeEditorOpen = false;
  }
  $: if (!settings.task || settings.task === 'edit' || planState.status === 'error') {
    planOpen = false;
  }
  $: if (!settings.task || settings.task === 'edit') {
    outputOpen = false;
  }
  $: videoKeepsSteps = usingTemporalVideo && keepsSteps(selectedVideoModel);
  $: temporalHidesSteps = hidesVideoSteps(usingTemporalVideo, selectedVideoModel);
  $: videoTuningShown = usingTemporalVideo && takesTuning(selectedVideoModel);
  $: videoAllowedScales =
    videoKeepsSteps && selectedVideoModel?.scales?.length ? selectedVideoModel.scales : null;
  $: slowMotion = slowMotionApplies(settings, temporalHidesSteps);
  // DNG and FITS are for camera RAW / FITS photos: the open photo's name and format say what the line reads.
  $: photoName = selectedMedia?.kind === 'image' ? selectedMedia.name : undefined;
  $: photoSourceFormat = selectedMedia?.kind === 'image' ? selectedMedia.source_format : undefined;
  $: photoBits = selectedMedia?.kind === 'image' ? selectedMedia.bits : undefined;
  $: photoDepth = photoDepthRow(settings, selectedMedia);
  $: photoHighDepth = photoDepth.shown && photoDepth.resolved === 16;
  $: rawQueued = snapshot.media.some((media) => media.kind === 'image' && isRawName(media.path));
  $: fitsQueued = snapshot.media.some((media) => media.kind === 'image' && isFitsMedia(media));
  $: fitsStretchShown = selectedMedia?.kind === 'image' && Boolean(selectedMedia.fits?.linear);
  $: fitsStretchValue = settings.fits_stretch === 'none' ? 'none' : 'auto';
  $: astroListed =
    settings.task !== 'video' &&
    (hasAnyAstroModel(snapshot.catalog.models) || settings.content === 'astro');
  $: astroAvailable = hasAvailableAstroModel(snapshot.catalog.models);
  $: contentDisabledBySame = restoring && !astroAvailable && settings.content !== 'astro';
  // 10-bit SDR: De-flicker, Colour and added frames are off, and the Output line says so.
  $: sourceHdr = Boolean(selectedMedia?.hdr_format);
  $: bitContext = {
    features: engineFeatures,
    usingTemporalVideo: temporalHidesSteps,
    preservingHdr,
    sourceHdr,
  };
  // SDR to HDR chosen for an SDR video: the Output line names the HDR format.
  $: hdrOutput = sdrToHdrOffered(settings, {
    features: engineFeatures,
    usingTemporalVideo: temporalHidesSteps,
    sourceHdr,
    hasVideo: selectedMedia?.kind === 'video',
  })
    ? colourOutputValue(settings)
    : 'sdr';
  $: highDepth = highDepthLock(settings, bitContext) || photoHighDepth;
  $: highDepthReason = photoHighDepth
    ? 'Not available with 16-bit output.'
    : highDepthLockReason(settings);
  $: tenBit = (() => {
    const state = bitDepthState(settings, bitContext);
    return state.shown && state.value === 10;
  })();
  $: outputLineText = outputSummary(settings, {
    preservingHdr,
    audioDisabled,
    slowMotion,
    photoName,
    sourceFormat: photoSourceFormat,
    photoBits,
    besideFolder: selectedMedia?.beside_folder,
    runBusy,
    activeAskFolder: snapshot.runtime.active_ask_output_directory,
    highDepth: tenBit,
    sdrToHdr: hdrOutput === 'sdr' ? null : hdrOutput,
  });
  $: outputLineTitle = outputTitle(settings, {
    preservingHdr,
    audioDisabled,
    slowMotion,
    photoName,
    sourceFormat: photoSourceFormat,
    photoBits,
    besideFolder: selectedMedia?.beside_folder,
    runBusy,
    activeAskFolder: snapshot.runtime.active_ask_output_directory,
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
  let videoTargetOpen = false;
  $: customOffered = settings.task === 'upscale' && !restoring;
  $: customOn = customOffered && Boolean(settings.target_size);
  $: if (!customOffered || settingsLocked) customOpen = false;
  $: if (!usingTemporalVideo || settingsLocked) videoTargetOpen = false;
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
    usingTemporalVideo: temporalHidesSteps,
    features: engineFeatures,
    fieldOrder,
    choice: scanSelected,
  });
  $: deinterlaceCandidates = stepModelsFor(SCAN_STEP, snapshot.catalog.models);
  $: deinterlaceModelId =
    deinterlaceCandidates.length > 0
      ? stepModelValue(settings, SCAN_STEP, snapshot.catalog.models)
      : '';
  $: deinterlaceChosenModel = deinterlaceModelId
    ? deinterlaceCandidates.find((candidate) => candidate.model_id === deinterlaceModelId)
    : undefined;
  $: deinterlacerValue = deinterlaceChosenModel ? displayName(deinterlaceChosenModel) : 'Standard';
  $: deinterlacerShown =
    scanShown && deinterlaceApplies(scanSelected, fieldOrder) && deinterlaceCandidates.length > 0;
  let deinterlacerOpen = false;
  $: if (settingsLocked || !deinterlacerShown) deinterlacerOpen = false;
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
    const existing = (settings.step_stages ?? []).find((selection) => selection.step === SCAN_STEP);
    const nextStage = scanStage(choice);
    const merged = nextStage
      ? { ...nextStage, ...(existing?.model_id ? { model_id: existing.model_id } : {}) }
      : existing?.model_id
        ? { step: SCAN_STEP, model_id: existing.model_id }
        : null;
    updateSettings({
      step_stages: withStepStage(settings.step_stages, SCAN_STEP, merged),
    });
  }
  $: editExpertState = editExpert(
    settings,
    editModel,
    editingDevice,
    snapshot.engine?.features ?? [],
  );
  $: editRecommended = editRecommendedSize(
    editModel,
    snapshot.capabilities,
    editingDevice,
    editExpertState,
    editSpeed === 'lightning' ? editAddon : undefined,
  );
  $: editSizeShown =
    editMemoryPreview?.plan?.max_dimension ??
    editSizeFor(settings.edit_max_dimension, editRecommended, editExpertState);
  $: editSysState =
    editModel && editMemoryPreview === undefined
      ? editSystemMemoryState(
          editModel,
          snapshot.capabilities,
          editingDevice,
          editSizeShown,
          editExpertState,
          editSpeed === 'lightning' ? editAddon : undefined,
          runBusy ? FREE_MEMORY_UNKNOWN : snapshot.runtime.live_system_ram_available,
        )
      : undefined;
  $: expertChanges = editExpertChanges(editExpertState);
  $: editNote =
    settings.task === 'edit'
      ? editStartNote({
          blockReason: editBlockReason || editPlanNote || '',
          canChooseRuntime: !editRuntime && Boolean(editingDevice) && editSupported,
          model: editModel,
          capabilities: snapshot.capabilities,
          device: editingDevice,
          expert: editExpertState,
          overMinimum: editOverMinimum,
          sizeShown: editSizeShown,
          recommendedSize: editRecommended,
          sysState: editSysState,
        })
      : null;
  let debouncedEditPrompt = editPrompt;
  let lastEditPrompt = editPrompt;
  let editPromptTimer: ReturnType<typeof setTimeout> | undefined;
  $: if (editPrompt !== lastEditPrompt) {
    lastEditPrompt = editPrompt;
    clearTimeout(editPromptTimer);
    const nextPrompt = editPrompt;
    editPromptTimer = setTimeout(() => {
      debouncedEditPrompt = nextPrompt;
      editPromptTimer = undefined;
    }, 600);
  }
  onDestroy(() => {
    clearTimeout(editPromptTimer);
  });
  $: editKindHint =
    settings.task === 'edit'
      ? editHint({
          enabled: Boolean(settings.suggestions),
          instruction: debouncedEditPrompt,
          kinds: snapshot.edit.edit_kinds,
          models: snapshot.edit.models,
          currentModel: editModel,
          capabilities: snapshot.capabilities,
          device: editingDevice,
          quickFor: (candidate) =>
            editRunsQuick(
              settings,
              candidate,
              snapshot.edit.addons,
              snapshot.engine?.features ?? [],
            ),
        })
      : null;
  $: facts = mediaFacts(selectedMedia);
  $: hasEditMask = engineFeatures.includes('edit_mask');
  $: hasEditRefs = engineFeatures.includes('edit_references');
  $: editRefModelLimit =
    editModel && editModel.model_id !== '__custom__' ? (editModel.max_references ?? 0) : 0;
  $: whatToChangeTip = (() => {
    const parts = ['Say what should change, in plain words. Examples has prompts to start from.'];
    if (hasEditMask) {
      parts.push(
        'Paint mask… limits the edit to the part you paint. The rest of the photo stays exactly as it is, at its full size. Without a mask the edit covers the whole photo, at the Edit size.',
      );
    }
    if (hasEditRefs && editModel) {
      const name =
        editModel.model_id === '__custom__'
          ? 'Your own model'
          : editFamilyLabel(editModel.family) || editModel.name.split(' · ')[0];
      if (editRefModelLimit > 0) {
        parts.push(
          `Reference adds an image the edit can take things from, like a sky, a jacket or a look. The photo is image 1 and the references are image 2 and up: name them like that in the prompt. ${name} takes ${editRefModelLimit}.`,
        );
      } else {
        const refFamilies = Array.from(
          new Set(
            snapshot.edit.models
              .filter((candidate) => (candidate.max_references ?? 0) > 0)
              .map((candidate) => editFamilyLabel(candidate.family)),
          ),
        );
        const refList =
          refFamilies.length > 1
            ? `${refFamilies.slice(0, -1).join(', ')} and ${refFamilies.at(-1)} do.`
            : refFamilies.length === 1
              ? `${refFamilies[0]} does.`
              : '';
        parts.push(`${name} takes no reference images.${refList ? ` ${refList}` : ''}`);
      }
    }
    if (hasEditMask && hasEditRefs) {
      parts.push(
        'With several photos selected, each uses its own mask and all use the same references.',
      );
    } else if (hasEditMask) {
      parts.push('With several photos selected, each uses its own mask.');
    } else if (hasEditRefs) {
      parts.push('With several photos selected, all use the same references.');
    }
    return parts.join('\n\n');
  })();
  $: editMaskSofter = Boolean(
    settings.task === 'edit' &&
    editMasked &&
    editMaskBounds &&
    Math.max(
      editMaskBounds.right - editMaskBounds.left,
      editMaskBounds.bottom - editMaskBounds.top,
    ) >
      editSizeShown * EDIT_MASK_SOFTER_RATIO,
  );

  $: taskTip =
    selectedMedia?.kind === 'video' || settings.task === 'video'
      ? 'Upscale & restore enlarges videos, cleans them up, or both. Edit is for photos.'
      : 'Upscale & restore enlarges photos and artwork, cleans them up, or both. Edit changes a photo from a written prompt.';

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
    if (stage.kind === 'audio_denoise') return 'Audio noise';
    return stage.label;
  }

  function stageNeedsUser(stage: PlanStage): boolean {
    if (stage.custom !== undefined) return true;
    const targets = stageTargets(stage);
    const target = stagePrimaryTarget(stage);
    if (
      settings.task === 'edit' &&
      stage.kind === 'edit' &&
      target &&
      editModel?.terms_acceptance_required &&
      (!termsAccepted[target.model_id] || stage.installed)
    ) {
      return true;
    }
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
    void termsAccepted,
    plan.filter((stage) => stageNeedsUser(stage)));

  const qualityTipPhoto =
    "Quick and Best are starting points. They choose the upscaler, and the model of each ticked fix that has more than one; a fix with a single model uses it either way. Quick takes faster models, Best slower and more careful ones. You can change one step's model in its row: that holds for this job until you press Quick or Best again, and the row is marked. For a video, Quick and Best go back to a frame-by-frame model.";
  $: lightningMissing = editSpeed === 'lightning' && editAddon && !editAddon.installed;
  $: addonDownload = lightningMissing && editAddon ? formatBytes(editAddon.total_size_bytes) : '';
  $: bestSteps = settings.edit_steps || editModel?.default_steps || 40;
  $: editLightningTipText = [
    `Lightning runs the edit in ${editAddon?.default_steps ?? 4} steps with a small add-on instead of ${editModel?.default_steps ?? 40}, which is several times faster.`,
    editingDevice?.id === 'mps'
      ? 'On a 16 GB M1 Pro Mac at 512 px, an edit takes about 2.3 minutes with Lightning and 20.6 without it.'
      : editingDevice && !editingDevice.is_integrated
        ? 'On a 16 GB graphics card, an edit takes about 24 seconds with Lightning and 161 without it.'
        : '',
    'Colour and style changes match well, and removing an object or replacing a background follows the prompt better with Lightning off.',
    addonDownload ? `The first Lightning edit downloads ${addonDownload}.` : '',
  ]
    .filter(Boolean)
    .join(' ');
  $: costTime = timeText(startAnswer, {
    form: 'line',
    count: costCount,
    kind: settings.task === 'edit' ? 'edits' : 'photos',
    deviceName: activeDevice?.name,
    modelName: (id) => modelDisplayName(snapshot, id, true),
  });
  $: costTitle =
    estimateScope && $measurementOutcome?.scope === JSON.stringify(estimateScope)
      ? partialMeasurement($measurementOutcome.progress, (id) =>
          modelDisplayName(snapshot, id, true),
        ) || costTime.title
      : costTime.title;
  $: ownsProbe = Boolean(
    estimateScope &&
    $measurement?.scope === JSON.stringify(estimateScope) &&
    ($measurement.pending ||
      (snapshot.runtime.speed_probe?.state === 'running' &&
        snapshot.runtime.speed_probe.scope_key === $measurement.id)),
  );
  let footCost: HTMLDivElement | undefined;
  let reservedCostHeight = 0;
  let previousCostScope = '';
  let previouslyOwnedProbe = false;
  $: costScopeKey = JSON.stringify(estimateScope);
  $: if (costScopeKey !== previousCostScope) {
    previousCostScope = costScopeKey;
    reservedCostHeight = 0;
  }
  $: if (ownsProbe !== previouslyOwnedProbe) {
    if (ownsProbe && footCost) reservedCostHeight = footCost.getBoundingClientRect().height;
    previouslyOwnedProbe = ownsProbe;
  }
  // An Edit is saved with its instruction and model; Enhance needs only a task.
  $: editInstructionReady = editPrompt.trim().length > 0 && editPrompt.length <= 4000;
  $: thenUpscale = Boolean(settings.then_upscale);
  $: thenScale = settings.then_scale === 3 || settings.then_scale === 4 ? settings.then_scale : 2;
  $: canSave =
    Boolean(settings.task) &&
    (settings.task !== 'edit' || (editInstructionReady && Boolean(editModel)));
  $: saveHint =
    settings.task === 'edit' && !editInstructionReady ? 'Write what to change first.' : '';
  $: displayPlan = withAutoDeinterlace(plan, settings, selectedMedia, temporalHidesSteps);
  $: planSteps =
    sizeResult === 'Invalid size'
      ? planLine(displayPlan, settings, selectedMedia).map((label, index) =>
          displayPlan[index]?.role === 'primary' && displayPlan[index]?.kind === 'upscale'
            ? 'Invalid size'
            : label,
        )
      : planLine(displayPlan, settings, selectedMedia);
  $: unpaintedNote =
    settings.task !== 'edit'
      ? unpaintedStepsNote(
          settings,
          usingTemporalVideo,
          selectedMedia?.kind === 'image' ? paintedSteps(selectedMedia) : [],
        )
      : '';
  $: multiFrameNote = multiFramePhotoNote(selectedMedia);
  $: activeJobMediaId = snapshot.runtime.active_job_id
    ? (snapshot.jobs.find((job) => job.id === snapshot.runtime.active_job_id)?.media_id ?? '')
    : '';
  $: jobForSelected =
    Boolean(snapshot.runtime.active_job_id) &&
    (!activeJobMediaId || selectedMedia?.id === activeJobMediaId);
  $: activePlanMarks =
    runBusy && jobForSelected && !(planState.status === 'loading' && planState.first)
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
  // The list under the Upscaler / Video model row: frame-by-frame upscalers plus photo
  // bundles (Kandinsky ImageSR) for photos and temporal video models (FlashVSR / SeedVR2) for videos.
  $: upscalerListed = !restoring && Boolean(settings.task) && settings.task !== 'edit';
  $: upscalerModels = upscalerListed
    ? libraryModelsForTask([...snapshot.catalog.models], settings.task, settings.content)
    : [];
  $: upscalerModelsWithSoon = upscalerListed
    ? libraryModelsForTask(
        [...snapshot.catalog.models],
        settings.task,
        settings.content,
        undefined,
        'upscale',
        true,
      )
    : [];
  $: photoBundleList =
    upscalerListed && settings.task !== 'video'
      ? listedPhotoModels(snapshot.catalog, settings.task, engineFeatures)
      : [];
  $: photoBundleListWithSoon =
    upscalerListed && settings.task !== 'video'
      ? listedPhotoModels(snapshot.catalog, settings.task, engineFeatures, true)
      : [];
  $: videoBundleList =
    upscalerListed && settings.task === 'video'
      ? videoModelsForJob(snapshot.catalog, 'video', videoTask)
      : [];
  $: videoBundleListWithSoon =
    upscalerListed && settings.task === 'video'
      ? videoModelsForJob(snapshot.catalog, 'video', videoTask, true)
      : [];
  $: photoAvailabilityOptions = (bundle: { model_id: string }) => ({
    plan: photoPlans[bundle.model_id],
    liveAvailableRam: runBusy ? 0 : snapshot.runtime.live_system_ram_available,
  });
  $: availablePhotoBundles = photoBundleList.filter(
    (bundle) =>
      !photoModelUnavailable(
        bundle,
        snapshot.engine,
        snapshot.capabilities,
        settings.device_id,
        photoAvailabilityOptions(bundle),
      ),
  );
  $: presetDevice = (settings.hardware_aware_presets ?? true) ? activeDevice : undefined;
  $: presetKind = (
    activeQuality === 'quick' || activeQuality === 'best' ? activeQuality : 'best'
  ) as 'quick' | 'best';
  $: preferredPhotoBundle = choosePhotoBundleForPreset(
    availablePhotoBundles,
    presetKind,
    presetDevice,
    snapshot.capabilities.system_ram_total,
  );
  $: creativeUnavailableReason =
    photoBundleList.length > 0 && !preferredPhotoBundle
      ? (photoModelUnavailable(
          photoBundleList[0],
          snapshot.engine,
          snapshot.capabilities,
          settings.device_id,
          photoAvailabilityOptions(photoBundleList[0]),
        )?.reason ?? 'Not available on this device.')
      : '';
  $: availableVideoBundles = videoBundleList.filter((model) => !videoAvailable[model.model_id]);
  $: preferredVideoBundle = chooseVideoBundleForPreset(
    availableVideoBundles,
    presetKind,
    presetDevice,
    snapshot.capabilities.system_ram_total,
  );
  $: videoAiUnavailableReason =
    videoBundleList.length > 0 && !preferredVideoBundle
      ? videoUnavailableSummary(videoBundleList, videoAvailable, settings.device_id)
      : '';
  $: methodOffered =
    settings.task === 'video' ? videoBundleList.length > 0 : photoBundleList.length > 0;
  $: methodIsGenerative =
    settings.task === 'video' ? usingTemporalVideo : Boolean(chosenPhotoModel);
  $: nativeUpscaleScale =
    !usingTemporalVideo && !chosenPhotoModel && sizeMaxScale > 1 ? sizeMaxScale : 0;
  $: hardwareDevice = settings.task === 'edit' ? editingDevice : activeDevice;
  $: hardwareInfo = planHardwareDetails(plan, settings, snapshot.capabilities, hardwareDevice);
  $: hardwareTag = hardwareInfo.tag;
  $: hardwareTagTitle = hardwareInfo.title;
  $: hasCustomModels = activeQuality === 'custom' || changedPicks.length > 0;
  $: presetSummaryLeft =
    activeQuality === 'custom'
      ? 'Custom model'
      : changedPicks.length > 0
        ? `${changedPicks.length} custom`
        : '';
  $: contentSelectValue = ['illustration', 'film', 'old_video', 'astro'].includes(settings.content)
    ? settings.content
    : 'photo';
  const presetTip =
    'Quick picks faster models and Best picks slower models with finer detail for upscaling and every ticked fix on this hardware, and you can change any model in its row.';
  const VIDEO_TARGET_RESOLUTIONS = [256, 512, 720, 1080, 1440, 2160] as const;
  $: activeUpscaleModelValue = usingTemporalVideo
    ? (selectedVideoModel?.model_id ?? '')
    : chosenPhotoModel
      ? chosenPhotoModel.model_id
      : (primaryStage?.model?.model_id ??
        (settings.selected_model_id === '__custom__' ? '__custom__' : ''));
  $: activeUpscalePrimaryOptions = upscalerOptions.filter(
    (option) => !isLegacyModel(option.modelId),
  );
  $: activeUpscaleLegacyOptions = upscalerOptions.filter((option) => isLegacyModel(option.modelId));
  function chooseUpscaleModel(value: string): void {
    if (settingsLocked) return;
    if (usingTemporalVideo) {
      const bundle = videoBundleList.find((item) => item.model_id === value);
      if (!bundle || isComingSoon(bundle) || videoAvailable[bundle.model_id]) return;
      pickVideoModel?.(bundle);
      return;
    }
    if (chosenPhotoModel) {
      const bundle = photoBundleList.find((item) => item.model_id === value);
      if (
        !bundle ||
        isComingSoon(bundle) ||
        photoModelUnavailable(
          bundle,
          snapshot.engine,
          snapshot.capabilities,
          settings.device_id,
          photoAvailabilityOptions(bundle),
        )
      ) {
        return;
      }
      pickPhotoModel?.(bundle);
      return;
    }
    const model = upscalerModels.find((item) => item.model_id === value);
    if (!model || isComingSoon(model) || fitFor(model, activeDevice) === 'too_heavy') return;
    pickUpscaler(model);
  }
  function handleUpscaleModelSelect(event: Event): void {
    const select = event.currentTarget as HTMLSelectElement;
    const value = select.value;
    if (value === '__library__') {
      select.value = activeUpscaleModelValue;
      openLibrary('primary');
      return;
    }
    chooseUpscaleModel(value);
  }
  function presetFixModel(
    fix: Exclude<import('./lib/types').FixKind, 'faces'>,
    quality: 'quick' | 'best',
  ): string | undefined {
    return chooseFixModel(
      snapshot,
      fix,
      quality,
      settings.preset_pins,
      presetDevice,
      settings.content,
    )?.model_id;
  }
  let editPickerOpen = false;
  $: if (editPickerOpen && checkEditMemory) checkEditMemory();
  function chooseEditModel(modelId: string): void {
    if (settingsLocked) return;
    const model = snapshot.edit.models.find((candidate) => candidate.model_id === modelId);
    if (
      !model ||
      isComingSoon(model) ||
      (editPreviews
        ? !editPreviews.some((entry) => entry.model_id === modelId && entry.plan)
        : editFitFor(model, snapshot.capabilities, editingDevice) === 'too_heavy')
    ) {
      return;
    }
    updateSettings({ edit_model_id: model.model_id, edit_steps: 0 });
  }
  $: presetUpscalers = (['quick', 'best'] as const).map((quality) =>
    upscalerListed && settings.task
      ? choosePresetModel(
          snapshot,
          settings.task,
          quality,
          settings.content,
          settings.preset_pins,
          'upscale',
          presetDevice,
        )?.model_id
      : undefined,
  );
  $: upscalerOptions = upscalerListed
    ? pickerOptions({
        models: upscalerModels,
        quickId: presetUpscalers[0],
        bestId: presetUpscalers[1],
        chosenId: usingTemporalVideo
          ? ''
          : (primaryStage?.model?.model_id ??
            (settings.selected_model_id === '__custom__'
              ? '__custom__'
              : photoBundleList.length > 0
                ? ''
                : (chosenPhotoModel?.model_id ?? ''))),
        own:
          settings.selected_model_id === '__custom__'
            ? { id: '__custom__', name: primaryName, line: 'Your own file' }
            : chosenPhotoModel && photoBundleList.length === 0
              ? { id: chosenPhotoModel.model_id, name: primaryName, line: 'Labs' }
              : undefined,
        device: activeDevice,
        scale: settings.task === 'upscale' && settings.target_size ? 0 : settings.output_scale,
        limit: upscalerModels.length + 1,
        includeSoon: true,
      })
    : [];
  $: upscalePickerOptions = usingTemporalVideo
    ? bundlePickerOptions(
        videoBundleListWithSoon,
        selectedVideoModel?.model_id ?? '',
        (bundle) => videoAvailable[bundle.model_id],
      )
    : chosenPhotoModel
      ? bundlePickerOptions(photoBundleListWithSoon, chosenPhotoModel.model_id, (bundle) =>
          photoModelUnavailable(
            bundle,
            snapshot.engine,
            snapshot.capabilities,
            settings.device_id,
            photoAvailabilityOptions(bundle),
          ),
        )
      : pickerOptions({
          models: upscalerModelsWithSoon.filter(
            (model) =>
              !isLegacyModel(model.model_id) ||
              model.model_id === primaryStage?.model?.model_id ||
              isComingSoon(model),
          ),
          quickId: presetUpscalers[0],
          bestId: presetUpscalers[1],
          chosenId:
            primaryStage?.model?.model_id ??
            (settings.selected_model_id === '__custom__' ? '__custom__' : ''),
          own:
            settings.selected_model_id === '__custom__'
              ? { id: '__custom__', name: primaryName, line: 'Your own file' }
              : undefined,
          device: activeDevice,
          scale: settings.task === 'upscale' && settings.target_size ? 0 : settings.output_scale,
          includeSoon: true,
        });
  $: upscaleModelCount = usingTemporalVideo
    ? available(videoBundleList).length
    : chosenPhotoModel
      ? available(photoBundleList).length
      : available(upscalerModels).length;
  $: editPickerOptions = editModelPickerOptions(
    snapshot.edit.models,
    settings.edit_model_id === '__custom__' ? '__custom__' : (editModel?.model_id ?? ''),
    snapshot.capabilities,
    editingDevice,
    settings.edit_model_id === '__custom__' && snapshot.edit.custom_model
      ? { id: '__custom__', name: snapshot.edit.custom_model.name, line: 'Your own file' }
      : undefined,
    editPreviews,
  );
  $: editModelCount = available(snapshot.edit.models).length;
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
  $: upscaleStageDownload = primaryStage
    ? stageTargets(primaryStage)
        .map((entry) => downloadMap.get(entry.model_id))
        .find(Boolean)
    : usingTemporalVideo && selectedVideoModel
      ? downloadMap.get(selectedVideoModel.model_id)
      : selectedModel
        ? downloadMap.get(selectedModel.model_id)
        : undefined;
  $: upscaleModelNote = (() => {
    if (usingTemporalVideo && selectedVideoModel) {
      return [
        'Several frames at once',
        'Labs',
        selectedVideoModel.installed
          ? 'Installed'
          : upscaleStageDownload
            ? ''
            : `${formatBytes(selectedVideoModel.total_size_bytes)} download`,
        temporalUnavailableReason,
      ]
        .filter(Boolean)
        .join(' · ');
    }
    if (chosenPhotoModel) {
      return [
        'Invents fine texture',
        'Labs',
        chosenPhotoModel.installed
          ? 'Installed'
          : upscaleStageDownload
            ? ''
            : `${formatBytes(chosenPhotoModel.total_size_bytes)} download`,
        photoModelReason || photoModelPlanNote(photoPlans[chosenPhotoModel.model_id]),
      ]
        .filter(Boolean)
        .join(' · ');
    }
    if (primaryStage?.model) {
      const fit = shownFit(primaryStage.model, activeDevice, snapshot.capabilities.devices);
      return [
        upscalerPick ? 'Chosen by you' : '',
        primaryStage.model.support_tier === 'labs' ? 'Labs' : '',
        primaryStage.model.commercial_use_allowed === false ? 'Non-commercial' : '',
        fit === 'heavy' || fit === 'too_heavy' ? FIT_LABELS[fit] : '',
        primaryStage.model.installed
          ? 'Installed'
          : upscaleStageDownload
            ? ''
            : `${formatBytes(primaryStage.model.size_bytes)} download`,
        mayBeUnstable(primaryStage.model)
          ? 'Can add artifacts to sharp pictures and line art.'
          : '',
      ]
        .filter(Boolean)
        .join(' · ');
    }
    return '';
  })();
  function openUpscaleLibrary(): void {
    const selectId = usingTemporalVideo
      ? selectedVideoModel?.model_id
      : chosenPhotoModel
        ? chosenPhotoModel.model_id
        : primaryStage?.model?.model_id;
    openLibrary('primary', undefined, selectId);
  }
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
    settings.task === 'video' && !temporalHidesSteps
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
  $: diagnosisSupported = Boolean(snapshot.engine?.features.includes('diagnosis'));
  $: autoRecipeDisabled = settingsLocked || runBusy || !selectedMedia;
  $: autoRecipeTitle = settingsLocked
    ? lockedTitle
    : runBusy
      ? 'Available when the queue is done.'
      : !selectedMedia
        ? 'Open a photo or video first.'
        : selectedMedia.kind === 'video'
          ? 'Inspect this video and suggest fixes'
          : 'Inspect this photo and suggest fixes';

  async function onAutoRecipeClick(): Promise<void> {
    if (autoRecipeDisabled || !selectedMedia) return;
    suggestionRows?.triggerAutoRecipe(selectedMedia.id);
  }

  function onSaveCustomRecipe(): void {
    recipesOpen = true;
    void openRecipeEditor();
  }

  $: upscaleDimsText = (() => {
    const out = sizeResult
      ? `${usingTemporalVideo ? outputDimensions.split(' · ')[0] : sizeResult}${
          outputFps !== null && outputFps !== fps ? ` · ${Number(outputFps.toFixed(3))} fps` : ''
        }${slowLength ? ` · ${slowLength}` : ''}`
      : '';
    if (selectedMedia && selectedMedia.width > 0 && selectedMedia.height > 0 && out && !restoring) {
      return `${selectedMedia.width}×${selectedMedia.height} → ${out}`;
    }
    return out || facts;
  })();

  const MOTION_FIX_IDS = ['stabilise', 'deflicker'] as const;
  const AUDIO_FIX_IDS = ['audio_denoise'] as const;
  const VIDEO_CLEANUP_EXCLUDE = ['stabilise', 'deflicker', 'audio_denoise'] as const;

  function scrollCues(node: HTMLElement): { destroy(): void } {
    const keepInline = (): void => {
      if (node.scrollLeft !== 0) node.scrollLeft = 0;
    };
    if (typeof CSS !== 'undefined' && CSS.supports?.('container-type', 'scroll-state')) {
      node.addEventListener('scroll', keepInline, { passive: true });
      return {
        destroy() {
          node.removeEventListener('scroll', keepInline);
        },
      };
    }
    const update = (): void => {
      keepInline();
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

<aside
  class="enhance-pane pane"
  aria-label={$t('shell.enhance.paneAria')}
  class:compact-hidden={page !== 'enhance'}
>
  <div class="pane-heading" data-tauri-drag-region>
    <h1 data-tauri-drag-region>{$t('shell.enhance.heading')}</h1>
    <div class="pane-heading-end" data-tauri-drag-region>
      <span class="pane-heading-status" data-tauri-drag-region>
        {#if movingModels}
          <span data-tauri-drag-region>{$t('shell.enhance.movingModels')}</span>
        {:else if settingsLocked && lockLineShown}
          <span data-tauri-drag-region class="pane-heading-lock" title={lockedTitle}>
            {$t('shell.enhance.lockedWhileRunning')}
          </span>
        {:else if facts}
          <span data-tauri-drag-region class="pane-heading-facts" title={facts}>{facts}</span>
        {:else}
          <span data-tauri-drag-region class="pane-heading-placeholder" aria-hidden="true">
            &nbsp;
          </span>
        {/if}
      </span>
      {#if !compactLayout}
        <button
          type="button"
          class="icon-button top-settings-btn"
          aria-label={$t('shell.settingsButtonAria')}
          aria-keyshortcuts={detectPlatform() === 'macos' ? 'Meta+,' : 'Control+,'}
          title={detectPlatform() === 'macos'
            ? $t('shell.settingsButtonTitleMac')
            : $t('shell.settingsButtonTitleOther')}
          on:click={() => openSettings('general')}
        >
          <svg
            aria-hidden="true"
            xmlns="http://www.w3.org/2000/svg"
            width="15"
            height="15"
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            stroke-width="1.8"
            stroke-linecap="round"
            stroke-linejoin="round"
          >
            <circle cx="12" cy="12" r="3" /><path
              d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 1 1-4 0v-.09a1.65 1.65 0 0 0-1-1.51 1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 1 1 0-4h.09a1.65 1.65 0 0 0 1.51-1 1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06a1.65 1.65 0 0 0 1.82.33h.08a1.65 1.65 0 0 0 1-1.51V3a2 2 0 1 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82v.08a1.65 1.65 0 0 0 1.51 1H21a2 2 0 1 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1Z"
            />
          </svg>
        </button>
      {/if}
    </div>
  </div>
  <!-- Locked: the header says so once, and the dimmed controls show the rest. Screen readers
       hear the explanation when the lock starts, and it describes the settings region. -->
  {#if settingsLocked}<span id="settings-lock-reason" class="visually-hidden" role="status">
      {lockReason}
    </span>{/if}
  <!-- svelte-ignore a11y_no_noninteractive_tabindex -->
  <div
    bind:this={inspectorScroll}
    use:scrollCues
    class="inspector-scroll"
    role="region"
    tabindex="0"
    aria-label={$t('shell.enhance.regionAria')}
    aria-describedby={settingsLocked ? 'settings-lock-reason' : undefined}
  >
    <fieldset
      class="processing-settings"
      disabled={settingsLocked}
      aria-label="Processing settings"
    >
      <section class="control-section top-section">
        <div class="panel-row">
          <div class="panel-key">
            <span class="panel-label">Task</span><HelpTip label="Task" text={taskTip} />
          </div>
          <div class="seg-inline task-switch" role="radiogroup" aria-label="Task">
            <button
              type="button"
              role="radio"
              aria-checked={Boolean(settings.task) && settings.task !== 'edit'}
              tabindex={settings.task === 'edit' ? -1 : 0}
              class:active={Boolean(settings.task) && settings.task !== 'edit'}
              on:keydown={radioGroupKeydown}
              on:click={() => {
                // A video has this one task; pressing it again must not reset the setup.
                if (settings.task !== 'video')
                  setTask(
                    settings.output_scale === 1 &&
                      !photoModelRunsAt1x(photoModel(snapshot, settings.selected_model_id))
                      ? 'denoise'
                      : 'upscale',
                  );
              }}
            >
              Upscale & restore
            </button>
            <button
              type="button"
              role="radio"
              aria-checked={settings.task === 'edit'}
              tabindex={settings.task === 'edit' ? 0 : -1}
              disabled={selectedMedia?.kind === 'video'}
              class:active={settings.task === 'edit'}
              on:keydown={radioGroupKeydown}
              on:click={() => setTask('edit')}
            >
              Edit
            </button>
          </div>
        </div>
        {#if scopeSwitchShown}
          <div class="panel-row scope-row">
            <div class="panel-key">
              <span class="panel-label" id="scope-label">Applies to</span><HelpTip
                label="Applies to"
                text={scopeTip}
              />
            </div>
            <div class="seg-inline scope-switch" role="radiogroup" aria-labelledby="scope-label">
              <button
                type="button"
                role="radio"
                aria-checked={!hasOwnSettings}
                tabindex={!hasOwnSettings ? 0 : -1}
                class:active={!hasOwnSettings}
                title={dropOwnTitle}
                on:keydown={radioGroupKeydown}
                on:click={() => setMediaScope?.('all')}
              >
                {scopeLabels.all}
              </button><button
                type="button"
                role="radio"
                aria-checked={hasOwnSettings}
                tabindex={hasOwnSettings ? 0 : -1}
                class:active={hasOwnSettings}
                on:keydown={radioGroupKeydown}
                on:click={() => setMediaScope?.('one')}
              >
                {scopeLabels.one}
              </button>
            </div>
          </div>
        {/if}
        {#if settings.task}
          <div
            class="recipe-bar"
            class:single={settings.task === 'edit' || !settings.suggestions || !diagnosisSupported}
          >
            <Popover
              bind:open={recipesOpen}
              align="left"
              label="Recipes"
              width={260}
              triggerClass="button compact recipe-bar-btn recipes-trigger"
              disabled={settingsLocked}
              let:close
            >
              <svelte:fragment slot="trigger">
                <span>Recipes</span><svg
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
                scopeHead={hasOwnSettings && settings.task !== 'edit'
                  ? selectedMedia?.kind === 'video'
                    ? 'For this video'
                    : 'For this photo'
                  : ''}
                onClose={() => close(false)}
              />
            </Popover>
            {#if settings.task !== 'edit' && settings.suggestions && diagnosisSupported}
              <button
                type="button"
                class="button compact auto-recipe-btn"
                disabled={autoRecipeDisabled}
                title={autoRecipeTitle}
                on:click={() => void onAutoRecipeClick()}
              >
                <svg
                  aria-hidden="true"
                  xmlns="http://www.w3.org/2000/svg"
                  width="13"
                  height="13"
                  viewBox="0 0 24 24"
                  fill="none"
                  stroke="currentColor"
                  stroke-width="2"
                  stroke-linecap="round"
                  stroke-linejoin="round"
                >
                  <path d="M4 8h16M4 16h16" /><circle
                    cx="9"
                    cy="8"
                    r="2.4"
                    fill="var(--panel)"
                  /><circle cx="15" cy="16" r="2.4" fill="var(--panel)" />
                </svg>
                <span>Suggest</span>
              </button>
            {/if}
          </div>
        {/if}
        {#if settings.task && settings.task !== 'edit'}
          <div class="preset-block">
            <div class="panel-row">
              <div class="panel-key">
                <span class="panel-label" id="preset-label">Preset</span><HelpTip
                  label="Preset"
                  text={presetTip}
                />
              </div>
              <div
                class="seg-inline preset-switch"
                role="radiogroup"
                aria-labelledby="preset-label"
              >
                {#each ['quick', 'best'] as quality}<button
                    type="button"
                    role="radio"
                    class:active={activeQuality === quality}
                    aria-checked={activeQuality === quality}
                    tabindex={activeQuality === quality ||
                    (activeQuality !== 'best' && quality === 'quick')
                      ? 0
                      : -1}
                    disabled={!settings.task}
                    title={`${qualityBlurb(quality as 'quick' | 'best')}${(quality === 'quick' ? quickDownload : bestDownload) ? ` · ${quality === 'quick' ? quickDownload : bestDownload}` : ''}`}
                    on:keydown={radioGroupKeydown}
                    on:click={() => applyPreset(quality as 'quick' | 'best')}
                  >
                    {quality === 'quick' ? 'Quick' : 'Best'}
                  </button>{/each}
              </div>
            </div>
            <div class="preset-meta">
              <span
                class="preset-meta-copy"
                title={activeQuality === 'custom'
                  ? chosenTitle
                  : changedPicks.length > 0
                    ? changedTitle
                    : undefined}
              >
                {#if presetSummaryLeft}<span>
                    {presetSummaryLeft}
                  </span>{/if}{#if hasCustomModels}<button
                    type="button"
                    class="link-button preset-reset-btn"
                    aria-label="Reset custom models to preset"
                    title={activeQuality === 'custom'
                      ? 'Switch back to automatic preset models'
                      : `Back to ${qualityName}'s models`}
                    on:click={() =>
                      activeQuality === 'custom' ? applyPreset('best') : resetPicks()}
                  >
                    Reset
                  </button>{/if}
              </span>
              {#if hardwareTag}<span class="preset-meta-hw" title={hardwareTagTitle}>
                  {hardwareTag}
                </span>{/if}
            </div>
          </div>
          {#if settings.suggestions && diagnosisSupported}<SuggestionRows
              bind:this={suggestionRows}
              card={true}
              onSaveRecipe={onSaveCustomRecipe}
              onMakePhotoPreset={async () => {
                const code = snapshot.runtime.autopilot?.reason?.code;
                const wasGenerative = methodIsGenerative;
                if (wasGenerative) {
                  setUpscaleMethod?.('faithful', true);
                }
                if (code === 'not_photo') {
                  setContent('photo', true);
                }
                if (code === 'size') {
                  setSize(4);
                }
                if (!wasGenerative && (code === 'quality' || code === 'main_model')) {
                  if (activeQuality === 'custom') applyPreset('best', true);
                  else if (changedPicks.length > 0) resetPicks();
                  else applyPreset(presetKind);
                }
              }}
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
              {suggestionCost}
              previewOffered={patchLink === 'photo'}
              previewing={suggestionPreviewing}
              preview={previewSuggestion}
              dismiss={dismissSuggestion}
              {loadSpeeds}
              {updateSettings}
              {radioGroupKeydown}
            />{/if}
        {/if}
      </section>

      {#if settings.task}
        {#if settings.task === 'edit'}
          <section class="control-section" aria-label="Edit prompt">
            <div class="panel-head eyebrow-row">
              <span class="panel-head-key">
                <span class="panel-head-title">What to change</span><HelpTip
                  label="What to change"
                  text={whatToChangeTip}
                />
              </span>
              {#if promptExamples.length > 0}
                <Popover
                  bind:open={examplesOpen}
                  label="Prompt examples"
                  width={296}
                  triggerClass="button compact edit-prompts-btn"
                  disabled={settingsLocked}
                  let:close
                >
                  <svelte:fragment slot="trigger">
                    <span>Examples</span><svg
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
                  <PromptExamples
                    examples={promptExamples}
                    textarea={promptField}
                    value={editPrompt}
                    referenceFirst={Boolean(editReferences?.length)}
                    onClose={() => close(false)}
                  />
                </Popover>
              {/if}
            </div>
            <EditComposer
              bind:value={editPrompt}
              bind:field={promptField}
              features={engineFeatures}
              model={editModel}
              references={editReferences ?? []}
              limit={editRefModelLimit}
              photo={selectedMedia?.kind === 'image' ? selectedMedia : undefined}
              several={Boolean(editSeveral)}
              batchCount={editBatchCount ?? 0}
              paintedCount={editPaintedCount ?? 0}
              masked={Boolean(editMasked)}
              painting={Boolean(editMaskPainting)}
              locked={settingsLocked}
              paintClosed={paintClosedHere}
              dropCount={editDropCount ?? 0}
              dropping={Boolean(editDropping)}
              paintMask={() => paintEditMask?.()}
              clearMask={() => clearEditMask?.()}
              showMask={(on) => showEditMask?.(on)}
              addReferences={() => addEditReferences?.()}
              removeReferences={(ids) => removeEditReferences?.(ids)}
            />
            {#if editSpeed !== null}
              <div class="edit-lightning-row">
                <div class="edit-lightning-key">
                  <label class="panel-label" for="edit-lightning">Lightning</label><HelpTip
                    label="Lightning"
                    text={editLightningTipText}
                  />
                  <span class="edit-lightning-meta">
                    {editSpeed === 'lightning'
                      ? `${editAddon?.default_steps ?? 4} steps${addonDownload ? ` · ${addonDownload} download` : ''}`
                      : `${bestSteps} steps`}
                  </span>
                </div>
                <input
                  id="edit-lightning"
                  class="switch"
                  type="checkbox"
                  role="switch"
                  checked={editSpeed === 'lightning'}
                  disabled={settingsLocked}
                  title={editSpeed === 'lightning'
                    ? `${editAddon?.default_steps ?? 4} steps${addonDownload ? ` · ${addonDownload} download` : ''}`
                    : `${bestSteps} steps`}
                  on:change={(event) =>
                    updateSettings({
                      edit_speed: event.currentTarget.checked ? 'lightning' : 'full',
                    })}
                />
              </div>
            {:else if editModel?.fast_steps}
              {@const fastOn = settings.edit_steps === editModel.fast_steps}
              <div class="edit-lightning-row">
                <div class="edit-lightning-key">
                  <label class="panel-label" for="edit-fast">Fast</label><HelpTip
                    label="Fast"
                    text={`Fast runs ${editModel.fast_steps} steps instead of ${editModel.default_steps}, cutting edit time by about 30% with slight detail softening.`}
                  />
                  <span class="edit-lightning-meta">
                    {fastOn ? `${editModel.fast_steps} steps` : `${bestSteps} steps`}
                  </span>
                </div>
                <input
                  id="edit-fast"
                  class="switch"
                  type="checkbox"
                  role="switch"
                  checked={fastOn}
                  disabled={settingsLocked}
                  title={fastOn ? `${editModel.fast_steps} steps` : `${bestSteps} steps`}
                  on:change={(event) =>
                    updateSettings({
                      edit_steps: event.currentTarget.checked ? editModel.fast_steps : 0,
                    })}
                />
              </div>
            {/if}
            <div class="panel-row edit-after-row">
              <div class="panel-key">
                <span class="panel-label">After</span><HelpTip
                  label="After"
                  text="Each edited photo is upscaled straight after its edit, with the settings of the Upscale & restore task and the size chosen here. The edit itself is saved too."
                />
              </div>
              <div class="edit-after-control">
                <label
                  class="fix-check edit-after-check"
                  class:disabled={settingsLocked}
                  title={settingsLocked ? lockReason : undefined}
                >
                  <input
                    type="checkbox"
                    checked={thenUpscale}
                    disabled={settingsLocked}
                    on:change={(event) =>
                      updateSettings({
                        then_upscale: event.currentTarget.checked,
                        then_scale: thenScale,
                      })}
                  /><span>Upscale the result</span>
                </label>
                <select
                  class="edit-after-scale"
                  aria-label="Upscale size after edit"
                  value={String(thenScale)}
                  disabled={settingsLocked}
                  title={settingsLocked ? lockReason : undefined}
                  on:change={(event) =>
                    updateSettings({
                      then_scale: Number(event.currentTarget.value),
                    })}
                >
                  <option value="2">2×</option>
                  <option value="3">3×</option>
                  <option value="4">4×</option>
                </select>
              </div>
            </div>
          </section>
        {/if}

        {#if settings.task !== 'edit'}
          <section class="control-section" aria-label="Upscale">
            <div class="panel-head">
              <span class="panel-head-title">Upscale</span>
              {#if upscaleDimsText}<span
                  class="panel-head-value field-value"
                  title={upscaleDimsText}
                >
                  {upscaleDimsText}
                </span>{/if}
            </div>
            {#if methodOffered}
              <div class="panel-row">
                <div class="panel-key">
                  <span class="panel-label" id="method-label">Method</span><HelpTip
                    label="Method"
                    text={settings.task === 'video'
                      ? 'Per frame runs fast frame-by-frame models with all Motion and Clean up tools. Video AI runs multi-frame models that keep detail steadier in motion.'
                      : 'Faithful keeps original structure with fast classical models, and Redraw runs Kandinsky ImageSR 2.0 (Labs) to invent fine hair, skin, and fabric texture.'}
                  />
                </div>
                <div
                  class="seg-inline method-switch"
                  role="radiogroup"
                  aria-labelledby="method-label"
                >
                  <button
                    type="button"
                    role="radio"
                    aria-checked={!methodIsGenerative}
                    tabindex={!methodIsGenerative ? 0 : -1}
                    class:active={!methodIsGenerative}
                    title={settings.task === 'video'
                      ? 'Frame-by-frame upscaling with all motion and clean-up tools'
                      : 'Faithful classical upscaling that preserves original structure'}
                    on:keydown={radioGroupKeydown}
                    on:click={() =>
                      setUpscaleMethod ? setUpscaleMethod('faithful') : applyPreset(presetKind)}
                  >
                    {settings.task === 'video' ? 'Per frame' : 'Faithful'}
                  </button><button
                    type="button"
                    role="radio"
                    aria-checked={methodIsGenerative}
                    tabindex={methodIsGenerative ? 0 : -1}
                    class:active={methodIsGenerative}
                    class:active-accent={methodIsGenerative}
                    disabled={settings.task === 'video'
                      ? !preferredVideoBundle && !usingTemporalVideo
                      : !preferredPhotoBundle && !chosenPhotoModel}
                    title={settings.task === 'video'
                      ? videoAiUnavailableReason ||
                        'Multi-frame temporal video (FlashVSR v1.1 / SeedVR2 · Labs)'
                      : creativeUnavailableReason ||
                        'Kandinsky ImageSR 2.0 (Labs): redraws fine texture and detail'}
                    on:keydown={radioGroupKeydown}
                    on:click={() => {
                      if (setUpscaleMethod) setUpscaleMethod('generative');
                      else if (settings.task === 'video' && preferredVideoBundle)
                        pickVideoModel?.(preferredVideoBundle);
                      else if (preferredPhotoBundle) pickPhotoModel?.(preferredPhotoBundle);
                    }}
                  >
                    Redraw
                  </button>
                </div>
              </div>
            {/if}
            {#if !methodIsGenerative}
              <div
                class="panel-row"
                title={contentDisabledBySame
                  ? 'Content chooses the upscaler. Nothing is enlarged at Same size.'
                  : contentAuto && contentAutoReason
                    ? `Auto-detected: ${contentAutoReason}`
                    : undefined}
              >
                <div class="panel-key">
                  <label class="panel-label" for="upscale-content">Content</label><HelpTip
                    label="Content"
                    text={settings.task === 'video'
                      ? 'Guessed from the clip. Video is for camera footage, Animation for drawings and cartoons, Film keeps grain on scanned reels, and Old video handles interlaced TV and VHS.'
                      : 'Guessed from the image. Photo is for camera pictures, Illustration for drawings, anime, and comics, Film keeps grain on scans, and Old video handles VHS and SD captures. Astro is for pictures of the night sky from a telescope or a tracked camera, and keeps stars round and faint detail real.'}
                  />
                </div>
                <select
                  id="upscale-content"
                  class="upscale-content-select"
                  value={contentSelectValue}
                  disabled={contentDisabledBySame}
                  title={contentDisabledBySame
                    ? 'Content chooses the upscaler. Nothing is enlarged at Same size.'
                    : contentAuto && contentAutoReason
                      ? `Auto-detected: ${contentAutoReason}`
                      : undefined}
                  on:change={(event) =>
                    setContent(event.currentTarget.value as typeof settings.content)}
                >
                  <option value="photo">
                    {settings.task === 'video' ? 'Video' : 'Photo'}{contentAuto &&
                    contentSelectValue === 'photo'
                      ? ' (Auto)'
                      : ''}
                  </option>
                  <option value="illustration">
                    {settings.task === 'video' ? 'Animation' : 'Illustration'}{contentAuto &&
                    contentSelectValue === 'illustration'
                      ? ' (Auto)'
                      : ''}
                  </option>
                  <option value="film">
                    Film{contentAuto && contentSelectValue === 'film' ? ' (Auto)' : ''}
                  </option>
                  <option value="old_video">
                    Old video{contentAuto && contentSelectValue === 'old_video' ? ' (Auto)' : ''}
                  </option>
                  {#if astroListed}
                    <option
                      value="astro"
                      disabled={!astroAvailable && contentSelectValue !== 'astro'}
                      title={!astroAvailable ? 'Coming in an update.' : undefined}
                    >
                      {!astroAvailable
                        ? 'Astro · soon'
                        : `Astro${contentAuto && contentSelectValue === 'astro' ? ' (Auto)' : ''}`}
                    </option>
                  {/if}
                </select>
              </div>
            {/if}
            {#if fitsStretchShown}
              <div class="panel-row">
                <div class="panel-key">
                  <span class="panel-label" id="stretch-label">Stretch</span><HelpTip
                    label="Stretch"
                    text="A FITS file from a stacking program is usually linear and looks almost black. Automatic brightens it for the screen and for PNG, TIFF and JPEG results. A FITS result always keeps the original values. Choose None for a file that is already stretched."
                  />
                </div>
                <div
                  class="seg-inline stretch-switch"
                  role="radiogroup"
                  aria-labelledby="stretch-label"
                >
                  <button
                    type="button"
                    role="radio"
                    aria-checked={fitsStretchValue === 'auto'}
                    tabindex={fitsStretchValue === 'auto' ? 0 : -1}
                    class:active={fitsStretchValue === 'auto'}
                    on:keydown={radioGroupKeydown}
                    on:click={() => updateSettings({ fits_stretch: 'auto' })}
                  >
                    Automatic
                  </button><button
                    type="button"
                    role="radio"
                    aria-checked={fitsStretchValue === 'none'}
                    tabindex={fitsStretchValue === 'none' ? 0 : -1}
                    class:active={fitsStretchValue === 'none'}
                    on:keydown={radioGroupKeydown}
                    on:click={() => updateSettings({ fits_stretch: 'none' })}
                  >
                    None
                  </button>
                </div>
              </div>
            {/if}
            <div class="panel-row">
              <div class="panel-key">
                <span class="panel-label" id="size-label">Size</span><HelpTip
                  label="Size"
                  text={usingTemporalVideo
                    ? `Smaller output needs less time and memory, so try 256p or 512p first.${flashVideo ? ' Above 4×, FlashVSR runs at 4× and resizes the rest.' : ''}`
                    : settings.task === 'video'
                      ? sizeMaxScale === 2
                        ? 'Same keeps the resolution and runs only your ticked tools. 2× enlarges at its native 2× scale after clean-up.'
                        : `Same keeps the resolution and runs only your ticked tools. 2× to ${sizeMaxScale}× enlarges after clean-up, where smaller scales resize down from ${sizeMaxScale}×.`
                      : `${
                          chosenPhotoModel
                            ? 'Same redraws the photo with finer detail at its current pixel size. 2× and 4× enlarge it, and 3× runs at 4× then resizes down.'
                            : sizeMaxScale === 2
                              ? 'Same keeps the pixel size and runs only your ticked tools. 2× enlarges at its native 2× scale after clean-up.'
                              : `Same keeps the pixel size and runs only your ticked tools. 2× to ${sizeMaxScale}× enlarges after clean-up, where the model runs at its native ${sizeMaxScale}× scale and resizes smaller choices down.`
                        }${customOffered ? customTip : ''}`}
                />
              </div>
              {#if temporalHidesSteps}
                {@const targetOn = (settings.video_target_resolution ?? 0) > 0}
                {@const activeVideoScale = Math.min(4, Math.max(2, settings.output_scale))}
                <div
                  class="seg-inline size-switch video-size-switch"
                  role="radiogroup"
                  aria-labelledby="size-label"
                >
                  {#each [2, 3, 4] as const as scale (scale)}{@const active =
                      !targetOn && activeVideoScale === scale}<button
                      type="button"
                      role="radio"
                      aria-checked={active}
                      tabindex={active ? 0 : -1}
                      class:active
                      title={selectedMedia && selectedMedia.width > 0 && selectedMedia.height > 0
                        ? `${scale}× · ${selectedMedia.width * scale} × ${selectedMedia.height * scale}`
                        : `${scale}×`}
                      on:keydown={radioGroupKeydown}
                      on:click={() =>
                        updateSettings({
                          output_scale: scale,
                          video_target_resolution: 0,
                        })}
                    >
                      {scale}×
                    </button>{/each}<Popover
                    label="Target resolution"
                    width={244}
                    triggerClass={targetOn ? 'active' : ''}
                    triggerTitle="Pick a shorter-edge target resolution"
                    triggerRole="radio"
                    triggerChecked={targetOn}
                    triggerTabIndex={targetOn ? 0 : -1}
                    triggerKeydown={radioGroupKeydown}
                    bind:open={videoTargetOpen}
                    let:close
                  >
                    <svelte:fragment slot="trigger">
                      {targetOn ? `${settings.video_target_resolution}p` : 'Target'} ▾
                    </svelte:fragment>
                    <div class="video-target-pop">
                      <div class="video-target-head">Shorter edge target</div>
                      <div class="video-target-grid">
                        {#each VIDEO_TARGET_RESOLUTIONS as resolution (resolution)}
                          <button
                            type="button"
                            class="video-target-pill"
                            class:active={settings.video_target_resolution === resolution}
                            on:click={() => {
                              updateSettings({ video_target_resolution: resolution });
                              close(true);
                            }}
                          >
                            {resolution}p
                          </button>
                        {/each}
                      </div>
                      <p class="video-target-note">
                        Keeps aspect ratio, with exact scale set per video.
                      </p>
                    </div>
                  </Popover>
                </div>
              {:else}
                {@const anyScaleActive =
                  !customOn &&
                  [1, 2, 3, 4].some(
                    (s) =>
                      (videoAllowedScales ? videoAllowedScales.includes(s) : s <= sizeMaxScale) &&
                      (restoring ? 1 : settings.output_scale) === s,
                  )}
                <div class="seg-inline size-switch" role="radiogroup" aria-labelledby="size-label">
                  {#each [1, 2, 3, 4] as const as scale (scale)}{@const active =
                      !customOn &&
                      (restoring ? 1 : settings.output_scale) === scale}{@const isNative =
                      scale === nativeUpscaleScale}{@const scaleBlocked = videoAllowedScales
                      ? !videoAllowedScales.includes(scale)
                      : scale > sizeMaxScale}<button
                      type="button"
                      role="radio"
                      aria-label={scale === 1 ? 'Same size' : undefined}
                      aria-labelledby={scale === 1 ? undefined : `size-main-${scale}`}
                      aria-describedby={isNative ? `size-native-${scale}` : undefined}
                      aria-checked={active}
                      tabindex={active || (!customOn && !anyScaleActive && scale === 1) ? 0 : -1}
                      class:active
                      class:with-sub={isNative}
                      disabled={scaleBlocked}
                      title={scaleBlocked
                        ? videoAllowedScales
                          ? `This model runs at ${videoAllowedScales.map((s) => (s === 1 ? 'Same size' : `${s}×`)).join(' or ')}.`
                          : `This model enlarges up to ${sizeMaxScale}×.`
                        : scale === 1
                          ? 'Same size'
                          : isNative
                            ? `${scale}× (model's native scale)`
                            : nativeUpscaleScale > scale
                              ? `${scale}× (upscaled at ${nativeUpscaleScale}× native, then resized down)`
                              : undefined}
                      on:keydown={radioGroupKeydown}
                      on:click={() => setSize(scale)}
                    >
                      <span id={`size-main-${scale}`}>
                        {scale === 1 ? 'Same' : `${scale}×`}
                      </span>{#if isNative}<span
                          id={`size-native-${scale}`}
                          class="size-native-sub"
                        >
                          native
                        </span>{/if}
                    </button>{/each}{#if customOffered}<Popover
                      label="Size"
                      width={308}
                      triggerClass={customOn ? 'active' : ''}
                      triggerTitle="An exact size in pixels, or a print size"
                      triggerRole="radio"
                      triggerChecked={customOn}
                      triggerTabIndex={customOn ? 0 : -1}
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
            {#if (!restoring || primaryStage?.custom !== undefined) && primaryName}
              <div class="plan-row upscale-model-row">
                <div class="panel-key">
                  <span class="panel-label">Model</span><HelpTip
                    label="Model"
                    text={usingTemporalVideo
                      ? SEVERAL_FRAMES_TIP
                      : 'Model that enlarges the picture. Preset picks a starting model for this hardware, and All models… opens the Model library with examples, speeds, and licences.'}
                  />
                </div>
                <div class="upscale-model-control">
                  <Popover
                    label="Upscale model options"
                    width={308}
                    triggerClass="fix-value upscale-model-trigger"
                    triggerLabel={`Upscale model, ${primaryName}`}
                    triggerTitle={settingsLocked
                      ? lockedTitle
                      : upscalerTitle
                        ? undefined
                        : primaryName}
                    disabled={settingsLocked}
                    let:close
                  >
                    <svelte:fragment slot="trigger">
                      <span class="upscale-model-name" title={upscalerTitle}>
                        {#if upscalerPick}<span class="pick-mark" aria-hidden="true"
                          ></span>{/if}<span class="upscale-model-name-text">
                          {primaryName}
                        </span>{#if upscalerPick}<span class="visually-hidden">
                            , chosen by you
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
                    <div class="fix-pop-head">Upscale model</div>
                    <ModelPicker
                      showHead={false}
                      options={upscalePickerOptions}
                      menuName="Upscale model"
                      disabled={settingsLocked}
                      allModelsLabel={`All ${upscaleModelCount} models…`}
                      onAllModels={() => {
                        close(true);
                        openUpscaleLibrary();
                      }}
                      choose={(modelId) => {
                        chooseUpscaleModel(modelId);
                        close(true);
                      }}
                    />
                  </Popover>
                  {#if upscaleStageDownload || (primaryStage?.needsFile && !primaryStage?.installed)}
                    <span
                      class="state"
                      class:warn={Boolean(!upscaleStageDownload && primaryStage?.needsFile)}
                    >
                      {upscaleStageDownload
                        ? upscaleStageDownload.status === 'queued'
                          ? 'Waiting'
                          : `${Math.round(upscaleStageDownload.progress)}%`
                        : 'Needs your file'}
                    </span>
                  {/if}
                </div>
                {#if upscaleModelNote || primaryStage?.custom !== undefined}
                  <p
                    class="plan-note"
                    title={(primaryStage?.custom !== undefined
                      ? settings.custom_model_path
                      : upscaleModelNote) || undefined}
                  >
                    {#if primaryStage?.custom !== undefined}<span class="path-text">
                        {#if settings.custom_model_path}<FileName
                            name={pathFileName(settings.custom_model_path)}
                            title={settings.custom_model_path}
                          />{:else}Safetensors is strongly recommended.{/if}
                      </span>{:else}{upscaleModelNote}{/if}
                  </p>
                {/if}
                {#if patchLink === 'photo' && !usingTemporalVideo && !upscalerPick && primaryStage?.custom === undefined}
                  <p class="plan-note try-others">
                    <button
                      class="link-button"
                      type="button"
                      disabled={settingsLocked || runBusy}
                      title={settingsLocked
                        ? lockedTitle
                        : runBusy
                          ? 'Available when the queue is done.'
                          : undefined}
                      on:click={openUpscaleLibrary}
                    >
                      Try others on this photo
                    </button>
                  </p>
                {/if}
              </div>
            {/if}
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
            {#if videoTuningShown}<VideoTuning
                primaryParams={settings.primary_params}
                disabled={settingsLocked || Boolean(temporalUnavailableReason)}
                onChange={(primary_params) => updateSettings({ primary_params })}
                onPreview={(params) => previewStepParams('video', params)}
                {radioGroupKeydown}
              />{/if}
            {#if settings.task === 'video' && selectedMedia?.image_sequence}<div
                class="panel-row source-rate-row"
              >
                <div class="panel-key">
                  <label class="panel-label" for="source-rate">Source rate</label><HelpTip
                    label="Source rate"
                    text="Playback rate of the numbered frames, read from sequence.json or 24 fps without one, where you can pick another rate if you know how the sequence was made."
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
                >
                  {#each sequenceRateOptions(selectedMedia.fps, selectedMedia.sequence_fps) as option (option.value)}<option
                      value={option.value === null ? '' : String(option.value)}
                    >
                      {option.label}
                    </option>{/each}
                </select>
              </div>{/if}
            {#if temporalHidesSteps}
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

          {#if !temporalHidesSteps}
            {#if settings.task === 'video'}
              <section class="control-section" aria-label="Motion and timing">
                <div class="panel-head">
                  <span class="panel-head-title">Motion &amp; timing</span>
                </div>
                {#if scanShown}<div class="panel-row">
                    <div class="panel-key">
                      <label class="panel-label" for="scan">Scan</label><HelpTip
                        label="Scan"
                        text={`Removes combing stripes from interlaced camcorder, TV, and DVD video, where Automatic deinterlaces flagged files and Double rate turns both fields into full frames at twice the frame count. Set field order by hand if stripes stay.${scanFilmListed ? ' Film restores 23.976 fps cinema frames.' : ''}`}
                      />
                    </div>
                    <select
                      id="scan"
                      title={scanTitle}
                      value={scanSelected}
                      on:change={(event) => setScan(event.currentTarget.value as ScanChoice)}
                    >
                      {#each scanChoices.filter((option) => option.group === '') as option}<option
                          value={option.value}
                          disabled={!scanSupported && option.value !== 'auto'}
                        >
                          {option.label}
                        </option>{/each}<optgroup label="Field order by hand">
                        {#each scanChoices.filter((option) => option.group === 'hand') as option}<option
                            value={option.value}
                            disabled={!scanSupported}
                          >
                            {option.label}
                          </option>{/each}
                      </optgroup>
                    </select>
                  </div>{/if}
                {#if deinterlacerShown}<div class="panel-row deinterlacer-row">
                    <div class="panel-key">
                      <span class="panel-label" id="deinterlacer-label">Deinterlacer</span><HelpTip
                        label="Deinterlacer"
                        text={STEP_MODEL_TIPS.deinterlace}
                      />
                    </div>
                    <div class="upscale-model-control">
                      <Popover
                        bind:open={deinterlacerOpen}
                        label="Deinterlacer options"
                        triggerClass="fix-value upscale-model-trigger deinterlacer-trigger"
                        triggerLabel={`Deinterlacer, ${deinterlacerValue}`}
                        triggerTitle={settingsLocked ? lockedTitle : deinterlacerValue}
                        disabled={settingsLocked || !scanSupported}
                        width={260}
                        let:close
                      >
                        <svelte:fragment slot="trigger">
                          <span class="fix-value-text">{deinterlacerValue}</span><svg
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
                        <div class="fix-pop-head">Deinterlacer</div>
                        <StepModelSelect
                          step={SCAN_STEP}
                          models={snapshot.catalog.models}
                          {settings}
                          updateSettings={(patch) => {
                            updateSettings(patch);
                            close(true);
                          }}
                          label="Deinterlacer"
                          tip={STEP_MODEL_TIPS.deinterlace}
                          showHead={false}
                          disabled={settingsLocked || !scanSupported}
                          device={activeDevice}
                        />
                      </Popover>
                    </div>
                  </div>{/if}
                <div class="panel-row">
                  <div class="panel-key">
                    <label class="panel-label" for="frame-rate">Frames</label><HelpTip
                      label="Frames"
                      text={`Adds interpolated frames with RIFE (Labs) for smoother motion, where running after upscaling is faster and running before upscaling takes longer because the added frames get upscaled too.${slowSupported ? ' Slow motion stretches playback 2× or 4× without audio.' : ''} Downloads 25 MB once.`}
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
                          ? highDepthReason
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
                  >
                    <option value="off">
                      Original
                    </option>{#each ['after_upscale', 'before_upscale'] as order}<optgroup
                        label={order === 'after_upscale'
                          ? 'Add frames after upscaling'
                          : 'Add frames before upscaling (slower)'}
                      >
                        {#each ['x2', 'x4', 'fps60', 'fps120'] as target}<option
                            value={`${target}:${order}`}
                            disabled={highDepth}
                          >
                            {frameLabel(
                              target as Exclude<InterpolationTarget, 'off'>,
                              baseFps,
                            )}{order === 'before_upscale' ? ' · before upscaling' : ''}
                          </option>{/each}
                      </optgroup>{/each}{#if slowSupported || slowMotion}<optgroup
                        label="Slow motion (no sound)"
                      >
                        {#each [2, 4].filter((factor) => slowSupported || settings.video_interpolation === `x${factor}`) as factor}<option
                            value={`slow:x${factor}`}
                            disabled={!slowSupported || highDepth}
                          >
                            {slowLabel(factor as 2 | 4)}
                          </option>{/each}
                      </optgroup>{/if}
                  </select>
                </div>
                <FixList
                  onlyIds={MOTION_FIX_IDS}
                  hideHead={true}
                  showAll={true}
                  heading="Motion & timing"
                  {settings}
                  mediaKind="video"
                  features={snapshot.engine?.features ?? []}
                  {highDepth}
                  {highDepthReason}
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
                  paintClosed={paintClosedHere}
                  {paintArea}
                  {clearArea}
                  {radioGroupKeydown}
                  {patchLink}
                  {updateSettings}
                  {changedPicks}
                  {qualityName}
                  {pickFixModel}
                  presetFixModel={(fix, quality) =>
                    chooseFixModel(
                      snapshot,
                      fix,
                      quality,
                      settings.preset_pins,
                      presetDevice,
                      settings.content,
                    )?.model_id}
                />
              </section>
              <section class="control-section" aria-label="Clean up and detail">
                <FixList
                  excludeIds={VIDEO_CLEANUP_EXCLUDE}
                  heading="Clean up & detail"
                  showAll={true}
                  {settings}
                  mediaKind="video"
                  features={snapshot.engine?.features ?? []}
                  {highDepth}
                  {highDepthReason}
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
                  paintClosed={paintClosedHere}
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
                    chooseFixModel(
                      snapshot,
                      fix,
                      quality,
                      settings.preset_pins,
                      presetDevice,
                      settings.content,
                    )?.model_id}
                />
                <FinishList
                  hideHead={true}
                  showAll={true}
                  heading="Detail & look"
                  {settings}
                  mediaKind="video"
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
                  paintClosed={paintClosedHere}
                  {paintArea}
                  {clearArea}
                  {textFacts}
                  {paintText}
                  models={snapshot.catalog.models}
                  stepDownloads={snapshot.catalog.step_downloads ?? []}
                  {downloadMap}
                  {activeDevice}
                  bind:moreOpen={moreFinishOpen}
                />
                <FixList
                  onlyIds={AUDIO_FIX_IDS}
                  hideHead={true}
                  showAll={true}
                  heading="Audio"
                  {settings}
                  mediaKind="video"
                  features={snapshot.engine?.features ?? []}
                  {highDepth}
                  {highDepthReason}
                  {plan}
                  models={snapshot.catalog.models}
                  {downloadMap}
                  {settingsLocked}
                  {activeDevice}
                  devices={snapshot.capabilities.devices}
                  capabilities={snapshot.capabilities}
                  stepModels={snapshot.edit.step_models ?? []}
                  {audioDisabled}
                  {slowMotion}
                  {audioModels}
                  {selectedAudioModel}
                  audioWarning={selectedMedia?.audio_warning ?? ''}
                  {openLibrary}
                  {toggleFix}
                  {seeFixOnPhoto}
                  {previewStepParams}
                  {showCropGuide}
                  {radioGroupKeydown}
                  {patchLink}
                  {updateSettings}
                  {changedPicks}
                  {qualityName}
                  {pickFixModel}
                />
              </section>
            {:else}
              <section class="control-section" aria-label="Clean up">
                <FixList
                  heading="Clean up"
                  showAll={true}
                  {settings}
                  mediaKind="image"
                  rawInput={settings.batch_mode
                    ? rawQueued
                    : selectedMedia?.kind === 'image' && isRawName(selectedMedia.path)}
                  features={snapshot.engine?.features ?? []}
                  {highDepth}
                  {highDepthReason}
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
                  paintClosed={paintClosedHere}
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
                    chooseFixModel(
                      snapshot,
                      fix,
                      quality,
                      settings.preset_pins,
                      presetDevice,
                      settings.content,
                    )?.model_id}
                />
                {#if cutoutShown}
                  <div
                    class="fix-row"
                    class:disabled={!cutoutSupported && !cutoutRemoved && !settingsLocked}
                    title={!cutoutSupported
                      ? 'This engine cannot remove backgrounds. Update LocalSR.'
                      : `Makes everything behind the main subject transparent (BiRefNet).${cutoutDownload ? ` The first use downloads ${cutoutDownload}.` : ''}`}
                  >
                    <label
                      class="fix-check"
                      class:disabled={!cutoutSupported && !cutoutRemoved && !settingsLocked}
                    >
                      <input
                        type="checkbox"
                        checked={cutoutRemoved}
                        disabled={!cutoutSupported && !cutoutRemoved}
                        on:change={(event) => setBackground(event.currentTarget.checked)}
                      />
                      <span class="fix-name">Remove background</span>
                    </label>
                    <HelpTip
                      label="Remove background"
                      text={`Makes everything behind the main subject transparent with BiRefNet and saves a PNG.${cutoutDownload ? ` First use downloads ${cutoutDownload}.` : ''}`}
                    />
                    {#if cutoutRemoved}
                      <span class="fix-value">
                        <span class="fix-value-text">
                          BiRefNet{cutoutDownload ? ` · ${cutoutDownload}` : ''}
                        </span>
                      </span>
                    {/if}
                  </div>
                {/if}
              </section>
              <section class="control-section" aria-label="Detail and look">
                <FinishList
                  heading="Detail & look"
                  showAll={true}
                  {settings}
                  mediaKind="image"
                  features={engineFeatures}
                  {settingsLocked}
                  {preservingHdr}
                  {enlarges}
                  hdrSource={false}
                  {seeFixOnPhoto}
                  {previewStepParams}
                  {patchLink}
                  {updateSettings}
                  {radioGroupKeydown}
                  areas={areaFacts}
                  paintClosed={paintClosedHere}
                  {paintArea}
                  {clearArea}
                  {textFacts}
                  {paintText}
                  models={snapshot.catalog.models}
                  stepDownloads={snapshot.catalog.step_downloads ?? []}
                  {downloadMap}
                  {activeDevice}
                  bind:moreOpen={moreFinishOpen}
                />
              </section>
            {/if}
          {/if}
        {/if}

        {#if settings.task === 'edit'}
          <section class="control-section model-section" aria-label="Model plan">
            <div class="panel-head eyebrow-row">
              <span class="panel-head-title">Model</span>
              <span class="eyebrow-actions">
                {#if !noRestoreModel && !plan.some((stage) => stage.role === 'primary')}<button
                    class="link-button"
                    type="button"
                    disabled={settingsLocked}
                    title={settingsLocked ? lockedTitle : undefined}
                    on:click={() => openLibrary('edit')}
                  >
                    {`All ${editModelCount} models…`}
                  </button>{/if}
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
                  ? stage.editModel.cpu_only && editPreviews
                    ? 'Mage-Flow · CPU · slower'
                    : editFamilyLabel(stage.editModel.family)
                  : stage.custom !== undefined
                    ? (customModels(settings).find(
                        (model) => model.path === settings.custom_model_path,
                      )?.name ?? 'Checkpoint')
                    : ''}
                {@const fitLabel =
                  editFit === 'too_heavy' && (!editOverMinimum || editSysState?.minimumExceedsTotal)
                    ? EDIT_FIT_LABELS.too_heavy
                    : editOverMinimum
                      ? 'Larger than this GPU'
                      : editFit !== 'unknown' && editFit !== 'runs'
                        ? EDIT_FIT_LABELS[editFit]
                        : ''}
                {@const baseMeta = stage.editModel
                  ? `${editVariantName(stage.editModel)}${fitLabel ? ` · ${fitLabel}` : ''}`
                  : ''}
                {@const meta = baseMeta
                  ? `${baseMeta}${expertChanges.length ? ' · Expert settings' : ''}`
                  : ''}
                {@const metaTitle = baseMeta ? [baseMeta, ...expertChanges].join(' · ') : ''}
                <div class="plan-row edit-model-row" role="listitem">
                  <span class="stage">{stage.label}</span>
                  {#if stage.editModel}
                    <div class="upscale-model-control">
                      <Popover
                        label="Edit model options"
                        bind:open={editPickerOpen}
                        width={308}
                        triggerClass="fix-value edit-model-trigger"
                        triggerLabel={`Edit model, ${name}`}
                        triggerTitle={settingsLocked ? lockedTitle : name || undefined}
                        disabled={settingsLocked}
                        let:close
                      >
                        <svelte:fragment slot="trigger">
                          <span class="upscale-model-name">
                            <span class="upscale-model-name-text">{name}</span>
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
                        <div class="fix-pop-head">Edit model</div>
                        <ModelPicker
                          showHead={false}
                          options={editPickerOptions}
                          menuName="Edit model"
                          disabled={settingsLocked}
                          allModelsLabel={`All ${editModelCount} models…`}
                          onAllModels={() => {
                            close(true);
                            openLibrary('edit');
                          }}
                          choose={(modelId) => {
                            chooseEditModel(modelId);
                            close(true);
                          }}
                        />
                      </Popover>
                      {#if stage.needsFile && !stage.installed}
                        <span class="state warn">Needs your file</span>
                      {/if}
                    </div>
                  {:else}
                    <div class="name" title={name || undefined}>{name}</div>
                    <div class="plan-end">
                      <span class="state" class:warn={stage.needsFile}>
                        {stage.needsFile && !stage.installed ? 'Needs your file' : ''}
                      </span>
                    </div>
                  {/if}
                  {#if meta || stage.custom !== undefined}<p
                      class="plan-note"
                      title={(stage.custom !== undefined
                        ? settings.custom_model_path
                        : metaTitle) || undefined}
                    >
                      {#if stage.custom !== undefined}<span class="path-text">
                          {#if settings.custom_model_path}<FileName
                              name={pathFileName(settings.custom_model_path)}
                              title={settings.custom_model_path}
                            />{:else}Safetensors is strongly recommended.{/if}
                        </span>{:else}{meta}{/if}
                    </p>{/if}{#if editKindHint && stage.editModel}
                    <div class="plan-extra edit-kind-hint">
                      <span class="edit-kind-hint-copy">
                        <span>{editKindHint.familyName} suits this better</span><HelpTip
                          label={editKindHint.familyName}
                          text={editKindHint.tip}
                        />
                      </span>
                      <button
                        type="button"
                        class="link-button"
                        disabled={settingsLocked}
                        title={settingsLocked ? lockedTitle : undefined}
                        on:click={() =>
                          editKindHint && chooseEditModel(editKindHint.model.model_id)}
                      >
                        {editKindHint.actionLabel}
                      </button>
                    </div>
                  {/if}
                </div>
              {/each}
            </div>
          </section>
        {/if}

        {#if lastFailure}
          <section class="control-section failure-note" tabindex="-1" bind:this={failureNote}>
            <InlineMessage
              ariaLabel="Last error"
              raw={lastFailureRaw || lastFailure}
              message={lastFailure}
              onTryAgainWithSafeMemory={safeMemoryFixOffered && retryWithSafeMemory
                ? () => void retryWithSafeMemory()
                : undefined}
              onUpscaleAt2x={upscaleAt2xFixOffered && retryAt2x
                ? () => void retryAt2x()
                : undefined}
              onTryAgainOnCpu={acceleratorFailure ? () => void retryOnCpu() : undefined}
            />
          </section>
        {/if}
        {#if snapshot.model_directory_missing}
          <section class="control-section failure-note">
            <InlineMessage
              ariaLabel="Model folder unavailable"
              message={`Model folder not found: ${settings.model_directory}. Reconnect the drive or choose another folder.`}
              actions={[
                { label: 'Choose folder…', onClick: () => void chooseModelFolder() },
                { label: 'Use default folder', onClick: () => void resetModelFolder() },
              ]}
            />
          </section>
        {/if}
        {#if settings.task === 'edit'}
          <AdvancedSettings
            {settings}
            editModel={editModel ??
              (editMemoryPreview?.model_id
                ? snapshot.edit.models.find(
                    (model) => model.model_id === editMemoryPreview?.model_id,
                  )
                : undefined)}
            {editMemoryPreview}
            {editingDevice}
            speed={editSpeed}
            addon={editAddon}
            capabilities={snapshot.capabilities}
            liveAvailableRam={runBusy
              ? FREE_MEMORY_UNKNOWN
              : snapshot.runtime.live_system_ram_available}
            features={snapshot.engine?.features ?? []}
            updateSettings={chooseInAdvanced}
            defaults={defaultSettings}
            onUseDefaults={useDefaultsForSession}
            {chooseOutput}
            {refreshCapabilities}
            mediaId={selectedMedia?.id ?? null}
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
            <button class="button" disabled={settingsLocked} on:click={chooseCustomModel}>
              {settings.custom_model_path ? 'Choose another checkpoint…' : 'Choose checkpoint…'}
            </button>
            {#if customModelNeedsOptIn}
              <label class="terms">
                <input
                  type="checkbox"
                  disabled={settingsLocked}
                  checked={settings.allow_unsafe_pickle_model}
                  on:change={(event) => void changeCheckpointConsent(event.currentTarget.checked)}
                /> Allow this pickle-based checkpoint. It may execute code inside the inference worker.
              </label>
            {/if}
          {:else if stage.model && licenseReviewModel?.model_id === stage.model.model_id && !stage.installed}
            <ModelCredit
              model={stage.model}
              openLicense={() => openAnyLicense(stage.model!.model_id)}
              openSource={() => openAnySource(stage.model!.model_id)}
            />
          {:else if stage.editModel?.model_id === '__custom__' && !stage.installed}
            <button
              class="button"
              type="button"
              disabled={settingsLocked}
              on:click={openCustomEdit}
            >
              Choose edit model files…
            </button>
          {:else if target && !stage.installed}
            {#if (stage.model ?? stage.editModel)?.terms_acceptance_required}
              <label class="terms">
                <input
                  type="checkbox"
                  disabled={settingsLocked}
                  bind:checked={termsAccepted[target.model_id]}
                /> I reviewed the model license and restrictions.
              </label>
            {/if}
            {#if !stage.canDownload}
              <button
                class="button"
                disabled={settingsLocked ||
                  (stage.videoModel && Boolean(temporalUnavailableReason)) ||
                  preparing}
                on:click={() => runDownload(target)}
              >
                Choose externally downloaded checkpoint…
              </button>
            {/if}
          {:else if settings.task === 'edit' && stage.kind === 'edit' && stage.installed && editModel?.terms_acceptance_required}
            <label class="terms">
              <input
                type="checkbox"
                disabled={settingsLocked}
                bind:checked={termsAccepted[editModel.model_id]}
              />
              I reviewed the {editModel.license_name} terms and accept them for this edit.
            </label>
          {/if}
        </div>
      {/each}{#if hasNothingToRun}
        <InlineMessage tone="warning" class="inline-warning" message={nothingToRunReason} />
      {:else if unpaintedNote}
        <InlineMessage tone="warning" class="inline-warning" message={unpaintedNote} />
      {/if}{#if removeGenerativeNote}
        <InlineMessage
          tone="warning"
          class="inline-warning"
          message={removeGenerativeNote}
          actionLabel="Use MI-GAN"
          onAction={useRemoveMiGan}
          busy={settingsLocked}
        />
      {/if}{#if multiFrameNote}
        <InlineMessage tone="warning" class="inline-warning" message={multiFrameNote} />
      {/if}{#if formatWarning}
        <InlineMessage tone="warning" class="inline-warning" message={formatWarning} />
      {/if}{#if usingTemporalVideo && temporalUnavailableReason}
        <InlineMessage tone="warning" class="inline-warning" message={temporalUnavailableReason} />
      {/if}{#if photoModelReason}
        <InlineMessage tone="warning" class="inline-warning" message={photoModelReason} />
      {/if}{#if settings.task === 'video' && !restoring && selectedMedia?.hdr_format && !hdrPreservationAvailable}
        <InlineMessage
          tone="warning"
          class="inline-warning"
          message="SDR output selected. This model cannot preserve HDR."
        />
      {/if}{#if settings.task === 'video' && selectedMedia?.hdr_format && preservingHdr && !hdrModelCompatible}
        <InlineMessage
          tone="warning"
          class="inline-warning"
          message="Choose a HAT model for HDR preservation."
        />
      {/if}{#if !fixPlanSupported && snapshot.engine}
        <InlineMessage
          tone="warning"
          class="inline-warning"
          message="This engine runs one fix at a time. Update LocalSR to run several."
        />
      {/if}{#if editNote}
        <InlineMessage tone="warning" class="inline-warning">
          {editNote.text}
          {#if editNote.chooseRuntime}<button
              class="link-button"
              type="button"
              disabled={settingsLocked}
              on:click={chooseEditRuntime}
            >
              Choose runtime…
            </button>{/if}
          {#if editAlternativeText && useEditAlternative && !editMemoryPreview?.smaller_size}
            <button class="link-button" type="button" on:click={useEditAlternative}>
              {editAlternativeText}
            </button>
          {:else if editMemoryPreview?.smaller_size && useEditAlternative}
            <button class="link-button" type="button" on:click={useEditAlternative}>
              Use {editMemoryPreview.smaller_size} px
            </button>
          {/if}
          {#if editBlockReason && editPreviews && checkEditMemory && !editBlockReason.startsWith('Checking') && !runBusy}
            <button class="link-button" type="button" on:click={checkEditMemory}>
              Check again
            </button>
          {/if}
          {#if editBlockReason && editPreviews && settings.edit_model_id && useRecommendedEdit}
            <button class="link-button" type="button" on:click={useRecommendedEdit}>
              Use recommended
            </button>
          {/if}
        </InlineMessage>
      {/if}{#if editMaskSofter}
        <InlineMessage
          tone="warning"
          class="inline-warning"
          message="The mask is larger than the edit size, so the edited part comes out softer than the rest. A larger Edit size keeps it sharper."
        />
      {/if}{#if planState.status === 'error'}
        <InlineMessage
          tone="warning"
          class="inline-warning"
          title={planState.message}
          message="Could not work out the plan."
          onTryAgain={retryPlan}
        />
      {:else if disabledStartReason && !hasNothingToRun && !removeGenerativeNote && !formatWarning && !(usingTemporalVideo && temporalUnavailableReason) && !photoModelReason && !(settings.task === 'video' && selectedMedia?.hdr_format && preservingHdr && !hdrModelCompatible) && !(!fixPlanSupported && snapshot.engine) && !editNote}
        <InlineMessage tone="warning" class="inline-warning" message={disabledStartReason} />
      {/if}{#if settings.task !== 'edit' && planState.status !== 'error'}
        <Popover
          bind:open={planOpen}
          placement="sheet"
          label="Advanced settings"
          triggerClass={`foot-line foot-plan foot-advanced foot-trigger${
            planState.status === 'loading' && planState.first ? ' muted' : ''
          }${planDimmed ? ' dimmed' : ''}`}
          triggerDescribedBy={planLineLabel ? 'foot-plan-detail' : undefined}
          triggerTitle={planLineTitle}
          triggerBusy={planState.status === 'loading' && !planState.first}
          let:close
        >
          <svelte:fragment slot="trigger">
            <span class="foot-advanced-key">Advanced settings</span>
            <span class="foot-advanced-value" class:marked={activePlanMarks.length > 0}>
              {#if activePlanMarks.length > 0}{#each activePlanMarks as mark, index (index)}{#if index > 0}{' → '}{/if}<span
                    class={`foot-plan-step ${mark.state}`}
                  >
                    {mark.state === 'done' ? `✓ ${mark.name}` : mark.name}
                  </span>{/each}{:else if planState.status === 'loading' && planState.first}Preparing…{:else if planSteps.length > 0}{hasCustomModels
                  ? 'Custom · '
                  : ''}{planSteps.length}
                {planSteps.length === 1 ? 'step' : 'steps'}{:else}Nothing to run{/if}
            </span>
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
              stroke-linejoin="round"
            >
              <path d={planOpen ? 'm6 9 6 6 6-6' : 'm9 6 6 6-6 6'} />
            </svg>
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
            plan={displayPlan}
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
            {upscalerListed}
            {activeUpscaleModelValue}
            {activeUpscalePrimaryOptions}
            {activeUpscaleLegacyOptions}
            {upscalePickerOptions}
            {upscaleModelCount}
            upscaleModelName={primaryName}
            {videoBundleList}
            {videoAvailable}
            {photoBundleList}
            {chosenPhotoModel}
            {upscalerTitle}
            {hasCustomModels}
            onChooseUpscaleModel={chooseUpscaleModel}
            onSelectUpscaleModel={handleUpscaleModelSelect}
            {pickFixModel}
            {presetFixModel}
            onResetModels={() => (activeQuality === 'custom' ? applyPreset('best') : resetPicks())}
          />
        </Popover>
        {#if planLineLabel}<span id="foot-plan-detail" class="visually-hidden">
            {planLineLabel}
          </span>{/if}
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
              stroke-linejoin="round"
            >
              <path d={outputOpen ? 'm6 9 6 6 6-6' : 'm9 6 6 6-6 6'} />
            </svg>
          </svelte:fragment>
          <OutputSheet
            {settings}
            {selectedMedia}
            {rawQueued}
            {fitsQueued}
            features={engineFeatures}
            {radioGroupKeydown}
            capabilities={snapshot.capabilities}
            usingTemporalVideo={temporalHidesSteps}
            {preservingHdr}
            {hdrPreservationAvailable}
            disabled={settingsLocked}
            {updateSettings}
            {chooseOutput}
            onOpenFfmpegSettings={() => openSettings('storage', 'ffmpeg')}
          />
        </Popover>
      {/if}{#if startAnswer || (estimateScope && engineFeatures.includes('speed_probe_v1'))}
        <div
          class="foot-line foot-cost"
          bind:this={footCost}
          style:min-height={reservedCostHeight ? `${reservedCostHeight}px` : undefined}
          class:has-improve={Boolean(
            estimateScope && (engineFeatures.includes('speed_probe_v1') || startAnswer?.improve),
          )}
        >
          {#if !ownsProbe}<span
              class="foot-cost-time"
              title={costTitle}
              aria-describedby="start-estimate-description"
            >
              <span aria-hidden="true">
                {costTime.text}{costTime.label ? ` · ${costTime.label}` : ''}
              </span><span class="visually-hidden">{costTime.spoken}</span>
            </span><span id="start-estimate-description" class="visually-hidden">
              {costTitle}
            </span>{/if}
          {#if engineFeatures.includes('speed_probe_v1') || startAnswer?.improve}<ImproveEstimate
              estimate={startAnswer}
              scope={estimateScope}
              progress={snapshot.runtime.speed_probe}
              busy={runBusy}
              modelName={(id) => modelDisplayName(snapshot, id, true)}
            />{/if}
        </div>
      {/if}
    </div>
  {/if}
</aside>

<style>
  .pane-heading-status {
    min-width: 0;
    flex: 1 1 auto;
    display: flex;
    justify-content: flex-end;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .pane-heading-facts,
  .pane-heading-lock {
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .pane-heading-placeholder {
    visibility: hidden;
  }
  .top-section {
    display: flex;
    flex-direction: column;
    gap: var(--space-4);
  }
  .recipe-bar {
    display: grid;
    grid-template-columns: 1fr 1fr;
    gap: var(--space-3);
  }
  .recipe-bar.single {
    grid-template-columns: 1fr;
  }
  .edit-lightning-row {
    position: relative;
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: var(--space-4);
    margin-top: var(--space-1);
    min-height: calc(24px * var(--ui-scale));
  }
  .edit-lightning-key {
    display: inline-flex;
    align-items: center;
    gap: var(--space-3);
    min-width: 0;
  }
  .edit-lightning-meta {
    color: var(--tertiary);
    font-size: var(--text-sm);
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .edit-after-row {
    grid-template-columns: 68px minmax(0, 1fr);
    margin-top: var(--space-3);
  }
  .edit-after-control {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: var(--space-3);
    min-width: 0;
  }
  .edit-after-check {
    flex: 0 1 auto;
    min-width: 0;
    min-height: 0;
    gap: var(--space-3);
    color: var(--text);
    font-size: var(--text-md);
  }
  .edit-after-check input[type='checkbox'] {
    margin: 0;
  }
  .edit-after-check input[type='checkbox']:checked {
    border-color: var(--accent);
    background: var(--accent);
  }
  .edit-after-check input[type='checkbox']:checked::before {
    background: var(--on-accent);
  }
  .edit-after-scale {
    width: auto;
    flex: none;
    min-height: calc(26px * var(--ui-scale));
    padding: 0 var(--space-7) 0 var(--space-4);
    font-size: var(--text-md);
    font-variant-numeric: tabular-nums;
  }
  :global(.edit-prompts-btn) {
    display: inline-flex;
    align-items: center;
    gap: 5px;
    padding: 0 var(--space-4);
    min-height: 24px;
    font-size: calc(11.5px * var(--ui-scale));
  }
  .recipe-bar :global(.pop-anchor) {
    display: flex;
    min-width: 0;
  }
  .recipe-bar :global(.recipe-bar-btn) {
    width: 100%;
    display: inline-flex;
    align-items: center;
    justify-content: space-between;
    gap: var(--space-3);
    padding: 0 9px;
  }
  .auto-recipe-btn {
    width: 100%;
    display: inline-flex;
    align-items: center;
    justify-content: center;
    gap: var(--space-3);
    border-color: color-mix(in srgb, var(--accent) 42%, var(--border));
    background: color-mix(in srgb, var(--accent) 13%, var(--raised));
    color: var(--text);
  }
  .auto-recipe-btn:hover:not(:disabled) {
    border-color: color-mix(in srgb, var(--accent) 62%, var(--border));
    background: color-mix(in srgb, var(--accent) 20%, var(--raised));
  }
  /* The label and its tip may be wider than the shared key column at a larger interface. */
  .source-rate-row {
    grid-template-columns: minmax(76px, max-content) minmax(0, 1fr);
  }
  .source-rate-row .panel-label {
    white-space: nowrap;
  }
  .deinterlacer-row {
    grid-template-columns: minmax(76px, max-content) minmax(0, 1fr);
  }
  .deinterlacer-row .panel-key {
    gap: var(--space-2);
  }
  .deinterlacer-row .panel-label {
    white-space: nowrap;
  }
  .upscale-model-control :global(.deinterlacer-trigger) {
    min-height: 34px;
    padding: 0 10px;
    border: 1px solid var(--chip-border);
    border-radius: var(--radius);
    background: var(--recess);
    font-size: var(--text-md);
    font-weight: 400;
  }
  .changed-line {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: var(--space-4);
    min-width: 0;
    min-height: calc(24px * var(--ui-scale));
    color: var(--secondary);
    font-size: var(--text-md);
  }
  .preset-block {
    display: flex;
    flex-direction: column;
    gap: var(--space-2);
  }
  .preset-meta {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: var(--space-4);
    padding-left: 0;
    min-height: 16px;
    font-size: var(--text-sm);
    line-height: 1.3;
    color: var(--tertiary);
  }
  .preset-meta-copy {
    display: inline-flex;
    align-items: center;
    gap: var(--space-3);
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .preset-reset-btn {
    font-size: inherit;
    flex: 0 0 auto;
  }
  .preset-meta-hw {
    flex: 0 1 auto;
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    color: var(--secondary);
    text-align: right;
  }
  .method-switch button.active-accent {
    background: color-mix(in srgb, var(--accent) 18%, var(--raised));
    color: var(--accent-text);
    box-shadow: inset 0 0 0 1px color-mix(in srgb, var(--accent) 52%, transparent);
  }
  .upscale-content-select {
    width: 100%;
    min-width: 0;
  }
  .video-target-pop {
    display: flex;
    flex-direction: column;
    gap: var(--space-4);
  }
  .video-target-head {
    color: var(--secondary);
    font-size: calc(11.5px * var(--ui-scale));
    font-weight: 500;
  }
  .video-target-grid {
    display: grid;
    grid-template-columns: repeat(3, minmax(0, 1fr));
    gap: 5px;
  }
  .video-target-pill {
    min-height: 28px;
    padding: 0 var(--space-3);
    border: 1px solid var(--hairline);
    border-radius: var(--radius);
    background: var(--recess);
    color: var(--secondary);
    font-size: calc(11.5px * var(--ui-scale));
    font-variant-numeric: tabular-nums;
  }
  .video-target-pill:hover {
    background: var(--hover);
    color: var(--text);
  }
  .video-target-pill.active {
    border-color: color-mix(in srgb, var(--accent) 52%, var(--border));
    background: color-mix(in srgb, var(--accent) 16%, var(--raised));
    color: var(--accent-text);
    font-weight: 500;
  }
  .video-target-note {
    margin: 0;
    color: var(--tertiary);
    font-size: var(--text-sm);
    line-height: 1.35;
  }
  .upscale-model-row {
    grid-template-columns: 76px minmax(0, 1fr);
    margin-top: var(--space-4);
    padding: 0;
    gap: 0;
  }
  .edit-model-row {
    grid-template-columns: 68px minmax(0, 1fr);
  }
  .upscale-model-control {
    display: flex;
    align-items: center;
    gap: var(--space-3);
    min-width: 0;
    min-height: 30px;
  }
  .upscale-model-control :global(.pop-anchor) {
    flex: 1 1 auto;
    min-width: 0;
    display: flex;
  }
  .upscale-model-control :global(.upscale-model-trigger),
  .upscale-model-control :global(.edit-model-trigger) {
    width: 100%;
    max-width: 100%;
    justify-content: space-between;
    margin-right: 0;
    padding: var(--space-2) var(--space-3);
    color: var(--text);
    text-align: left;
  }
  .upscale-model-row .link-button {
    padding-block: 5px;
    margin-block: -5px;
    white-space: nowrap;
  }
  .upscale-model-name {
    position: relative;
    display: inline-flex;
    align-items: center;
    gap: var(--space-3);
    min-width: 0;
    flex: 1 1 auto;
    font-size: var(--text-md);
    font-weight: 500;
    color: var(--text);
  }
  .upscale-model-row .plan-note {
    margin: 0;
    padding-left: var(--space-3);
    grid-column: 2 / -1;
  }
  .edit-model-row .plan-note {
    padding-left: var(--space-3);
    grid-column: 2 / -1;
  }
  .edit-model-row .edit-kind-hint {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: var(--space-2);
    padding-left: var(--space-3);
    margin-top: var(--space-1);
    grid-column: 2 / -1;
    color: var(--secondary);
    font-size: var(--text-sm);
    line-height: 1.4;
  }
  .edit-kind-hint-copy {
    display: inline-flex;
    align-items: center;
    gap: var(--space-1);
    min-width: 0;
  }
  .edit-kind-hint .link-button {
    flex: none;
    white-space: nowrap;
  }
  .upscale-model-row .try-others {
    margin-top: var(--space-1);
  }
  .upscale-model-row .try-others .link-button {
    padding-block: 0;
    margin-block: 0;
  }
  .upscale-model-name-text {
    min-width: 0;
    display: -webkit-box;
    -webkit-box-orient: vertical;
    -webkit-line-clamp: 2;
    line-clamp: 2;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: normal;
    overflow-wrap: break-word;
  }
  .foot-advanced-key {
    color: var(--secondary);
    white-space: nowrap;
  }
  .foot-advanced-value {
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    text-align: right;
    color: var(--text);
  }
  .foot-advanced-value.marked {
    color: var(--secondary);
  }
</style>
