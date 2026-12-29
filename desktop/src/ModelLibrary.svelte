<script lang="ts">
  import { backendDetail } from './lib/backendText';
  import { isIntelMacEdition } from './lib/buildEdition';
  import Progress from './Progress.svelte';
  import { onMount, tick } from 'svelte';
  import {
    available,
    comingSoon,
    comingSoonTip,
    engineSupportsImageModel,
    isComingSoon,
  } from './lib/comingSoon';
  import { customModels } from './lib/customModels';
  import InlineMessage from './InlineMessage.svelte';
  import { plainError } from './lib/plainError';
  import { downloadFailureText, progressBytes, type DownloadFailure } from './lib/downloadProgress';
  import {
    DEREFLECT_FAMILY,
    DEREFLECT_FEATURE,
    DEREFLECT_STEP,
    dereflectChosen,
    dereflectDevice,
    dereflectDownload,
    dereflectFamilySummary,
    dereflectModels,
    dereflectSizeFit,
    dereflectSizeName,
    dereflectTech,
  } from './lib/dereflect';
  import { keptTrialSettings, trialIncompatibility, trialTime } from './lib/modelTrials';
  import { modelDisplayName } from './lib/modelNames';
  import { expandAddonOf } from './lib/expandUi';
  import {
    fixLabel,
    modelDescription,
    modelRole,
    modelRuntimeLabel,
    modelSummary,
    stepLabel,
  } from './lib/modelCopy';
  import {
    choosePresetModel,
    displayName,
    fitFor,
    fixesOf,
    isStepModel,
    libraryModelsForTask,
    modelsForTask,
    rightsAllowPreset,
    servesStep,
  } from './lib/plan';
  import { STEPS, type StepDefinition } from './lib/steps';
  import { chooseFixModel, fixQuality, rememberedFixModel } from './lib/fixStages';
  import { formatBytes } from './lib/format';
  import { activeLocale, formatNumber, t } from './lib/i18n';
  import {
    generativeBlurb,
    generativeHead,
    generativeTip,
    isExtraVariant,
    isPhotoBundleTooHeavy,
    listedPhotoModels,
    photoModelLicences,
    photoModelRequirement,
    photoModelUnavailable,
  } from './lib/photoBundles';
  import {
    NO_SPEEDS,
    hardwareBundleEstimate,
    modelTime,
    referenceFor,
    runBasisText,
    runCell,
    runJob,
    runOf,
    timeBasisText,
    timeCell,
    timesHead,
    type BundleEstimate,
    type HardwareContext,
    type JobPhoto,
    type ModelRun,
    type ModelSpeedsAnswer,
    type SpeedEntry,
    type TimeCell,
  } from './lib/modelTime';
  import {
    familyOf,
    formatFactMemory,
    localQuantNote,
    recommendedSizeForFamily,
    type FamilyContext,
    type LocalQuantContext,
    type SizeLine,
  } from './lib/families';
  import ModelSizes from './ModelSizes.svelte';
  import FileName from './FileName.svelte';
  import ModelExample from './ModelExample.svelte';
  import {
    exampleCaption,
    exampleChoice,
    examplePartner,
    subjectOfCatalog,
    subjectOfEdit,
    subjectOfVideo,
    type ExampleSubject,
  } from './lib/examples';
  import EmptyState from './EmptyState.svelte';
  import HelpTip from './HelpTip.svelte';
  import ImproveEstimate from './ImproveEstimate.svelte';
  import { timeText } from './lib/timeText';
  import { measurement } from './lib/improveEstimate';
  import Dialog from './Dialog.svelte';
  import { formatActionErrorLine, type ActionError } from './lib/actionError';
  import { fitLine, runsOnAccelerator } from './lib/neuralEngine';
  import { shownFit } from './lib/fixRows';
  import {
    frameByFrameTip,
    isVideoTooHeavy,
    severalFramesTip,
    videoAvailability,
    videoEngineName,
    videoFamilySummary,
    videoModelShortName,
    videoModelSummary,
    videoModelsForJob,
    LIVE_ENGINE_KIND,
  } from './lib/videoEngines';
  import {
    estimateModelTrials,
    installMlxComponent,
    modelTimes,
    openCustomModelTutorial,
  } from './lib/api';
  import {
    EDIT_FAMILIES,
    EDIT_GIB,
    EDIT_LIGHTNING_FEATURE,
    editAddonName,
    editCapacity,
    editDevice,
    editExpert,
    editFamilyLabel,
    editFamilySummary,
    editFitFor,
    editFitLabel,
    editHardwareLabel,
    editTimeUnit,
    editModelOverMinimum,
    editNeededMemory,
    editRecommendedSize,
    editRunsQuick,
    editRuntimeLabel,
    editSpeed,
    editSpeedAddon,
    editSystemMemoryState,
    editVariantName,
    FREE_MEMORY_UNKNOWN,
  } from './lib/editing';
  import {
    isLegacyModel,
    isStrictFaithfulModel,
    legacyInfo,
    strictFaithfulInfo,
  } from './lib/legacyModels';
  import type {
    AppSnapshot,
    CatalogModel,
    CatalogVideoModel,
    ContentKind,
    DeviceInfo,
    EditModel,
    FixKind,
    ModelDownloadStatus,
    Quality,
    StartBatchInput,
    TaskKind,
    TrialEstimate,
    UiSettings,
  } from './lib/types';

  export let snapshot: AppSnapshot;
  export let settings: UiSettings;
  export let context: {
    task: TaskKind | '';
    videoTask?: 'upscale' | 'denoise';
    content: Exclude<ContentKind, 'face'>;
    quality: Quality | '';
    slot: 'primary' | 'fix' | 'face' | 'browse' | 'edit' | 'try';
    fix?: Exclude<FixKind, 'faces'>;
    /** A model to open on instead of the one the job uses now. */
    select?: string;
  };
  export let device: DeviceInfo | undefined;
  export let downloads: ModelDownloadStatus[] = [];
  export let downloadErrors: Record<string, string> = {};
  export let downloadFailures: Record<string, DownloadFailure> = {};
  export let downloadDetails: Record<string, string> = {};
  export let cancelDownload: (modelId: string) => Promise<void> = async () => {};
  export let retryDownload: (modelId: string) => Promise<void> = async () => {};
  export let dismissDownloadError: (modelId: string) => void = () => {};
  export let busy = false;
  // While Start waits for downloads, models can still be chosen; the folder cannot move.
  export let folderBusy = false;
  $: folderLocked = busy || folderBusy;
  export let close: () => void;
  export let useForJob: (model: CatalogModel) => void;
  /** The preview patch's two-model comparison; null hides the button (setting Off, no engine). */
  export let tryOnPhoto:
    ((model: CatalogModel | CatalogVideoModel, fix: string, accepted?: boolean) => void) | null =
    null;
  export let tryOnLabel: string | undefined = undefined;
  export let tryOnPhotoOpen = true;
  export let keptDownloadBytes: Readonly<Record<string, number>> = {};
  export let offline = false;
  export let useVideoForJob: (model: CatalogVideoModel) => void = () => {};
  /** Kandinsky ImageSR (a photo bundle) for this job. */
  export let usePhotoForJob: (model: CatalogVideoModel) => void = () => {};
  /** Remember a model for one problem (a fix chip, or Same size with a chip on). */
  export let rememberFix: (model: CatalogModel, fix: Exclude<FixKind, 'faces'>) => void;
  export let forgetFix: (fix: Exclude<FixKind, 'faces'>) => void;
  export let useEditModel: (model: EditModel) => void;
  export let editPreviews: import('./lib/editing').EditMemoryPreview[] | undefined = undefined;
  export let activeEditModel: EditModel | undefined = undefined;
  export let setEditSpeed: ((speed: import('./lib/types').EditSpeed) => void) | undefined =
    undefined;
  export let pin: (model: CatalogModel, quality: 'quick' | 'best') => void;
  // "Try others…": the image, the settings frozen when the sheet opened, and
  // the action that queues one run per ticked model.
  export let trialMedia: { id: string; name: string } | undefined = undefined;
  export let trialBase: StartBatchInput | undefined = undefined;
  export let runTrials: (modelIds: string[]) => Promise<void> = async () => {};
  /** Trials queue behind other work, so only starting one blocks the sheet. */
  export let trialBusy = false;
  export let download: (
    model: CatalogModel | CatalogVideoModel | EditModel,
    accepted?: boolean,
  ) => Promise<void>;
  export let importFile: (model: CatalogModel, accepted: boolean) => Promise<void>;
  export let remove: (model: CatalogModel | CatalogVideoModel | EditModel) => Promise<void>;
  export let chooseCustom: () => Promise<void>;
  export let selectCustomModel: (path: string) => void = () => {};
  export let renameCustomModel: (path: string, name: string) => void = () => {};
  export let actionError: ActionError | null = null;
  export let onShowErrorDetails: ((error: ActionError) => void) | undefined = undefined;
  let renamingPath = '';
  let customName = '';
  export let openCustomEdit: () => void = () => {};
  export let openLicense: (modelId: string, part?: string) => Promise<void>;
  export let openSource: (modelId: string) => Promise<void>;
  /** Opens the page of an example picture's source; rejects with the reason when it cannot. */
  export let openExampleSource: (sourceId: string) => Promise<void> = async () => undefined;
  /** The measured speeds for a device; the library asks on opening and when the hardware changes. */
  export let loadSpeeds: (device: string) => Promise<ModelSpeedsAnswer> = async () => NO_SPEEDS;
  /** Weight-free worker photo bundle memory plans for the selected device. */
  export let photoPlans: Record<string, import('./lib/types').PhotoPlanEntry> = {};
  /** The photo of the job the library was opened from: its own size is the job a time is for. */
  export let jobPhoto: JobPhoto | undefined = undefined;
  export let modelDirectoryMissing = false;
  export let chooseModelFolder: () => Promise<void> = async () => undefined;
  export let resetModelFolder: () => Promise<void> = async () => undefined;

  type GroupId =
    'job' | 'photos' | 'illustration' | 'fix' | 'video' | 'audio' | 'edit' | 'installed' | 'own';

  let group: GroupId =
    context.slot === 'browse' ? 'photos' : context.slot === 'edit' ? 'edit' : 'job';
  let tutorialNote = '';

  async function openTutorial(): Promise<void> {
    tutorialNote = '';
    try {
      await openCustomModelTutorial();
    } catch (error) {
      tutorialNote = String(error);
    }
  }
  // Choosing the model for one problem: a fix chip, or Same size with a chip on.
  $: restoring =
    context.task === 'denoise' || (context.task === 'video' && context.videoTask === 'denoise');
  $: fixing =
    context.fix !== undefined &&
    (context.slot === 'fix' || (context.slot === 'primary' && restoring))
      ? context.fix
      : undefined;
  // A fix or temporal video picker opens on the model the job uses now.
  let selectedId = context.select
    ? context.select
    : context.slot === 'primary' &&
        settings.task === 'upscale' &&
        available(snapshot.catalog.photo_models ?? []).some(
          (model) => model.model_id === settings.selected_model_id,
        )
      ? settings.selected_model_id
      : context.slot === 'primary' &&
          context.task === 'video' &&
          context.videoTask !== 'denoise' &&
          settings.selected_video_model_id !== 'frame_by_frame'
        ? settings.selected_video_model_id
        : context.fix === undefined
          ? ''
          : context.slot === 'fix'
            ? (settings.fix_stages.find((selection) => selection.fix === context.fix)?.model_id ??
              '')
            : context.slot === 'primary' &&
                (context.task === 'denoise' ||
                  (context.task === 'video' && context.videoTask === 'denoise'))
              ? settings.selected_model_id
              : '';
  let listEl: HTMLElement | undefined;
  onMount(() => {
    listEl?.querySelector('.row.selected')?.scrollIntoView?.({ block: 'center' });
  });

  function libraryRowButtons(container: HTMLElement): HTMLButtonElement[] {
    return [
      ...container.querySelectorAll<HTMLButtonElement>(
        'button.row, .installed-row > button.row-select',
      ),
    ];
  }

  function syncLibraryRowTabStops(container: HTMLElement): void {
    const rows = libraryRowButtons(container);
    if (!rows.length) return;
    const active =
      rows.find((row) => row.closest('.row')?.classList.contains('selected')) ??
      rows.find((row) => row === document.activeElement) ??
      rows[0];
    for (const row of rows) {
      const isStop = row === active;
      row.tabIndex = isStop ? 0 : -1;
      const installedRow = row.closest('.installed-row');
      if (installedRow) {
        const removeBtn = installedRow.querySelector<HTMLButtonElement>(
          'button.link-button.danger',
        );
        if (removeBtn) removeBtn.tabIndex = isStop ? 0 : -1;
      }
    }
  }

  function rovingModelList(node: HTMLElement) {
    syncLibraryRowTabStops(node);
    const observer =
      typeof MutationObserver === 'undefined'
        ? null
        : new MutationObserver(() => syncLibraryRowTabStops(node));
    observer?.observe(node, {
      childList: true,
      subtree: true,
      attributes: true,
      attributeFilter: ['class'],
    });
    return {
      destroy() {
        observer?.disconnect();
      },
    };
  }

  function libraryListKeydown(event: KeyboardEvent): void {
    if (!listEl) return;
    if (!['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(event.key)) return;
    const target = event.target as HTMLElement | null;
    if (!target) return;
    const rows = libraryRowButtons(listEl);
    if (!rows.length) return;
    const currentBtn = target.matches('button.row, .installed-row > button.row-select')
      ? (target as HTMLButtonElement)
      : (target.closest('.installed-row')?.querySelector<HTMLButtonElement>('button.row-select') ??
        null);
    if (!currentBtn) return;
    const current = rows.indexOf(currentBtn);
    if (current < 0) return;
    event.preventDefault();
    const next =
      event.key === 'Home'
        ? 0
        : event.key === 'End'
          ? rows.length - 1
          : Math.max(0, Math.min(rows.length - 1, current + (event.key === 'ArrowDown' ? 1 : -1)));
    const nextBtn = rows[next];
    if (!nextBtn) return;
    for (const row of rows) row.tabIndex = row === nextBtn ? 0 : -1;
    nextBtn.scrollIntoView?.({ block: 'nearest' });
    nextBtn.focus();
    if (next !== current) nextBtn.click();
  }
  let termsAccepted = false;
  let showHeavyEdit = false;
  const COMING_SOON_COLLAPSE_THRESHOLD = 3;
  let soonOpenByGroup: Partial<Record<GroupId, boolean>> = {};
  let selectedOwnPath = '';
  // Another model in the details pane starts at its name and example, not where the last one was
  // scrolled to (GUI campaign A-04).
  let detailEl: HTMLElement | undefined;
  $: resetDetailScroll(selectedId);
  function resetDetailScroll(_id: string): void {
    if (detailEl) detailEl.scrollTop = 0;
  }
  let trialIds: string[] = [];
  let trialEstimates: TrialEstimate[] = [];
  let estimateKey = '';
  let estimateError = '';
  let runningTrials = false;

  $: fmtInt = (n: number) => formatNumber(n, { useGrouping: false }, $activeLocale);
  $: fmtBytes = (bytes: number, decimals?: number) => formatBytes(bytes, decimals, $activeLocale);
  $: resolvedTryOnLabel = tryOnLabel ?? $t('modelLibrary.action.tryOnPhoto');
  $: models = available(snapshot.catalog.models).filter(
    (model) => !isStepModel(model) && engineSupportsImageModel(model, snapshot.engine),
  );
  // A step's own model (MI-GAN for Dust & scratches, BiRefNet for the background) is nothing to
  // choose: it is listed under Installed, where it can be read about and removed. An installed
  // model that an older active engine does not yet recognise stays there too.
  $: installedStepModels = available(snapshot.catalog.models).filter(
    (model) =>
      model.installed && (isStepModel(model) || !engineSupportsImageModel(model, snapshot.engine)),
  );
  $: videoModels = available(snapshot.catalog.video_models);
  // The Intel Mac edition has no editing runtime and runs no temporal video engine.
  $: intelMac = isIntelMacEdition(snapshot.build);
  $: if (intelMac && group === 'edit') group = context.slot === 'browse' ? 'photos' : 'job';
  $: videoUnavailable = videoAvailability(
    videoModels,
    snapshot.engine,
    snapshot.capabilities,
    settings.device_id,
    $t,
    intelMac,
  );
  $: jobVideoModels =
    context.slot === 'primary'
      ? videoModelsForJob(snapshot.catalog, context.task, context.videoTask)
      : [];
  // Kandinsky ImageSR (Labs): always listed under Upscale photos while the engine lists its
  // feature, and in Photo / Same size jobs of the primary slot under For this job; an installed
  // variant is under Installed whatever the engine says.
  $: photoBundles = available(snapshot.catalog.photo_models ?? []);
  $: listedBundles = listedPhotoModels(
    snapshot.catalog,
    'upscale',
    snapshot.engine?.features ?? [],
  ).filter((model) => !photoUnavailable[model.model_id]?.hidden);
  $: jobBundles =
    context.slot === 'primary'
      ? listedPhotoModels(snapshot.catalog, context.task, snapshot.engine?.features ?? []).filter(
          (model) => !photoUnavailable[model.model_id]?.hidden,
        )
      : [];
  $: photoUnavailable = Object.fromEntries(
    photoBundles.map((model) => [
      model.model_id,
      photoModelUnavailable(
        model,
        snapshot.engine,
        snapshot.capabilities,
        settings.device_id,
        {
          plan: photoPlans[model.model_id],
          liveAvailableRam: busy ? 0 : snapshot.runtime.live_system_ram_available,
          intelMac,
        },
        $t,
      ),
    ]),
  );
  // The device rules the model out (not its memory): a time for it would be for nowhere.
  $: notOnThisDevice = (unavailable: { tag?: string } | undefined): boolean =>
    unavailable?.tag === $t('modelLibrary.photoBundle.req.notOnCpu') ||
    unavailable?.tag === $t('modelLibrary.photoBundle.req.notOnDevice');
  $: chosenPhotoId =
    settings.task === 'upscale' &&
    photoBundles.some((model) => model.model_id === settings.selected_model_id)
      ? settings.selected_model_id
      : '';
  $: installedPhotoModels = photoBundles.filter((model) => model.installed);
  $: audioModels = available(snapshot.catalog.audio_models ?? []);
  $: editModels = available(snapshot.edit.models);

  type ComingSoonModel = CatalogModel | CatalogVideoModel | EditModel;
  const isSoonIllustration = (model: CatalogModel): boolean =>
    model.purposes.includes('illustration') || model.purposes.includes('anime');
  const isSoonPhotoUpscaler = (model: CatalogModel): boolean =>
    !isSoonIllustration(model) &&
    !model.purposes.includes('text') &&
    model.native_scale > 1 &&
    !model.purposes.includes('face') &&
    (model.purposes.includes('photo') ||
      model.purposes.includes('general') ||
      model.purposes.includes('scans'));
  function soonName(model: ComingSoonModel): string {
    return 'native_scale' in model ? displayName(model) : model.name;
  }
  $: soonRole = (model: ComingSoonModel): string => {
    if ('native_scale' in model) return modelRole(model, $t) || modelDescription(model, $t);
    if ('temporal_window' in model) return videoModelSummary(model, $t);
    return (
      modelRole(model, $t) ||
      editFamilySummary(model.family, $t) ||
      modelDescription(model, $t) ||
      ''
    );
  };
  $: soonDescription = (model: ComingSoonModel): string => {
    if ('description' in model && model.description) return modelDescription(model, $t);
    if ('family' in model && model.family) return editFamilySummary(model.family, $t);
    return '';
  };
  function soonExpectedSize(model: ComingSoonModel): number {
    return model.expected_size_bytes && model.expected_size_bytes > 0
      ? model.expected_size_bytes
      : 0;
  }
  function soonAuthor(model: ComingSoonModel): string {
    return model.author?.trim() || 'LocalSR';
  }
  /** LocalSR's own planned models are to be published under PolyForm Shield 1.0.0. */
  const SOON_OWN_LICENCE = 'PolyForm Shield 1.0.0';
  /**
   * The licence a stand-in is planned to ship under: LocalSR's own models show the catalog's
   * planned licence (PolyForm Shield 1.0.0 when it names none); a third-party stand-in shows
   * none, as its authors decide its licence when they publish it.
   */
  function soonLicense(model: ComingSoonModel): string {
    const author = model.author?.trim() ?? '';
    const own =
      model.model_id.startsWith('localsr_') ||
      !author ||
      author === 'Hermes Reisner' ||
      author.startsWith('LocalSR');
    if (!own) return '';
    const name = model.license_name?.trim() ?? '';
    // The catalog spells it as the SPDX id; the library shows the licence's own name.
    return !name || name === 'PolyForm-Shield-1.0.0' ? SOON_OWN_LICENCE : name;
  }
  function soonSort<T extends ComingSoonModel>(list: readonly T[]): T[] {
    return [...list].sort((left, right) => soonName(left).localeCompare(soonName(right)));
  }

  $: comingSoonCatalogModels = comingSoon(snapshot.catalog.models);
  $: soonPhotos = soonSort<ComingSoonModel>([
    ...comingSoonCatalogModels.filter(isSoonPhotoUpscaler),
    ...comingSoon(snapshot.catalog.photo_models ?? []),
  ]);
  $: soonIllustration = soonSort<ComingSoonModel>(
    comingSoonCatalogModels.filter(isSoonIllustration),
  );
  $: soonFix = soonSort<ComingSoonModel>([
    ...comingSoonCatalogModels.filter(
      (model) => !isSoonIllustration(model) && !isSoonPhotoUpscaler(model),
    ),
    ...comingSoon(snapshot.edit.step_models ?? []),
  ]);
  $: soonVideo = soonSort<ComingSoonModel>([
    ...comingSoon(snapshot.catalog.video_models),
    ...comingSoon(snapshot.catalog.interpolation_models ?? []),
  ]);
  $: soonAudio = soonSort<ComingSoonModel>(comingSoon(snapshot.catalog.audio_models ?? []));
  $: soonEdit = soonSort<ComingSoonModel>(comingSoon(snapshot.edit.models));
  $: allComingSoonModels = [
    ...comingSoonCatalogModels,
    ...comingSoon(snapshot.catalog.photo_models ?? []),
    ...comingSoon(snapshot.catalog.video_models),
    ...comingSoon(snapshot.catalog.interpolation_models ?? []),
    ...comingSoon(snapshot.catalog.audio_models ?? []),
    ...comingSoon(snapshot.edit.models),
    ...comingSoon(snapshot.edit.step_models ?? []),
  ];
  // The speed add-ons (Quick's Lightning file) list with their model while the engine can use them.
  $: editAddons = available(snapshot.edit.addons ?? []).filter(
    (addon) =>
      addon.kind === 'speed_addon' &&
      (snapshot.engine?.features ?? []).includes(EDIT_LIGHTNING_FEATURE),
  );
  // The Expand add-on (Labs) lists with FLUX.2 klein 4B once Settings › Labs › Expand is on.
  $: expandAddonShown = settings.expand
    ? expandAddonOf(snapshot.edit.addons, snapshot.engine?.features)
    : undefined;
  const addonName = (model: Pick<EditModel, 'name' | 'kind'>): string =>
    model.kind === 'task_addon' ? $t('expand.addon.name') : editAddonName(model);
  $: chosenEdit =
    settings.edit_model_id === '__custom__'
      ? undefined
      : (activeEditModel ?? editModels.find((model) => model.model_id === settings.edit_model_id));
  $: chosenAddon = editSpeedAddon(chosenEdit, editAddons, snapshot.engine?.features ?? []);
  $: quickApplies = editSpeed(settings, chosenEdit, chosenAddon) === 'lightning';
  // Reflections' three sizes list as a family under the fix models while the engine has the step.
  $: reflectionSizes = dereflectModels(snapshot.edit);
  $: reflectionShown = (snapshot.engine?.features ?? []).includes(DEREFLECT_FEATURE)
    ? reflectionSizes
    : [];
  $: reflectionChosen = dereflectChosen(
    reflectionSizes,
    (settings.step_stages ?? []).find((selection) => selection.step === DEREFLECT_STEP),
  );
  $: customEdit = snapshot.edit.custom_model ?? undefined;
  $: interpolationModels = available(snapshot.catalog.interpolation_models ?? []);
  // Every model that can have an example picture, for borrowing one from a size of the same
  // design and for the switch's third segment.
  $: examplePool = [
    ...available(snapshot.catalog.models).map((model) => subjectOfCatalog(model, $t)),
    ...videoModels.map((model) => subjectOfVideo(model, $t)),
    ...photoBundles.map((model) => subjectOfVideo(model, $t)),
    ...interpolationModels.map((model) => subjectOfVideo(model, $t)),
    ...editModels.map((model) => subjectOfEdit(model, reflectionSizes, $t)),
    ...available(snapshot.edit.addons ?? []).map((model) => subjectOfEdit(model, [], $t)),
    ...reflectionSizes.map((model) => subjectOfEdit(model, reflectionSizes, $t)),
  ];
  $: downloadMap = new Map(downloads.map((item) => [item.model_id, item]));
  $: failedEntries = Object.entries(downloadErrors).filter(
    ([id, message]) => Boolean(message) && !downloadMap.has(id),
  );
  $: runningDownloadCount = downloads.filter(
    (item) => item.status === 'downloading' && item.phase !== 'preparing',
  ).length;
  $: queuedDownloadCount = downloads.filter((item) => item.status === 'queued').length;
  $: preparingDownloadCount = downloads.filter((item) => item.phase === 'preparing').length;
  $: editGpu = editDevice(snapshot.capabilities, settings);
  $: reflectionDevice = dereflectDevice(snapshot.capabilities, settings.device_id);
  $: editExpertFor = (model: EditModel) =>
    editExpert(settings, model, editGpu, snapshot.engine?.features ?? []);
  $: editLimit = editPreviews
    ? editPreviews.find((entry) => entry.model_id === selectedEdit?.model_id)?.plan?.max_dimension
    : editRecommendedSize(
        selectedEdit,
        snapshot.capabilities,
        editGpu,
        editExpert(settings, selectedEdit, editGpu, snapshot.engine?.features ?? []),
        quickApplies && chosenEdit?.family === selectedEdit?.family ? chosenAddon : undefined,
      );
  $: editSysStateFor = (model: EditModel) =>
    editSystemMemoryState(
      model,
      snapshot.capabilities,
      editGpu,
      512,
      editExpertFor(model),
      editRunsQuick(settings, model, editAddons, snapshot.engine?.features ?? [])
        ? editAddons.find((addon) => addon.family === model.family)
        : undefined,
      busy ? FREE_MEMORY_UNKNOWN : snapshot.runtime.live_system_ram_available,
    );
  // A model's fit counts the speed add-on's memory when its edits run Quick.
  $: editFit = (model: EditModel) => {
    if (editPreviews)
      return editPreviews.some((entry) => entry.model_id === model.model_id && entry.plan)
        ? 'runs'
        : 'too_heavy';
    const quick = editRunsQuick(settings, model, editAddons, snapshot.engine?.features ?? []);
    return editFitFor(
      model,
      snapshot.capabilities,
      editGpu,
      quick,
      editExpertFor(model),
      quick ? editAddons.find((addon) => addon.family === model.family) : undefined,
    );
  };
  $: editOverMinimum = (model: EditModel) =>
    editModelOverMinimum(model, snapshot.capabilities, editGpu, editExpertFor(model));
  $: editBlockedBySystem = (model: EditModel) => editSysStateFor(model).minimumExceedsTotal;
  $: editCannotUse = (model: EditModel) =>
    editFit(model) === 'too_heavy' &&
    (Boolean(editPreviews) || !editOverMinimum(model) || editBlockedBySystem(model));
  // What a bundle needs here: a Mac's memory, system memory for a CPU-only bundle or CPU offload, or a card's.
  $: editNeedsLine = (model: EditModel, tooHeavy: boolean): string => {
    if (model.cpu_only) return $t('modelLibrary.edit.usesSystemRam');
    const need = editNeededMemory(model, editGpu, snapshot.capabilities, editExpertFor(model));
    if (need.where === 'gpu') {
      return $t('modelLibrary.edit.needsGpuMemory', { gb: fmtInt(need.gb) });
    }
    return tooHeavy && need.where === 'unified'
      ? $t('modelLibrary.edit.needsMacGb', { gb: fmtInt(need.gb) })
      : $t('modelLibrary.edit.needsMemory', { gb: fmtInt(need.gb) });
  };
  $: editNeedsFact = (model: EditModel): string => {
    const need = editNeededMemory(model, editGpu, snapshot.capabilities, editExpertFor(model));
    if (need.where === 'gpu') return $t('modelLibrary.fact.gpuMemory', { gb: fmtInt(need.gb) });
    return need.gb
      ? $t('modelLibrary.fact.memory', { gb: fmtInt(need.gb) })
      : $t('modelLibrary.fact.notOnMac');
  };
  $: installedVideoModels = videoModels.filter((model) => model.installed);
  $: installedInterpolationModels = interpolationModels.filter((model) => model.installed);
  $: installedAudioModels = audioModels.filter((model) => model.installed);
  // Installed stays removable whatever the engine lists: the file is on the disk either way.
  $: installedEditModels = [
    ...editModels,
    ...available(snapshot.edit.addons ?? []),
    ...reflectionSizes,
  ].filter((model) => model.installed);
  $: ownModels = customModels(settings);
  // Variants that cannot run here stay out of the way until asked for.
  $: onMac = editGpu?.id === 'mps';
  $: editFamilies = EDIT_FAMILIES.map((family) => {
    const members = editModels.filter((model) => model.family === family.id);
    const fitting = members.filter((model) => !editCannotUse(model));
    const heavy = members.filter((model) => editCannotUse(model));
    const addons = editAddons.filter((addon) => addon.family === family.id);
    return {
      ...family,
      members,
      fitting,
      heavy,
      addons,
    };
  }).sort((left, right) => Number(right.fitting.length > 0) - Number(left.fitting.length > 0));
  $: heavyEditFamiliesCount = editFamilies.filter(
    (family) => family.fitting.length === 0 && family.heavy.length > 0,
  ).length;
  function familyRepresentative(family: (typeof editFamilies)[number]): EditModel | undefined {
    if (
      selectedEdit &&
      selectedEdit.model_id !== '__custom__' &&
      family.members.some((model) => model.model_id === selectedEdit?.model_id)
    ) {
      return selectedEdit;
    }
    const pool = family.fitting.length > 0 ? family.fitting : family.heavy;
    return (
      pool.find((model) => model.model_id === settings.edit_model_id) ??
      pool.find((model) => model.installed) ??
      recommendedInFamily(family.members) ??
      family.members.find((model) => model.model_id === settings.edit_model_id) ??
      pool[0]
    );
  }
  interface VideoFamily {
    id: string;
    label: string;
    summary: string;
    engine_kind: string;
    members: CatalogVideoModel[];
  }

  function videoFamilyTitle(model: CatalogVideoModel): string {
    return videoModelShortName(model).replace(
      /\s+(?:\d+M|Sharp\s+Q\d+|Q\d+\S*|FP8|FP16|BF16)$/i,
      '',
    );
  }

  $: groupVideoFamilies = (list: CatalogVideoModel[]): VideoFamily[] => {
    const map = new Map<string, CatalogVideoModel[]>();
    for (const model of list) {
      const key = model.family || model.model_id;
      const bucket = map.get(key);
      if (bucket) bucket.push(model);
      else map.set(key, [model]);
    }
    return [...map.entries()].map(([id, members]) => {
      if (members.length === 1) {
        const only = members[0];
        return {
          id,
          label: videoModelShortName(only),
          summary: videoModelSummary(only, $t),
          engine_kind: only.engine_kind,
          members,
        };
      }
      const baseLabel = videoFamilyTitle(members[0]);
      const rawSummary = videoFamilySummary(members, $t);
      return {
        id,
        label: baseLabel,
        summary: rawSummary,
        engine_kind: members[0].engine_kind,
        members,
      };
    });
  };

  function videoFamilyRepresentative(family: VideoFamily): CatalogVideoModel {
    if (
      selectedVideo &&
      family.members.some((model) => model.model_id === selectedVideo?.model_id)
    ) {
      return selectedVideo;
    }
    // An AMD-only extra (INT8) comes after the default sizes whatever its download.
    const sorted = [...family.members].sort(
      (left, right) =>
        Number(isExtraVariant(left)) - Number(isExtraVariant(right)) ||
        left.total_size_bytes - right.total_size_bytes,
    );
    const bundle = photoBundles.some((item) => item.model_id === sorted[0]?.model_id);
    const unavail = bundle ? photoUnavailable : videoUnavailable;
    const isChosen = (model: CatalogVideoModel) =>
      bundle
        ? model.model_id === chosenPhotoId
        : context.task === 'video' &&
          !restoring &&
          model.model_id === settings.selected_video_model_id;
    return (
      family.members.find((model) => isChosen(model) && !unavail[model.model_id]) ??
      sorted.find((model) => model.installed && !unavail[model.model_id]) ??
      recommendedInFamily(family.members) ??
      family.members.find(isChosen) ??
      sorted.find((model) => model.installed) ??
      sorted.find((model) => !unavail[model.model_id]) ??
      sorted[0]
    );
  }
  $: isUpscaler = (model: CatalogModel): boolean =>
    model.native_scale > 1 && !model.purposes.includes('face');
  $: jobModels = ((): CatalogModel[] => {
    if (!context.task || context.slot === 'browse') return [];
    if (context.slot === 'face') return models.filter((model) => model.purposes.includes('face'));
    if (context.slot === 'fix') {
      const fix = context.fix;
      return libraryModelsForTask(models, 'denoise', context.content, fix);
    }
    return libraryModelsForTask(
      models,
      context.task,
      context.content,
      context.fix,
      context.videoTask,
    );
  })();
  // Installed models for this job first; the rest say why they cannot join.
  $: trialModels =
    context.slot === 'try'
      ? [
          ...jobModels,
          ...modelsForTask(snapshot, context.task, context.videoTask).filter(
            (model) =>
              model.installed &&
              !jobModels.includes(model) &&
              (!restoring || !context.fix || fixesOf(model).includes(context.fix)),
          ),
        ].sort((left, right) => Number(right.installed) - Number(left.installed))
      : [];
  $: trialReason = (model: CatalogModel): string => trialIncompatibility(model, settings, $t);
  $: if (
    context.slot === 'try' &&
    `${trialIds.join('|')}#${snapshot.runtime.speed_revision ?? 0}` !== estimateKey
  )
    void estimateTrials(`${trialIds.join('|')}#${snapshot.runtime.speed_revision ?? 0}`);

  $: trialAnswer = (() => {
    if (!trialEstimates.length || trialEstimates.some((entry) => !entry.estimate)) return null;
    const answers = trialEstimates.map((entry) => entry.estimate!);
    const rank = {
      job: 0,
      probe: 1,
      benchmark: 1,
      arch: 1.5,
      anchor: 2,
      shared: 3,
      catalog: 4,
    } as const;
    const weakest = answers.reduce((a, b) => (rank[a.source] >= rank[b.source] ? a : b));
    const offered = answers.find((answer) => answer.improve)?.improve;
    return {
      ...weakest,
      seconds: answers.reduce((sum, answer) => sum + answer.seconds, 0),
      low: answers.reduce((sum, answer) => sum + answer.low, 0),
      high: answers.reduce((sum, answer) => sum + answer.high, 0),
      parts: answers.flatMap((answer) => answer.parts ?? []),
      improve: offered,
    };
  })();

  async function estimateTrials(key: string): Promise<void> {
    const sameModels = estimateKey.split('#')[0] === key.split('#')[0];
    estimateKey = key;
    estimateError = '';
    if (!sameModels) trialEstimates = [];
    if (!trialIds.length || !trialBase || !trialMedia) return;
    const ids = [...trialIds];
    try {
      const estimates = await estimateModelTrials(trialMedia.id, ids, trialBase);
      if (estimateKey === key) trialEstimates = estimates;
    } catch (error) {
      if (estimateKey === key) estimateError = plainError(error).message;
    }
  }

  function modelLine(model: { model_id: string; name: string }): string {
    return `Model: ${model.name} (${model.model_id})`;
  }

  function toggleTrial(id: string): void {
    trialIds = trialIds.includes(id) ? trialIds.filter((value) => value !== id) : [...trialIds, id];
    selectedId = id;
  }

  async function startTrials(): Promise<void> {
    runningTrials = true;
    try {
      await runTrials([...trialIds]);
    } finally {
      runningTrials = false;
    }
  }

  $: flashVsrModels = videoModels.filter((model) => model.engine_kind === 'flashvsr');
  $: kandinskyVsrModels = videoModels.filter((model) => model.engine_kind === 'kandinsky_vsr');
  $: liveVideoModels = videoModels.filter((model) => model.engine_kind === LIVE_ENGINE_KIND);
  $: seedVrModels = videoModels.filter(
    (model) =>
      model.engine_kind !== 'flashvsr' &&
      model.engine_kind !== 'kandinsky_vsr' &&
      model.engine_kind !== LIVE_ENGINE_KIND,
  );
  $: videoFamilies = groupVideoFamilies(videoModels);
  $: seedVrFamilies = groupVideoFamilies(seedVrModels);
  // Live ×2 runs frame by frame: in a job it has its own head, not "Several frames at once".
  $: jobLiveFamilies = groupVideoFamilies(
    jobVideoModels.filter((model) => model.engine_kind === LIVE_ENGINE_KIND),
  );
  $: jobVideoFamilies = groupVideoFamilies(
    jobVideoModels.filter((model) => model.engine_kind !== LIVE_ENGINE_KIND),
  );
  $: listedBundleFamilies = groupVideoFamilies(listedBundles);
  $: jobBundleFamilies = groupVideoFamilies(jobBundles);
  $: groups = [
    ...(context.slot !== 'browse' &&
    context.slot !== 'edit' &&
    context.task &&
    context.task !== 'edit'
      ? [
          {
            id: 'job' as GroupId,
            label: $t('modelLibrary.group.forThisJob'),
            count:
              jobModels.length +
              jobLiveFamilies.length +
              jobVideoFamilies.length +
              jobBundleFamilies.length,
          },
        ]
      : []),
    {
      id: 'photos' as GroupId,
      label: $t('modelLibrary.group.upscalePhotos'),
      count:
        models.filter(
          (model) =>
            isUpscaler(model) &&
            (model.purposes.includes('photo') || model.purposes.includes('general')),
        ).length + listedBundleFamilies.length,
    },
    {
      id: 'illustration' as GroupId,
      label: $t('modelLibrary.group.illustration'),
      count: models.filter(
        (model) =>
          isUpscaler(model) &&
          (model.purposes.includes('illustration') || model.purposes.includes('anime')),
      ).length,
    },
    {
      id: 'fix' as GroupId,
      label: $t('modelLibrary.group.fix'),
      count:
        models.filter((model) => model.native_scale === 1 && !model.purposes.includes('face'))
          .length + (reflectionShown.length ? 1 : 0),
    },
    {
      id: 'video' as GroupId,
      label: $t('modelLibrary.group.videoLabs'),
      count: videoFamilies.length + interpolationModels.length,
    },
    ...(audioModels.length || soonAudio.length
      ? [
          {
            id: 'audio' as GroupId,
            label: $t('modelLibrary.group.audio'),
            count: audioModels.length,
          },
        ]
      : []),
    ...(intelMac
      ? []
      : [
          {
            id: 'edit' as GroupId,
            label: $t('modelLibrary.group.edit'),
            count: editFamilies.filter((family) => family.members.length > 0).length,
          },
        ]),
    {
      id: 'installed' as GroupId,
      label: $t('engine.meta.installed'),
      count:
        models.filter((model) => model.installed).length +
        installedStepModels.length +
        installedVideoModels.length +
        installedPhotoModels.length +
        installedInterpolationModels.length +
        installedAudioModels.length +
        installedEditModels.length,
    },
    // A fix runs a catalog model only; a file of your own replaces the upscaler.
    ...(context.slot === 'fix'
      ? []
      : [{ id: 'own' as GroupId, label: $t('modelLibrary.own.label'), count: 0 }]),
  ];
  $: rows = ((): CatalogModel[] => {
    switch (group) {
      case 'job':
        return jobModels;
      case 'photos':
        return models
          .filter(
            (model) =>
              isUpscaler(model) &&
              (model.purposes.includes('photo') || model.purposes.includes('general')),
          )
          .sort((left, right) => right.quality_tier - left.quality_tier);
      case 'illustration':
        return models.filter(
          (model) =>
            isUpscaler(model) &&
            (model.purposes.includes('illustration') || model.purposes.includes('anime')),
        );
      case 'fix':
        return models.filter(
          (model) => model.native_scale === 1 && !model.purposes.includes('face'),
        );
      case 'installed':
        return [...models.filter((model) => model.installed), ...installedStepModels];
      default:
        return [];
    }
  })();
  $: splitLegacy =
    context.slot !== 'try' &&
    (group === 'job' || group === 'photos' || group === 'illustration' || group === 'fix');
  // HAT at 17 to 43 min per frame is no choice for a clip: a video's job list leaves the Strict
  // faithful block out unless one of them is the chosen model (GUI check 18 Dec, item 7e).
  $: strictFaithfulRows = splitLegacy
    ? rows.filter(
        (model) =>
          isStrictFaithfulModel(model.model_id) &&
          !(
            context.task === 'video' &&
            group === 'job' &&
            model.model_id !== settings.selected_model_id
          ),
      )
    : [];
  $: legacyRows = splitLegacy ? rows.filter((model) => isLegacyModel(model.model_id)) : [];
  $: primaryRows = splitLegacy
    ? rows.filter(
        (model) => !isStrictFaithfulModel(model.model_id) && !isLegacyModel(model.model_id),
      )
    : rows;
  function uniqueBundleBytes(
    shared: Record<string, string>,
    bundles: ReadonlyArray<{
      model_id: string;
      family?: string;
      total_size_bytes: number;
      files?: ReadonlyArray<{ filename: string; size_bytes: number }>;
    }>,
  ): number {
    const seen = new Map<string, number>();
    for (const bundle of bundles) {
      if (bundle.files && bundle.files.length > 0) {
        const prefix = bundle.family || bundle.model_id;
        for (const file of bundle.files) {
          // A file stored once under several families is one file on this computer.
          const path = `${prefix}/${file.filename}`;
          seen.set(shared[path] ? `file:${shared[path]}` : path, file.size_bytes);
        }
      } else {
        seen.set(`bundle:${bundle.model_id}`, bundle.total_size_bytes);
      }
    }
    let total = 0;
    for (const bytes of seen.values()) total += bytes;
    return total;
  }

  $: installedBytes =
    models
      .filter((model) => model.installed)
      .reduce((total, model) => total + model.size_bytes, 0) +
    installedStepModels.reduce((total, model) => total + model.size_bytes, 0) +
    uniqueBundleBytes(snapshot.shared_model_files ?? {}, [
      ...installedVideoModels,
      ...installedPhotoModels,
      ...installedInterpolationModels,
      ...installedAudioModels,
      ...installedEditModels,
    ]);
  $: soonRows = ((): ComingSoonModel[] => {
    switch (group) {
      case 'photos':
        return soonPhotos;
      case 'illustration':
        return soonIllustration;
      case 'fix':
        return soonFix;
      case 'video':
        return soonVideo;
      case 'audio':
        return soonAudio;
      case 'edit':
        return soonEdit;
      default:
        return [];
    }
  })();
  $: hasAvailableInGroup = ((): boolean => {
    switch (group) {
      case 'job':
        return Boolean(rows.length || jobVideoModels.length || jobBundles.length);
      case 'photos':
        return Boolean(rows.length || listedBundles.length);
      case 'illustration':
        return Boolean(rows.length);
      case 'fix':
        return Boolean(rows.length || reflectionShown.length);
      case 'video':
        return Boolean(videoModels.length || interpolationModels.length);
      case 'audio':
        return Boolean(audioModels.length);
      case 'edit':
        return Boolean(editFamilies.some((family) => family.members.length > 0) || customEdit);
      case 'installed':
        return Boolean(
          rows.length ||
          installedVideoModels.length ||
          installedPhotoModels.length ||
          installedInterpolationModels.length ||
          installedAudioModels.length ||
          installedEditModels.length,
        );
      case 'own':
        return true;
    }
  })();
  $: selectedSoon =
    group === 'job' || group === 'installed' || group === 'own'
      ? undefined
      : (allComingSoonModels.find((model) => model.model_id === selectedId) ??
        (!hasAvailableInGroup ? soonRows[0] : undefined));
  $: selectedEdit = selectedSoon
    ? undefined
    : ((selectedId === '__custom__' ? customEdit : undefined) ??
      editModels.find((model) => model.model_id === selectedId) ??
      available(snapshot.edit.addons ?? []).find((model) => model.model_id === selectedId) ??
      reflectionSizes.find((model) => model.model_id === selectedId) ??
      (group === 'edit'
        ? ((settings.edit_model_id === '__custom__' ? customEdit : undefined) ??
          editModels.find((model) => model.model_id === settings.edit_model_id) ??
          editFamilies.flatMap((family) => family.fitting)[0] ??
          editModels[0])
        : undefined));
  $: selectedAudio = selectedSoon
    ? undefined
    : (audioModels.find((model) => model.model_id === selectedId) ??
      (group === 'audio' ? audioModels[0] : undefined));
  $: selectedInterpolation = selectedSoon
    ? undefined
    : interpolationModels.find((model) => model.model_id === selectedId);
  $: selectedVideo = selectedSoon
    ? undefined
    : ([...videoModels, ...photoBundles].find((model) => model.model_id === selectedId) ??
      (group === 'video' && !selectedInterpolation
        ? (flashVsrModels[0] ??
          [...videoModels].sort((left, right) => left.total_size_bytes - right.total_size_bytes)[0])
        : undefined));
  $: selectedIsBundle = Boolean(
    selectedVideo && photoBundles.some((model) => model.model_id === selectedVideo?.model_id),
  );
  $: selectedOwn =
    group === 'own'
      ? (ownModels.find((model) => model.path === selectedOwnPath) ??
        ownModels.find((model) => model.path === settings.custom_model_path) ??
        ownModels[0])
      : undefined;
  $: selected =
    selectedSoon ||
    selectedEdit ||
    selectedAudio ||
    selectedVideo ||
    selectedInterpolation ||
    selectedOwn
      ? undefined
      : (available(snapshot.catalog.models).find((model) => model.model_id === selectedId) ??
        primaryRows[0] ??
        rows[0]);
  // What the selected model's row uses it for, when a step does: the warning under Remove.
  // A model several steps use (MI-GAN: Dust & scratches and Remove objects) names a ticked one.
  $: selectedSteps = selected ? STEPS.filter((step) => servesStep(selected, step)) : [];
  $: selectedStep =
    selectedSteps.find((step) =>
      (settings.step_stages ?? []).some((entry) => entry.step === step.id),
    ) ?? selectedSteps[0];
  $: selectedStepTicked = Boolean(
    selectedStep && (settings.step_stages ?? []).some((entry) => entry.step === selectedStep.id),
  );
  // The accelerator the selected hardware will use for a model: the Neural Engine on a Mac,
  // an Intel NPU elsewhere. Memoised per model id: rows and details read it on every render.
  $: accelerator = (model: CatalogModel) =>
    runsOnAccelerator(settings, snapshot.capabilities, model);
  $: fitLines = new Map(
    models.map((model) => [
      model.model_id,
      fitLine(model, settings, snapshot.capabilities, device, $t),
    ]),
  );
  // Low light's model is marked on the device it runs on, and only when it is too heavy there.
  $: fitOf = (model: CatalogModel) => shownFit(model, device, snapshot.capabilities.devices);

  // What this computer has measured, asked for on opening, when the device, the precision or the
  // Neural Engine setting changes, and when a job finishes. A failed or missing answer leaves the
  // Benchmark's times only.
  let speeds: ModelSpeedsAnswer = NO_SPEEDS;
  // Edits run on their own device, which an NPU choice leaves to the GPU.
  let editRuns: ModelRun[] = [];
  let speedKey = '';
  let hostTimes = new Map<string, import('./lib/types').Estimate | null>();
  let hostTimesSupported = false;
  let hostTimesReady = false;
  let hostTimeKey = '';
  $: speedDevice = device?.id ?? settings.device_id;
  $: finishedJobs = (snapshot.jobs ?? []).filter((job) => job.status === 'completed').length;
  $: timeMediaId = group === 'job' ? snapshot.media.find((media) => media.selected)?.id : undefined;
  $: void askModelTimes(
    `${speedDevice}|${timeMediaId ?? ''}|${snapshot.runtime.speed_revision ?? 0}|${finishedJobs}`,
  );

  async function askModelTimes(key: string): Promise<void> {
    if (key === hostTimeKey) return;
    hostTimeKey = key;
    hostTimesReady = false;
    try {
      const answer = await modelTimes(speedDevice, timeMediaId);
      if (hostTimeKey === key) {
        hostTimes = new Map(answer.map((row) => [row.model_id, row.estimate]));
        hostTimesSupported = answer.length > 0;
        hostTimesReady = true;
      }
    } catch {
      if (hostTimeKey === key) {
        hostTimes = new Map();
        hostTimesSupported = false;
        hostTimesReady = true;
      }
    }
  }

  $: hostCell = (
    estimate: import('./lib/types').Estimate | null,
    frames = false,
  ): TimeCell | undefined => {
    if (!estimate) return undefined;
    const formatted = timeText(estimate, { form: 'cell', frames, modelName: modelLabel }, $t);
    const basis = [frames ? $t('modelLibrary.time.perFrame') : '', formatted.label]
      .filter(Boolean)
      .join(' · ');
    return {
      text: formatted.text,
      basis,
      spoken: formatted.spoken,
      duration: formatted.spoken,
      title: formatted.title,
    };
  };

  $: hostBundle = (
    estimate: import('./lib/types').Estimate | null,
    frames = false,
  ): BundleEstimate | undefined => {
    const cell = hostCell(estimate, frames);
    return cell && estimate
      ? {
          cell,
          job: frames ? $t('modelLibrary.time.perFrame') : $t('modelLibrary.time.thisModel'),
          basisText: timeText(estimate, { form: 'cell', frames, modelName: modelLabel }, $t).title,
        }
      : undefined;
  };
  $: if (hostTimesReady && !hostTimesSupported)
    void askSpeeds(
      [
        speedDevice,
        editGpu?.id ?? '',
        settings.precision,
        settings.neural_engine,
        finishedJobs,
      ].join('|'),
    );

  async function askSpeeds(key: string): Promise<void> {
    if (key === speedKey) return;
    speedKey = key;
    const editId = editGpu?.id ?? speedDevice;
    try {
      const [answer, edits] = await Promise.all([
        loadSpeeds(speedDevice),
        editId === speedDevice ? undefined : loadSpeeds(editId),
      ]);
      if (speedKey !== key) return;
      speeds = answer;
      editRuns = (edits ?? answer).runs;
    } catch {
      /* the Benchmark's times only */
    }
  }

  $: benchmark = snapshot.latest_benchmark;
  $: hardwareContext = {
    device,
    systemRamBytes: snapshot.capabilities?.system_ram_total,
  } satisfies HardwareContext;
  $: editHardwareContext = {
    device: editGpu,
    systemRamBytes: snapshot.capabilities?.system_ram_total,
  } satisfies HardwareContext;
  $: classicForVideo = group === 'job' && context.task === 'video';
  // A video job's classic times are for one frame of the selected clip, the one the host times
  // too (GUI round 2, #17). Before its size is known they use a 1080p frame and say only "per
  // frame", never a size the clip may not have.
  $: jobFrame = (() => {
    const media = classicForVideo ? snapshot.media.find((item) => item.selected) : undefined;
    return media?.kind === 'video' && media.width > 0 && media.height > 0
      ? { width: media.width, height: media.height }
      : undefined;
  })();
  /** A classic model's time for the job its list is for, with the job. */
  $: timeOf = (model: CatalogModel) => {
    const frameSize = jobFrame ?? jobPhoto;
    const reference = classicForVideo
      ? frameSize
        ? referenceFor(model, frameSize, $t, 'frame')
        : {
            ...referenceFor(model, { width: 1920, height: 1080 }, $t, 'frame'),
            job: $t('modelLibrary.time.perFrame'),
          }
      : referenceFor(model, group === 'job' ? jobPhoto : undefined, $t);
    if (hostTimesSupported) {
      const estimate = hostTimes.get(model.model_id) ?? null;
      return { time: undefined, reference, cell: hostCell(estimate, classicForVideo) };
    }
    const time =
      fitOf(model) === 'too_heavy'
        ? undefined
        : modelTime({
            model,
            catalog: snapshot.catalog.models,
            speeds: speeds.speeds as SpeedEntry[],
            benchmark,
            deviceId: speedDevice,
            neuralEngine: accelerator(model) === 'Neural Engine',
            reference,
            hardware: isStepModel(model) ? undefined : hardwareContext,
          });
    const cell: TimeCell | undefined = time
      ? timeCell(time, reference, { forVideo: classicForVideo }, $t)
      : undefined;
    return { time, reference, cell };
  };
  // A Lightning edit's time belongs to the add-on, of whichever size of the family ran it.
  $: addonRun = (addon: EditModel): ModelRun | undefined =>
    editRuns.find(
      (run) =>
        run.detail.speed === 'lightning' &&
        editModels.some(
          (model) => model.model_id === run.model_id && model.family === addon.family,
        ),
    );
  $: bundleOrVideoEstimate = (model: CatalogVideoModel): BundleEstimate | undefined => {
    const bundle = photoBundles.some((item) => item.model_id === model.model_id);
    // A model that cannot run here has no time, from the host either (GUI test R2 B2-18).
    const unavailable = bundle
      ? photoUnavailable[model.model_id]
      : videoUnavailable[model.model_id];
    if (unavailable && snapshot.engine !== null) {
      return undefined;
    }
    if (hostTimesSupported) return hostBundle(hostTimes.get(model.model_id) ?? null, !bundle);
    const run = runOf(speeds.runs, model.model_id);
    const unitName = device?.name ?? $t('modelLibrary.device.thisDevice');
    if (run) {
      const cell = runCell(run, $t);
      return (
        cell && {
          cell,
          job: runJob(bundle ? 'photo_bundle' : 'video', run, $t),
          basisText: runBasisText(run, unitName, undefined, $t),
        }
      );
    }
    return hardwareBundleEstimate(
      bundle ? 'photo_bundle' : 'video',
      model.model_id,
      speedDevice,
      unitName,
      hardwareContext,
      undefined,
      $t,
    );
  };
  $: interpolationEstimate = (model: CatalogVideoModel): BundleEstimate | undefined => {
    if (hostTimesSupported) return hostBundle(hostTimes.get(model.model_id) ?? null, true);
    const run = runOf(speeds.runs, model.model_id);
    const unitName = device?.name ?? $t('modelLibrary.device.thisDevice');
    if (run) {
      const cell = runCell(run, $t);
      return (
        cell && {
          cell,
          job: runJob('interpolation', run, $t),
          basisText: runBasisText(run, unitName, undefined, $t),
        }
      );
    }
    return hardwareBundleEstimate(
      'interpolation',
      model.model_id,
      speedDevice,
      unitName,
      hardwareContext,
      undefined,
      $t,
    );
  };
  $: reflectionEstimate = (model: EditModel): BundleEstimate | undefined => {
    if (hostTimesSupported) return hostBundle(hostTimes.get(model.model_id) ?? null);
    if (dereflectSizeFit(model, snapshot.capabilities, reflectionDevice) === 'too_heavy')
      return undefined;
    const unitName = editTimeUnit(editGpu, model, $t);
    const run = runOf(editRuns, model.model_id);
    if (run) {
      const cell = runCell(run, $t);
      return (
        cell && {
          cell,
          job: runJob('reflection', run, $t),
          basisText: runBasisText(run, unitName, undefined, $t),
        }
      );
    }
    return hardwareBundleEstimate(
      'reflection',
      model.model_id,
      editGpu?.id ?? speedDevice,
      unitName,
      editHardwareContext,
      undefined,
      $t,
    );
  };
  $: editEstimate = (
    model: EditModel,
    speedMode: 'full' | 'lightning' = 'full',
  ): BundleEstimate | undefined => {
    if (model.model_id === '__custom__' || editFit(model) === 'too_heavy') return undefined;
    if (hostTimesSupported) return hostBundle(hostTimes.get(model.model_id) ?? null);
    const unitName = editTimeUnit(editGpu, model, $t);
    const run =
      model.kind === 'speed_addon' ? addonRun(model) : runOf(editRuns, model.model_id, speedMode);
    if (run) {
      const without = editRuns.find(
        (candidate) =>
          candidate.model_id === run.model_id &&
          candidate.detail.speed === 'full' &&
          candidate.detail.max_dimension === run.detail.max_dimension,
      );
      const cell = runCell(run, $t);
      return (
        cell && {
          cell,
          job: runJob('edit', run, $t),
          basisText: runBasisText(run, unitName, without, $t),
        }
      );
    }
    return hardwareBundleEstimate(
      'edit',
      model.model_id,
      editGpu?.id ?? speedDevice,
      unitName,
      editHardwareContext,
      {
        speed: model.kind === 'speed_addon' ? 'lightning' : speedMode,
        cpuOnly: Boolean(model.cpu_only),
      },
      $t,
    );
  };
  $: rowsHaveTimes = rows.some((model) => Boolean(timeOf(model).cell));
  $: listHead =
    group === 'job'
      ? rows.length && rowsHaveTimes && jobPhoto && !jobVideoModels.length
        ? $t('modelLibrary.listHead.sortedByQualityWithTimes')
        : $t('modelLibrary.listHead.sortedByQuality')
      : rowsHaveTimes && (group === 'photos' || group === 'illustration' || group === 'fix')
        ? timesHead(group, false, $t)
        : '';
  $: localQuantContext = {
    deviceId: speedDevice,
    editDeviceId: editGpu?.id,
    engine: snapshot.engine,
    capabilities: snapshot.capabilities,
    liveAvailableRam: busy ? 0 : snapshot.runtime.live_system_ram_available,
    precision: settings.precision,
    buildArch: snapshot.build?.arch,
    photoPlans,
  } satisfies LocalQuantContext;
  $: familyContext = {
    onMac,
    imageFit: fitOf,
    editFit: (model: EditModel) => {
      const fit = editFit(model);
      return fit === 'too_heavy' && !editCannotUse(model) ? 'over_gpu' : fit;
    },
    reflectionFit: (model: EditModel) =>
      dereflectSizeFit(model, snapshot.capabilities, reflectionDevice),
    reflections: reflectionSizes,
    videoUnavailable,
    photoUnavailable,
    localQuant: localQuantContext,
  } satisfies FamilyContext;
  $: sizeLines = ((): SizeLine[] => {
    const shown = selectedEdit ?? selectedVideo ?? selectedInterpolation ?? selected;
    return shown ? familyOf(shown.model_id, snapshot, familyContext, $t) : [];
  })();
  $: familyQuickEditFor = (model: EditModel) =>
    editRunsQuick(settings, model, editAddons, snapshot.engine?.features ?? []);
  function recommendedInFamily<T extends { model_id: string }>(
    members: readonly T[],
  ): T | undefined {
    const first = members[0];
    if (!first || !familyContext) return undefined;
    const lines = familyOf(first.model_id, snapshot, familyContext, $t);
    const recId = recommendedSizeForFamily(lines, snapshot, {
      quality: context.quality === 'quick' ? 'quick' : 'best',
      device,
      editDevice: editGpu,
      quickEditFor: familyQuickEditFor,
    });
    return recId ? members.find((model) => model.model_id === recId) : undefined;
  }
  // No size of the shown family runs here (a model without sizes: the model itself). Its Download
  // then is a plain button with the reason as its title, not the primary action.
  $: noSizeFits = (tooHeavy: boolean): boolean =>
    tooHeavy &&
    (sizeLines.length < 2 ||
      sizeLines.every((line) => line.fit === 'too_heavy' || line.fit === 'unavailable'));
  $: familyRecommendedId = recommendedSizeForFamily(sizeLines, snapshot, {
    quality: context.quality === 'quick' ? 'quick' : 'best',
    device,
    editDevice: editGpu,
    quickEditFor: familyQuickEditFor,
  });
  $: familyAlternative = ((): string => {
    if (!sizeLines.length) return '';
    const kind = sizeLines[0].kind;
    if (kind === 'video') {
      const fallback = choosePresetModel(
        snapshot,
        'video',
        context.quality === 'quick' ? 'quick' : 'best',
        context.content,
        settings.preset_pins,
        'upscale',
        device,
      );
      return fallback
        ? $t('modelLibrary.alternative.perFrameWith', { model: displayName(fallback) })
        : $t('modelLibrary.alternative.perFrame');
    }
    if (kind === 'photo_bundle') {
      const fallback = choosePresetModel(
        snapshot,
        'upscale',
        context.quality === 'quick' ? 'quick' : 'best',
        context.content,
        settings.preset_pins,
        'upscale',
        device,
      );
      return fallback
        ? $t('modelLibrary.alternative.faithfulWith', { model: displayName(fallback) })
        : $t('modelLibrary.alternative.faithful');
    }
    // An edit model has no other size to name here: Fix is a plan-line button, not in the library.
    return '';
  })();
  $: selectedSizeMissingBytes = (modelId: string, totalBytes: number): number => {
    const line = sizeLines.find((entry) => entry.model_id === modelId);
    if (!line || line.installed || line.missingBytes === undefined) return totalBytes;
    return line.missingBytes;
  };

  /** The right end of a size line: the time of that size. */
  $: sizeTime = (line: SizeLine): { text: string; spoken: string } | undefined => {
    if (line.kind === 'image') {
      const model = models.find((entry) => entry.model_id === line.model_id);
      const cell = model ? timeOf(model).cell : undefined;
      return cell && { text: cell.text, spoken: cell.duration };
    }
    if (line.kind === 'video' || line.kind === 'photo_bundle') {
      const model = [...videoModels, ...photoBundles].find(
        (entry) => entry.model_id === line.model_id,
      );
      const cell = model ? bundleOrVideoEstimate(model)?.cell : undefined;
      return cell && { text: cell.text, spoken: cell.duration };
    }
    if (line.kind === 'reflection') {
      const model = reflectionSizes.find((entry) => entry.model_id === line.model_id);
      const cell = model ? reflectionEstimate(model)?.cell : undefined;
      return cell && { text: cell.text, spoken: cell.duration };
    }
    const model = editModels.find((entry) => entry.model_id === line.model_id);
    const cell = model ? editEstimate(model, 'full')?.cell : undefined;
    return cell && { text: cell.text, spoken: cell.duration };
  };

  async function selectSize(modelId: string): Promise<void> {
    const line = sizeLines.find((entry) => entry.model_id === modelId);
    if (line?.kind === 'edit' && (line.fit === 'too_heavy' || line.fit === 'over_gpu')) {
      showHeavyEdit = true;
    }
    selectRow({ model_id: modelId });
    await tick();
    listEl?.querySelector('.row.selected')?.scrollIntoView?.({ block: 'nearest' });
  }
  $: quickId = fixing
    ? chooseFixModel(snapshot, fixing, 'quick', settings.preset_pins)?.model_id
    : context.task
      ? choosePresetModel(
          snapshot,
          context.task,
          'quick',
          context.content,
          settings.preset_pins,
          context.videoTask,
        )?.model_id
      : '';
  $: bestId = fixing
    ? chooseFixModel(snapshot, fixing, 'best', settings.preset_pins)?.model_id
    : context.task
      ? choosePresetModel(
          snapshot,
          context.task,
          'best',
          context.content,
          settings.preset_pins,
          context.videoTask,
        )?.model_id
      : '';
  $: rememberedFix = fixing
    ? rememberedFixModel(snapshot, fixing, fixQuality(context.quality), settings.preset_pins)
    : undefined;
  $: canUseForJob = (model: CatalogModel): boolean =>
    context.slot !== 'browse' &&
    jobModels.some((candidate) => candidate.model_id === model.model_id);
  $: canPin = (model: CatalogModel): boolean =>
    (context.slot === 'primary' || context.slot === 'try') &&
    !restoring &&
    canUseForJob(model) &&
    rightsAllowPreset(model) &&
    fitOf(model) !== 'too_heavy';

  // The slot the library was opened for: a fix's model, or the size step's.
  $: tryOnFix = fixing ?? (context.slot === 'primary' && !restoring ? 'upscale' : '');

  function tryOnButtonState(
    model: CatalogModel | CatalogVideoModel | undefined,
    incompatibleReason: string | undefined,
    opts: {
      missingBytes?: number;
      termsAccepted: boolean;
      offline: boolean;
      kept: Readonly<Record<string, number>>;
      photoOpen: boolean;
      busy: boolean;
      label: string;
      tr: typeof $t;
    },
  ): { label: string; disabled: boolean; title: string | undefined } {
    if (!model) return { label: opts.label, disabled: true, title: undefined };
    if (model.installed) {
      const title = !opts.photoOpen
        ? opts.tr('modelLibrary.tryOn.openPhotoFirst')
        : incompatibleReason;
      return { label: opts.label, disabled: opts.busy || Boolean(title), title };
    }
    if (!model.automated_download_allowed) {
      const title = !opts.photoOpen
        ? opts.tr('modelLibrary.tryOn.openPhotoFirst')
        : (incompatibleReason ?? opts.tr('modelLibrary.action.chooseExternalCheckpoint'));
      return { label: opts.label, disabled: true, title };
    }
    const rawTotal = 'total_size_bytes' in model ? model.total_size_bytes : model.size_bytes;
    const baseMissing =
      opts.missingBytes !== undefined
        ? opts.missingBytes
        : 'total_size_bytes' in model
          ? (model.missing_size_bytes ?? model.total_size_bytes)
          : model.size_bytes;
    const alreadyInstalled = 'total_size_bytes' in model ? Math.max(0, rawTotal - baseMissing) : 0;
    const partialKept = Math.max(0, Math.max(0, opts.kept[model.model_id] ?? 0) - alreadyInstalled);
    const remaining = Math.max(0, baseMissing - partialKept);
    const label =
      rawTotal > 0 && remaining > 0
        ? opts.tr('modelLibrary.action.downloadThenTry', { size: fmtBytes(remaining) })
        : opts.tr('modelLibrary.action.downloadThenTryUnknown');
    const title = !opts.photoOpen
      ? opts.tr('modelLibrary.tryOn.openPhotoFirst')
      : incompatibleReason
        ? incompatibleReason
        : model.terms_acceptance_required && !opts.termsAccepted
          ? opts.tr('download.summary.reviewTermsBody')
          : opts.offline
            ? opts.tr('viewer.patch.offline')
            : undefined;
    return { label, disabled: opts.busy || Boolean(title), title };
  }

  function selectRow(model: { model_id: string }): void {
    selectedId = model.model_id;
    termsAccepted = false;
    confirmingRemoveId = '';
    removeTriggerEl = null;
  }

  function pickGroup(next: GroupId): void {
    group = next;
    selectedId = '';
    termsAccepted = false;
    confirmingRemoveId = '';
    removeTriggerEl = null;
  }

  function modelLabel(modelId: string): string {
    if (modelId === '__custom__' && customEdit) return customEdit.name;
    return modelDisplayName(snapshot, modelId, true, $t);
  }

  function selectByModelId(modelId: string): void {
    confirmingRemoveId = '';
    removeTriggerEl = null;
    if (photoBundles.some((item) => item.model_id === modelId)) {
      group = jobBundles.some((item) => item.model_id === modelId)
        ? 'job'
        : listedBundles.some((item) => item.model_id === modelId)
          ? 'photos'
          : 'installed';
      selectedId = modelId;
      termsAccepted = false;
      return;
    }
    if (
      videoModels.some((item) => item.model_id === modelId) ||
      interpolationModels.some((item) => item.model_id === modelId)
    ) {
      group = 'video';
      selectedId = modelId;
      termsAccepted = false;
      return;
    }
    if (modelId === '__custom__' && customEdit) {
      group = 'edit';
      selectedId = '__custom__';
      termsAccepted = false;
      return;
    }
    if (reflectionSizes.some((item) => item.model_id === modelId)) {
      group = reflectionShown.length ? 'fix' : 'installed';
      selectedId = modelId;
      termsAccepted = false;
      return;
    }
    const edit = [...editModels, ...editAddons].find((item) => item.model_id === modelId);
    if (edit) {
      group = 'edit';
      if (!edit.kind && editFit(edit) === 'too_heavy' && !editOverMinimum(edit))
        showHeavyEdit = true;
      selectedId = modelId;
      termsAccepted = false;
      return;
    }
    const image = available(snapshot.catalog.models).find((item) => item.model_id === modelId);
    if (!image) return;
    if (jobModels.some((item) => item.model_id === modelId)) {
      group = 'job';
    } else if (isStepModel(image)) {
      // A step's model is only ever listed under Installed.
      group = 'installed';
    } else if (image.purposes.includes('face')) {
      // Face models have no group of their own any more; installed ones stay removable.
      group = 'installed';
    } else if (image.native_scale === 1) {
      group = 'fix';
    } else if (image.purposes.includes('illustration') || image.purposes.includes('anime')) {
      group = 'illustration';
    } else {
      group = 'photos';
    }
    selectedId = modelId;
    termsAccepted = false;
  }

  $: downloadButtonLabel = (entry: ModelDownloadStatus | undefined, sizeBytes: number): string => {
    if (!entry) return $t('modelLibrary.action.downloadSize', { size: fmtBytes(sizeBytes) });
    if (entry.phase === 'preparing') return $t('download.phase.preparingMac');
    return entry.status === 'queued'
      ? $t('modelLibrary.download.waitingEllipsis')
      : $t('common.downloadingEllipsis');
  };

  $: downloadRowStatus = (entry: ModelDownloadStatus | undefined): string => {
    if (!entry) return '';
    if (entry.phase === 'preparing') {
      const pct = Math.round(entry.progress ?? 0);
      return pct > 0 && pct < 100
        ? $t('modelLibrary.download.preparingMacPercent', { percent: fmtInt(pct) })
        : $t('download.phase.preparingMac');
    }
    return entry.status === 'queued'
      ? $t('modelLibrary.download.waiting')
      : $t('modelLibrary.download.downloading');
  };

  $: rightsLabel = (model: CatalogModel): string => {
    switch (
      model.rights_status ??
      (model.commercial_use_allowed === true ? 'verified' : 'unresolved')
    ) {
      case 'non_commercial':
        return $t('modelLibrary.rights.nonCommercial');
      case 'unresolved':
        return $t('modelLibrary.rights.unresolvedYourFile');
      case 'attribution':
        return $t('modelLibrary.rights.attribution', { license: model.license_name });
      default:
        return model.license_name;
    }
  };

  $: memoryLabel = (model: CatalogModel): string => {
    if (!model.vram_estimate_mb) return $t('modelLibrary.memory.notEstimated');
    if (model.vram_estimate_mb >= 1000) {
      const places = model.vram_estimate_mb % 1000 ? 1 : 0;
      const gb = formatNumber(
        model.vram_estimate_mb / 1000,
        {
          minimumFractionDigits: places,
          maximumFractionDigits: places,
          useGrouping: false,
        },
        $activeLocale,
      );
      return $t('modelLibrary.memory.aboutGb', { gb });
    }
    return $t('modelLibrary.memory.aboutMb', { mb: fmtInt(model.vram_estimate_mb) });
  };

  $: polyformShieldTip = $t('modelLibrary.rights.polyformShieldTip');

  $: tooHeavyDownloadTitle = $t('modelLibrary.download.tooHeavyTitle');

  function isPolyFormShield(licenseName?: string): boolean {
    return Boolean(
      licenseName &&
      (licenseName.startsWith('PolyForm Shield') || licenseName.startsWith('PolyForm-Shield')),
    );
  }

  $: stepFinderText = (step: StepDefinition | undefined): string => {
    if (!step?.downloads?.length) return '';
    const bytes = step.downloads.reduce((total, file) => total + file.size_bytes, 0);
    if (bytes <= 0) return '';
    const size = fmtBytes(bytes, bytes >= 1_000_000 && bytes < 10_000_000 ? 1 : undefined);
    if (step.id === 'faces') return $t('modelLibrary.finder.face', { size });
    if (step.id === 'text') return $t('modelLibrary.finder.text', { size });
    return $t('modelLibrary.finder.default', { size });
  };

  $: commercialUseLabel = (model: {
    license_name?: string;
    commercial_use_allowed?: boolean | null;
    attribution_required?: boolean;
  }): string => {
    if (isPolyFormShield(model.license_name)) {
      return $t('modelLibrary.rights.polyformAllowed');
    }
    return model.commercial_use_allowed === true
      ? model.attribution_required
        ? $t('modelLibrary.rights.allowedAttribution')
        : $t('modelLibrary.rights.allowed')
      : model.commercial_use_allowed === false
        ? $t('modelLibrary.rights.notAllowed')
        : $t('modelLibrary.rights.unresolved');
  };

  $: commercialUseTip = (model: { license_name?: string }): string | undefined => {
    return isPolyFormShield(model.license_name) ? polyformShieldTip : undefined;
  };

  $: trialNewFilesParts = (() => {
    const tpl =
      trialIds.length === 0
        ? $t('modelLibrary.trials.newFilesNone', { folder: '{{folder}}' })
        : $t('modelLibrary.trials.newFiles', {
            count: trialIds.length,
            formatted: fmtInt(trialIds.length),
            folder: '{{folder}}',
          });
    const [before = '', after = ''] = tpl.split('{{folder}}');
    return { before, after };
  })();

  /** A video's content in the panel's own words; plain video has none. */
  $: videoContentWord = (content: string | undefined): string =>
    ({
      illustration: $t('enhance.panel.content.animation'),
      film: $t('enhance.stepRows.scan.film'),
      old_video: $t('enhance.panel.content.oldVideo'),
      astro: $t('enhance.panel.content.astro'),
    })[content ?? ''] ?? '';

  $: choosingContextTarget = (() => {
    const taskPart =
      context.task === 'video'
        ? restoring
          ? $t('modelLibrary.context.videoSameSize')
          : $t('recipes.media.video')
        : restoring
          ? $t('recipes.plan.sameSize')
          : $t('statusBar.action.upscale');
    if (fixing) return `${taskPart} · ${fixLabel(fixing, $t)}`;
    if (context.slot === 'fix') return `${taskPart} · ${$t('modelLibrary.context.fix')}`;
    if (context.slot === 'face') return `${taskPart} · ${$t('modelLibrary.context.faces')}`;
    const qualityPart =
      context.quality === 'quick'
        ? $t('benchmark.role.quick')
        : context.quality === 'best'
          ? $t('benchmark.role.best')
          : $t('modelLibrary.context.custom');
    // A video names its content with the panel's own words; plain video adds nothing to Video.
    const contentName = restoring
      ? ''
      : context.task === 'video'
        ? videoContentWord(context.content)
        : context.content === 'illustration'
          ? $t('modelLibrary.group.illustration')
          : $t('recipes.media.photo');
    const contentPart = contentName ? ` · ${contentName}` : '';
    return `${taskPart} · ${qualityPart}${contentPart}`;
  })();

  function ownFileName(path: string): string {
    return path.split(/[\\/]/).pop() || path;
  }

  type RemovableModel = CatalogModel | CatalogVideoModel | EditModel;
  let confirmingRemoveId = '';
  let removing = false;
  let cancelRemoveBtn: HTMLButtonElement | undefined;
  let removeTriggerEl: HTMLElement | null = null;

  function modelSizeBytes(model: RemovableModel): number {
    return 'total_size_bytes' in model ? model.total_size_bytes : model.size_bytes;
  }

  function removeHeadingName(model: RemovableModel): string {
    if ('kind' in model && (model.kind === 'speed_addon' || model.kind === 'task_addon'))
      return addonName(model);
    if ('native_scale' in model) return displayName(model);
    return model.name;
  }

  /** C32: a model a running or waiting job names stays; without it the job would fail at its turn. */
  $: inQueueTitle = $t('modelLibrary.remove.inQueueTitle');
  $: queued = new Set(snapshot.runtime.models_in_queue ?? []);
  $: inQueue = (model: { model_id: string }): boolean => queued.has(model.model_id);

  async function askRemove(model: RemovableModel, event?: MouseEvent): Promise<void> {
    if (busy || removing || inQueue(model)) return;
    removeTriggerEl = (event?.currentTarget as HTMLElement | null) ?? null;
    if (selectedId !== model.model_id) {
      selectedId = model.model_id;
      termsAccepted = false;
    }
    confirmingRemoveId = model.model_id;
    await tick();
    cancelRemoveBtn?.focus({ focusVisible: true } as FocusOptions);
  }

  function cancelRemove(): void {
    confirmingRemoveId = '';
    const trigger = removeTriggerEl;
    removeTriggerEl = null;
    void tick().then(() => {
      if (trigger?.isConnected) {
        trigger.focus({ focusVisible: true } as FocusOptions);
        return;
      }
      document
        .querySelector<HTMLButtonElement>('.detail .actions .button.danger')
        ?.focus({ focusVisible: true } as FocusOptions);
    });
  }

  async function confirmRemove(model: RemovableModel): Promise<void> {
    if (removing) return;
    removing = true;
    try {
      await remove(model);
      confirmingRemoveId = '';
      removeTriggerEl = null;
      await tick();
      focusDetailsAfterRemove();
    } finally {
      removing = false;
    }
  }

  // The Remove buttons are gone once the model is: keep focus in the details, on Download where
  // the model offers it again, instead of letting it drop to the page (GUI round 2, D2-17).
  function focusDetailsAfterRemove(): void {
    const active = document.activeElement;
    if (active && active !== document.body && active.isConnected) return;
    const target =
      detailEl?.querySelector<HTMLElement>('.pinned button:not(:disabled)') ??
      detailEl?.querySelector<HTMLElement>('button:not(:disabled), input:not(:disabled)');
    target?.focus({ focusVisible: true } as FocusOptions);
  }

  function handleEscape(): void {
    if (confirmingRemoveId) {
      cancelRemove();
      return;
    }
    close();
  }
</script>

<Dialog
  variant="sheet"
  backdropClass="library-backdrop"
  titleId="library-title"
  onClose={handleEscape}
>
  <div class="sheet-head">
    <h2 id="library-title">{$t('modelLibrary.title')}</h2>
    {#if context.slot === 'try'}
      <span class="sheet-context">
        {restoring
          ? $t('modelLibrary.context.tryRestoration', {
              name: trialMedia?.name ?? $t('modelLibrary.context.thisPhoto'),
            })
          : $t('modelLibrary.context.tryUpscalers', {
              name: trialMedia?.name ?? $t('modelLibrary.context.thisPhoto'),
            })}
      </span>
    {:else if context.slot === 'edit'}
      <span class="sheet-context">{$t('modelLibrary.context.choosingForEdit')}</span>
    {:else if context.slot !== 'browse' && context.task}
      <span class="sheet-context">
        {$t('modelLibrary.context.choosingFor', { target: choosingContextTarget })}
      </span>
    {/if}
    <div class="sheet-right">
      <span
        title={$t('modelLibrary.catalogRevisionTitle', {
          rev: snapshot.catalog.catalog_revision.slice(0, 7),
        })}
      >
        {installedBytes
          ? $t('modelLibrary.installedOnComputer', { size: fmtBytes(installedBytes) })
          : ''}
      </span>
      <button
        class="close"
        type="button"
        aria-label={$t('modelLibrary.closeAria')}
        on:click={close}
      >
        <svg
          xmlns="http://www.w3.org/2000/svg"
          width="16"
          height="16"
          viewBox="0 0 24 24"
          fill="none"
          stroke="currentColor"
          stroke-width="2"
          stroke-linecap="round"
          stroke-linejoin="round"
        >
          <path d="M18 6 6 18M6 6l12 12" />
        </svg>
      </button>
    </div>
  </div>
  {#if actionError}
    {@const activeError = actionError}
    <div class="sheet-action-error">
      <InlineMessage
        raw={activeError.details || activeError.message}
        message={formatActionErrorLine(activeError)}
        context={activeError.context ?? ''}
        onDetails={onShowErrorDetails && (activeError.details || activeError.context)
          ? () => onShowErrorDetails?.(activeError)
          : undefined}
      />
    </div>
  {/if}
  {#if modelDirectoryMissing}
    <section
      class="library-downloads"
      role="alert"
      aria-label={$t('modelLibrary.missingFolder.aria')}
    >
      <div class="library-downloads-head">
        <span class="library-downloads-title">
          {$t('modelLibrary.missingFolder.message', { path: settings.model_directory ?? '' })}
        </span>
        <div class="pair">
          <button
            class="button compact"
            type="button"
            disabled={folderLocked}
            on:click={chooseModelFolder}
          >
            {$t('modelLibrary.missingFolder.chooseFolder')}
          </button>
          <button
            class="button compact"
            type="button"
            disabled={folderLocked}
            on:click={resetModelFolder}
          >
            {$t('settings.storage.modelFolder.reset')}
          </button>
        </div>
      </div>
    </section>
  {/if}
  {#if downloads.length > 0 || failedEntries.length > 0}
    <section class="library-downloads" aria-label={$t('modelLibrary.downloads.aria')}>
      <div class="library-downloads-head">
        <span class="library-downloads-title">
          {#if runningDownloadCount > 0 || queuedDownloadCount > 0}
            {queuedDownloadCount > 0
              ? $t('modelLibrary.downloads.activeAndWaiting', {
                  active: fmtInt(runningDownloadCount),
                  waiting: fmtInt(queuedDownloadCount),
                })
              : $t('modelLibrary.downloads.active', { active: fmtInt(runningDownloadCount) })}
          {:else if preparingDownloadCount > 0}
            {$t('modelLibrary.downloads.preparing', { count: preparingDownloadCount })}
          {:else}
            {$t('modelLibrary.downloads.heading')}
          {/if}
        </span>
      </div>
      <div class="library-downloads-list">
        {#each downloads as item (item.model_id)}
          {@const name = modelLabel(item.model_id)}
          <div class="library-download-item">
            <div class="library-download-top">
              <button
                class="library-download-name"
                type="button"
                on:click={() => selectByModelId(item.model_id)}
              >
                {name}
              </button>
              <span class="library-download-meta">
                {#if item.status === 'queued'}
                  {item.total_bytes
                    ? $t('modelLibrary.download.waitingWithSize', {
                        size: fmtBytes(item.total_bytes),
                      })
                    : $t('modelLibrary.download.waiting')}
                {:else if item.phase === 'preparing'}
                  {downloadRowStatus(item)}
                {:else}
                  {downloadDetails[item.model_id] ||
                    progressBytes(item.downloaded_bytes ?? 0, item.total_bytes ?? 0)}
                {/if}
              </span>
              {#if item.phase !== 'preparing'}
                <button
                  class="link-button"
                  type="button"
                  aria-label={$t('modelLibrary.downloads.cancelAria', { name })}
                  on:click={() => void cancelDownload(item.model_id)}
                >
                  {$t('statusBar.action.cancel')}
                </button>
              {/if}
            </div>
            {#if item.status === 'downloading'}
              <Progress
                class="download-progress"
                value={item.progress / 100}
                label={$t('modelLibrary.downloads.progressAria', { name })}
              />
            {/if}
          </div>
        {/each}
        {#each failedEntries as [modelId, message] (modelId)}
          {@const name = modelLabel(modelId)}
          {@const failure = downloadFailures[modelId] ?? {
            modelId,
            name,
            reason: 'other',
            done: 0,
            total: 0,
            message,
          }}
          <div class="library-download-item is-error" role="alert">
            <div class="library-download-top">
              <button
                class="library-download-name"
                type="button"
                on:click={() => selectByModelId(modelId)}
              >
                {name}
              </button>
              <div class="eyebrow-actions">
                <button
                  class="link-button"
                  type="button"
                  disabled={busy}
                  aria-label={$t('modelLibrary.downloads.retryAria', { name })}
                  on:click={() => void retryDownload(modelId)}
                >
                  {$t('common.tryAgain')}
                </button>
                <button
                  class="link-button"
                  type="button"
                  aria-label={$t('modelLibrary.downloads.dismissAria', { name })}
                  on:click={() => dismissDownloadError(modelId)}
                >
                  {$t('modelLibrary.downloads.dismiss')}
                </button>
              </div>
            </div>
            <p class="library-download-error" title={failure.message || undefined}>
              {downloadFailureText(failure, false).detail}
            </p>
          </div>
        {/each}
      </div>
    </section>
  {/if}
  <div class="sheet-body">
    {#snippet improveModel(modelId: string)}
      {#if (snapshot.engine?.features.includes('speed_probe_v1') || hostTimes.get(modelId)?.improve) && hostTimes.has(modelId)}
        <div class="library-improve">
          <ImproveEstimate
            estimate={hostTimes.get(modelId)}
            scope={{ kind: 'model', model_id: modelId, device: speedDevice }}
            progress={snapshot.runtime.speed_probe}
            {busy}
            modelName={(id) => modelLabel(id)}
          />
        </div>
      {/if}
    {/snippet}
    <nav class="rail" aria-label={$t('modelLibrary.groupsAria')}>
      {#each context.slot === 'try' ? groups.filter((item) => item.id === 'job') : groups as item (item.id)}
        <button
          class="rail-item"
          class:active={group === item.id}
          type="button"
          aria-pressed={group === item.id}
          on:click={() => pickGroup(item.id)}
        >
          <span>{item.label}</span><small>
            {item.id === 'installed'
              ? `${fmtInt(item.count)}${installedBytes ? ` · ${fmtBytes(installedBytes)}` : ''}`
              : item.id === 'own'
                ? ''
                : fmtInt(item.count)}
          </small>
        </button>
      {/each}
    </nav>

    <!-- svelte-ignore a11y_no_noninteractive_element_interactions -->
    <section
      class="list"
      aria-label={$t('modelLibrary.listAria')}
      bind:this={listEl}
      use:rovingModelList
      on:keydown={libraryListKeydown}
    >
      {#snippet timeCellView(cell: TimeCell | undefined)}
        <!-- The figures are drawn; the spoken form carries them with the job instead. -->
        <div class="right time" title={cell?.title}>
          {#if cell}<b aria-hidden="true">{cell.text}</b><span
              aria-hidden="true"
              class:long-edit-basis={Boolean(cell.longBasis)}
            >
              {cell.basis}
            </span><span class="visually-hidden">{cell.spoken}</span>{/if}
        </div>
      {/snippet}
      {#snippet videoRow(model: CatalogVideoModel)}
        {@const dl = downloadMap.get(model.model_id)}
        {@const dlError = downloadErrors[model.model_id]}
        {@const bundle = photoBundles.some((item) => item.model_id === model.model_id)}
        {@const unavailable = bundle
          ? photoUnavailable[model.model_id]
          : videoUnavailable[model.model_id]}
        {@const chosen = bundle
          ? chosenPhotoId === model.model_id
          : context.task === 'video' &&
            !restoring &&
            settings.selected_video_model_id === model.model_id}
        <button
          class="row"
          type="button"
          class:selected={selectedId === model.model_id}
          aria-pressed={selectedId === model.model_id}
          on:click={() => selectRow(model)}
        >
          <div>
            <div class="name">{videoModelShortName(model)}</div>
            <div class="role">{videoModelSummary(model, $t)}</div>
            <div class="pills">
              <span class="pill labs">{$t('common.labs')}</span><span class="pill">
                {bundle ? photoModelLicences(model) : model.license_name}
              </span>{#if chosen}<span class="pill chosen">
                  {$t('modelLibrary.pill.chosen')}
                </span>{/if}{#if unavailable}<span class="pill bad">{unavailable.tag}</span>{/if}
            </div>
          </div>
          <!-- No time beside "Not on the CPU": it will not run here (GUI R2 C2-11). -->
          {@render timeCellView(
            notOnThisDevice(unavailable) ? undefined : bundleOrVideoEstimate(model)?.cell,
          )}
          <div class="right">
            <b>{fmtBytes(model.total_size_bytes)}</b>{#if dl}<span
                class:downloading={dl.status === 'downloading'}
              >
                {downloadRowStatus(dl)}
              </span>{:else if dlError}<span class="error">
                {$t('modelLibrary.status.failed')}
              </span>{:else if model.installed}<span class="ok">
                {$t('engine.meta.installed')}
              </span>{:else}<span>{$t('modelLibrary.status.notDownloaded')}</span>{/if}
          </div>
        </button>
      {/snippet}
      {#snippet videoFamilyRow(family: VideoFamily)}
        {#if family.members.length === 1}
          {@render videoRow(family.members[0])}
        {:else}
          {@const rep = videoFamilyRepresentative(family)}
          {@const bundle = photoBundles.some((item) => item.model_id === rep.model_id)}
          {@const unavailMap = bundle ? photoUnavailable : videoUnavailable}
          {@const isSelected = Boolean(
            selectedVideo &&
            family.members.some((model) => model.model_id === selectedVideo?.model_id),
          )}
          {@const activeMember = isSelected && selectedVideo ? selectedVideo : rep}
          {@const isChosen = bundle
            ? family.members.some((model) => model.model_id === chosenPhotoId)
            : context.task === 'video' &&
              !restoring &&
              family.members.some((model) => model.model_id === settings.selected_video_model_id)}
          {@const allUnavailable = family.members.every((model) =>
            Boolean(unavailMap[model.model_id]),
          )}
          {@const unavailableTag = allUnavailable ? unavailMap[rep.model_id]?.tag : ''}
          <!-- Time, size and state are those of one size: the one the details open with. A
               download of another size still shows while it runs. -->
          {@const activeDl =
            downloadMap.get(activeMember.model_id) ??
            family.members.map((model) => downloadMap.get(model.model_id)).find(Boolean)}
          {@const activeErr = downloadErrors[activeMember.model_id]}
          <button
            class="row"
            type="button"
            class:selected={isSelected}
            aria-pressed={isSelected}
            on:click={() => selectRow(rep)}
          >
            <div>
              <div class="name">
                {family.label}<small class="tech">
                  {$t('modelLibrary.sizesCount', {
                    count: family.members.length,
                    formatted: fmtInt(family.members.length),
                  })}
                </small>
              </div>
              <div class="role">{family.summary}</div>
              <div class="pills">
                <span class="pill labs">{$t('common.labs')}</span><span class="pill">
                  {bundle ? photoModelLicences(rep) : rep.license_name}
                </span>{#if isChosen}<span class="pill chosen">
                    {$t('modelLibrary.pill.chosen')}
                  </span>{/if}{#if unavailableTag}<span class="pill bad">
                    {unavailableTag}
                  </span>{/if}
              </div>
            </div>
            {@render timeCellView(
              notOnThisDevice(unavailMap[activeMember.model_id])
                ? undefined
                : bundleOrVideoEstimate(activeMember)?.cell,
            )}
            <div class="right">
              <b>{fmtBytes(activeMember.total_size_bytes)}</b>{#if activeDl}<span
                  class:downloading={activeDl.status === 'downloading'}
                >
                  {downloadRowStatus(activeDl)}
                </span>{:else if activeErr}<span class="error">
                  {$t('modelLibrary.status.failed')}
                </span>{:else if activeMember.installed}<span class="ok">
                  {$t('engine.meta.installed')}
                </span>{:else}<span>{$t('modelLibrary.status.notDownloaded')}</span>{/if}
            </div>
          </button>
        {/if}
      {/snippet}
      {#snippet interpolationRow(model: CatalogVideoModel)}
        {@const dl = downloadMap.get(model.model_id)}
        {@const dlError = downloadErrors[model.model_id]}
        <button
          class="row"
          type="button"
          class:selected={selectedInterpolation?.model_id === model.model_id}
          aria-pressed={selectedInterpolation?.model_id === model.model_id}
          on:click={() => selectRow(model)}
        >
          <div>
            <div class="name">{videoModelShortName(model)}</div>
            <div class="role">{videoModelSummary(model, $t)}</div>
            <div class="pills">
              <span class="pill labs">{$t('common.labs')}</span><span class="pill">
                {model.license_name}
              </span>
            </div>
          </div>
          {@render timeCellView(interpolationEstimate(model)?.cell)}
          <div class="right">
            <b>{fmtBytes(model.total_size_bytes)}</b>{#if dl}<span
                class:downloading={dl.status === 'downloading'}
              >
                {downloadRowStatus(dl)}
              </span>{:else if dlError}<span class="error">
                {$t('modelLibrary.status.failed')}
              </span>{:else if model.installed}<span class="ok">
                {$t('engine.meta.installed')}
              </span>{:else}<span>{$t('modelLibrary.status.notDownloaded')}</span>{/if}
          </div>
        </button>
      {/snippet}
      {#snippet catalogRow(model: CatalogModel, legacy = false, strictFaithful = false)}
        <button
          class="row"
          class:legacy-row={legacy}
          type="button"
          class:selected={selected?.model_id === model.model_id}
          aria-pressed={selected?.model_id === model.model_id}
          on:click={() => selectRow(model)}
        >
          <div>
            <div class="name">{displayName(model)}</div>
            <div class="role">{modelRole(model, $t) || modelDescription(model, $t)}</div>
            {#if fitLines.get(model.model_id)}
              {@const line = fitLines.get(model.model_id)}
              <div class="fit row-fit" title={line?.text}>
                <i aria-hidden="true" class:warn={line?.fit !== 'runs'}></i><span>
                  {line?.text}
                </span>
              </div>
            {/if}
            <!-- Badges mark exceptions only: a license that limits use, a model that
                   will struggle here, a non-4x native scale, a strict faithful transformer, or a legacy model. -->
            {#if legacy || strictFaithful || (model.native_scale > 1 && model.native_scale !== 4) || model.model_id === quickId || model.model_id === bestId || model.support_tier === 'labs' || model.commercial_use_allowed !== true || ['heavy', 'too_heavy'].includes(fitOf(model))}
              <div class="pills">
                {#if model.native_scale > 1 && model.native_scale !== 4}<span class="pill">
                    {$t('modelLibrary.pill.nativeScale', {
                      scale: fmtInt(model.native_scale),
                    })}
                  </span>{/if}
                {#if strictFaithful}<span class="pill">
                    {$t('modelLibrary.pill.strictFaithful')}
                  </span>{/if}
                {#if legacy}<span class="pill legacy">{$t('modelLibrary.pill.legacy')}</span>{/if}
                {#if model.model_id === quickId}<span class="pill quick">
                    {$t('benchmark.role.quick')}
                  </span>{/if}
                {#if model.model_id === bestId}<span class="pill best">
                    {$t('benchmark.role.best')}
                  </span>{/if}
                {#if model.support_tier === 'labs'}<span class="pill labs">
                    {$t('common.labs')}
                  </span>{/if}
                {#if model.commercial_use_allowed !== true}<span class="pill warn">
                    {rightsLabel(model)}
                  </span>{/if}
                {#if fitOf(model) === 'heavy'}<span class="pill warn">
                    {$t('modelSizes.fit.heavy')}
                  </span>{:else if fitOf(model) === 'too_heavy'}<span class="pill bad">
                    {$t('modelSizes.fit.tooHeavy')}
                  </span>{/if}
              </div>
            {/if}
          </div>
          {@render timeCellView(timeOf(model).cell)}
          <div class="right">
            <b>{fmtBytes(model.size_bytes)}</b>{#if downloadMap.get(model.model_id)}
              {@const dl = downloadMap.get(model.model_id)}<span
                class:downloading={dl?.status === 'downloading'}
              >
                {downloadRowStatus(dl)}
              </span>{:else if downloadErrors[model.model_id]}<span class="error">
                {$t('modelLibrary.status.failed')}
              </span>{:else if model.installed}<span class="ok">
                {$t('engine.meta.installed')}
              </span>{:else if !model.automated_download_allowed}<span>
                {$t('modelLibrary.status.yourFile')}
              </span>{/if}
          </div>
        </button>
      {/snippet}
      {#snippet soonRow(model: ComingSoonModel)}
        {@const name = soonName(model)}
        {@const role = soonRole(model)}
        <button
          class="row soon"
          type="button"
          class:selected={selectedSoon?.model_id === model.model_id}
          aria-pressed={selectedSoon?.model_id === model.model_id}
          aria-label={$t('modelLibrary.comingSoon.rowAria', { name })}
          on:click={() => selectRow(model)}
        >
          <div>
            <div class="name">{name}</div>
            {#if role}<div class="role">{role}</div>{/if}
            {#if soonLicense(model)}
              <div class="pills">
                <span class="pill">
                  {$t('modelLibrary.comingSoon.plannedLicencePill', {
                    license: soonLicense(model),
                  })}
                </span>
              </div>
            {/if}
          </div>
          <span aria-hidden="true"></span>
          <div class="right"><span>{$t('modelLibrary.comingSoon.heading')}</span></div>
        </button>
      {/snippet}
      {#snippet soonSection(list: ComingSoonModel[])}
        {#if list.length}
          {@const expanded =
            soonOpenByGroup[group] ?? list.length <= COMING_SOON_COLLAPSE_THRESHOLD}
          <div class="list-head soon-head">
            <div class="label-with-tip">
              <button
                class="soon-toggle"
                type="button"
                aria-expanded={expanded}
                on:click={() =>
                  (soonOpenByGroup = {
                    ...soonOpenByGroup,
                    [group]: !expanded,
                  })}
              >
                <svg
                  class="soon-chevron"
                  xmlns="http://www.w3.org/2000/svg"
                  width="12"
                  height="12"
                  viewBox="0 0 12 12"
                  fill="none"
                  stroke="currentColor"
                  stroke-width="1.6"
                  stroke-linecap="round"
                  stroke-linejoin="round"
                  aria-hidden="true"
                >
                  <path d="M3 4.5 6 7.5l3-3" />
                </svg>
                {$t('modelLibrary.comingSoon.heading')}
              </button><HelpTip
                label={$t('modelLibrary.comingSoon.heading')}
                text={comingSoonTip($t)}
              />
            </div>
            <span>
              {$t('modelLibrary.listHead.modelCount', {
                count: list.length,
                formatted: fmtInt(list.length),
              })}
            </span>
          </div>
          {#if expanded}
            {#each list as model (model.model_id)}
              {@render soonRow(model)}
            {/each}
          {/if}
        {/if}
      {/snippet}
      {#if context.slot === 'try'}
        <div class="list-head">
          {$t('modelLibrary.group.forThisJob')}<span>{$t('modelLibrary.trials.pickHint')}</span>
        </div>
        {#if trialModels.filter((model) => model.installed && !trialReason(model)).length < 2}
          <p class="trial-hint" role="status">
            {$t('modelLibrary.trials.needTwo')}
          </p>
        {/if}
        {#each trialModels as model (model.model_id)}
          {@const reason = trialReason(model)}
          {@const picked = trialIds.includes(model.model_id)}
          <label
            class="row trial-row"
            class:dimmed={Boolean(reason)}
            class:selected={selected?.model_id === model.model_id}
          >
            <input
              type="checkbox"
              checked={picked}
              disabled={trialBusy || Boolean(reason) || (!picked && trialIds.length >= 4)}
              on:change={() => toggleTrial(model.model_id)}
            />
            <div>
              <div class="name">{displayName(model)}</div>
              <div class="role">
                {reason || modelRole(model, $t) || modelDescription(model, $t)}
              </div>
              {#if (model.native_scale > 1 && model.native_scale !== 4) || model.model_id === quickId || model.model_id === bestId || ['heavy', 'too_heavy'].includes(fitFor(model, device))}
                <div class="pills">
                  {#if model.native_scale > 1 && model.native_scale !== 4}<span class="pill">
                      {$t('modelLibrary.pill.nativeScale', {
                        scale: fmtInt(model.native_scale),
                      })}
                    </span>{/if}
                  {#if model.model_id === quickId}<span class="pill quick">
                      {$t('benchmark.role.quick')}
                    </span>{/if}
                  {#if model.model_id === bestId}<span class="pill best">
                      {$t('benchmark.role.best')}
                    </span>{/if}
                  {#if fitFor(model, device) === 'heavy'}<span class="pill warn">
                      {$t('modelSizes.fit.heavy')}
                    </span>{:else if fitFor(model, device) === 'too_heavy'}<span class="pill bad">
                      {$t('modelSizes.fit.tooHeavy')}
                    </span>{/if}
                </div>
              {/if}
            </div>
            <div class="right">
              <b>{fmtBytes(model.size_bytes)}</b>{#if model.installed}<span class="ok">
                  {$t('engine.meta.installed')}
                </span>{:else}<span>{$t('engine.meta.notInstalled')}</span>{/if}
            </div>
          </label>
        {/each}
      {:else if group === 'video'}
        {#if liveVideoModels.length}
          <div class="list-head">
            {$t('modelLibrary.listHead.liveVideo')}<span>
              {$t('modelLibrary.listHead.liveVideoBlurb')}
            </span>
          </div>
          {#each liveVideoModels as model (model.model_id)}
            {@render videoRow(model)}
          {/each}
        {/if}
        {#if flashVsrModels.length}
          <div class="list-head">
            {$t('modelLibrary.listHead.flashvsr')}<span>
              {$t('modelLibrary.listHead.flashvsrBlurb')}
            </span>
          </div>
          {#each flashVsrModels as model (model.model_id)}
            {@render videoRow(model)}
          {/each}
        {/if}
        {#if kandinskyVsrModels.length}
          <div class="list-head">
            {$t('modelLibrary.listHead.kandinskyVsr')}<span>
              {$t('modelLibrary.listHead.kandinskyVsrBlurb')}
            </span>
          </div>
          {#each kandinskyVsrModels as model (model.model_id)}
            {@render videoRow(model)}
          {/each}
        {/if}
        {#if seedVrFamilies.length}
          <div class="list-head">
            {$t('modelLibrary.listHead.seedvr2')}<span>
              {$t('modelLibrary.listHead.seedvr2Count', {
                count: seedVrFamilies.length,
                formatted: fmtInt(seedVrFamilies.length),
              })}
            </span>
          </div>
          {#each seedVrFamilies as family (family.id)}
            {@render videoFamilyRow(family)}
          {/each}
        {/if}
        {#if interpolationModels.length}
          <div class="list-head">
            {$t('modelLibrary.listHead.frameInterpolation')}<span>
              {$t('modelLibrary.listHead.modelCount', {
                count: interpolationModels.length,
                formatted: fmtInt(interpolationModels.length),
              })}
            </span>
          </div>
          {#each interpolationModels as model (model.model_id)}
            {@render interpolationRow(model)}
          {/each}
        {/if}
        {@render soonSection(soonVideo)}
      {:else if group === 'audio'}
        {#if audioModels.length}
          <div class="list-head">
            {$t('modelLibrary.group.audio')}<span>
              {$t('modelLibrary.listHead.modelCount', {
                count: audioModels.length,
                formatted: fmtInt(audioModels.length),
              })}
            </span>
          </div>
        {/if}
        {#each audioModels as model (model.model_id)}
          {@const dl = downloadMap.get(model.model_id)}
          {@const dlError = downloadErrors[model.model_id]}
          <button
            class="row"
            type="button"
            class:selected={selectedAudio?.model_id === model.model_id}
            aria-pressed={selectedAudio?.model_id === model.model_id}
            on:click={() => selectRow(model)}
          >
            <div>
              <div class="name">{model.name}</div>
              <div class="role">{modelSummary(model, $t)}</div>
              <div class="pills">
                <span class="pill">{model.license_name}</span>
              </div>
            </div>
            <span aria-hidden="true"></span>
            <div class="right">
              <b>{fmtBytes(model.total_size_bytes)}</b>{#if dl}<span
                  class:downloading={dl.status === 'downloading'}
                >
                  {dl.status === 'queued'
                    ? $t('modelLibrary.download.waiting')
                    : $t('modelLibrary.download.downloading')}
                </span>{:else if dlError}<span class="error">
                  {$t('modelLibrary.status.failed')}
                </span>{:else if model.installed}<span class="ok">
                  {$t('engine.meta.installed')}
                </span>{:else}<span>{$t('modelLibrary.status.notDownloaded')}</span>{/if}
            </div>
          </button>
        {/each}
        {@render soonSection(soonAudio)}
      {:else if group === 'edit'}
        {#each editFamilies as family (family.id)}
          {@const visible = family.fitting.length > 0 || (showHeavyEdit && family.heavy.length > 0)}
          {@const rep = familyRepresentative(family)}
          {#if visible && rep}
            {@const isSelected = Boolean(
              selectedEdit &&
              selectedEdit.model_id !== '__custom__' &&
              selectedEdit.family === family.id,
            )}
            {@const activeEdit =
              isSelected && selectedEdit && selectedEdit.model_id !== '__custom__'
                ? selectedEdit
                : rep}
            {@const isChosen = family.members.some(
              (model) => model.model_id === settings.edit_model_id,
            )}
            {@const activeDl =
              downloadMap.get(activeEdit.model_id) ??
              family.members.map((model) => downloadMap.get(model.model_id)).find(Boolean)}
            {@const activeErr = downloadErrors[activeEdit.model_id]}
            <button
              class="row"
              type="button"
              class:selected={isSelected}
              aria-pressed={isSelected}
              on:click={() => selectRow(rep)}
            >
              <div>
                <div class="name">
                  {family.label}{#if family.members.length > 1}<small class="tech">
                      {$t('modelLibrary.sizesCount', {
                        count: family.members.length,
                        formatted: fmtInt(family.members.length),
                      })}
                    </small>{/if}
                </div>
                <div class="role">
                  {editFamilySummary(family.id, $t)}
                </div>
                {#if isChosen || family.addons.length > 0 || expandAddonShown?.family === family.id || rep.terms_acceptance_required || rep.support_tier === 'labs'}
                  <div class="pills">
                    {#if isChosen}<span class="pill chosen">
                        {$t('modelLibrary.pill.chosen')}
                      </span>{/if}
                    {#if rep.support_tier === 'labs'}<span class="pill labs">
                        {$t('common.labs')}
                      </span>{/if}
                    {#if family.addons.length > 0}<span class="pill">
                        {$t('modelLibrary.edit.lightningPill')}
                      </span>{/if}
                    {#if expandAddonShown && expandAddonShown.family === family.id}<span
                        class="pill labs"
                      >
                        {$t('expand.addon.name')} · {$t('common.labs')}
                      </span>{/if}
                    {#if rep.terms_acceptance_required}<span class="pill warn">
                        {rep.family === 'flux-3-image-klein'
                          ? $t('modelLibrary.edit.fluxKommunityPill')
                          : rep.license_name}
                      </span>{/if}
                  </div>
                {/if}
              </div>
              {@render timeCellView(editEstimate(activeEdit, 'full')?.cell)}
              <div class="right">
                <b>{fmtBytes(activeEdit.total_size_bytes)}</b>{#if activeDl}<span
                    class:downloading={activeDl.status === 'downloading'}
                  >
                    {downloadRowStatus(activeDl)}
                  </span>{:else if activeErr}<span class="error">
                    {$t('modelLibrary.status.failed')}
                  </span>{:else if activeEdit.installed}<span class="ok">
                    {$t('engine.meta.installed')}
                  </span>{:else}<span>{$t('modelLibrary.status.notDownloaded')}</span>{/if}
              </div>
            </button>
          {/if}
        {/each}
        {#if heavyEditFamiliesCount}
          <button
            class="list-more"
            type="button"
            aria-expanded={showHeavyEdit}
            on:click={() => (showHeavyEdit = !showHeavyEdit)}
          >
            {showHeavyEdit
              ? $t('modelLibrary.edit.hideHeavy')
              : $t('modelLibrary.edit.showHeavy', {
                  count: heavyEditFamiliesCount,
                  formatted: fmtInt(heavyEditFamiliesCount),
                })}
          </button>
        {/if}
        {#if customEdit}
          <div class="list-head">{$t('modelLibrary.edit.yourOwnModel')}</div>
          <button
            class="row"
            type="button"
            class:selected={selectedEdit?.model_id === customEdit.model_id}
            aria-pressed={selectedEdit?.model_id === customEdit.model_id}
            on:click={() => selectRow(customEdit)}
          >
            <div>
              <div class="name">
                {editFamilyLabel(customEdit.family)}<small class="tech">
                  {$t('modelLibrary.context.custom')}
                </small>
              </div>
              <div class="role">
                {editNeedsLine(customEdit, false)}
              </div>
              {#if settings.edit_model_id === customEdit.model_id}
                <div class="pills">
                  <span class="pill chosen">{$t('modelLibrary.pill.chosen')}</span>
                </div>
              {/if}
            </div>
            <span aria-hidden="true"></span>
            <div class="right">
              <b>{fmtBytes(customEdit.total_size_bytes)}</b>
              <span class:ok={customEdit.installed} class:error={!customEdit.installed}>
                {customEdit.installed
                  ? $t('modelLibrary.edit.yourFiles')
                  : $t('modelLibrary.edit.missingFile')}
              </span>
            </div>
          </button>
        {/if}
        <button class="list-more custom-edit-link" type="button" on:click={openCustomEdit}>
          {$t('modelLibrary.action.useOwnEditModel')}
        </button>
        {@render soonSection(soonEdit)}
      {:else if group === 'own'}
        <div class="list-head">{$t('modelLibrary.own.label')}</div>
        {#each ownModels as model (model.path)}
          <div class="own-file">
            <div class="name">{model.name}</div>
            <div class="role">{model.path}</div>
            {#if renamingPath === model.path}
              <label>
                {$t('modelLibrary.own.nameLabel')}
                <input aria-label={$t('modelLibrary.own.nameLabel')} bind:value={customName} />
              </label>
              <button
                class="button"
                type="button"
                on:click={() => {
                  renameCustomModel(model.path, customName);
                  renamingPath = '';
                }}
              >
                {$t('modelLibrary.action.saveName')}
              </button>
              <button class="button" type="button" on:click={() => (renamingPath = '')}>
                {$t('statusBar.action.cancel')}
              </button>
            {:else}
              {#if context.slot === 'primary'}<button
                  class="button"
                  type="button"
                  on:click={() => selectCustomModel(model.path)}
                >
                  {$t('modelLibrary.action.useCustom', { name: model.name })}
                </button>{/if}
              <button
                class="button"
                type="button"
                aria-label={$t('modelLibrary.action.renameAria', { name: model.name })}
                on:click={() => {
                  renamingPath = model.path;
                  customName = model.name;
                }}
              >
                {$t('recipes.action.rename')}
              </button>
              {#if ownModels.length > 1}<button
                  class="button"
                  type="button"
                  aria-pressed={selectedOwn?.path === model.path}
                  on:click={() => (selectedOwnPath = model.path)}
                >
                  {$t('common.details')}
                </button>{/if}
            {/if}
          </div>
        {/each}
        <div class="own-file">
          <p>
            {$t('modelLibrary.own.intro')}
          </p>
          <div class="own-actions">
            <button class="button" type="button" on:click={() => void chooseCustom()}>
              {$t('modelLibrary.action.chooseCheckpoint')}
            </button><button class="link-button" type="button" on:click={() => void openTutorial()}>
              {$t('modelLibrary.action.watchTutorial')}
            </button>
          </div>
          {#if tutorialNote}<p class="own-note">{tutorialNote}</p>{/if}
        </div>
      {:else}
        {#if group === 'installed' || group === 'job' || hasAvailableInGroup || !soonRows.length}
          <div class="list-head">
            {#if group === 'job' && jobVideoModels.length}<div class="label-with-tip">
                {$t('modelLibrary.listHead.frameByFrame')}<HelpTip
                  label={$t('modelLibrary.listHead.frameByFrame')}
                  text={frameByFrameTip($t)}
                />
              </div>{:else}{group === 'job'
                ? $t('modelLibrary.group.forThisJob')
                : group === 'installed'
                  ? $t('modelLibrary.installedHead', { size: fmtBytes(installedBytes) })
                  : groups.find((item) => item.id === group)?.label}{/if}<span>{listHead}</span>
          </div>
        {/if}
        {#each primaryRows as model (model.model_id)}
          {#if group === 'installed'}
            <div class="row installed-row" class:selected={selected?.model_id === model.model_id}>
              <button class="row-select" type="button" on:click={() => selectRow(model)}>
                <div class="name">{displayName(model)}</div>
                <div class="role">
                  {model.model_id === bestId
                    ? $t('modelLibrary.installedRole.usedByBest')
                    : model.model_id === quickId
                      ? $t('modelLibrary.installedRole.usedByQuick')
                      : modelRole(model, $t)}
                </div>
                {#if model.native_scale > 1 && model.native_scale !== 4}
                  <div class="pills">
                    <span class="pill">
                      {$t('modelLibrary.pill.nativeScale', {
                        scale: fmtInt(model.native_scale),
                      })}
                    </span>
                  </div>
                {/if}
              </button>
              <div class="right">
                <b>{fmtBytes(model.size_bytes)}</b><span class="ok">
                  {$t('engine.meta.verified')}
                </span>
              </div>
              <button
                class="link-button danger"
                type="button"
                disabled={busy || removing || inQueue(model)}
                title={inQueue(model) ? inQueueTitle : undefined}
                aria-label={$t('modelLibrary.action.removeAria', { name: displayName(model) })}
                on:click={(event) => void askRemove(model, event)}
              >
                {$t('settings.general.linuxMenu.remove')}
              </button>
            </div>
          {:else}
            {@render catalogRow(model, false)}
          {/if}
        {/each}
        {#if strictFaithfulRows.length}
          <div class="list-head">
            {$t('modelLibrary.pill.strictFaithful')}<span>
              {$t('modelLibrary.strictFaithful.blurb')}
            </span>
          </div>
          {#each strictFaithfulRows as model (model.model_id)}
            {@render catalogRow(model, false, true)}
          {/each}
        {/if}
        {#if group === 'fix' && reflectionShown.length}
          {@const sortedRefl = [...reflectionShown].sort(
            (left, right) => left.total_size_bytes - right.total_size_bytes,
          )}
          {@const isReflSelected = Boolean(
            selectedEdit &&
            reflectionShown.some((model) => model.model_id === selectedEdit?.model_id),
          )}
          {@const repRefl =
            (isReflSelected && selectedEdit ? selectedEdit : undefined) ??
            reflectionChosen ??
            sortedRefl.find(
              (model) =>
                model.installed &&
                dereflectSizeFit(model, snapshot.capabilities, reflectionDevice) !== 'too_heavy',
            ) ??
            recommendedInFamily(reflectionShown) ??
            sortedRefl.find(
              (model) =>
                dereflectSizeFit(model, snapshot.capabilities, reflectionDevice) !== 'too_heavy',
            ) ??
            sortedRefl[0]}
          {@const activeReflDl =
            downloadMap.get(repRefl.model_id) ??
            reflectionShown.map((model) => downloadMap.get(model.model_id)).find(Boolean)}
          {@const activeReflErr = downloadErrors[repRefl.model_id]}
          <div class="list-head">
            {$t('modelLibrary.listHead.reflections')}<span>{dereflectFamilySummary($t)}</span>
          </div>
          <button
            class="row"
            type="button"
            class:selected={isReflSelected}
            aria-pressed={isReflSelected}
            on:click={() => selectRow(repRefl)}
          >
            <div>
              <div class="name">
                {DEREFLECT_FAMILY.label}{#if reflectionShown.length > 1}<small class="tech">
                    {$t('modelLibrary.sizesCount', {
                      count: reflectionShown.length,
                      formatted: fmtInt(reflectionShown.length),
                    })}
                  </small>{/if}
              </div>
              <div class="role">{dereflectFamilySummary($t)}</div>
              <div class="pills">
                <span class="pill labs">{$t('common.labs')}</span><span class="pill">
                  {repRefl.license_name}
                </span>{#if reflectionChosen}<span class="pill chosen">
                    {$t('modelLibrary.pill.chosen')}
                  </span>{/if}
              </div>
            </div>
            {@render timeCellView(reflectionEstimate(repRefl)?.cell)}
            <div class="right">
              <b>{fmtBytes(repRefl.total_size_bytes)}</b>{#if activeReflDl}<span
                  class:downloading={activeReflDl.status === 'downloading'}
                >
                  {downloadRowStatus(activeReflDl)}
                </span>{:else if activeReflErr}<span class="error">
                  {$t('modelLibrary.status.failed')}
                </span>{:else if repRefl.installed}<span class="ok">
                  {$t('engine.meta.installed')}
                </span>{:else}<span>{$t('modelLibrary.status.notDownloaded')}</span>{/if}
            </div>
          </button>
        {/if}
        {#if (group === 'job' ? jobBundleFamilies : group === 'photos' ? listedBundleFamilies : []).length}
          <div class="list-head">
            <div class="label-with-tip">
              {generativeHead($t)}<HelpTip
                label={$t('modelLibrary.generative.helpLabel')}
                text={generativeTip($t)}
              />
            </div>
            <span>{generativeBlurb($t)}</span>
          </div>
          {#each group === 'job' ? jobBundleFamilies : listedBundleFamilies as family (family.id)}
            {@render videoFamilyRow(family)}
          {/each}
        {/if}
        {#if group === 'job' && jobLiveFamilies.length}
          <div class="list-head">
            {$t('modelLibrary.listHead.liveVideo')}<span>
              {$t('modelLibrary.listHead.liveVideoBlurb')}
            </span>
          </div>
          {#each jobLiveFamilies as family (family.id)}
            {@render videoFamilyRow(family)}
          {/each}
        {/if}
        {#if group === 'job' && jobVideoFamilies.length}
          <div class="list-head">
            <div class="label-with-tip">
              {$t('modelLibrary.listHead.severalFrames')}<HelpTip
                label={$t('modelLibrary.listHead.severalFramesHelpLabel')}
                text={severalFramesTip($t)}
              />
            </div>
            <span>{$t('modelLibrary.listHead.severalFramesBlurb')}</span>
          </div>
          {#each jobVideoFamilies as family (family.id)}
            {@render videoFamilyRow(family)}
          {/each}
        {/if}
        {#if legacyRows.length}
          <div class="list-head">
            {$t('modelLibrary.pill.legacy')}<span>{$t('modelLibrary.legacy.blurb')}</span>
          </div>
          {#each legacyRows as model (model.model_id)}
            {@render catalogRow(model, true)}
          {/each}
        {/if}
        {#if group === 'installed'}
          {#each installedPhotoModels as model (model.model_id)}
            <div
              class="row installed-row"
              class:selected={selectedVideo?.model_id === model.model_id}
            >
              <button class="row-select" type="button" on:click={() => selectRow(model)}>
                <div class="name">{videoModelShortName(model)}</div>
                <div class="role">{videoModelSummary(model, $t)}</div>
              </button>
              <div class="right">
                <b>{fmtBytes(model.total_size_bytes)}</b><span class="ok">
                  {$t('engine.meta.verified')}
                </span>
              </div>
              <button
                class="link-button danger"
                type="button"
                disabled={busy || removing || inQueue(model)}
                title={inQueue(model) ? inQueueTitle : undefined}
                aria-label={$t('modelLibrary.action.removeAria', { name: model.name })}
                on:click={(event) => void askRemove(model, event)}
              >
                {$t('settings.general.linuxMenu.remove')}
              </button>
            </div>
          {/each}
          {#each installedVideoModels as model (model.model_id)}
            <div
              class="row installed-row"
              class:selected={selectedVideo?.model_id === model.model_id}
            >
              <button class="row-select" type="button" on:click={() => selectRow(model)}>
                <div class="name">{videoModelShortName(model)}</div>
                <div class="role">
                  {$t('modelLibrary.video.installedRole', {
                    engine: videoEngineName(model.engine_kind),
                  })}
                </div>
              </button>
              <div class="right">
                <b>{fmtBytes(model.total_size_bytes)}</b><span class="ok">
                  {$t('engine.meta.verified')}
                </span>
              </div>
              <button
                class="link-button danger"
                type="button"
                disabled={busy || removing || inQueue(model)}
                title={inQueue(model) ? inQueueTitle : undefined}
                aria-label={$t('modelLibrary.action.removeAria', {
                  name: videoModelShortName(model),
                })}
                on:click={(event) => void askRemove(model, event)}
              >
                {$t('settings.general.linuxMenu.remove')}
              </button>
            </div>
          {/each}
          {#each installedInterpolationModels as model (model.model_id)}
            <div
              class="row installed-row"
              class:selected={selectedInterpolation?.model_id === model.model_id}
            >
              <button class="row-select" type="button" on:click={() => selectRow(model)}>
                <div class="name">{videoModelShortName(model)}</div>
                <div class="role">{$t('modelExample.label.frameInterpolation')}</div>
              </button>
              <div class="right">
                <b>{fmtBytes(model.total_size_bytes)}</b><span class="ok">
                  {$t('engine.meta.verified')}
                </span>
              </div>
              <button
                class="link-button danger"
                type="button"
                disabled={busy || removing || inQueue(model)}
                title={inQueue(model) ? inQueueTitle : undefined}
                aria-label={$t('modelLibrary.action.removeAria', {
                  name: videoModelShortName(model),
                })}
                on:click={(event) => void askRemove(model, event)}
              >
                {$t('settings.general.linuxMenu.remove')}
              </button>
            </div>
          {/each}
          {#each installedAudioModels as model (model.model_id)}
            {@const audioSummaryText = modelSummary(model, $t)}
            <div
              class="row installed-row"
              class:selected={selectedAudio?.model_id === model.model_id}
            >
              <button class="row-select" type="button" on:click={() => selectRow(model)}>
                <div class="name">{model.name}</div>
                <div class="role">
                  {audioSummaryText
                    ? $t('modelLibrary.audio.rowRole', { summary: audioSummaryText })
                    : $t('modelLibrary.group.audio')}
                </div>
              </button>
              <div class="right">
                <b>{fmtBytes(model.total_size_bytes)}</b><span class="ok">
                  {$t('engine.meta.verified')}
                </span>
              </div>
              <button
                class="link-button danger"
                type="button"
                disabled={busy || removing || inQueue(model)}
                title={inQueue(model) ? inQueueTitle : undefined}
                aria-label={$t('modelLibrary.action.removeAria', { name: model.name })}
                on:click={(event) => void askRemove(model, event)}
              >
                {$t('settings.general.linuxMenu.remove')}
              </button>
            </div>
          {/each}
          {#each installedEditModels as model (model.model_id)}
            <div
              class="row installed-row"
              class:selected={selectedEdit?.model_id === model.model_id}
            >
              <button class="row-select" type="button" on:click={() => selectRow(model)}>
                <div class="name">
                  {model.kind === 'speed_addon' || model.kind === 'task_addon'
                    ? addonName(model)
                    : model.name}
                </div>
                <div class="role">
                  {model.kind === 'step_model'
                    ? $t('modelLibrary.edit.reflectionRole', {
                        files: $t('modelLibrary.filesCount', {
                          count: model.files.length,
                          formatted: fmtInt(model.files.length),
                        }),
                      })
                    : model.kind
                      ? $t('modelLibrary.edit.addonInstalledRole')
                      : $t('modelLibrary.edit.installedComponentsRole', {
                          components: $t('modelLibrary.edit.componentsCount', {
                            count: model.files.length,
                            formatted: fmtInt(model.files.length),
                          }),
                        })}
                </div>
              </button>
              <div class="right">
                <b>{fmtBytes(model.total_size_bytes)}</b><span class="ok">
                  {$t('engine.meta.verified')}
                </span>
              </div>
              <button
                class="link-button danger"
                type="button"
                disabled={busy || removing || inQueue(model)}
                title={inQueue(model) ? inQueueTitle : undefined}
                aria-label={$t('modelLibrary.action.removeAria', { name: model.name })}
                on:click={(event) => void askRemove(model, event)}
              >
                {$t('settings.general.linuxMenu.remove')}
              </button>
            </div>
          {/each}
        {/if}
        {#if !hasAvailableInGroup && !soonRows.length}
          <EmptyState
            class="library-empty"
            title={$t('modelLibrary.empty.title')}
            line={$t('modelLibrary.empty.line')}
          />
        {/if}
        {@render soonSection(soonRows)}
      {/if}
    </section>

    <aside class="detail" aria-label={$t('modelLibrary.detailsAria')} bind:this={detailEl}>
      {#snippet exampleOf(subject: ExampleSubject)}
        {@const choice = exampleChoice(subject, examplePool)}
        {#if choice}
          <ModelExample
            example={choice.example}
            caption={exampleCaption(choice, models, undefined, $t)}
            modelLabel={choice.maker ?? subject.variant}
            partner={choice.borrowed
              ? undefined
              : examplePartner(subject, examplePool, undefined, $t)}
            openSource={openExampleSource}
          />
        {:else}
          <!-- No own picture and none from a size of the same family: say so, in the picture's
               place (GUI check 18 Dec, item 7d). -->
          <p class="example-honest">{$t('modelExample.none')}</p>
        {/if}
      {/snippet}
      {#snippet estFact(est: BundleEstimate | undefined)}
        <div>
          <dt>{$t('modelLibrary.fact.timeHere')}</dt>
          <dd title={est ? (est.cell.title ?? est.job) : undefined}>
            {#if est}{est.cell.text}<small>{est.job}</small>{:else}{$t(
                'benchmark.speeds.noTimeYet',
              )}{/if}
          </dd>
        </div>
      {/snippet}
      {#snippet sizesOfModel()}
        {#if sizeLines.length}
          <ModelSizes
            lines={sizeLines}
            current={(selectedEdit ?? selectedVideo ?? selectedInterpolation ?? selected)
              ?.model_id ?? ''}
            recommendedId={familyRecommendedId}
            alternative={familyAlternative}
            timeOf={sizeTime}
            select={(modelId) => void selectSize(modelId)}
          />
        {/if}
      {/snippet}
      {#snippet licenseAndSource(
        modelId: string,
        licenseName: string,
        author: string,
        sourceUrl: string,
      )}
        <div>
          <dt>{$t('modelLibrary.kv.license')}</dt>
          <dd>
            <button class="link-button" type="button" on:click={() => void openLicense(modelId)}>
              {licenseName} ↗
            </button>
          </dd>
        </div>
        <div>
          <dt>{$t('modelLibrary.kv.source')}</dt>
          <dd class="source-value">
            {#if author}
              <button
                class="link-button"
                type="button"
                title={sourceUrl}
                aria-label={$t('modelLibrary.kv.sourceAria', { author })}
                on:click={() => void openSource(modelId)}
              >
                {author}<span class="source-link">{$t('modelLibrary.kv.modelSourceSuffix')}</span>
              </button>
            {:else}
              <button
                class="link-button"
                type="button"
                title={sourceUrl}
                on:click={() => void openSource(modelId)}
              >
                {$t('modelLibrary.kv.modelSourceLink')}
              </button>
            {/if}
          </dd>
        </div>
      {/snippet}
      {#snippet integrityAndRights(commercialText: string, commercialTip?: string)}
        <div>
          <dt>{$t('modelLibrary.kv.integrity')}</dt>
          <dd>{$t('modelLibrary.kv.integrityValue')}</dd>
        </div>
        <div style={commercialTip ? 'position: relative' : undefined}>
          <dt class:label-with-tip={Boolean(commercialTip)}>
            {$t('modelLibrary.kv.commercialUse')}{#if commercialTip}<HelpTip
                label={$t('modelLibrary.kv.commercialUse')}
                text={commercialTip}
              />{/if}
          </dt>
          <dd class:rights-value={Boolean(commercialTip)}>{commercialText}</dd>
        </div>
      {/snippet}
      {#snippet removeAction(model: RemovableModel, warning: string, confirmNote = '')}
        {#if confirmingRemoveId === model.model_id}
          <p class="recipe-question">
            <b>{$t('modelLibrary.remove.confirmTitle', { name: removeHeadingName(model) })}</b>
            <span>
              {warning ||
                confirmNote ||
                $t('modelLibrary.remove.confirmNote', {
                  size: fmtBytes(modelSizeBytes(model)),
                })}
            </span>
          </p>
          <div class="pair">
            <button
              class="button danger"
              type="button"
              disabled={busy || removing}
              on:click={() => void confirmRemove(model)}
            >
              {$t('settings.general.linuxMenu.remove')}
            </button>
            <button
              bind:this={cancelRemoveBtn}
              class="button"
              type="button"
              disabled={busy || removing}
              on:click={cancelRemove}
            >
              {$t('statusBar.action.cancel')}
            </button>
          </div>
        {:else}
          <button
            class="button danger"
            type="button"
            disabled={busy || removing || inQueue(model)}
            title={inQueue(model) ? inQueueTitle : undefined}
            on:click={(event) => void askRemove(model, event)}
          >
            {$t('modelLibrary.action.removeFromComputer')}
          </button>
          {#if warning}
            <p class="inline-warning">{warning}</p>
          {/if}
        {/if}
      {/snippet}
      {#if context.slot === 'try'}
        <div class="trial-summary">
          <h3>
            {$t('modelLibrary.trials.picked', {
              count: trialIds.length,
              formatted: fmtInt(trialIds.length),
            })}
          </h3>
          <p>
            {$t('modelLibrary.trials.keptSettings', {
              settings: keptTrialSettings(settings, $t),
            })}
          </p>
          {#if trialIds.length && trialEstimates.length === trialIds.length}
            {#if trialAnswer}
              {@const text = timeText(trialAnswer, { form: 'line' }, $t)}
              {@const visualTime = `${text.text}${text.label ? ` · ${text.label}` : ''}`}
              {#if trialMedia && trialBase && snapshot.engine?.features.includes('speed_probe_v1')}
                {@const trialScope = {
                  kind: 'trials' as const,
                  media_id: trialMedia.id,
                  model_ids: trialIds,
                  base: trialBase,
                }}
                {@const ownsTrial =
                  $measurement?.scope === JSON.stringify(trialScope) &&
                  ($measurement.pending ||
                    (snapshot.runtime.speed_probe?.state === 'running' &&
                      snapshot.runtime.speed_probe.scope_key === $measurement.id))}
                <div class="library-improve">
                  {#if !ownsTrial}<span
                      title={text.title}
                      aria-describedby="trial-estimate-description"
                    >
                      <span aria-hidden="true">
                        {$t('modelLibrary.trials.inTotal', { time: visualTime })}
                      </span><span class="visually-hidden">
                        {$t('modelLibrary.trials.inTotal', { time: text.spoken })}
                      </span>
                    </span><span id="trial-estimate-description" class="visually-hidden">
                      {text.title}
                    </span>{/if}
                  <ImproveEstimate
                    estimate={trialAnswer}
                    scope={trialScope}
                    progress={snapshot.runtime.speed_probe}
                    {busy}
                    modelName={(id) => modelLabel(id)}
                  />
                </div>
              {:else}<p title={text.title} aria-describedby="trial-estimate-description">
                  <span aria-hidden="true">
                    {$t('modelLibrary.trials.inTotal', { time: visualTime })}
                  </span><span class="visually-hidden">
                    {$t('modelLibrary.trials.inTotal', { time: text.spoken })}
                  </span><span id="trial-estimate-description" class="visually-hidden">
                    {text.title}
                  </span>
                </p>{/if}
            {:else}<p>{trialTime(trialEstimates, $t)}</p>{/if}
          {/if}
          <p>
            {trialNewFilesParts.before}<span class="path-text">
              {trialBase?.output_directory || $t('modelLibrary.trials.outputFolderFallback')}
            </span>{trialNewFilesParts.after}
          </p>
          <button
            class="button"
            type="button"
            disabled={trialBusy || runningTrials || trialIds.length < 2 || trialIds.length > 4}
            on:click={() => void startTrials()}
          >
            {runningTrials
              ? $t('modelLibrary.trials.queueing')
              : $t('modelLibrary.trials.runModels', {
                  count: trialIds.length,
                  formatted: fmtInt(trialIds.length),
                })}
          </button>
          <p>{$t('modelLibrary.trials.pick2to4')}</p>
          {#if estimateError}<InlineMessage
              tone="warning"
              message={$t('modelLibrary.trials.estimateUnavailable', { error: estimateError })}
            />{/if}
        </div>
      {/if}
      {#if selectedSoon && group !== 'own'}
        {@const soonTitle = soonName(selectedSoon)}
        {@const soonRoleText = soonRole(selectedSoon)}
        {@const soonDesc = soonDescription(selectedSoon)}
        {@const soonSize = soonExpectedSize(selectedSoon)}
        {@const soonLic = soonLicense(selectedSoon)}
        <div class="title-block">
          <div class="title-line">
            <h3 title={soonTitle}>{soonTitle}</h3>
            <span class="pill soon">{$t('modelLibrary.pill.soon')}</span>
          </div>
          {#if soonRoleText}<div class="role" title={soonRoleText}>{soonRoleText}</div>{/if}
        </div>
        {#if soonDesc}<p class="model-description">{soonDesc}</p>{/if}
        <dl class="kv">
          <div style="position: relative">
            <dt class="label-with-tip">
              {$t('modelLibrary.kv.status')}<HelpTip
                label={$t('modelLibrary.kv.status')}
                text={comingSoonTip($t)}
              />
            </dt>
            <dd>{$t('modelLibrary.comingSoon.heading')}</dd>
          </div>
          {#if soonLic}
            <div>
              <dt>{$t('modelLibrary.kv.plannedLicense')}</dt>
              <dd>{soonLic}</dd>
            </div>
          {/if}
          {#if soonSize}
            <div>
              <dt>{$t('modelLibrary.kv.size')}</dt>
              <dd>{$t('modelLibrary.kv.aboutSize', { size: fmtBytes(soonSize) })}</dd>
            </div>
          {/if}
          <div>
            <dt>{$t('modelLibrary.kv.by')}</dt>
            <dd>{soonAuthor(selectedSoon)}</dd>
          </div>
        </dl>
      {:else if selectedVideo && group !== 'own'}
        {@const videoTitle = sizeLines.length
          ? videoFamilyTitle(selectedVideo)
          : videoModelShortName(selectedVideo)}
        {@const videoRole = `${selectedVideo.author} · ${
          selectedIsBundle
            ? $t('modelLibrary.filesCount', {
                count: selectedVideo.files.length,
                formatted: fmtInt(selectedVideo.files.length),
              })
            : selectedVideo.license_name
        }`}
        <div class="title-block">
          <div class="title-line">
            <h3 title={videoTitle}>{videoTitle}</h3>
            <span class="pill labs">{$t('common.labs')}</span>
          </div>
          <div class="role" title={videoRole}>{videoRole}</div>
        </div>
        {@render sizesOfModel()}
        {@render exampleOf(subjectOfVideo(selectedVideo, $t))}
        <p class="model-description">{modelDescription(selectedVideo, $t)}</p>
        {@const videoEst = bundleOrVideoEstimate(selectedVideo)}
        {#if selectedIsBundle}
          {@const missingPhotoBytes = selectedSizeMissingBytes(
            selectedVideo.model_id,
            selectedVideo.total_size_bytes,
          )}
          <dl class="facts">
            {#if !photoUnavailable[selectedVideo.model_id]}{@render estFact(videoEst)}{/if}
            <div>
              <dt>{$t('common.download')}</dt>
              <dd>
                {selectedVideo.installed
                  ? $t('engine.meta.installed')
                  : fmtBytes(missingPhotoBytes)}
              </dd>
            </div>
            {#if !selectedVideo.installed && missingPhotoBytes > 0 && missingPhotoBytes < selectedVideo.total_size_bytes}
              <div>
                <dt>{$t('modelLibrary.fact.totalSize')}</dt>
                <dd>{fmtBytes(selectedVideo.total_size_bytes)}</dd>
              </div>
            {/if}
            <div>
              <dt>{$t('modelLibrary.fact.needs')}</dt>
              <dd>{photoModelRequirement(selectedVideo, settings.device_id, $t)}</dd>
            </div>
            <div>
              <dt>{$t('modelLibrary.fact.scale')}</dt>
              <dd>
                {(selectedVideo.scales ?? [])
                  .map((scale) => (scale === 1 ? $t('recipes.plan.sameSize') : `${fmtInt(scale)}×`))
                  .join(', ')}
              </dd>
            </div>
            {#if selectedVideo.parameters?.includes('creativity')}
              <div>
                <dt>{$t('modelLibrary.fact.creativity')}</dt>
                <dd>{$t('modelLibrary.creativity.threeStops')}</dd>
              </div>
            {/if}
          </dl>
          {#if photoUnavailable[selectedVideo.model_id]}
            <div class="fit">
              <i aria-hidden="true" class="warn"></i>{photoUnavailable[selectedVideo.model_id]
                ?.reason}
            </div>
          {:else if videoEst}
            <p class="time-basis">{videoEst.basisText}</p>
            {@render improveModel(selectedVideo.model_id)}
          {:else if hostTimes.has(selectedVideo.model_id)}
            <p class="time-basis">
              {timeText(null, { form: 'cell', deviceName: device?.name }, $t).title}
            </p>
            {@render improveModel(selectedVideo.model_id)}
          {/if}
        {:else}
          {@const missingVideoBytes = selectedSizeMissingBytes(
            selectedVideo.model_id,
            selectedVideo.total_size_bytes,
          )}
          <dl class="facts">
            {#if !videoUnavailable[selectedVideo.model_id]}{@render estFact(videoEst)}{/if}
            <div>
              <dt>{$t('common.download')}</dt>
              <dd>
                {selectedVideo.installed
                  ? $t('engine.meta.installed')
                  : fmtBytes(missingVideoBytes)}
              </dd>
            </div>
            {#if !selectedVideo.installed && missingVideoBytes > 0 && missingVideoBytes < selectedVideo.total_size_bytes}
              <div>
                <dt>{$t('modelLibrary.fact.totalSize')}</dt>
                <dd>{fmtBytes(selectedVideo.total_size_bytes)}</dd>
              </div>
            {/if}
            {#if formatFactMemory(selectedVideo, $t)}
              <div>
                <dt>{$t('benchmark.share.field.memory')}</dt>
                <dd>{formatFactMemory(selectedVideo, $t)}</dd>
              </div>
            {/if}
            <div>
              <dt>{$t('settings.performance.engine.label')}</dt>
              <dd>{videoEngineName(selectedVideo.engine_kind)}</dd>
            </div>
            <div>
              <dt>{$t('modelLibrary.fact.worksOn')}</dt>
              <dd>
                {$t('modelLibrary.fact.worksOnFrames', {
                  count: selectedVideo.temporal_window,
                  formatted: fmtInt(selectedVideo.temporal_window),
                })}
              </dd>
            </div>
          </dl>
          {#if videoUnavailable[selectedVideo.model_id]}
            <div class="fit">
              <i aria-hidden="true" class="warn"></i>{videoUnavailable[selectedVideo.model_id]
                ?.reason}
            </div>
            {#if selectedVideo.engine_kind === 'flashvsr' && !selectedVideo.unsupported_backends?.includes('mps') && snapshot.engines?.mlx_component?.available && !snapshot.engines.mlx_component.installed}
              {@const mlx = snapshot.engines.mlx_component}
              {@const mlxBusy = mlx.stage === 'downloading' || mlx.stage === 'installing'}
              <div class="actions">
                <button
                  class="button"
                  type="button"
                  disabled={busy || mlxBusy}
                  on:click={() => void installMlxComponent()}
                >
                  {mlxBusy
                    ? mlx.stage === 'installing'
                      ? $t('modelLibrary.mlx.installing')
                      : $t('modelLibrary.mlx.downloading', {
                          percent: fmtInt(
                            mlx.total > 0 ? Math.round((mlx.downloaded / mlx.total) * 100) : 0,
                          ),
                        })
                    : mlx.size > 0
                      ? $t('modelLibrary.mlx.downloadWithSize', { size: fmtBytes(mlx.size) })
                      : $t('modelLibrary.mlx.download')}
                </button>
              </div>
            {/if}
          {:else if videoEst}
            <p class="time-basis">{videoEst.basisText}</p>
            {@render improveModel(selectedVideo.model_id)}
          {:else if hostTimes.has(selectedVideo.model_id)}
            <p class="time-basis">
              {timeText(null, { form: 'cell', deviceName: device?.name }, $t).title}
            </p>
            {@render improveModel(selectedVideo.model_id)}
          {/if}
        {/if}
        <dl class="kv">
          {#if selectedIsBundle && selectedVideo.licenses?.length}
            {#each selectedVideo.licenses as part (part.part)}
              <div>
                <dt>
                  {part.part === 'vae'
                    ? 'VAE'
                    : part.part.charAt(0).toUpperCase() + part.part.slice(1)}
                </dt>
                <dd class="source-value">
                  <button
                    class="link-button"
                    type="button"
                    title={part.url}
                    on:click={() => void openLicense(selectedVideo.model_id, part.part)}
                  >
                    {part.license_name} · {part.holder} ↗
                  </button>
                </dd>
              </div>
            {/each}
            <div>
              <dt>{$t('modelLibrary.kv.source')}</dt>
              <dd class="source-value">
                <button
                  class="link-button"
                  type="button"
                  title={selectedVideo.source_url}
                  aria-label={$t('modelLibrary.kv.sourceAria', { author: selectedVideo.author })}
                  on:click={() => void openSource(selectedVideo.model_id)}
                >
                  {selectedVideo.author}<span class="source-link">
                    {$t('modelLibrary.kv.modelSourceSuffix')}
                  </span>
                </button>
              </dd>
            </div>
          {:else}
            {@render licenseAndSource(
              selectedVideo.model_id,
              selectedVideo.license_name,
              selectedVideo.author,
              selectedVideo.source_url,
            )}
          {/if}
          {#if selectedVideo.files.length === 1}
            <div>
              <dt>{$t('modelLibrary.kv.file')}</dt>
              <dd><FileName name={selectedVideo.files[0].filename} /></dd>
            </div>
          {:else if selectedVideo.files.length > 1}
            <div>
              <dt>{$t('modelLibrary.kv.files')}</dt>
              <dd>
                {$t('modelLibrary.filesCount', {
                  count: selectedVideo.files.length,
                  formatted: fmtInt(selectedVideo.files.length),
                })}
              </dd>
            </div>
          {/if}
          {@render integrityAndRights(
            commercialUseLabel(selectedVideo),
            commercialUseTip(selectedVideo),
          )}
        </dl>
        {@const videoUnavail = selectedIsBundle
          ? photoUnavailable[selectedVideo.model_id]
          : videoUnavailable[selectedVideo.model_id]}
        {@const videoTooHeavy = selectedIsBundle
          ? isPhotoBundleTooHeavy(videoUnavail)
          : isVideoTooHeavy(videoUnavail)}
        <div class="actions pin-main">
          {#if selectedVideo.installed}
            <div class="installed-badge">{$t('modelLibrary.installedBadge')}</div>
          {/if}
          <div class="pinned">
            {#if !selectedVideo.installed && !isComingSoon(selectedVideo)}
              {@const dl = downloadMap.get(selectedVideo.model_id)}
              {@const dlError = downloadErrors[selectedVideo.model_id]}
              {@const missingBytes = selectedSizeMissingBytes(
                selectedVideo.model_id,
                selectedVideo.total_size_bytes,
              )}
              {#if dlError}<InlineMessage raw={dlError} context={modelLine(selectedVideo)} />{/if}
              <button
                class="button"
                class:primary={!noSizeFits(videoTooHeavy)}
                type="button"
                disabled={busy || Boolean(dl) || (Boolean(videoUnavail) && !videoTooHeavy)}
                title={videoTooHeavy ? tooHeavyDownloadTitle : undefined}
                on:click={() => void download(selectedVideo)}
              >
                {downloadButtonLabel(dl, missingBytes)}
              </button>
            {/if}
            {#if selectedIsBundle && !isComingSoon(selectedVideo)}
              {#if context.slot === 'primary' && (context.task === 'upscale' || context.task === 'denoise') && jobBundles.some((item) => item.model_id === selectedVideo?.model_id)}
                <button
                  class="button"
                  class:primary={selectedVideo.installed}
                  type="button"
                  disabled={busy || Boolean(photoUnavailable[selectedVideo.model_id])}
                  title={photoUnavailable[selectedVideo.model_id]?.reason}
                  on:click={() => usePhotoForJob(selectedVideo)}
                >
                  {$t('modelLibrary.action.useForJob')}
                </button>
                {#if tryOnPhoto && tryOnFix === 'upscale'}
                  {@const bundleTry = tryOnButtonState(
                    selectedVideo,
                    photoUnavailable[selectedVideo.model_id]?.reason,
                    {
                      missingBytes: selectedSizeMissingBytes(
                        selectedVideo.model_id,
                        selectedVideo.total_size_bytes,
                      ),
                      termsAccepted,
                      offline,
                      kept: keptDownloadBytes,
                      photoOpen: tryOnPhotoOpen,
                      busy,
                      label: resolvedTryOnLabel,
                      tr: $t,
                    },
                  )}
                  <button
                    class="button"
                    type="button"
                    disabled={bundleTry.disabled}
                    title={bundleTry.title}
                    on:click={() => tryOnPhoto?.(selectedVideo, tryOnFix, termsAccepted)}
                  >
                    {bundleTry.label}
                  </button>
                {/if}
              {/if}
            {:else if context.slot === 'primary' && context.task === 'video' && !restoring && !isComingSoon(selectedVideo)}
              <button
                class="button"
                class:primary={selectedVideo.installed}
                type="button"
                disabled={busy || Boolean(videoUnavailable[selectedVideo.model_id])}
                title={videoUnavailable[selectedVideo.model_id]?.reason}
                on:click={() => useVideoForJob(selectedVideo)}
              >
                {$t('modelLibrary.action.useForJob')}
              </button>
            {/if}
          </div>
          {#if selectedVideo.installed}
            {@render removeAction(
              selectedVideo,
              '',
              selectedVideo.model_id === chosenPhotoId ||
                (settings.task === 'video' &&
                  selectedVideo.model_id === settings.selected_video_model_id)
                ? $t('modelLibrary.remove.warnCurrentSetup', {
                    size: fmtBytes(selectedVideo.total_size_bytes),
                  })
                : '',
            )}
          {/if}
        </div>
      {:else if selectedInterpolation && group !== 'own'}
        {@const interpTitle = videoModelShortName(selectedInterpolation)}
        {@const interpRole = `${selectedInterpolation.author} · ${selectedInterpolation.license_name}`}
        <div class="title-block">
          <div class="title-line">
            <h3 title={interpTitle}>{interpTitle}</h3>
            <span class="pill labs">{$t('common.labs')}</span>
          </div>
          <div class="role" title={interpRole}>{interpRole}</div>
        </div>
        {@render exampleOf(subjectOfVideo(selectedInterpolation, $t))}
        <p class="model-description">{modelDescription(selectedInterpolation, $t)}</p>
        {@const interpolationEst = interpolationEstimate(selectedInterpolation)}
        <dl class="facts">
          {@render estFact(interpolationEst)}
          <div>
            <dt>{$t('common.download')}</dt>
            <dd>{fmtBytes(selectedInterpolation.total_size_bytes)}</dd>
          </div>
          {#if formatFactMemory(selectedInterpolation, $t)}
            <div>
              <dt>{$t('benchmark.share.field.memory')}</dt>
              <dd>{formatFactMemory(selectedInterpolation, $t)}</dd>
            </div>
          {/if}
          <div>
            <dt>{$t('modelLibrary.fact.worksOn')}</dt>
            <dd>
              {$t('modelLibrary.fact.worksOnFrames', {
                count: selectedInterpolation.temporal_window,
                formatted: fmtInt(selectedInterpolation.temporal_window),
              })}
            </dd>
          </div>
        </dl>
        {#if interpolationEst}
          <p class="time-basis">{interpolationEst.basisText}</p>
          {@render improveModel(selectedInterpolation.model_id)}
        {:else if hostTimes.has(selectedInterpolation.model_id)}
          <p class="time-basis">
            {timeText(null, { form: 'cell', deviceName: device?.name }).title}
          </p>
          {@render improveModel(selectedInterpolation.model_id)}
        {/if}
        {@render sizesOfModel()}
        <dl class="kv">
          {@render licenseAndSource(
            selectedInterpolation.model_id,
            selectedInterpolation.license_name,
            selectedInterpolation.author,
            selectedInterpolation.source_url,
          )}
          {#if selectedInterpolation.files.length === 1}
            <div>
              <dt>{$t('modelLibrary.kv.file')}</dt>
              <dd><FileName name={selectedInterpolation.files[0].filename} /></dd>
            </div>
          {:else if selectedInterpolation.files.length > 1}
            <div>
              <dt>{$t('modelLibrary.kv.files')}</dt>
              <dd>
                {$t('modelLibrary.filesCount', {
                  count: selectedInterpolation.files.length,
                  formatted: fmtInt(selectedInterpolation.files.length),
                })}
              </dd>
            </div>
          {/if}
          {@render integrityAndRights(
            commercialUseLabel(selectedInterpolation),
            commercialUseTip(selectedInterpolation),
          )}
        </dl>
        <div class="actions pin-main">
          {#if !selectedInterpolation.installed}
            {@const dl = downloadMap.get(selectedInterpolation.model_id)}
            {@const dlError = downloadErrors[selectedInterpolation.model_id]}
            <div class="pinned">
              {#if dlError}<InlineMessage
                  raw={dlError}
                  context={modelLine(selectedInterpolation)}
                />{/if}
              <button
                class="button primary"
                type="button"
                disabled={busy || Boolean(dl)}
                on:click={() => void download(selectedInterpolation)}
              >
                {downloadButtonLabel(dl, selectedInterpolation.total_size_bytes)}
              </button>
            </div>
          {:else}
            <div class="installed-badge">{$t('modelLibrary.installedBadge')}</div>
            {@render removeAction(selectedInterpolation, '')}
          {/if}
        </div>
      {:else if selectedAudio && group !== 'own'}
        {@const audioRole = [selectedAudio.author, modelSummary(selectedAudio, $t)]
          .filter(Boolean)
          .join(' · ')}
        <div class="title-block">
          <div class="title-line">
            <h3 title={selectedAudio.name}>{selectedAudio.name}</h3>
          </div>
          <div class="role" title={audioRole}>{audioRole}</div>
        </div>
        <p class="model-description">{modelDescription(selectedAudio, $t)}</p>
        <dl class="facts">
          <div>
            <dt>{$t('common.download')}</dt>
            <dd>{fmtBytes(selectedAudio.total_size_bytes)}</dd>
          </div>
          <div>
            <dt>{$t('modelLibrary.fact.memoryWhileRunning')}</dt>
            <dd>{$t('modelLibrary.audio.memoryValue')}</dd>
          </div>
          <div>
            <dt>{$t('modelLibrary.fact.runsOn')}</dt>
            <dd>CPU · ONNX Runtime</dd>
          </div>
        </dl>
        <dl class="kv">
          {@render licenseAndSource(
            selectedAudio.model_id,
            selectedAudio.license_name,
            selectedAudio.author,
            selectedAudio.source_url,
          )}
          {#if selectedAudio.files.length === 1}
            <div>
              <dt>{$t('modelLibrary.kv.file')}</dt>
              <dd><FileName name={selectedAudio.files[0].filename} /></dd>
            </div>
          {:else if selectedAudio.files.length > 1}
            <div>
              <dt>{$t('modelLibrary.kv.files')}</dt>
              <dd>
                {$t('modelLibrary.filesCount', {
                  count: selectedAudio.files.length,
                  formatted: fmtInt(selectedAudio.files.length),
                })}
              </dd>
            </div>
          {/if}
          {@render integrityAndRights(
            commercialUseLabel(selectedAudio),
            commercialUseTip(selectedAudio),
          )}
        </dl>
        <div class="actions pin-main">
          {#if !selectedAudio.installed}
            {@const dl = downloadMap.get(selectedAudio.model_id)}
            {@const dlError = downloadErrors[selectedAudio.model_id]}
            <div class="pinned">
              {#if dlError}<InlineMessage raw={dlError} context={modelLine(selectedAudio)} />{/if}
              <button
                class="button primary"
                type="button"
                disabled={busy || Boolean(dl)}
                on:click={() => void download(selectedAudio)}
              >
                {downloadButtonLabel(dl, selectedAudio.total_size_bytes)}
              </button>
            </div>
          {:else}
            <div class="installed-badge">{$t('modelLibrary.installedBadge')}</div>
            {@render removeAction(selectedAudio, '')}
          {/if}
        </div>
      {:else if selectedEdit && group !== 'own'}
        {@const isReflection = selectedEdit.kind === 'step_model'}
        {@const fit = isReflection
          ? dereflectSizeFit(selectedEdit, snapshot.capabilities, reflectionDevice)
          : editFit(selectedEdit)}
        {@const isCustomEdit = selectedEdit.model_id === '__custom__'}
        {@const isExpandAddon = selectedEdit.kind === 'task_addon'}
        {@const isAddon = selectedEdit.kind === 'speed_addon' || isExpandAddon}
        {@const memory = editPreviews?.find((entry) => entry.model_id === selectedEdit.model_id)}
        {@const timed = !isCustomEdit && !isExpandAddon && fit !== 'too_heavy'}
        {@const editEst = !timed
          ? undefined
          : isReflection
            ? reflectionEstimate(selectedEdit)
            : editEstimate(selectedEdit, isAddon ? 'lightning' : 'full')}
        {@const editTitle = isCustomEdit
          ? editFamilyLabel(selectedEdit.family)
          : isAddon
            ? addonName(selectedEdit)
            : sizeLines.length
              ? isReflection
                ? DEREFLECT_FAMILY.label
                : editFamilyLabel(selectedEdit.family)
              : selectedEdit.name}
        {@const editRole = isReflection
          ? $t('modelLibrary.edit.reflectionRole', {
              files: $t('modelLibrary.filesCount', {
                count: selectedEdit.files.length,
                formatted: fmtInt(selectedEdit.files.length),
              }),
            })
          : isAddon
            ? $t('modelLibrary.edit.addonRole', {
                family: editFamilyLabel(selectedEdit.family),
              })
            : $t('modelLibrary.edit.familyComponentsRole', {
                family: editFamilyLabel(selectedEdit.family),
                components: $t('modelLibrary.edit.componentsCount', {
                  count: selectedEdit.files.length,
                  formatted: fmtInt(selectedEdit.files.length),
                }),
              })}
        <div class="title-block">
          <div class="title-line">
            <h3 title={editTitle}>{editTitle}</h3>
            {#if isReflection || isExpandAddon || selectedEdit.support_tier === 'labs'}
              <span class="pill labs">{$t('common.labs')}</span>
            {/if}
          </div>
          <div class="role" title={editRole}>{editRole}</div>
        </div>
        {@render sizesOfModel()}
        {#if !isCustomEdit}{@render exampleOf(
            subjectOfEdit(selectedEdit, reflectionSizes, $t),
          )}{/if}
        {@const editLocalNote =
          sizeLines.length === 0 && !isReflection && !isAddon && !isCustomEdit
            ? localQuantNote(
                selectedEdit.model_id,
                editCannotUse(selectedEdit) ? 'too_heavy' : fit,
                localQuantContext,
                $t,
              )
            : ''}
        <p class="model-description">
          {#if isReflection}
            {$t('modelLibrary.edit.reflectionDescription')}
          {:else if isExpandAddon}
            {modelDescription(selectedEdit, $t)}
            {$t('expand.addon.note')}
          {:else if isAddon}
            {$t('modelLibrary.edit.addonDescription', {
              family: editFamilyLabel(selectedEdit.family),
              steps: fmtInt(selectedEdit.default_steps),
            })}
          {:else if isCustomEdit}
            {$t('modelLibrary.edit.customDescription', {
              summary: editFamilySummary(selectedEdit.family, $t),
            })}
          {:else if sizeLines.length < 2}
            {$t('modelLibrary.edit.singleSizeDescription', {
              summary: editFamilySummary(selectedEdit.family, $t),
            })}{#if selectedEdit.description}{' '}{modelDescription(selectedEdit, $t)}{/if}
          {:else}
            {$t('modelLibrary.edit.sizeDescription', {
              summary: editFamilySummary(selectedEdit.family, $t),
              variant: editVariantName(selectedEdit, $t),
            })}{#if selectedEdit.description}{' '}{modelDescription(selectedEdit, $t)}{/if}
          {/if}
        </p>
        {#if editLocalNote}
          <p class="model-local-note">{editLocalNote}</p>
        {/if}
        <dl class="facts">
          {#if timed}{@render estFact(editEst)}{/if}
          <div>
            <dt>{isCustomEdit ? $t('modelLibrary.kv.size') : $t('common.download')}</dt>
            <dd>{fmtBytes(selectedEdit.total_size_bytes)}</dd>
          </div>
          {#if isAddon}
            <div>
              <dt>{$t('recipes.stepsAria')}</dt>
              <dd>{fmtInt(selectedEdit.default_steps)}</dd>
            </div>
          {:else}
            <div>
              <dt>{$t('modelLibrary.fact.needs')}</dt>
              <dd>
                {editNeedsFact(selectedEdit)}
              </dd>
            </div>
            {#if !isReflection}<div>
                <dt>
                  {editPreviews
                    ? $t('modelLibrary.fact.editSize')
                    : $t('modelLibrary.fact.largestEdit')}
                </dt>
                <dd>{editLimit ? `${fmtInt(editLimit)} px` : '—'}</dd>
              </div>{/if}
          {/if}
        </dl>
        {#if editPreviews && !isReflection && !isAddon}
          <div class="fit">
            <i class:warn={!memory?.plan}></i>
            {#if memory?.plan}
              {editFitLabel('runs', $t)} · {memory.device === 'cpu'
                ? $t('modelLibrary.edit.cpuSlower')
                : (snapshot.capabilities.devices.find((device) => device.id === memory.device)
                    ?.name ?? editRuntimeLabel(editGpu, selectedEdit, $t))}
            {:else}
              {backendDetail(memory?.message ?? '', $t) || $t('modelLibrary.edit.cantCheckMemory')}
            {/if}
          </div>
        {:else if fit !== 'unknown' && !isAddon}
          {@const overMinimum = !isReflection && editOverMinimum(selectedEdit)}
          {@const sysState = !isReflection ? editSysStateFor(selectedEdit) : undefined}
          {@const systemTooHeavy = Boolean(sysState?.minimumExceedsTotal)}
          {@const need = editNeededMemory(
            selectedEdit,
            editGpu,
            snapshot.capabilities,
            editExpertFor(selectedEdit),
          )}
          {@const cardGb = Math.round(
            editCapacity(snapshot.capabilities, editGpu, selectedEdit) / EDIT_GIB,
          )}
          {@const needWhere = systemTooHeavy ? 'system' : need.where}
          <div class="fit">
            <i class:warn={fit !== 'runs' || Boolean(sysState?.exceedsAvailable) || systemTooHeavy}
            ></i>{#if systemTooHeavy}
              {$t('modelLibrary.edit.fit.systemTooHeavy', {
                hardware: editHardwareLabel(
                  snapshot.capabilities,
                  editGpu,
                  selectedEdit,
                  'system',
                  $t,
                ),
                needGb: fmtInt(sysState?.neededGb ?? 0),
              })}
            {:else if overMinimum && sysState?.exceedsAvailable}
              {$t('modelLibrary.edit.fit.overMinAvailable', {
                availGb: sysState.availableGbText,
              })}
            {:else if overMinimum}
              {$t('modelLibrary.edit.fit.overMinGpu', {
                needGb: fmtInt(need.gb),
                cardGb: fmtInt(cardGb),
              })}
            {:else if (fit === 'runs' || fit === 'heavy') && sysState?.exceedsAvailable}
              {$t('modelLibrary.edit.fit.exceedsAvailable', {
                fit: editFitLabel(fit, $t),
                needGb: fmtInt(sysState.neededGb),
                availGb: sysState.availableGbText,
              })}
            {:else}
              {editFitLabel(fit, $t)} · {editHardwareLabel(
                snapshot.capabilities,
                editGpu,
                selectedEdit,
                needWhere,
                $t,
              )}
            {/if}
          </div>
        {/if}
        {#if timed && editEst}
          <p class="time-basis">{editEst.basisText}</p>
          {@render improveModel(selectedEdit.model_id)}
        {:else if timed && hostTimes.has(selectedEdit.model_id)}
          <p class="time-basis">
            {timeText(null, { form: 'cell', deviceName: device?.name }).title}
          </p>
          {@render improveModel(selectedEdit.model_id)}
        {/if}
        {#if !isReflection && !isAddon && !isCustomEdit}
          {@const familyAddon = editAddons.find((addon) => addon.family === selectedEdit.family)}
          {#if familyAddon}
            {@const addonDl = downloadMap.get(familyAddon.model_id)}
            {@const addonErr = downloadErrors[familyAddon.model_id]}
            {@const lightningOn = (settings.edit_speed ?? 'lightning') === 'lightning'}
            <div class="addon-toggle-card">
              <label class="addon-toggle-row">
                <input
                  type="checkbox"
                  checked={lightningOn}
                  disabled={busy}
                  on:change={(event) => {
                    const next = event.currentTarget.checked ? 'lightning' : 'full';
                    setEditSpeed?.(next);
                  }}
                />
                <span class="addon-toggle-copy">
                  <span class="addon-toggle-head">
                    <b>{$t('modelLibrary.edit.addonToggleHead')}</b>
                    <small class="tech">Lightning LoRA</small>
                    <span class="addon-toggle-size">{fmtBytes(familyAddon.total_size_bytes)}</span>
                  </span>
                  <span class="addon-toggle-desc">
                    {$t('modelLibrary.edit.addonToggleDesc', {
                      fastSteps: fmtInt(familyAddon.default_steps),
                      defaultSteps: fmtInt(selectedEdit.default_steps),
                      family: editFamilyLabel(selectedEdit.family),
                    })}
                  </span>
                </span>
              </label>
              {#if addonErr}<InlineMessage raw={addonErr} context={modelLine(familyAddon)} />{/if}
              <div class="addon-toggle-actions">
                {#if familyAddon.installed}
                  <span class="ok">{$t('modelLibrary.installedBadgeShort')}</span>
                  <button
                    type="button"
                    class="link-button"
                    disabled={busy || removing || inQueue(familyAddon)}
                    title={inQueue(familyAddon) ? inQueueTitle : undefined}
                    on:click={(event) => void askRemove(familyAddon, event)}
                  >
                    {$t('modelLibrary.action.removeAddon')}
                  </button>
                {:else if addonDl}
                  <span class="downloading">
                    {addonDl.phase === 'preparing'
                      ? downloadRowStatus(addonDl)
                      : addonDl.status === 'queued'
                        ? $t('modelLibrary.download.waitingEllipsis')
                        : $t('modelLibrary.download.downloadingPercent', {
                            percent: fmtInt(Math.round(addonDl.progress)),
                          })}
                  </span>
                  {#if addonDl.phase !== 'preparing'}
                    <button
                      type="button"
                      class="link-button"
                      on:click={() => void cancelDownload(familyAddon.model_id)}
                    >
                      {$t('statusBar.action.cancel')}
                    </button>
                  {/if}
                {:else}
                  <span class="addon-toggle-note">{$t('modelLibrary.edit.addonToggleNote')}</span>
                  <button
                    type="button"
                    class="button compact"
                    disabled={busy}
                    on:click={() => void download(familyAddon)}
                  >
                    {$t('modelLibrary.action.downloadSize', {
                      size: fmtBytes(familyAddon.total_size_bytes),
                    })}
                  </button>
                {/if}
              </div>
            </div>
          {/if}
        {/if}

        {#if !isReflection && !isAddon && !isCustomEdit && expandAddonShown && expandAddonShown.family === selectedEdit.family}
          {@const expandDl = downloadMap.get(expandAddonShown.model_id)}
          {@const expandErr = downloadErrors[expandAddonShown.model_id]}
          <div class="addon-toggle-card expand-addon-card">
            <div class="addon-toggle-copy">
              <span class="addon-toggle-head">
                <b>{$t('expand.addon.name')}</b>
                <span class="pill labs">{$t('common.labs')}</span>
                <span class="addon-toggle-size">{fmtBytes(expandAddonShown.total_size_bytes)}</span>
              </span>
              <span class="addon-toggle-desc">{modelDescription(expandAddonShown, $t)}</span>
            </div>
            {#if expandErr}<InlineMessage
                raw={expandErr}
                context={modelLine(expandAddonShown)}
              />{/if}
            <div class="addon-toggle-actions">
              {#if expandAddonShown.installed}
                <span class="ok">{$t('modelLibrary.installedBadgeShort')}</span>
                <button
                  type="button"
                  class="link-button"
                  disabled={busy || removing || inQueue(expandAddonShown)}
                  title={inQueue(expandAddonShown) ? inQueueTitle : undefined}
                  on:click={(event) => void askRemove(expandAddonShown, event)}
                >
                  {$t('modelLibrary.action.removeAddon')}
                </button>
              {:else if expandDl}
                <span class="downloading">
                  {expandDl.phase === 'preparing'
                    ? downloadRowStatus(expandDl)
                    : expandDl.status === 'queued'
                      ? $t('modelLibrary.download.waitingEllipsis')
                      : $t('modelLibrary.download.downloadingPercent', {
                          percent: fmtInt(Math.round(expandDl.progress)),
                        })}
                </span>
                {#if expandDl.phase !== 'preparing'}
                  <button
                    type="button"
                    class="link-button"
                    on:click={() => void cancelDownload(expandAddonShown.model_id)}
                  >
                    {$t('statusBar.action.cancel')}
                  </button>
                {/if}
              {:else}
                <button
                  type="button"
                  class="button compact"
                  disabled={busy}
                  on:click={() => void download(expandAddonShown)}
                >
                  {$t('modelLibrary.action.downloadSize', {
                    size: fmtBytes(expandAddonShown.total_size_bytes),
                  })}
                </button>
              {/if}
            </div>
          </div>
        {/if}

        <dl class="kv">
          {#if isCustomEdit}
            <div>
              <dt>{$t('modelLibrary.kv.license')}</dt>
              <dd>{$t('modelLibrary.own.label')}</dd>
            </div>
            <div>
              <dt>{$t('modelLibrary.kv.source')}</dt>
              <dd>{$t('modelLibrary.own.label')}</dd>
            </div>
            <div>
              <dt>{$t('modelLibrary.kv.format')}</dt>
              <dd>
                {$t('modelLibrary.format.custom', {
                  files: $t('modelLibrary.filesCount', {
                    count: selectedEdit.files.length,
                    formatted: fmtInt(selectedEdit.files.length),
                  }),
                })}
              </dd>
            </div>
            <div>
              <dt>{$t('modelLibrary.kv.runtime')}</dt>
              <dd>stable-diffusion.cpp · {editRuntimeLabel(editGpu, selectedEdit, $t)}</dd>
            </div>
            <div>
              <dt>{$t('settings.section.storage')}</dt>
              <dd>{$t('modelLibrary.kv.keptInPlace')}</dd>
            </div>
          {:else}
            {@render licenseAndSource(
              selectedEdit.model_id,
              selectedEdit.license_name,
              selectedEdit.author ?? '',
              selectedEdit.source_url,
            )}
            <div>
              <dt>{$t('modelLibrary.kv.format')}</dt>
              <dd>
                {#if isAddon}{$t('modelLibrary.format.lora', {
                    files: $t('modelLibrary.filesCount', {
                      count: selectedEdit.files.length,
                      formatted: fmtInt(selectedEdit.files.length),
                    }),
                  })}{:else if isReflection}{$t('modelLibrary.format.gguf', {
                    quant: dereflectTech(selectedEdit),
                    files: $t('modelLibrary.filesCount', {
                      count: selectedEdit.files.length,
                      formatted: fmtInt(selectedEdit.files.length),
                    }),
                  })}{:else}{$t('modelLibrary.format.gguf', {
                    quant: selectedEdit.quantization,
                    files: $t('modelLibrary.filesCount', {
                      count: selectedEdit.files.length,
                      formatted: fmtInt(selectedEdit.files.length),
                    }),
                  })}{/if}
              </dd>
            </div>
            {#if !isAddon && !isReflection}<div>
                <dt>{$t('modelLibrary.kv.runtime')}</dt>
                <dd>stable-diffusion.cpp · {editRuntimeLabel(editGpu, selectedEdit, $t)}</dd>
              </div>{/if}
            {@render integrityAndRights(
              selectedEdit.terms_acceptance_required
                ? selectedEdit.family === 'flux-3-image-klein'
                  ? $t('modelLibrary.edit.fluxKommunityRights')
                  : $t('modelLibrary.edit.reviewTermsRights', {
                      license: selectedEdit.license_name,
                    })
                : commercialUseLabel({
                    ...selectedEdit,
                    commercial_use_allowed: selectedEdit.commercial_use_allowed ?? true,
                  }),
              selectedEdit.terms_acceptance_required ? undefined : commercialUseTip(selectedEdit),
            )}
          {/if}
        </dl>
        {#if selectedEdit.family === 'flux-3-image-klein'}
          <p class="license-notice">
            This FLUX Model is licensed by Black Forest Labs Inc. under the FLUX Kommunity License.
            Copyright Black Forest Labs Inc. IN NO EVENT SHALL BLACK FOREST LABS INC. BE LIABLE FOR
            ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR
            OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH USE OF THIS MODEL. Unsloth AI
            modified this FLUX Model: the transformer weights were quantized to GGUF.
          </p>
        {/if}
        <div class="actions pin-main">
          {#if isCustomEdit}
            {#if selectedEdit.installed}
              <div class="installed-badge">{$t('modelLibrary.edit.customReadyBadge')}</div>
            {:else}
              <InlineMessage
                message={$t('modelLibrary.edit.customMissingFiles')}
                context={modelLine(selectedEdit)}
              />
            {/if}
            <div class="pinned">
              {#if context.slot === 'edit' || context.task === 'edit'}
                <button
                  class="button primary"
                  type="button"
                  disabled={busy || !selectedEdit.installed || editCannotUse(selectedEdit)}
                  on:click={() => useEditModel(selectedEdit)}
                >
                  {$t('modelLibrary.action.useForJob')}
                </button>
              {/if}
              <button class="button" type="button" disabled={busy} on:click={openCustomEdit}>
                {$t('modelLibrary.action.chooseFiles')}
              </button>
            </div>
          {:else}
            {#if selectedEdit.installed}
              <div class="installed-badge">{$t('modelLibrary.installedBadge')}</div>
            {/if}
            <div class="pinned">
              {#if !selectedEdit.installed && !isComingSoon(selectedEdit)}
                {@const dl = downloadMap.get(selectedEdit.model_id)}
                {@const dlError = downloadErrors[selectedEdit.model_id]}
                {#if selectedEdit.terms_acceptance_required}
                  <label class="terms">
                    <input type="checkbox" bind:checked={termsAccepted} />
                    {selectedEdit.family === 'flux-3-image-klein'
                      ? $t('modelLibrary.terms.acceptEditAup', {
                          license: selectedEdit.license_name,
                        })
                      : $t('modelLibrary.terms.acceptEditGeneric', {
                          license: selectedEdit.license_name,
                        })}
                  </label>
                {/if}
                {#if dlError}<InlineMessage raw={dlError} context={modelLine(selectedEdit)} />{/if}
                {@const editTooHeavy = isReflection
                  ? fit === 'too_heavy'
                  : editCannotUse(selectedEdit)}
                <button
                  class="button"
                  class:primary={!noSizeFits(editTooHeavy)}
                  type="button"
                  disabled={busy ||
                    Boolean(dl) ||
                    (selectedEdit.terms_acceptance_required && !termsAccepted)}
                  title={editTooHeavy ? tooHeavyDownloadTitle : undefined}
                  on:click={() => void download(selectedEdit, termsAccepted)}
                >
                  {downloadButtonLabel(
                    dl,
                    selectedSizeMissingBytes(selectedEdit.model_id, selectedEdit.total_size_bytes),
                  )}
                </button>
              {/if}
              {#if !isAddon && !isReflection && (context.slot === 'edit' || context.task === 'edit') && !isComingSoon(selectedEdit)}
                <button
                  class="button"
                  class:primary={selectedEdit.installed}
                  type="button"
                  disabled={busy || editCannotUse(selectedEdit)}
                  title={editCannotUse(selectedEdit)
                    ? $t('modelLibrary.tooHeavySentence')
                    : undefined}
                  on:click={() => useEditModel(selectedEdit)}
                >
                  {$t('modelLibrary.action.useForJob')}
                </button>
              {/if}
            </div>
            {#if selectedEdit.installed}
              {@const editWarning =
                isAddon && quickApplies && chosenAddon?.model_id === selectedEdit.model_id
                  ? $t('modelLibrary.remove.warnLightning', {
                      size: fmtBytes(selectedEdit.total_size_bytes),
                    })
                  : isReflection && reflectionChosen?.model_id === selectedEdit.model_id
                    ? $t('modelLibrary.remove.warnReflections', {
                        size: dereflectDownload(selectedEdit),
                      })
                    : ''}
              {@render removeAction(
                selectedEdit,
                editWarning,
                !isAddon && !isReflection && settings.edit_model_id === selectedEdit.model_id
                  ? $t('modelLibrary.remove.warnEdit', {
                      size: fmtBytes(selectedEdit.total_size_bytes),
                    })
                  : '',
              )}
            {/if}
          {/if}
        </div>
      {:else if group !== 'own' && selected}
        {@const rating = timeOf(selected)}
        {@const roleText = modelRole(selected, $t) || selected.name}
        {@const line = fitLines.get(selected.model_id)}
        {@const leg = legacyInfo(selected.model_id, $t)}
        {@const strict = strictFaithfulInfo(selected.model_id, $t)}
        {@const total = line?.total_memory ? Math.round(line.total_memory / 1024 ** 3) : 0}
        <div class="title-block">
          <div class="title-line">
            <h3 title={displayName(selected)}>{displayName(selected)}</h3>
            {#if strict}<span class="pill">{$t('modelLibrary.pill.strictFaithful')}</span>{/if}
            {#if leg}<span class="pill legacy">{$t('modelLibrary.pill.legacy')}</span>{/if}
            {#if selected.support_tier === 'labs'}<span class="pill labs">
                {$t('common.labs')}
              </span>{/if}
          </div>
          <div class="role" title={roleText}>{roleText}</div>
        </div>
        {@render exampleOf(subjectOfCatalog(selected, $t))}
        <div class="detail-copy">
          <p class="model-description">{modelDescription(selected, $t)}</p>
          {#if strict}
            <p class="legacy-note">{strict.summary}</p>
          {:else if leg}
            <p class="legacy-note">
              {$t('modelLibrary.legacy.note', { replacedBy: leg.replacedBy, reason: leg.reason })}
            </p>
          {/if}
        </div>
        {@const finderText = stepFinderText(selectedStep)}
        <dl class="facts">
          {#if !selectedStep && fitOf(selected) !== 'too_heavy'}
            <div>
              <dt>{$t('modelLibrary.fact.timeHere')}</dt>
              <dd title={rating.cell ? (rating.cell.title ?? rating.reference.job) : undefined}>
                {#if rating.cell}{rating.cell.text}<small>
                    {rating.time?.perRun ? $t('modelLibrary.fact.perPhoto') : rating.reference.job}
                  </small>{:else}{$t('benchmark.speeds.noTimeYet')}{/if}
              </dd>
            </div>
          {/if}
          {#if !selectedStep}
            {@const memoryText =
              selected.vram_estimate_mb && total
                ? $t('modelLibrary.fact.memoryOfTotal', {
                    estimate: memoryLabel(selected),
                    total: fmtInt(total),
                  })
                : memoryLabel(selected)}
            <div>
              <dt>{$t('benchmark.share.field.memory')}</dt>
              <dd title={memoryText}>{memoryText}</dd>
            </div>
            <div>
              <dt>{$t('modelLibrary.fact.scale')}</dt>
              <dd>×{fmtInt(selected.native_scale)}</dd>
            </div>
          {/if}
          <div>
            <dt>{$t('common.download')}</dt>
            <dd>{fmtBytes(selected.size_bytes)}{finderText ? ` + ${finderText}` : ''}</dd>
          </div>
          {#if !selectedStep && accelerator(selected)}
            <div>
              <dt>{$t('modelLibrary.fact.runsOn')}</dt>
              <dd>{accelerator(selected)}</dd>
            </div>
          {/if}
          {#if selectedStep && rating.cell}
            <div>
              <dt>{$t('modelLibrary.fact.timeHere')}</dt>
              <dd title={rating.cell.title ?? rating.reference.job}>
                {rating.cell.text}<small>{rating.reference.job}</small>
              </dd>
            </div>
          {/if}
        </dl>
        {#if line}
          <div class="fit">
            <i aria-hidden="true" class:warn={line.fit !== 'runs'}></i>{line.text}
          </div>
        {/if}
        {#if (!selectedStep || rating.cell || hostTimes.has(selected.model_id)) && fitOf(selected) !== 'too_heavy'}
          <p class="time-basis">
            {hostTimesSupported
              ? timeText(
                  hostTimes.get(selected.model_id),
                  {
                    form: 'cell',
                    modelName: modelLabel,
                    deviceName: device?.name,
                  },
                  $t,
                ).title
              : timeBasisText(
                  rating.time,
                  line?.unit ?? device?.name ?? $t('modelLibrary.device.thisDevice'),
                  modelLabel(rating.time?.anchor ?? ''),
                  $t,
                )}{hostTimesSupported && ['DDColor', 'BiRefNet'].includes(selected.architecture)
              ? $t('modelLibrary.time.basis.sizeIndependentSuffix')
              : ''}
          </p>
          {@render improveModel(selected.model_id)}
        {/if}
        {@render sizesOfModel()}
        <dl class="kv">
          {@render licenseAndSource(
            selected.model_id,
            selected.license_name,
            selected.author,
            selected.source_url,
          )}
          {#if !selectedStep}
            <div>
              <dt>{$t('modelLibrary.kv.architecture')}</dt>
              <dd>{selected.architecture} · {modelRuntimeLabel(selected)}</dd>
            </div>
          {/if}
          <div>
            <dt>{$t('modelLibrary.kv.file')}</dt>
            <dd><FileName name={selected.filename} /></dd>
          </div>
          {@render integrityAndRights(commercialUseLabel(selected), commercialUseTip(selected))}
        </dl>
        {@const selectedTooHeavy = fitOf(selected) === 'too_heavy'}
        <div class="actions pin-main">
          {#if selected.installed}
            <div class="installed-badge">{$t('modelLibrary.installedBadge')}</div>
          {/if}
          <div class="pinned">
            {#if !selected.installed && selected.automated_download_allowed && !isComingSoon(selected)}
              {@const dl = downloadMap.get(selected.model_id)}
              {@const dlError = downloadErrors[selected.model_id]}
              {#if selected.terms_acceptance_required}
                <label class="terms">
                  <input type="checkbox" bind:checked={termsAccepted} />
                  {$t('modelLibrary.terms.acceptModel')}
                </label>
              {/if}
              {#if dlError}<InlineMessage raw={dlError} context={modelLine(selected)} />{/if}
              <button
                class="button primary"
                type="button"
                disabled={busy ||
                  Boolean(dl) ||
                  (selected.terms_acceptance_required && !termsAccepted)}
                title={selectedTooHeavy ? tooHeavyDownloadTitle : undefined}
                on:click={() => void download(selected, termsAccepted)}
              >
                {downloadButtonLabel(dl, selected.size_bytes)}
              </button>
            {:else if !selected.installed && !isComingSoon(selected)}
              <label class="terms">
                <input type="checkbox" bind:checked={termsAccepted} />
                {$t('modelLibrary.terms.acceptUnresolved')}
              </label>
              <button
                class="button"
                type="button"
                disabled={busy || !termsAccepted}
                on:click={() => void importFile(selected, termsAccepted)}
              >
                {$t('modelLibrary.action.chooseExternalCheckpoint')}
              </button>
            {/if}
            {#if fixing && !isComingSoon(selected)}
              {@const problem = fixing}
              <div class="pair">
                {#if canUseForJob(selected) && rightsAllowPreset(selected)}
                  <button
                    class="button"
                    class:primary={selected.installed}
                    type="button"
                    disabled={busy || selectedTooHeavy}
                    title={selectedTooHeavy
                      ? (line?.text ?? $t('modelLibrary.tooHeavySentence'))
                      : undefined}
                    on:click={() => rememberFix(selected, problem)}
                  >
                    {context.quality === 'quick' || context.quality === 'best'
                      ? $t('modelLibrary.action.useForFixPreset', {
                          fix: fixLabel(problem, $t),
                          preset:
                            context.quality === 'quick'
                              ? $t('benchmark.role.quick')
                              : $t('benchmark.role.best'),
                        })
                      : $t('modelLibrary.action.useForFix', {
                          fix: fixLabel(problem, $t),
                        })}
                  </button>
                  {#if tryOnPhoto && tryOnFix}
                    {@const fixTry = tryOnButtonState(
                      selected,
                      selectedTooHeavy
                        ? (fitLines.get(selected.model_id)?.text ??
                            $t('modelLibrary.tooHeavySentence'))
                        : undefined,
                      {
                        termsAccepted,
                        offline,
                        kept: keptDownloadBytes,
                        photoOpen: tryOnPhotoOpen,
                        busy,
                        label: resolvedTryOnLabel,
                        tr: $t,
                      },
                    )}
                    <button
                      class="button"
                      type="button"
                      disabled={fixTry.disabled}
                      title={fixTry.title}
                      on:click={() => tryOnPhoto?.(selected, tryOnFix, termsAccepted)}
                    >
                      {fixTry.label}
                    </button>
                  {/if}
                {/if}
                {#if rememberedFix}
                  <button
                    class="link-button"
                    type="button"
                    disabled={busy}
                    on:click={() => forgetFix(problem)}
                  >
                    {$t('modelLibrary.action.backToDefault')}
                  </button>
                {/if}
              </div>
            {:else if canUseForJob(selected) && !isComingSoon(selected)}
              <div class="pair">
                <button
                  class="button"
                  class:primary={selected.installed}
                  type="button"
                  disabled={busy || selectedTooHeavy}
                  title={selectedTooHeavy
                    ? (line?.text ?? $t('modelLibrary.tooHeavySentence'))
                    : undefined}
                  on:click={() => useForJob(selected)}
                >
                  {$t('modelLibrary.action.useForJob')}
                </button>
                {#if tryOnPhoto && tryOnFix}
                  {@const jobTry = tryOnButtonState(
                    selected,
                    selectedTooHeavy
                      ? (fitLines.get(selected.model_id)?.text ??
                          $t('modelLibrary.tooHeavySentence'))
                      : undefined,
                    {
                      termsAccepted,
                      offline,
                      kept: keptDownloadBytes,
                      photoOpen: tryOnPhotoOpen,
                      busy,
                      label: resolvedTryOnLabel,
                      tr: $t,
                    },
                  )}
                  <button
                    class="button"
                    type="button"
                    disabled={jobTry.disabled}
                    title={jobTry.title}
                    on:click={() => tryOnPhoto?.(selected, tryOnFix, termsAccepted)}
                  >
                    {jobTry.label}
                  </button>
                {/if}
                {#if canPin(selected)}
                  <button
                    class="button"
                    type="button"
                    disabled={busy || selectedTooHeavy}
                    title={selectedTooHeavy
                      ? (line?.text ?? $t('modelLibrary.tooHeavySentence'))
                      : undefined}
                    on:click={() => pin(selected, context.quality === 'quick' ? 'quick' : 'best')}
                  >
                    {$t('modelLibrary.action.makeMyPreset', {
                      preset:
                        context.quality === 'quick'
                          ? $t('benchmark.role.quick')
                          : $t('benchmark.role.best'),
                      content:
                        context.task === 'video'
                          ? videoContentWord(context.content) || $t('recipes.media.video')
                          : context.content === 'illustration'
                            ? $t('modelLibrary.group.illustration')
                            : $t('recipes.media.photo'),
                    })}
                  </button>
                {/if}
              </div>
            {/if}
          </div>
          {#if selected.installed}
            {@const catalogWarning =
              selected.model_id === quickId || selected.model_id === bestId
                ? $t('modelLibrary.remove.warnPreset', {
                    preset:
                      selected.model_id === bestId
                        ? $t('benchmark.role.best')
                        : $t('benchmark.role.quick'),
                    size: fmtBytes(selected.size_bytes),
                  })
                : selectedStep && selectedStepTicked
                  ? $t('modelLibrary.remove.warnStep', {
                      step: stepLabel(selectedStep.id, $t) || selectedStep.label,
                      size: fmtBytes(selected.size_bytes),
                    })
                  : ''}
            {@render removeAction(
              selected,
              catalogWarning,
              selected.model_id === settings.selected_model_id
                ? $t('modelLibrary.remove.warnCurrentSetup', {
                    size: fmtBytes(selected.size_bytes),
                  })
                : '',
            )}
          {/if}
        </div>
      {:else if selectedOwn}
        <div>
          <h3>{selectedOwn.name}</h3>
          <div class="role">{$t('modelLibrary.own.label')}</div>
        </div>
        <p class="model-description">
          {$t('modelLibrary.own.description')}
        </p>
        <dl class="kv">
          <div>
            <dt>{$t('modelLibrary.kv.license')}</dt>
            <dd>{$t('modelLibrary.own.label')}</dd>
          </div>
          <div>
            <dt>{$t('modelLibrary.kv.source')}</dt>
            <dd>{$t('modelLibrary.own.label')}</dd>
          </div>
          <div>
            <dt>{$t('modelLibrary.kv.file')}</dt>
            <dd><FileName name={ownFileName(selectedOwn.path)} /></dd>
          </div>
          <div>
            <dt>{$t('settings.section.storage')}</dt>
            <dd>{$t('modelLibrary.kv.keptInPlace')}</dd>
          </div>
        </dl>
      {:else if group !== 'own'}
        <p class="model-description">
          {$t('modelLibrary.selectPrompt')}
        </p>
      {:else}
        <!-- Your own file with no file chosen: what that means, not an empty bordered column (D-09). -->
        <div>
          <h3>{$t('modelLibrary.own.label')}</h3>
        </div>
        <p class="model-description">
          {$t('modelLibrary.own.description')}
        </p>
      {/if}
    </aside>
  </div>
</Dialog>
