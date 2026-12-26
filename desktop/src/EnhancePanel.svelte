<script lang="ts">
  import { newSize, NO_SIDES, shapeTooLarge, type Shape, type Sides } from './lib/expand';
  import {
    expandAvailable,
    expandMode,
    expandPrompt,
    expandShape,
    expandSides,
    setExpand,
    setExpandShape,
  } from './lib/expandStore';
  import { expandAddonOf } from './lib/expandUi';
  import { onDestroy } from 'svelte';
  import AdvancedSettings from './AdvancedSettings.svelte';
  import CreativityRow from './CreativityRow.svelte';
  import EditComposer from './EditComposer.svelte';
  import EditLorasRow from './EditLorasRow.svelte';
  import ExpandSection from './ExpandSection.svelte';
  import FileName from './FileName.svelte';
  import FinishList from './FinishList.svelte';
  import FixList from './FixList.svelte';
  import HelpTip from './HelpTip.svelte';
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
  import { fixLabel } from './lib/modelCopy';
  import { paintedSteps, shownFit } from './lib/fixRows';
  import { chooseFixModel, mayBeUnstable } from './lib/fixStages';
  import {
    bundlePickerOptions,
    editFamilySize,
    editModelPickerOptions,
    editSizeChoosable,
    editSizeLabel,
    editSizePickerOptions,
    pickerOptions,
    type EditPickContext,
    type PickerOption,
  } from './lib/modelPicker';
  import { editHint } from './lib/editKind';
  import {
    editExpert,
    editExpertChanges,
    editFamilyLabel,
    editFitLabel,
    editRecommendedSize,
    editRunsQuick,
    editSizeFor,
    editStartNote,
    editSystemMemoryState,
    editUserLoraBytes,
    editVariantName,
    EDIT_FAMILIES,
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
  import { measurementOutcome, partialMeasurement } from './lib/improveEstimate';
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
  import { formatBytes, formatDuration, keepUnits } from './lib/format';
  import { formatList, formatNumber, t, type Translator } from './lib/i18n';
  import {
    choosePresetModel,
    displayName,
    stagePrimaryTarget,
    stageTargets,
    fitFor,
    fitLabel,
    libraryModelsForTask,
    photoModel,
    photoModelRunsAt1x,
    resultFps,
    slowMotionApplies,
    type PlanStage,
  } from './lib/plan';
  import {
    CREATIVITY_PARAM,
    FAST_PREVIEW_DECODER_PARAM,
    creativityOf,
    listedPhotoModels,
    photoModelNeeds,
    photoModelPlanNote,
    recoverTimeNote,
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
    stepModelTip,
    stepModels as stepModelsFor,
    stepModelValue,
    withStepStage,
    type ScanChoice,
  } from './lib/stepRows';
  import { EDIT_MASK_SOFTER_RATIO } from './lib/maskPaint';
  import { examplesFor } from './lib/promptExamples';
  import { detectPlatform } from './lib/platform';
  import { firstTarget, resultFormatWarning, targetOnlyResizes } from './lib/targetSize';
  import type { EditModel, InterpolationOrder, InterpolationTarget, TaskKind } from './lib/types';
  import {
    hidesVideoSteps,
    keepsSteps,
    isLiveVideo,
    videoModelTip,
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
  $: scopeLabels = scopeLabel(selectedMedia?.kind, isMixedMedia(snapshot.media), $t);
  $: hasOwnSettings = Boolean(selectedMedia?.own_settings);
  $: sharedScopeTitle = hasOwnSettings
    ? $t('enhance.scope.requiresSharedTitle', { all: scopeLabels.all })
    : '';
  $: scopeTip = scopeHelpText(scopeLabels, $t);
  $: dropOwnTitle = hasOwnSettings ? dropOwnSettingsTitle(scopeLabels, $t) : undefined;
  $: promptExamples = examplesFor(editModel?.family, hasEditRefs && editRefModelLimit > 0, $t);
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
  $: customTip = ` ${$t('enhance.panel.size.customTip')}`;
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
    expandChanged = () => {},
    addEditReferences,
    removeEditReferences,
    chooseEditUserLoras,
    removeEditUserLora,
    setEditUserLoraWeight,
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
    expandNeedsModel,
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
    intelMacEdition = false,
    windowsArmEdition = false,
    licenseReviewModel,
    preparing,
    hasNothingToRun,
    nothingToRunReason,
    disabledStartReason = '',
    temporalUnavailableReason,
    removeGenerativeNote = '',
    removeWholeNote = '',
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
    estimatePending = false,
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
    editUserLoras = [],
    editUserLoraNote = '',
    editUserLorasPicking = false,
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
    ? $t('enhance.panel.highDepth16BitReason')
    : highDepthLockReason(settings, $t);
  $: tenBit = (() => {
    const state = bitDepthState(settings, bitContext);
    return state.shown && state.value === 10;
  })();
  $: outputLineText = outputSummary(
    settings,
    {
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
    },
    $t,
  );
  $: outputLineTitle = outputTitle(
    settings,
    {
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
    },
    $t,
  );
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
    $t,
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
  $: deinterlacerValue = deinterlaceChosenModel
    ? displayName(deinterlaceChosenModel)
    : $t('enhance.stepModel.standard');
  $: deinterlacerShown =
    scanShown && deinterlaceApplies(scanSelected, fieldOrder) && deinterlaceCandidates.length > 0;
  let deinterlacerOpen = false;
  $: if (settingsLocked || !deinterlacerShown) deinterlacerOpen = false;
  $: scanChoices = scanOptions(
    fieldOrder,
    selectedMedia?.fps ?? 0,
    scanSelected,
    engineFeatures,
    $t,
  );
  $: scanFilmListed = scanChoices.some(
    (option) => option.value === 'film:auto' || option.value === 'detect:auto',
  );
  $: scanSupported = engineFeatures.includes('video_deinterlace');
  $: scanTitle = !scanSupported
    ? $t('enhance.panel.scan.engineUnsupported')
    : scanSelected.endsWith(':auto') &&
        scanSelected !== 'frame:auto' &&
        fieldOrder === 'progressive'
      ? $t('enhance.panel.scan.progressiveTitle')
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
  $: editActiveLoraBytes =
    !expandModeOn &&
    editModel &&
    editModel.runtime !== 'kandinsky5_i2i' &&
    engineFeatures.includes('edit_user_loras')
      ? editUserLoraBytes(editUserLoras)
      : 0;
  $: editRecommended = editRecommendedSize(
    editModel,
    snapshot.capabilities,
    editingDevice,
    editExpertState,
    editSpeed === 'lightning' ? editAddon : undefined,
    editActiveLoraBytes,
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
          editActiveLoraBytes,
        )
      : undefined;
  $: expertChanges = editExpertChanges(editExpertState, $t);
  $: editNote =
    settings.task === 'edit'
      ? editStartNote(
          {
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
          },
          $t,
        )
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
      ? editHint(
          {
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
          },
          $t,
        )
      : null;
  $: facts = mediaFacts(selectedMedia, $t);
  $: hasEditMask = engineFeatures.includes('edit_mask');
  $: hasEditRefs = engineFeatures.includes('edit_references');
  $: editRefModelLimit =
    editModel && editModel.model_id !== '__custom__' ? (editModel.max_references ?? 0) : 0;
  // Expand (Labs): Edit › Mode, shown with Labs › Expand on and an engine that lists it. Only
  // Mode = Expand uses the sizes; the new size is one more line of the Edit row.
  $: expandOn =
    settings.task === 'edit' && expandAvailable(engineFeatures, Boolean(settings.expand));
  $: expandModeOn = expandOn && $expandMode;
  $: expandPhoto = selectedMedia?.kind === 'image' ? selectedMedia : undefined;
  $: expandSet = expandModeOn && expandPhoto ? $expandSides[expandPhoto.id] : undefined;
  $: expandAddon = expandAddonOf(snapshot.edit.addons, engineFeatures);
  $: expandDownload =
    expandAddon && !expandAddon.installed ? formatBytes(expandAddon.total_size_bytes) : '';
  function chooseExpandMode(on: boolean): void {
    expandMode.set(on);
  }
  $: expandShapeHere = (() => {
    if (!expandPhoto) return 'free' as Shape;
    const picked = $expandShape[expandPhoto.id] ?? 'free';
    return picked !== 'free' && shapeTooLarge(expandPhoto, picked) ? 'free' : picked;
  })();
  function expandShapeChosen(shape: Shape, next: Sides): void {
    if (!expandPhoto) return;
    setExpandShape(expandPhoto.id, shape);
    setExpand(expandPhoto.id, next);
    expandChanged();
  }
  function expandSidesTyped(next: Sides): void {
    if (!expandPhoto) return;
    setExpand(expandPhoto.id, next);
    expandChanged();
  }
  $: expandMeta =
    expandSet && selectedMedia
      ? $t('plan.sheet.expandMeta', {
          width: formatNumber(newSize(selectedMedia, expandSet).width, { useGrouping: false }),
          height: formatNumber(newSize(selectedMedia, expandSet).height, { useGrouping: false }),
        })
      : '';
  $: whatToChangeTip = (() => {
    const parts = [$t('enhance.panel.edit.whatToChangeBase')];
    if (hasEditMask) {
      parts.push($t('enhance.panel.edit.whatToChangeMask'));
    }
    if (hasEditRefs && editModel) {
      const name =
        editModel.model_id === '__custom__'
          ? $t('enhance.panel.edit.yourOwnModel')
          : editFamilyLabel(editModel.family) || editModel.name.split(' · ')[0];
      if (editRefModelLimit > 0) {
        parts.push(
          $t('enhance.panel.edit.whatToChangeRefs', {
            name,
            limit: formatNumber(editRefModelLimit, { useGrouping: false }),
          }),
        );
      } else {
        const refFamilies = Array.from(
          new Set(
            snapshot.edit.models
              .filter((candidate) => (candidate.max_references ?? 0) > 0)
              .map((candidate) => editFamilyLabel(candidate.family)),
          ),
        );
        if (refFamilies.length > 0) {
          parts.push(
            $t('enhance.panel.edit.whatToChangeNoRefsWithOther', {
              count: refFamilies.length,
              name,
              others: formatList(refFamilies),
            }),
          );
        } else {
          parts.push($t('enhance.panel.edit.whatToChangeNoRefs', { name }));
        }
      }
    }
    if (hasEditMask && hasEditRefs) {
      parts.push($t('enhance.panel.edit.whatToChangeMultiBoth'));
    } else if (hasEditMask) {
      parts.push($t('enhance.panel.edit.whatToChangeMultiMask'));
    } else if (hasEditRefs) {
      parts.push($t('enhance.panel.edit.whatToChangeMultiRefs'));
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
      ? $t('enhance.panel.task.tipVideo')
      : $t('enhance.panel.task.tipPhoto');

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

  function stageName(stage: PlanStage, tr: Translator): string {
    if (stage.model) return displayName(stage.model);
    if (stage.videoModel) return videoModelShortName(stage.videoModel);
    if (stage.photoModel) return videoModelShortName(stage.photoModel);
    if (stage.interpolationModel) return stage.interpolationModel.name.split(' — ')[0];
    if (stage.audioModel) return stage.audioModel.name.split(' — ')[0];
    if (stage.kind === 'dereflect') return DEREFLECT_FAMILY.label;
    if (stage.editModel) return editFamilyLabel(stage.editModel.family);
    if (stage.missing) return tr('recipes.step.noModelForFix');
    if (stage.custom !== undefined) {
      return (
        customModels(settings).find((model) => model.path === settings.custom_model_path)?.name ??
        tr('enhance.fix.checkpointFallback')
      );
    }
    return '';
  }

  function needsYouStep(stage: PlanStage, tr: Translator): string {
    const isVideo = selectedMedia?.kind === 'video' || settings.task === 'video';
    if (stage.role === 'fix' || (stage.role === 'primary' && stage.fix)) {
      if (stage.fix === 'blur') return tr('benchmark.role.blur');
      if (stage.fix === 'jpeg') return isVideo ? tr('modelCatalog.step.compression') : 'JPEG';
      if (stage.fix === 'noise') return tr('benchmark.role.noise');
      if (stage.fix === 'colour') return tr('benchmark.role.colour');
      return stage.label;
    }
    if (stage.kind === 'upscale' || stage.kind === 'video') return tr('statusBar.action.upscale');
    if (stage.kind === 'restore') return tr('recipes.plan.fix');
    if (stage.kind === 'edit') return tr('statusBar.action.edit');
    if (stage.kind === 'interpolate') return tr('enhance.panel.frames.label');
    if (stage.kind === 'audio_denoise') return tr('modelCatalog.step.audioNoise');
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

  $: lightningMissing = editSpeed === 'lightning' && editAddon && !editAddon.installed;
  $: addonDownload = lightningMissing && editAddon ? formatBytes(editAddon.total_size_bytes) : '';
  $: bestSteps = settings.edit_steps || editModel?.default_steps || 40;
  $: editLightningTipText = [
    $t('enhance.panel.edit.lightningTipBase', {
      fast: formatNumber(editAddon?.default_steps ?? 4, { useGrouping: false }),
      default: formatNumber(editModel?.default_steps ?? 40, { useGrouping: false }),
    }),
    addonDownload ? $t('enhance.panel.edit.lightningTipDownload', { size: addonDownload }) : '',
  ]
    .filter(Boolean)
    .join(' ');
  $: costBenchmarkRunning =
    snapshot.runtime.active_job_id.startsWith('benchmark-') ||
    startAnswer?.improve?.blocked === 'benchmark_running';
  $: costTime = timeText(
    startAnswer,
    {
      form: 'foot',
      count: costCount,
      kind:
        settings.task === 'edit'
          ? $t('estimate.time.kindEdits')
          : settings.task === 'video'
            ? $t('estimate.time.kindVideos')
            : $t('estimate.time.kindPhotos'),
      deviceName: activeDevice?.name,
      modelName: (id) => modelDisplayName(snapshot, id, true, $t),
      benchmarkRunning: costBenchmarkRunning,
    },
    $t,
  );
  $: costTitle =
    estimateScope && $measurementOutcome?.scope === JSON.stringify(estimateScope)
      ? partialMeasurement(
          $measurementOutcome.progress,
          (id) => modelDisplayName(snapshot, id, true, $t),
          $t,
        ) || costTime.title
      : costTime.title;
  let footCost: HTMLDivElement | undefined;
  // The Time row keeps its place while the plan and then the estimate refresh for the same
  // files and task (GUI check 18 Dec, item 4): it says "…" instead of the old time, so an open
  // popover above it does not jump when the row would otherwise go and come back.
  $: costAnswerShown = Boolean(
    startAnswer || (estimateScope && engineFeatures.includes('speed_probe_v1')),
  );
  $: costKey = JSON.stringify([settings.task ?? '', selectedMedia?.id ?? '', costCount]);
  $: costRefreshing = (planState.status === 'loading' && !planState.first) || estimatePending;
  let costHeldKey = '';
  $: costHeldKey = nextCostHeldKey(
    costHeldKey,
    costKey,
    planState.status === 'error' || (planState.status === 'loading' && planState.first),
    costAnswerShown,
    costRefreshing,
  );
  function nextCostHeldKey(
    held: string,
    key: string,
    reset: boolean,
    shown: boolean,
    refreshing: boolean,
  ): string {
    if (reset || (held && held !== key)) return '';
    if (refreshing) return held;
    // Settled: a row that shows may be held next time; no row means no estimate at all.
    return shown ? key : '';
  }
  $: costHolding = Boolean(costHeldKey) && costRefreshing && !startAnswer;
  let costHoldHeight = 0;
  let previouslyHolding = false;
  $: if (costHolding !== previouslyHolding) {
    costHoldHeight = costHolding && footCost ? footCost.getBoundingClientRect().height : 0;
    previouslyHolding = costHolding;
  }
  // An Edit is saved with its instruction and model; Enhance needs only a task.
  // Recipes carry no expansion: what is saved is the Change prompt.
  $: editInstructionReady = editPrompt.trim().length > 0 && editPrompt.length <= 4000;
  $: thenUpscale = Boolean(settings.then_upscale);
  $: thenScale = settings.then_scale === 3 || settings.then_scale === 4 ? settings.then_scale : 2;
  $: canSave =
    Boolean(settings.task) &&
    (settings.task !== 'edit' || (editInstructionReady && Boolean(editModel)));
  $: saveHint =
    settings.task === 'edit' && !editInstructionReady ? $t('enhance.panel.edit.saveHint') : '';
  $: displayPlan = withAutoDeinterlace(plan, settings, selectedMedia, temporalHidesSteps);
  $: invalidSizeLabel = $t('enhance.targetSize.invalid');
  $: planSteps =
    sizeResult === invalidSizeLabel
      ? planLine(displayPlan, settings, selectedMedia, {}, $t).map((label, index) =>
          displayPlan[index]?.role === 'primary' && displayPlan[index]?.kind === 'upscale'
            ? invalidSizeLabel
            : label,
        )
      : planLine(displayPlan, settings, selectedMedia, {}, $t);
  $: unpaintedNote =
    settings.task !== 'edit'
      ? unpaintedStepsNote(
          settings,
          usingTemporalVideo,
          selectedMedia?.kind === 'image' ? paintedSteps(selectedMedia) : [],
          undefined,
          $t,
        )
      : '';
  $: multiFrameNote = multiFramePhotoNote(selectedMedia, $t);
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
      ? $t('enhance.panel.plan.workingOut')
      : planSteps.length > 0
        ? planSteps.join(' → ')
        : $t('enhance.panel.plan.nothingToRun');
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
      ? $t('enhance.panel.plan.workingOut')
      : activePlanMarks.length > 0
        ? $t('enhance.panel.plan.aria', {
            steps: activePlanMarks
              .map((mark) =>
                mark.state === 'done'
                  ? $t('enhance.panel.plan.stepDone', { name: mark.name })
                  : mark.state === 'running'
                    ? $t('enhance.panel.plan.stepRunning', { name: mark.name })
                    : mark.state === 'skipped'
                      ? $t('enhance.panel.plan.stepSkipped', { name: mark.name })
                      : mark.name,
              )
              .join(', '),
          })
        : planSteps.length > 0
          ? $t('enhance.panel.plan.aria', { steps: planSteps.join(', ') })
          : $t('enhance.panel.plan.ariaNothing');

  $: primaryStage = plan.find((stage) => stage.role === 'primary');
  // Models chosen by hand for this job (a pick), or the setup the segments do not describe.
  $: qualityName =
    activeQuality === 'quick'
      ? $t('benchmark.role.quick')
      : activeQuality === 'best'
        ? $t('benchmark.role.best')
        : '';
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
          $t,
        )?.reason ?? $t('modelLibrary.video.unavail.fallbackSummary'))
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
      ? videoUnavailableSummary(videoBundleList, videoAvailable, settings.device_id, $t)
      : '';
  $: methodOffered =
    settings.task === 'video' ? videoBundleList.length > 0 : photoBundleList.length > 0;
  $: methodIsGenerative =
    settings.task === 'video' ? usingTemporalVideo : Boolean(chosenPhotoModel);
  $: nativeUpscaleScale =
    !usingTemporalVideo && !chosenPhotoModel && sizeMaxScale > 1 ? sizeMaxScale : 0;
  $: hardwareDevice = settings.task === 'edit' ? editingDevice : activeDevice;
  $: hardwareInfo = planHardwareDetails(plan, settings, snapshot.capabilities, hardwareDevice, $t);
  $: hardwareTag = hardwareInfo.tag;
  $: hardwareTagTitle = hardwareInfo.title;
  $: hasCustomModels = activeQuality === 'custom' || changedPicks.length > 0;
  $: presetSummaryLeft =
    activeQuality === 'custom'
      ? $t('enhance.panel.customModel')
      : changedPicks.length > 0
        ? $t('enhance.panel.customCount', {
            count: formatNumber(changedPicks.length, { useGrouping: false }),
          })
        : '';
  $: contentSelectValue = ['illustration', 'film', 'old_video', 'astro'].includes(settings.content)
    ? settings.content
    : 'photo';
  // The Content menu (GUI check 18 Dec, item 1): the app's own list, as Model and Deinterlacer.
  let contentOpen = false;
  $: if (settingsLocked || contentDisabledBySame) contentOpen = false;
  $: contentNames = {
    photo: settings.task === 'video' ? $t('recipes.media.video') : $t('recipes.media.photo'),
    illustration:
      settings.task === 'video'
        ? $t('enhance.panel.content.animation')
        : $t('modelLibrary.group.illustration'),
    film: $t('enhance.stepRows.scan.film'),
    old_video: $t('enhance.panel.content.oldVideo'),
    astro: $t('enhance.panel.content.astro'),
  } as const;
  const CONTENT_IDS = ['photo', 'illustration', 'film', 'old_video', 'astro'] as const;
  $: contentOptions = CONTENT_IDS.filter((id) => astroListed || id !== 'astro').map(
    (id): PickerOption => {
      const soon = id === 'astro' && !astroAvailable;
      return {
        modelId: id,
        name:
          !soon && contentAuto && contentSelectValue === id
            ? $t('enhance.panel.content.autoSuffix', { label: contentNames[id] })
            : contentNames[id],
        presets: [],
        role: '',
        notes: [],
        chosen: contentSelectValue === id,
        disabled: soon,
        disabledReason: '',
        own: false,
        soon: soon || undefined,
        title: soon ? $t('modelPicker.comingInUpdate') : undefined,
      };
    },
  );
  $: contentValue =
    contentSelectValue === 'astro' && !astroAvailable
      ? $t('enhance.panel.content.astroSoon')
      : (contentOptions.find((option) => option.chosen)?.name ?? contentNames.photo);
  $: presetTip = $t('enhance.panel.preset.tip');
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
  // The Edit model and Size lists judge a size the same way: the worker's answer when it has
  // one, else the estimate, so nothing is disabled or moves while the memory check runs.
  let editPickContext: EditPickContext;
  $: editPickContext = {
    snapshot,
    device: editingDevice,
    previews: editPreviews,
    quickFor: (model) =>
      editRunsQuick(settings, model, snapshot.edit.addons, snapshot.engine?.features ?? []),
  };
  $: editChosenId = editModel?.model_id ?? settings.edit_model_id ?? '';
  /** Choose this exact size (the Size list, or a hint naming one size). */
  function chooseEditModel(modelId: string): void {
    if (settingsLocked) return;
    const model = snapshot.edit.models.find((candidate) => candidate.model_id === modelId);
    if (!model || !editSizeChoosable(model, editPickContext, $t)) return;
    updateSettings({ edit_model_id: model.model_id, edit_steps: 0 });
  }
  /** Choose a family from the Edit model list: the size its entry names. */
  function chooseEditFamily(modelId: string): void {
    const family = snapshot.edit.models.find((candidate) => candidate.model_id === modelId)?.family;
    const size = family ? editFamilySize(family, editChosenId, editPickContext, $t) : undefined;
    if (size) chooseEditModel(size.model_id);
  }
  let editSizeOpen = false;
  // The Size row follows the model the plan shows, so it stays put while a new choice's plan
  // is on its way (GUI check 18 Dec, item 4).
  $: editSizeOptionsFor = (model: EditModel | undefined): PickerOption[] =>
    model && model.model_id !== '__custom__'
      ? editSizePickerOptions(model.family, model.model_id, editPickContext, $t)
      : [];
  $: editSizeOptions = editSizeOptionsFor(editModel);
  $: if (settingsLocked || !editSizeOptions.length) editSizeOpen = false;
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
    ? pickerOptions(
        {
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
              ? { id: '__custom__', name: primaryName, line: $t('modelLibrary.own.label') }
              : chosenPhotoModel && photoBundleList.length === 0
                ? { id: chosenPhotoModel.model_id, name: primaryName, line: $t('common.labs') }
                : undefined,
          device: activeDevice,
          scale: settings.task === 'upscale' && settings.target_size ? 0 : settings.output_scale,
          limit: upscalerModels.length + 1,
          includeSoon: true,
        },
        $t,
      )
    : [];
  $: upscalePickerOptions = usingTemporalVideo
    ? bundlePickerOptions(
        videoBundleListWithSoon,
        selectedVideoModel?.model_id ?? '',
        (bundle) => videoAvailable[bundle.model_id],
        $t,
      )
    : chosenPhotoModel
      ? bundlePickerOptions(
          photoBundleListWithSoon,
          chosenPhotoModel.model_id,
          (bundle) =>
            photoModelUnavailable(
              bundle,
              snapshot.engine,
              snapshot.capabilities,
              settings.device_id,
              photoAvailabilityOptions(bundle),
              $t,
            ),
          $t,
        )
      : pickerOptions(
          {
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
                ? { id: '__custom__', name: primaryName, line: $t('modelLibrary.own.label') }
                : undefined,
            device: activeDevice,
            scale: settings.task === 'upscale' && settings.target_size ? 0 : settings.output_scale,
            includeSoon: true,
          },
          $t,
        );
  $: upscaleModelCount = usingTemporalVideo
    ? available(videoBundleList).length
    : chosenPhotoModel
      ? available(photoBundleList).length
      : available(upscalerModels).length;
  $: editPickerOptions = editModelPickerOptions(
    editPickContext,
    settings.edit_model_id === '__custom__' ? '__custom__' : editChosenId,
    settings.edit_model_id === '__custom__' && snapshot.edit.custom_model
      ? {
          id: '__custom__',
          name: snapshot.edit.custom_model.name,
          line: $t('modelLibrary.own.label'),
        }
      : undefined,
    $t,
  );
  $: editModelCount = EDIT_FAMILIES.filter((family) =>
    snapshot.edit.models.some((model) => model.family === family.id && !isComingSoon(model)),
  ).length;
  $: upscalerTitle = upscalerPick
    ? upscalerPick.preset
      ? $t('enhance.fix.chosenByYouWithPreset', {
          quality: qualityName,
          model: displayName(upscalerPick.preset),
        })
      : $t('enhance.fix.chosenByYou')
    : activeQuality === 'custom'
      ? chosenTitle
      : undefined;
  $: changedTitle = changedPicks
    .map((entry) => {
      const slot =
        entry.key === 'upscaler' ? $t('enhance.panel.upscalerSlot') : fixLabel(entry.key, $t);
      const modelName = displayName(entry.model);
      return entry.preset
        ? $t('enhance.panel.changedPickItemReplaced', {
            slot,
            model: modelName,
            preset: displayName(entry.preset),
          })
        : $t('enhance.panel.changedPickItem', { slot, model: modelName });
    })
    .join('\n');
  $: chosenTitle = usingTemporalVideo
    ? $t('enhance.panel.chosenTitleTemporal')
    : $t('enhance.panel.chosenTitle');
  $: primaryName = primaryStage
    ? stageName(primaryStage, $t)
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
    // A hand pick says so first in every branch: the Model row has no other mark (no dot).
    const chosenByYou = upscalerPick ? $t('enhance.fix.chosenByYou').replace(/\.$/, '') : '';
    if (usingTemporalVideo && selectedVideoModel) {
      return [
        chosenByYou,
        isLiveVideo(selectedVideoModel)
          ? $t('enhance.panel.model.liveNeuralEngine')
          : $t('enhance.panel.model.severalFramesAtOnce'),
        $t('common.labs'),
        selectedVideoModel.installed
          ? $t('engine.meta.installed')
          : upscaleStageDownload
            ? ''
            : $t('enhance.fix.downloadSize', {
                size: formatBytes(selectedVideoModel.total_size_bytes),
              }),
        temporalUnavailableReason,
      ]
        .filter(Boolean)
        .join(' · ');
    }
    if (chosenPhotoModel) {
      return [
        chosenByYou,
        $t('enhance.panel.model.inventsFineTexture'),
        $t('common.labs'),
        chosenPhotoModel.installed
          ? $t('engine.meta.installed')
          : upscaleStageDownload
            ? ''
            : $t('enhance.fix.downloadSize', {
                size: formatBytes(chosenPhotoModel.total_size_bytes),
              }),
        // Why the model cannot run is the warning under the panel; said here too it was the same
        // sentence twice, once cut short (GUI campaign C13).
        photoModelReason ? '' : photoModelPlanNote(photoPlans[chosenPhotoModel.model_id], $t),
        photoModelReason ? '' : recoverTimeNote(chosenPhotoModel.model_id, activeDevice, $t),
      ]
        .filter(Boolean)
        .join(' · ');
    }
    if (primaryStage?.model) {
      const fit = shownFit(primaryStage.model, activeDevice, snapshot.capabilities.devices);
      return [
        chosenByYou,
        primaryStage.model.support_tier === 'labs' ? $t('common.labs') : '',
        primaryStage.model.commercial_use_allowed === false
          ? $t('modelLibrary.rights.nonCommercial')
          : '',
        fit === 'heavy' || fit === 'too_heavy' ? fitLabel(fit, $t) : '',
        primaryStage.model.installed
          ? $t('engine.meta.installed')
          : upscaleStageDownload
            ? ''
            : $t('enhance.fix.downloadSize', { size: formatBytes(primaryStage.model.size_bytes) }),
        mayBeUnstable(primaryStage.model) ? $t('enhance.panel.model.unstableShort') : '',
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
  $: fastPreviewDecoderShown =
    Boolean(primaryStage?.photoModel) &&
    Boolean(primaryStage?.photoModel?.parameters?.includes(FAST_PREVIEW_DECODER_PARAM));
  $: taef1Entry = (snapshot.catalog.step_downloads ?? []).find(
    (entry) => entry.model_id === 'taef1',
  );
  $: fastPreviewDecoderMissingBytes =
    fastPreviewDecoderShown &&
    settings.primary_params?.fast_preview_decoder === true &&
    taef1Entry &&
    !taef1Entry.installed
      ? taef1Entry.size_bytes
      : 0;
  $: creativityFacts = primaryStage?.photoModel
    ? [
        $t('common.labs'),
        primaryStage.photoModel.installed
          ? ''
          : $t('enhance.fix.downloadSize', {
              size: formatBytes(primaryStage.photoModel.total_size_bytes),
            }),
        photoModelNeeds(primaryStage.photoModel, settings.device_id, $t),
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
  function slowLabel(factor: 2 | 4, tr: Translator): string {
    const seconds = selectedMedia?.duration_seconds ?? 0;
    const f = formatNumber(factor, { useGrouping: false });
    return seconds > 0
      ? tr('enhance.panel.frames.slowSlowerDuration', {
          factor: f,
          duration: formatDuration(seconds * factor),
        })
      : tr('enhance.panel.frames.slowSlower', { factor: f });
  }
  function frameLabel(target: Exclude<InterpolationTarget, 'off'>, baseRate: number): string {
    if (target === 'fps60') return '60 fps';
    if (target === 'fps120') return '120 fps';
    const rate = resultFps(target, baseRate);
    return `${target === 'x2' ? '2×' : '4×'}${rate === null ? '' : ` · ${Number(rate.toFixed(3))} fps`}`;
  }
  function qualityBlurb(quality: 'quick' | 'best', tr: Translator): string {
    return quality === 'quick'
      ? tr('enhance.panel.preset.quickBlurb')
      : tr('enhance.panel.preset.bestBlurb');
  }
  $: diagnosisSupported = Boolean(snapshot.engine?.features.includes('diagnosis'));
  $: autoRecipeDisabled = settingsLocked || runBusy || !selectedMedia;
  $: autoRecipeTitle = settingsLocked
    ? lockedTitle
    : runBusy
      ? $t('enhance.panel.autoRecipe.disabledBusy')
      : !selectedMedia
        ? $t('enhance.panel.autoRecipe.disabledNoMedia')
        : selectedMedia.kind === 'video'
          ? $t('enhance.panel.autoRecipe.titleVideo')
          : $t('enhance.panel.autoRecipe.titlePhoto');

  async function onAutoRecipeClick(): Promise<void> {
    if (autoRecipeDisabled || !selectedMedia) return;
    suggestionRows?.triggerAutoRecipe(selectedMedia.id);
  }

  function onSaveCustomRecipe(): void {
    recipesOpen = true;
    void openRecipeEditor();
  }

  $: upscaleDimsText = (() => {
    // An unreadable file has no sizes to show, whatever the host kept (GUI round 2, #26).
    if (selectedMedia?.probe_status === 'failed') return '';
    const out = sizeResult
      ? `${usingTemporalVideo ? outputDimensions.split(' · ')[0] : sizeResult}${
          outputFps !== null && outputFps !== fps ? ` · ${Number(outputFps.toFixed(3))} fps` : ''
        }${slowLength ? ` · ${slowLength}` : ''}`
      : '';
    if (selectedMedia && selectedMedia.width > 0 && selectedMedia.height > 0 && out && !restoring) {
      return `${selectedMedia.width} × ${selectedMedia.height} → ${out}`;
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
  role="region"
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
      aria-label={$t('enhance.panel.processingSettingsAria')}
    >
      <section class="control-section top-section">
        <div class="panel-row">
          <div class="panel-key">
            <span class="panel-label">{$t('enhance.panel.task.label')}</span><HelpTip
              label={$t('enhance.panel.task.label')}
              text={taskTip}
            />
          </div>
          <div
            class="seg-inline task-switch"
            role="radiogroup"
            aria-label={$t('enhance.panel.task.label')}
          >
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
              {$t('enhance.panel.task.upscaleAndRestore')}
            </button>
            <button
              type="button"
              role="radio"
              aria-checked={settings.task === 'edit'}
              tabindex={settings.task === 'edit' ? 0 : -1}
              disabled={selectedMedia?.kind === 'video' || intelMacEdition || windowsArmEdition}
              title={intelMacEdition
                ? $t('common.notInIntelMacEdition')
                : windowsArmEdition
                  ? $t('common.notInWindowsArmEdition')
                  : selectedMedia?.kind === 'video'
                    ? $t('enhance.panel.task.editPhotosOnly')
                    : undefined}
              class:active={settings.task === 'edit'}
              on:keydown={radioGroupKeydown}
              on:click={() => setTask('edit')}
            >
              {$t('statusBar.action.edit')}
            </button>
          </div>
        </div>
        {#if expandOn}
          <div class="panel-row scope-row mode-row">
            <div class="panel-key">
              <span class="panel-label" id="edit-mode-label">
                {$t('enhance.panel.edit.mode.label')}
              </span><HelpTip
                label={$t('enhance.panel.edit.mode.label')}
                text={$t('enhance.panel.edit.mode.tip')}
              />
            </div>
            <div
              class="seg-inline scope-switch"
              role="radiogroup"
              aria-labelledby="edit-mode-label"
            >
              <button
                type="button"
                role="radio"
                aria-checked={!expandModeOn}
                tabindex={expandModeOn ? -1 : 0}
                class:active={!expandModeOn}
                on:keydown={radioGroupKeydown}
                on:click={() => chooseExpandMode(false)}
              >
                {$t('enhance.panel.edit.mode.change')}
              </button><button
                type="button"
                role="radio"
                aria-checked={expandModeOn}
                tabindex={expandModeOn ? 0 : -1}
                class:active={expandModeOn}
                on:keydown={radioGroupKeydown}
                on:click={() => chooseExpandMode(true)}
              >
                {$t('expand.bar.name')}
              </button>
            </div>
          </div>
        {/if}
        {#if scopeSwitchShown}
          <div class="panel-row scope-row">
            <div class="panel-key">
              <span class="panel-label" id="scope-label">
                {$t('enhance.panel.appliesTo')}
              </span><HelpTip label={$t('enhance.panel.appliesTo')} text={scopeTip} />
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
        {#if settings.task && !expandModeOn}
          <div
            class="recipe-bar"
            class:single={settings.task === 'edit' || !settings.suggestions || !diagnosisSupported}
          >
            <Popover
              bind:open={recipesOpen}
              align="left"
              label={$t('recipes.title')}
              width={260}
              triggerClass="button compact recipe-bar-btn recipes-trigger"
              disabled={settingsLocked}
              let:close
            >
              <svelte:fragment slot="trigger">
                <span>{$t('recipes.title')}</span><svg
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
                    ? $t('enhance.panel.recipes.forThisVideo')
                    : $t('enhance.panel.recipes.forThisPhoto')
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
                <span>{$t('enhance.panel.suggest')}</span>
              </button>
            {/if}
          </div>
        {/if}
        {#if settings.task && settings.task !== 'edit'}
          <div class="preset-block">
            <div class="panel-row">
              <div class="panel-key">
                <span class="panel-label" id="preset-label">
                  {$t('performance.v3.defaultPresetLabel')}
                </span><HelpTip label={$t('performance.v3.defaultPresetLabel')} text={presetTip} />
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
                    title={`${qualityBlurb(quality as 'quick' | 'best', $t)}${(quality === 'quick' ? quickDownload : bestDownload) ? ` · ${quality === 'quick' ? quickDownload : bestDownload}` : ''}`}
                    on:keydown={radioGroupKeydown}
                    on:click={() => applyPreset(quality as 'quick' | 'best')}
                  >
                    {quality === 'quick' ? $t('benchmark.role.quick') : $t('benchmark.role.best')}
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
                    aria-label={$t('enhance.panel.preset.resetAria')}
                    title={activeQuality === 'custom'
                      ? $t('enhance.panel.preset.resetCustomTitle')
                      : $t('enhance.panel.preset.backToModels', { quality: qualityName })}
                    on:click={() =>
                      activeQuality === 'custom' ? applyPreset('best') : resetPicks()}
                  >
                    {$t('enhance.panel.preset.reset')}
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
          <section
            class="control-section"
            aria-label={expandModeOn ? $t('expand.bar.name') : $t('enhance.panel.edit.promptAria')}
          >
            {#if expandModeOn}
              <ExpandSection
                media={expandPhoto}
                sides={(expandPhoto && $expandSides[expandPhoto.id]) || NO_SIDES}
                shape={expandShapeHere}
                bind:prompt={$expandPrompt}
                downloadSize={expandDownload}
                locked={settingsLocked}
                closed={paintClosedHere}
                masked={Boolean(editMasked)}
                referenceCount={hasEditRefs ? (editReferences?.length ?? 0) : 0}
                onShape={expandShapeChosen}
                onSides={expandSidesTyped}
                clearMask={() => clearEditMask?.()}
              />
            {:else}
              <div class="panel-head eyebrow-row">
                <span class="panel-head-key">
                  <span class="panel-head-title">
                    {$t('enhance.panel.edit.whatToChange')}
                  </span><HelpTip
                    label={$t('enhance.panel.edit.whatToChange')}
                    text={whatToChangeTip}
                  />
                </span>
                {#if promptExamples.length > 0}
                  <Popover
                    bind:open={examplesOpen}
                    label={$t('enhance.panel.edit.promptExamplesAria')}
                    width={296}
                    triggerClass="button compact edit-prompts-btn"
                    disabled={settingsLocked}
                    let:close
                  >
                    <svelte:fragment slot="trigger">
                      <span>{$t('enhance.panel.edit.examples')}</span><svg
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
            {/if}
            {#if expandModeOn}
              <!-- Expand has its own speed and steps: no Quick or Fast switch. -->
            {:else if editSpeed !== null}
              {@const lightningMeta =
                editSpeed === 'lightning'
                  ? `${$t('enhance.panel.edit.stepsCount', { count: formatNumber(editAddon?.default_steps ?? 4, { useGrouping: false }) })}${addonDownload ? ` · ${$t('enhance.fix.downloadSize', { size: addonDownload })}` : ''}`
                  : $t('enhance.panel.edit.stepsCount', {
                      count: formatNumber(bestSteps, { useGrouping: false }),
                    })}
              <div class="edit-lightning-row">
                <div class="edit-lightning-key">
                  <label class="panel-label" for="edit-lightning">
                    {$t('enhance.panel.edit.lightningLabel')}
                  </label><HelpTip
                    label={$t('enhance.panel.edit.lightningLabel')}
                    text={editLightningTipText}
                  />
                  <span class="edit-lightning-meta">
                    {lightningMeta}
                  </span>
                </div>
                <input
                  id="edit-lightning"
                  class="switch"
                  type="checkbox"
                  role="switch"
                  checked={editSpeed === 'lightning'}
                  disabled={settingsLocked}
                  title={lightningMeta}
                  on:change={(event) =>
                    updateSettings({
                      edit_speed: event.currentTarget.checked ? 'lightning' : 'full',
                    })}
                />
              </div>
            {:else if editModel?.fast_steps}
              {@const fastOn = settings.edit_steps === editModel.fast_steps}
              {@const fastMeta = $t('enhance.panel.edit.stepsCount', {
                count: formatNumber(fastOn ? editModel.fast_steps : bestSteps, {
                  useGrouping: false,
                }),
              })}
              <div class="edit-lightning-row">
                <div class="edit-lightning-key">
                  <label class="panel-label" for="edit-fast">
                    {$t('enhance.panel.edit.fastLabel')}
                  </label><HelpTip
                    label={$t('enhance.panel.edit.fastLabel')}
                    text={$t('enhance.panel.edit.fastTip', {
                      fast: formatNumber(editModel.fast_steps, { useGrouping: false }),
                      default: formatNumber(editModel.default_steps, { useGrouping: false }),
                    })}
                  />
                  <span class="edit-lightning-meta">
                    {fastMeta}
                  </span>
                </div>
                <input
                  id="edit-fast"
                  class="switch"
                  type="checkbox"
                  role="switch"
                  checked={fastOn}
                  disabled={settingsLocked}
                  title={fastMeta}
                  on:change={(event) =>
                    updateSettings({
                      edit_steps: event.currentTarget.checked ? editModel.fast_steps : 0,
                    })}
                />
              </div>
            {/if}
            {#if !expandModeOn}
              <EditLorasRow
                model={editModel}
                features={engineFeatures}
                loras={editUserLoras}
                note={editUserLoraNote}
                picking={editUserLorasPicking}
                locked={settingsLocked}
                {lockReason}
                onAdd={async () => {
                  await chooseEditUserLoras?.();
                }}
                onRemove={async (id) => {
                  await removeEditUserLora?.(id);
                }}
                onWeight={async (id, weight) => {
                  await setEditUserLoraWeight?.(id, weight);
                }}
              />
            {/if}
            <div class="panel-row edit-after-row">
              <div class="panel-key">
                <span class="panel-label">{$t('enhance.panel.after.label')}</span><HelpTip
                  label={$t('enhance.panel.after.label')}
                  text={$t('enhance.panel.after.tip')}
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
                  /><span>{$t('enhance.panel.after.upscaleResult')}</span>
                </label>
                <select
                  class="edit-after-scale"
                  aria-label={$t('enhance.panel.after.scaleAria')}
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
          <section class="control-section" aria-label={$t('statusBar.action.upscale')}>
            <div class="panel-head">
              <span class="panel-head-title">{$t('statusBar.action.upscale')}</span>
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
                  <span class="panel-label" id="method-label">
                    {$t('enhance.fix.method')}
                  </span><HelpTip
                    label={$t('enhance.fix.method')}
                    text={settings.task === 'video'
                      ? $t('enhance.panel.method.tipVideo')
                      : $t('enhance.panel.method.tipPhoto', { model: 'Kandinsky ImageSR 2.0' })}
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
                      ? $t('enhance.panel.method.perFrameTitle')
                      : $t('enhance.panel.method.faithfulTitle')}
                    on:keydown={radioGroupKeydown}
                    on:click={() =>
                      setUpscaleMethod ? setUpscaleMethod('faithful') : applyPreset(presetKind)}
                  >
                    {settings.task === 'video'
                      ? $t('modelLibrary.alternative.perFrame')
                      : $t('modelLibrary.alternative.faithful')}
                  </button><button
                    type="button"
                    role="radio"
                    aria-checked={methodIsGenerative}
                    tabindex={methodIsGenerative ? 0 : -1}
                    class:active={methodIsGenerative}
                    disabled={settings.task === 'video'
                      ? !preferredVideoBundle && !usingTemporalVideo
                      : !preferredPhotoBundle && !chosenPhotoModel}
                    title={settings.task === 'video'
                      ? videoAiUnavailableReason ||
                        $t('enhance.panel.method.redrawVideoTitle', {
                          models: 'FlashVSR v1.1 / SeedVR2',
                        })
                      : creativeUnavailableReason ||
                        $t('enhance.panel.method.redrawPhotoTitle', {
                          model: 'Kandinsky ImageSR 2.0',
                        })}
                    on:keydown={radioGroupKeydown}
                    on:click={() => {
                      if (setUpscaleMethod) setUpscaleMethod('generative');
                      else if (settings.task === 'video' && preferredVideoBundle)
                        pickVideoModel?.(preferredVideoBundle);
                      else if (preferredPhotoBundle) pickPhotoModel?.(preferredPhotoBundle);
                    }}
                  >
                    {$t('paint.textFind.redrawLabel')}
                  </button>
                </div>
              </div>
            {/if}
            {#if !methodIsGenerative}
              {@const contentTitle = contentDisabledBySame
                ? $t('enhance.panel.content.disabledSame')
                : contentAuto && contentAutoReason
                  ? $t('enhance.panel.content.autoDetected', { reason: contentAutoReason })
                  : undefined}
              <div class="panel-row" title={contentTitle}>
                <div class="panel-key">
                  <span class="panel-label" id="content-label">
                    {$t('enhance.panel.content.label')}
                  </span><HelpTip
                    label={$t('enhance.panel.content.label')}
                    text={settings.task === 'video'
                      ? $t('enhance.panel.content.tipVideo')
                      : $t('enhance.panel.content.tipPhoto')}
                  />
                </div>
                <div class="upscale-model-control">
                  <Popover
                    bind:open={contentOpen}
                    label={$t('enhance.panel.content.label')}
                    triggerClass="select-trigger upscale-content-trigger"
                    triggerLabel={$t('enhance.panel.content.triggerAria', { value: contentValue })}
                    triggerTitle={contentTitle}
                    disabled={contentDisabledBySame}
                    width={230}
                    let:close
                  >
                    <svelte:fragment slot="trigger">
                      <span class="select-trigger-text">{contentValue}</span><svg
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
                    <ModelPicker
                      compact
                      showHead={false}
                      options={contentOptions}
                      menuName={$t('enhance.panel.content.label')}
                      disabled={contentDisabledBySame}
                      choose={(id) => {
                        setContent(id as typeof settings.content);
                        close(true);
                      }}
                    />
                  </Popover>
                </div>
              </div>
            {/if}
            {#if fitsStretchShown}
              <div class="panel-row">
                <div class="panel-key">
                  <span class="panel-label" id="stretch-label">
                    {$t('enhance.panel.fits.stretch')}
                  </span><HelpTip
                    label={$t('enhance.panel.fits.stretch')}
                    text={$t('enhance.panel.fits.stretchTip')}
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
                    {$t('settings.general.previewPatch.auto')}
                  </button><button
                    type="button"
                    role="radio"
                    aria-checked={fitsStretchValue === 'none'}
                    tabindex={fitsStretchValue === 'none' ? 0 : -1}
                    class:active={fitsStretchValue === 'none'}
                    on:keydown={radioGroupKeydown}
                    on:click={() => updateSettings({ fits_stretch: 'none' })}
                  >
                    {$t('enhance.panel.fits.none')}
                  </button>
                </div>
              </div>
            {/if}
            <div class="panel-row">
              <div class="panel-key">
                <span class="panel-label" id="size-label">
                  {$t('modelLibrary.kv.size')}
                </span><HelpTip
                  label={$t('modelLibrary.kv.size')}
                  text={usingTemporalVideo
                    ? flashVideo
                      ? $t('enhance.panel.size.tipTemporalFlash', { model: 'FlashVSR' })
                      : $t('enhance.panel.size.tipTemporal')
                    : settings.task === 'video'
                      ? sizeMaxScale === 2
                        ? $t('enhance.panel.size.tipVideo2x')
                        : $t('enhance.panel.size.tipVideoMulti', {
                            max: formatNumber(sizeMaxScale, { useGrouping: false }),
                          })
                      : `${
                          chosenPhotoModel
                            ? photoModelRunsAt1x(chosenPhotoModel)
                              ? $t('enhance.panel.size.tipPhotoGenerative')
                              : $t('enhance.panel.size.tipPhotoGenerativeNoSame')
                            : sizeMaxScale === 2
                              ? $t('enhance.panel.size.tipPhoto2x')
                              : $t('enhance.panel.size.tipPhotoMulti', {
                                  max: formatNumber(sizeMaxScale, { useGrouping: false }),
                                })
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
                    label={$t('enhance.panel.size.targetAria')}
                    width={244}
                    triggerClass={targetOn ? 'active' : ''}
                    triggerTitle={$t('enhance.panel.size.targetTriggerTitle')}
                    triggerRole="radio"
                    triggerChecked={targetOn}
                    triggerTabIndex={targetOn ? 0 : -1}
                    triggerKeydown={radioGroupKeydown}
                    bind:open={videoTargetOpen}
                    let:close
                  >
                    <svelte:fragment slot="trigger">
                      {targetOn
                        ? `${settings.video_target_resolution}p`
                        : $t('enhance.panel.size.target')}
                    </svelte:fragment>
                    <div class="video-target-pop">
                      <div class="video-target-head">{$t('enhance.panel.size.targetHead')}</div>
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
                        {$t('enhance.panel.size.targetNote')}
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
                      aria-label={scale === 1 ? $t('recipes.plan.sameSize') : undefined}
                      aria-labelledby={scale === 1 ? undefined : `size-main-${scale}`}
                      aria-describedby={isNative ? `size-native-${scale}` : undefined}
                      aria-checked={active}
                      tabindex={active || (!customOn && !anyScaleActive && scale === 1) ? 0 : -1}
                      class:active
                      class:with-sub={isNative}
                      disabled={scaleBlocked}
                      title={scaleBlocked
                        ? videoAllowedScales
                          ? $t('enhance.panel.size.allowedScales', {
                              scales: videoAllowedScales
                                .map((s) => (s === 1 ? $t('recipes.plan.sameSize') : `${s}×`))
                                .join($t('enhance.panel.size.allowedScalesOr')),
                            })
                          : $t('enhance.panel.size.maxScaleBlocked', {
                              max: formatNumber(sizeMaxScale, { useGrouping: false }),
                            })
                        : scale === 1
                          ? $t('recipes.plan.sameSize')
                          : isNative
                            ? $t('enhance.panel.size.nativeTitle', {
                                scale: formatNumber(scale, { useGrouping: false }),
                              })
                            : nativeUpscaleScale > scale
                              ? $t('enhance.panel.size.resizedFromNativeTitle', {
                                  scale: formatNumber(scale, { useGrouping: false }),
                                  native: formatNumber(nativeUpscaleScale, {
                                    useGrouping: false,
                                  }),
                                })
                              : undefined}
                      on:keydown={radioGroupKeydown}
                      on:click={() => setSize(scale)}
                    >
                      <span id={`size-main-${scale}`}>
                        {scale === 1 ? $t('enhance.panel.size.same') : `${scale}×`}
                      </span>{#if isNative}<span
                          id={`size-native-${scale}`}
                          class="size-native-sub"
                        >
                          {$t('enhance.panel.size.nativeBadge')}
                        </span>{/if}
                    </button>{/each}{#if customOffered}<Popover
                      label={$t('modelLibrary.kv.size')}
                      width={308}
                      triggerClass={customOn ? 'active' : ''}
                      triggerTitle={$t('enhance.panel.size.customTriggerTitle')}
                      triggerRole="radio"
                      triggerChecked={customOn}
                      triggerTabIndex={customOn ? 0 : -1}
                      triggerKeydown={radioGroupKeydown}
                      bind:open={customOpen}
                    >
                      <svelte:fragment slot="trigger">
                        {$t('enhance.panel.size.custom')}
                      </svelte:fragment>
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
                  <span class="panel-label">{$t('benchmark.task.defaultModel')}</span><HelpTip
                    label={$t('benchmark.task.defaultModel')}
                    control=".upscale-model-trigger"
                    text={usingTemporalVideo
                      ? videoModelTip(selectedVideoModel, $t)
                      : $t('enhance.panel.model.tip')}
                  />
                </div>
                <div class="upscale-model-control">
                  <Popover
                    label={$t('enhance.panel.model.upscaleOptionsAria')}
                    width={308}
                    triggerClass="fix-value upscale-model-trigger"
                    triggerLabel={$t('enhance.panel.model.upscaleTriggerAria', {
                      name: primaryName,
                    })}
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
                        <span class="upscale-model-name-text">
                          {primaryName}
                        </span>{#if upscalerPick}<span class="visually-hidden">
                            {$t('enhance.fix.chosenByYouSr')}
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
                    <div class="fix-pop-head">{$t('enhance.panel.model.upscaleHeading')}</div>
                    <ModelPicker
                      showHead={false}
                      options={upscalePickerOptions}
                      menuName={$t('enhance.panel.model.upscaleHeading')}
                      disabled={settingsLocked}
                      allModelsLabel={$t('enhance.fix.allModelsEllipsis', {
                        count: formatNumber(upscaleModelCount, { useGrouping: false }),
                      })}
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
                          ? $t('modelLibrary.download.waiting')
                          : `${Math.round(upscaleStageDownload.progress)}%`
                        : $t('recipes.step.needsFile')}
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
                          />{:else}{$t('enhance.panel.needsYou.safetensorsRecommended')}{/if}
                      </span>{:else}{keepUnits(upscaleModelNote)}{/if}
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
                          ? $t('enhance.panel.autoRecipe.disabledBusy')
                          : undefined}
                      on:click={openUpscaleLibrary}
                    >
                      {selectedMedia?.kind === 'video'
                        ? $t('enhance.panel.model.tryOthersFrame')
                        : $t('enhance.panel.model.tryOthers')}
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
            {#if fastPreviewDecoderShown && patchLink === 'photo'}
              <div class="panel-row panel-switch-row">
                <div class="panel-key">
                  <label class="panel-label" for="fast-preview-decoder">
                    {$t('enhance.panel.fastPreviewDecoder.label')}
                  </label><HelpTip
                    label={$t('enhance.panel.fastPreviewDecoder.label')}
                    text={$t('enhance.panel.fastPreviewDecoder.tip')}
                  />
                </div>
                <input
                  id="fast-preview-decoder"
                  class="switch"
                  type="checkbox"
                  role="switch"
                  checked={settings.primary_params?.fast_preview_decoder === true}
                  disabled={settingsLocked || Boolean(photoModelReason)}
                  on:change={(event) =>
                    updateSettings({
                      primary_params: {
                        ...settings.primary_params,
                        fast_preview_decoder: event.currentTarget.checked,
                      },
                    })}
                />
              </div>
              {#if fastPreviewDecoderMissingBytes > 0}
                <p class="plan-note fast-preview-decoder-note">
                  {$t('enhance.panel.fastPreviewDecoder.downloadRequired', {
                    size: formatBytes(fastPreviewDecoderMissingBytes),
                  })}
                </p>
              {/if}
            {/if}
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
                  <label class="panel-label" for="source-rate">
                    {$t('enhance.panel.sourceRate.label')}
                  </label><HelpTip
                    label={$t('enhance.panel.sourceRate.label')}
                    text={$t('enhance.panel.sourceRate.tip')}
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
                  {#each sequenceRateOptions(selectedMedia.fps, selectedMedia.sequence_fps, $t) as option (option.value)}<option
                      value={option.value === null ? '' : String(option.value)}
                    >
                      {option.label}
                    </option>{/each}
                </select>
              </div>{/if}
            {#if temporalHidesSteps}
              {#if !(flashVideo && temporalUnavailableReason) && selectedVideoModel?.engine_kind !== 'live_ane'}<VideoMemory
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
                  disabled={Boolean(snapshot.runtime.active_job_id) || hasOwnSettings}
                  on:change={(event) => updateSettings({ video_low_memory: event.detail })}
                />{/if}
              {#if selectedMedia && settings.video_target_resolution && settings.video_target_resolution < Math.min(selectedMedia.width, selectedMedia.height)}<p
                  class="video-target-note target-reduces-note"
                >
                  {$t('enhance.panel.size.targetReducesNotice', {
                    width: formatNumber(selectedMedia.width, { useGrouping: false }),
                    height: formatNumber(selectedMedia.height, { useGrouping: false }),
                    // The size alone: the summary's `· SDR` tag does not belong in the sentence.
                    output: outputDimensions.split(' · ')[0],
                  })}
                </p>{/if}
            {/if}
          </section>

          {#if !temporalHidesSteps}
            {#if settings.task === 'video'}
              <section class="control-section" aria-label={$t('enhance.panel.motionAndTimingAria')}>
                <div class="panel-head">
                  <span class="panel-head-title">{$t('enhance.panel.motionAndTiming')}</span>
                </div>
                {#if scanShown}<div class="panel-row">
                    <div class="panel-key">
                      <label class="panel-label" for="scan">
                        {$t('enhance.panel.scan.label')}
                      </label><HelpTip
                        label={$t('enhance.panel.scan.label')}
                        text={$t(
                          scanFilmListed
                            ? 'enhance.panel.scan.tipWithFilm'
                            : 'enhance.panel.scan.tip',
                        )}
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
                        </option>{/each}<optgroup label={$t('enhance.panel.scan.fieldOrderGroup')}>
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
                      <span class="panel-label" id="deinterlacer-label">
                        {$t('enhance.panel.deinterlacer')}
                      </span><HelpTip
                        label={$t('enhance.panel.deinterlacer')}
                        text={stepModelTip('deinterlace', $t)}
                      />
                    </div>
                    <div class="upscale-model-control">
                      <Popover
                        bind:open={deinterlacerOpen}
                        label={$t('enhance.panel.deinterlacerOptionsAria')}
                        triggerClass="fix-value upscale-model-trigger deinterlacer-trigger"
                        triggerLabel={$t('enhance.panel.deinterlacerTriggerAria', {
                          value: deinterlacerValue,
                        })}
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
                        <div class="fix-pop-head">{$t('enhance.panel.deinterlacer')}</div>
                        <StepModelSelect
                          step={SCAN_STEP}
                          models={snapshot.catalog.models}
                          {settings}
                          updateSettings={(patch) => {
                            updateSettings(patch);
                            close(true);
                          }}
                          label={$t('enhance.panel.deinterlacer')}
                          tip={stepModelTip('deinterlace', $t)}
                          showHead={false}
                          disabled={settingsLocked || !scanSupported}
                          device={activeDevice}
                        />
                      </Popover>
                    </div>
                  </div>{/if}
                <div class="panel-row">
                  <div class="panel-key">
                    <label class="panel-label" for="frame-rate">
                      {$t('enhance.panel.frames.label')}
                    </label><HelpTip
                      label={$t('enhance.panel.frames.label')}
                      text={$t(
                        slowSupported
                          ? 'enhance.panel.frames.tipWithSlow'
                          : 'enhance.panel.frames.tipBase',
                        { model: 'RIFE' },
                      )}
                    />
                  </div>
                  <select
                    id="frame-rate"
                    disabled={hasOwnSettings || preservingHdr || !interpolationSupported}
                    title={hasOwnSettings
                      ? sharedScopeTitle
                      : preservingHdr
                        ? $t('enhance.finish.hdrPreservedReason')
                        : !interpolationSupported
                          ? $t('enhance.panel.frames.engineUnsupported')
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
                      {$t('modelExample.original')}
                    </option>{#each ['after_upscale', 'before_upscale'] as order}<optgroup
                        label={order === 'after_upscale'
                          ? $t('enhance.panel.frames.addAfterGroup')
                          : $t('enhance.panel.frames.addBeforeGroup')}
                      >
                        {#each ['x2', 'x4', 'fps60', 'fps120'] as target}{@const fLabel =
                            frameLabel(
                              target as Exclude<InterpolationTarget, 'off'>,
                              baseFps,
                            )}<option value={`${target}:${order}`} disabled={highDepth}>
                            {order === 'before_upscale'
                              ? $t('enhance.panel.frames.beforeUpscalingSuffix', { label: fLabel })
                              : fLabel}
                          </option>{/each}
                      </optgroup>{/each}{#if slowSupported || slowMotion}<optgroup
                        label={$t('enhance.panel.frames.slowMotionGroup')}
                      >
                        {#each [2, 4].filter((factor) => slowSupported || settings.video_interpolation === `x${factor}`) as factor}<option
                            value={`slow:x${factor}`}
                            disabled={!slowSupported || highDepth}
                          >
                            {slowLabel(factor as 2 | 4, $t)}
                          </option>{/each}
                      </optgroup>{/if}
                  </select>
                </div>
                <FixList
                  {preservingHdr}
                  {hasOwnSettings}
                  {sharedScopeTitle}
                  onlyIds={MOTION_FIX_IDS}
                  hideHead={true}
                  showAll={true}
                  heading={$t('enhance.panel.motionAndTiming')}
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
              <section
                class="control-section"
                aria-label={$t('enhance.panel.cleanUpAndDetailAria')}
              >
                <FixList
                  {preservingHdr}
                  {hasOwnSettings}
                  {sharedScopeTitle}
                  excludeIds={VIDEO_CLEANUP_EXCLUDE}
                  heading={$t('enhance.panel.cleanUpAndDetail')}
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
                  heading={$t('enhance.panel.detailAndLook')}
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
                  {preservingHdr}
                  {hasOwnSettings}
                  {sharedScopeTitle}
                  onlyIds={AUDIO_FIX_IDS}
                  hideHead={true}
                  showAll={true}
                  heading={$t('modelLibrary.group.audio')}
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
              <section class="control-section" aria-label={$t('enhance.panel.cleanUp')}>
                <FixList
                  {preservingHdr}
                  heading={$t('enhance.panel.cleanUp')}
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
                      ? $t('enhance.panel.background.engineUnsupported')
                      : cutoutDownload
                        ? $t('enhance.panel.background.titleWithDownload', {
                            model: 'BiRefNet',
                            size: cutoutDownload,
                          })
                        : $t('enhance.panel.background.title', { model: 'BiRefNet' })}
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
                      <span class="fix-name">{$t('modelCatalog.step.removeBackground')}</span>
                    </label>
                    <HelpTip
                      label={$t('modelCatalog.step.removeBackground')}
                      text={cutoutDownload
                        ? $t('enhance.panel.background.tipWithDownload', {
                            model: 'BiRefNet',
                            size: cutoutDownload,
                          })
                        : $t('enhance.panel.background.tip', { model: 'BiRefNet' })}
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
              <section class="control-section" aria-label={$t('enhance.panel.detailAndLookAria')}>
                <FinishList
                  heading={$t('enhance.panel.detailAndLook')}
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
          <section
            class="control-section model-section"
            aria-label={$t('enhance.panel.edit.modelPlanAria')}
          >
            <div class="panel-head eyebrow-row">
              <span class="panel-head-title">{$t('benchmark.task.defaultModel')}</span>
              <span class="eyebrow-actions">
                {#if !noRestoreModel && !plan.some((stage) => stage.role === 'primary')}<button
                    class="link-button"
                    type="button"
                    disabled={settingsLocked}
                    title={settingsLocked ? lockedTitle : undefined}
                    on:click={() => openLibrary('edit')}
                  >
                    {$t('enhance.fix.allModelsEllipsis', {
                      count: formatNumber(editModelCount, { useGrouping: false }),
                    })}
                  </button>{/if}
              </span>
            </div>
            <div
              class="plan"
              role="list"
              aria-label={$t('enhance.panel.edit.stagesAria')}
              aria-busy={planState.status === 'loading' && !planState.first ? 'true' : undefined}
            >
              {#each plan.filter((stage) => stage.kind !== 'edit_addon' && stage.kind !== 'expand_addon') as stage (`${stage.role}:${stage.fix ?? stage.kind}`)}
                {@const name = stage.editModel
                  ? stage.editModel.cpu_only && editPreviews
                    ? $t('enhance.panel.edit.mageFlowCpu', {
                        model: stage.editModel.cpu_fallback
                          ? editFamilyLabel(stage.editModel.family)
                          : 'Mage-Flow',
                      })
                    : editFamilyLabel(stage.editModel.family)
                  : stage.custom !== undefined
                    ? (customModels(settings).find(
                        (model) => model.path === settings.custom_model_path,
                      )?.name ?? $t('enhance.fix.checkpointFallback'))
                    : ''}
                {@const fitText =
                  editFit === 'too_heavy' && (!editOverMinimum || editSysState?.minimumExceedsTotal)
                    ? // The warning card below gives the reason in full: not "Too heavy" twice.
                      editNote
                      ? ''
                      : editFitLabel('too_heavy', $t)
                    : editOverMinimum
                      ? $t('enhance.panel.edit.largerThanGpu')
                      : editFit !== 'unknown' && editFit !== 'runs'
                        ? editFitLabel(editFit, $t)
                        : ''}
                {@const sizeOptions =
                  stage.kind === 'edit' && stage.role === 'primary'
                    ? editSizeOptionsFor(stage.editModel)
                    : []}
                {@const sizeRow = Boolean(stage.editModel && sizeOptions.length)}
                {@const baseParts = stage.editModel
                  ? [sizeRow ? '' : editVariantName(stage.editModel, $t), fitText].filter(Boolean)
                  : []}
                {@const meta = stage.editModel
                  ? [
                      ...baseParts,
                      expertChanges.length ? $t('enhance.panel.edit.expertSettings') : '',
                      stage.kind === 'edit' ? expandMeta : '',
                    ]
                      .filter(Boolean)
                      .join(' · ')
                  : ''}
                {@const metaTitle = stage.editModel
                  ? [...baseParts, ...expertChanges, stage.kind === 'edit' ? expandMeta : '']
                      .filter(Boolean)
                      .join(' · ')
                  : ''}
                <div class="plan-row edit-model-row" role="listitem">
                  <!-- The plan's labels are English keys: the edit row names the task in the UI's language. -->
                  <span class="stage">
                    {stage.kind === 'edit' ? $t('statusBar.action.edit') : stage.label}
                  </span>
                  {#if stage.editModel}
                    <div class="upscale-model-control">
                      <Popover
                        label={$t('enhance.panel.edit.modelOptionsAria')}
                        bind:open={editPickerOpen}
                        width={308}
                        triggerClass="fix-value edit-model-trigger"
                        triggerLabel={$t('enhance.panel.edit.modelTriggerAria', { name })}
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
                        <div class="fix-pop-head">{$t('enhance.panel.edit.modelHeading')}</div>
                        <ModelPicker
                          showHead={false}
                          options={editPickerOptions}
                          menuName={$t('enhance.panel.edit.modelHeading')}
                          disabled={settingsLocked}
                          allModelsLabel={$t('enhance.fix.allModelsEllipsis', {
                            count: formatNumber(editModelCount, { useGrouping: false }),
                          })}
                          onAllModels={() => {
                            close(true);
                            openLibrary('edit');
                          }}
                          choose={(modelId) => {
                            chooseEditFamily(modelId);
                            close(true);
                          }}
                        />
                      </Popover>
                      {#if stage.needsFile && !stage.installed}
                        <span class="state warn">{$t('recipes.step.needsFile')}</span>
                      {/if}
                    </div>
                  {:else}
                    <div class="name" title={name || undefined}>{name}</div>
                    <div class="plan-end">
                      <span class="state" class:warn={stage.needsFile}>
                        {stage.needsFile && !stage.installed ? $t('recipes.step.needsFile') : ''}
                      </span>
                    </div>
                  {/if}
                  {#if sizeRow && stage.editModel}
                    {@const sizeValue = editSizeLabel(stage.editModel, $t)}
                    <span class="stage edit-size-key">
                      <span>{$t('enhance.panel.edit.size')}</span><HelpTip
                        label={$t('enhance.panel.edit.size')}
                        text={$t('modelSizes.tip')}
                      />
                    </span>
                    <div class="upscale-model-control edit-size-control">
                      <Popover
                        label={$t('enhance.panel.edit.sizeOptionsAria')}
                        bind:open={editSizeOpen}
                        width={308}
                        triggerClass="fix-value edit-model-trigger edit-size-trigger"
                        triggerLabel={$t('enhance.panel.edit.sizeTriggerAria', {
                          value: sizeValue,
                        })}
                        triggerTitle={settingsLocked ? lockedTitle : sizeValue}
                        disabled={settingsLocked}
                        let:close
                      >
                        <svelte:fragment slot="trigger">
                          <span class="upscale-model-name">
                            <span class="upscale-model-name-text">{sizeValue}</span>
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
                        <div class="fix-pop-head">{$t('enhance.panel.edit.size')}</div>
                        <ModelPicker
                          compact
                          showHead={false}
                          options={sizeOptions}
                          menuName={$t('enhance.panel.edit.size')}
                          disabled={settingsLocked}
                          choose={(modelId) => {
                            chooseEditModel(modelId);
                            close(true);
                          }}
                        />
                      </Popover>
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
                            />{:else}{$t('enhance.panel.needsYou.safetensorsRecommended')}{/if}
                        </span>{:else}{meta}{/if}
                    </p>{/if}{#if editKindHint && stage.editModel}
                    <div class="plan-extra edit-kind-hint">
                      <span class="edit-kind-hint-copy">
                        <span>
                          {$t('enhance.panel.edit.suitsBetter', {
                            family: editKindHint.familyName,
                          })}
                        </span><HelpTip label={editKindHint.familyName} text={editKindHint.tip} />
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
              ariaLabel={$t('enhance.panel.lastErrorAria')}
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
              ariaLabel={$t('modelLibrary.missingFolder.aria')}
              message={$t('enhance.panel.missingFolder.message', {
                path: settings.model_directory ?? '',
              })}
              actions={[
                {
                  label: $t('modelLibrary.missingFolder.chooseFolder'),
                  onClick: () => void chooseModelFolder(),
                },
                {
                  label: $t('enhance.panel.missingFolder.useDefault'),
                  onClick: () => void resetModelFolder(),
                },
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
            extraLoraBytes={editActiveLoraBytes}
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
        {@const name = stageName(stage, $t)}
        {@const step = needsYouStep(stage, $t)}
        {@const head = name ? `${step} · ${name}` : step}
        <div class="needs-you">
          <p class="needs-you-head">{head}</p>
          {#if stage.custom !== undefined}
            <button class="button" disabled={settingsLocked} on:click={chooseCustomModel}>
              {settings.custom_model_path
                ? $t('enhance.panel.needsYou.chooseAnotherCheckpoint')
                : $t('modelLibrary.action.chooseCheckpoint')}
            </button>
            {#if customModelNeedsOptIn}
              {#if intelMacEdition}
                <p class="needs-you-note">
                  {$t('enhance.panel.needsYou.pickleUnsupportedIntelMac')}
                </p>
              {:else}
                <label class="terms">
                  <input
                    type="checkbox"
                    disabled={settingsLocked}
                    checked={settings.allow_unsafe_pickle_model}
                    on:change={(event) => void changeCheckpointConsent(event.currentTarget.checked)}
                  />
                  {$t('enhance.panel.needsYou.allowPickle')}
                </label>
              {/if}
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
              {$t('enhance.panel.needsYou.chooseEditFiles')}
            </button>
          {:else if target && !stage.installed}
            {#if (stage.model ?? stage.editModel)?.terms_acceptance_required}
              <label class="terms">
                <input
                  type="checkbox"
                  disabled={settingsLocked}
                  bind:checked={termsAccepted[target.model_id]}
                />
                {$t('modelLibrary.terms.acceptModel')}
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
                {$t('modelLibrary.action.chooseExternalCheckpoint')}
              </button>
            {/if}
          {:else if settings.task === 'edit' && stage.kind === 'edit' && stage.installed && editModel?.terms_acceptance_required}
            <label class="terms">
              <input
                type="checkbox"
                disabled={settingsLocked}
                bind:checked={termsAccepted[editModel.model_id]}
              />
              {$t('enhance.panel.needsYou.editLicenseTerms', { license: editModel.license_name })}
            </label>
          {/if}
        </div>
      {/each}{#if hasNothingToRun}
        <InlineMessage tone="warning" class="inline-warning" message={nothingToRunReason} />
      {:else if unpaintedNote}
        <InlineMessage tone="warning" class="inline-warning" message={unpaintedNote} />
      {/if}{#if removeWholeNote}
        <InlineMessage tone="warning" class="inline-warning" message={removeWholeNote} />
      {/if}{#if removeGenerativeNote}
        <InlineMessage
          tone="warning"
          class="inline-warning"
          message={removeGenerativeNote}
          actionLabel={$t('enhance.panel.removeGenerative.useMiGan', { model: 'MI-GAN' })}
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
          message={$t('enhance.panel.hdr.sdrOutputSelected')}
        />
      {/if}{#if settings.task === 'video' && selectedMedia?.hdr_format && preservingHdr && !hdrModelCompatible}
        <InlineMessage
          tone="warning"
          class="inline-warning"
          message={$t('enhance.panel.hdr.chooseHat', { model: 'HAT' })}
        />
      {/if}{#if !fixPlanSupported && snapshot.engine}
        <InlineMessage
          tone="warning"
          class="inline-warning"
          message={$t('enhance.panel.fixPlanSingleWarning')}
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
              {$t('customEditModel.chooseRuntime')}
            </button>{/if}
          {#if editAlternativeText && useEditAlternative && !editMemoryPreview?.smaller_size}
            <button class="link-button" type="button" on:click={useEditAlternative}>
              {editAlternativeText}
            </button>
          {:else if editMemoryPreview?.smaller_size && useEditAlternative}
            <button class="link-button" type="button" on:click={useEditAlternative}>
              {$t('enhance.panel.edit.useSizePx', {
                size: formatNumber(editMemoryPreview.smaller_size, { useGrouping: false }),
              })}
            </button>
          {/if}
          {#if editBlockReason && editPreviews && checkEditMemory && !editBlockReason.startsWith($t('enhance.panel.edit.checkingPrefix')) && !runBusy}
            <button class="link-button" type="button" on:click={checkEditMemory}>
              {$t('engine.action.checkAgain')}
            </button>
          {/if}
          {#if editBlockReason && editPreviews && settings.edit_model_id && useRecommendedEdit}
            <button class="link-button" type="button" on:click={useRecommendedEdit}>
              {$t('modelSizes.action.useRecommended')}
            </button>
          {/if}
        </InlineMessage>
      {/if}{#if expandNeedsModel}
        <InlineMessage tone="warning" class="inline-warning">
          {expandNeedsModel.text}
          {#if expandNeedsModel.action}<button
              class="link-button"
              type="button"
              on:click={expandNeedsModel.use}
            >
              {expandNeedsModel.action}
            </button>{/if}
        </InlineMessage>
      {/if}{#if editMaskSofter}
        <InlineMessage
          tone="warning"
          class="inline-warning"
          message={$t('enhance.panel.edit.maskSofterWarning')}
        />
      {/if}{#if planState.status === 'error'}
        <InlineMessage
          tone="warning"
          class="inline-warning"
          title={planState.message}
          message={$t('enhance.panel.plan.errorMessage')}
          onTryAgain={retryPlan}
        />
      {:else if disabledStartReason && !hasNothingToRun && !removeGenerativeNote && !removeWholeNote && !formatWarning && !(usingTemporalVideo && temporalUnavailableReason) && !photoModelReason && !(settings.task === 'video' && selectedMedia?.hdr_format && preservingHdr && !hdrModelCompatible) && !(!fixPlanSupported && snapshot.engine) && !editNote && !expandNeedsModel}
        <InlineMessage tone="warning" class="inline-warning" message={disabledStartReason} />
      {/if}{#if settings.task !== 'edit' && planState.status !== 'error'}
        <Popover
          bind:open={planOpen}
          placement="sheet"
          label={$t('enhance.panel.advancedSettings')}
          triggerClass={`foot-line foot-plan foot-advanced foot-trigger${
            planState.status === 'loading' && planState.first ? ' muted' : ''
          }${planDimmed ? ' dimmed' : ''}`}
          triggerDescribedBy={planLineLabel ? 'foot-plan-detail' : undefined}
          triggerTitle={planLineTitle}
          triggerBusy={planState.status === 'loading' && !planState.first}
          let:close
        >
          <svelte:fragment slot="trigger">
            <span class="foot-advanced-key">{$t('enhance.panel.advancedSettings')}</span>
            <span class="foot-advanced-value" class:marked={activePlanMarks.length > 0}>
              {#if activePlanMarks.length > 0}{#each activePlanMarks as mark, index (index)}{#if index > 0}{' → '}{/if}<span
                    class={`foot-plan-step ${mark.state}`}
                  >
                    {mark.state === 'done' ? `✓ ${mark.name}` : mark.name}
                  </span>{/each}{:else if planState.status === 'loading' && planState.first}{$t(
                  'enhance.panel.plan.preparingEllipsis',
                )}{:else if planSteps.length > 0}{hasCustomModels
                  ? $t('enhance.panel.plan.customPrefix')
                  : ''}{$t('enhance.panel.plan.stepsCount', {
                  count: planSteps.length,
                })}{:else}{$t('enhance.panel.plan.nothingToRun')}{/if}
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
          label={$t('recipes.field.output')}
          triggerClass="foot-line foot-output foot-trigger"
          triggerTitle={outputLineTitle}
          let:close
        >
          <svelte:fragment slot="trigger">
            <span class="foot-output-key">{$t('recipes.field.output')}</span>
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
      {/if}{#if costAnswerShown || costHolding}
        <div
          class="foot-line foot-cost"
          bind:this={footCost}
          style:min-height={costHoldHeight ? `${costHoldHeight}px` : undefined}
          aria-busy={costHolding ? 'true' : undefined}
        >
          <span class="foot-output-key">{$t('enhance.panel.foot.time')}</span>
          {#if costHolding}<span class="foot-cost-time">…</span>
          {:else}<span
              class="foot-cost-time"
              title={costTitle}
              aria-describedby="start-estimate-description"
            >
              {#if costTime.action === 'benchmark'}<span class="foot-cost-value" aria-hidden="true">
                  {costTime.text}
                </span><span class="visually-hidden">{costTime.spoken}</span><button
                  type="button"
                  class="foot-cost-link"
                  title={costTitle}
                  aria-describedby="start-estimate-description"
                  on:click={() => openSettings('benchmark')}
                >
                  {costTime.label}
                </button>{:else}<span class="foot-cost-visual" aria-hidden="true">
                  <span class="foot-cost-value">{costTime.text}</span>{#if costTime.label}
                    {' '}<span class="foot-cost-word">{costTime.label}</span>
                  {/if}
                </span><span class="visually-hidden">{costTime.spoken}</span>{/if}
            </span><span id="start-estimate-description" class="visually-hidden">
              {costTitle}
            </span>{/if}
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
    /* Optical centre: the icon is lighter than the word, so the pair moves left by about half
       the icon's share and the word reads as centred (owner, 20 Dec). */
    padding-inline: calc(var(--space-4) + var(--space-1) / 2)
      calc(
        var(--space-4) + var(--space-1) / 2 +
          (var(--space-5) + var(--space-1) / 2 + var(--space-3)) / 2
      );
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
    /* The key column grows with the interface scale, as in the shared rows (styles.css). */
    grid-template-columns: calc(76px + var(--panel-key-extra, 0px)) minmax(0, 1fr);
    margin-top: var(--space-4);
    padding: 0;
    gap: 0;
  }
  .edit-model-row {
    grid-template-columns: calc(68px + var(--panel-key-extra, 0px)) minmax(0, 1fr);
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
  /* The Size row sits in the Edit stage's row, right under its Model. */
  .edit-size-key {
    display: inline-flex;
    align-items: center;
    gap: var(--space-1);
    min-width: 0;
    margin-top: var(--space-1);
  }
  .edit-size-control {
    margin-top: var(--space-1);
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
    /* One link, nothing to clamp: hidden overflow cut its focus ring to two bars (D2-21). */
    overflow: visible;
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
