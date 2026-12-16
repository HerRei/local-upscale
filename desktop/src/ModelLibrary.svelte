<script lang="ts">
  import Progress from './Progress.svelte';
  import { onMount, tick } from 'svelte';
  import { COMING_SOON_TIP, available, comingSoon, isComingSoon } from './lib/comingSoon';
  import { customModels } from './lib/customModels';
  import InlineMessage from './InlineMessage.svelte';
  import { plainError } from './lib/plainError';
  import { downloadFailureText, progressBytes, type DownloadFailure } from './lib/downloadProgress';
  import {
    DEREFLECT_FAMILY,
    DEREFLECT_FEATURE,
    DEREFLECT_STEP,
    dereflectChosen,
    dereflectDownload,
    dereflectMissing,
    dereflectModels,
    dereflectNeeds,
    dereflectSizeFit,
    dereflectDevice,
    dereflectSizeName,
    dereflectTech,
  } from './lib/dereflect';
  import { keptTrialSettings, trialIncompatibility, trialTime } from './lib/modelTrials';
  import { modelDisplayName } from './lib/modelNames';
  import {
    FIX_LABELS,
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
  import {
    GENERATIVE_BLURB,
    GENERATIVE_HEAD,
    GENERATIVE_TIP,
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
    recommendedSizeForFamily,
    type FamilyContext,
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
  import { modal } from './lib/modal';
  import { fitLine, runsOnAccelerator } from './lib/neuralEngine';
  import { shownFit } from './lib/fixRows';
  import {
    FRAME_BY_FRAME_TIP,
    SEVERAL_FRAMES_TIP,
    videoAvailability,
    videoEngineName,
    videoModelShortName,
    videoModelSummary,
    videoModelsForJob,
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
    EDIT_FIT_LABELS,
    editCapacity,
    editDevice,
    editExpert,
    editFamilyLabel,
    editFamilySummary,
    editFitFor,
    editHardwareLabel,
    editModelOverMinimum,
    editNeededMemory,
    editAddonName,
    editRecommendedSize,
    editRuntimeLabel,
    editSpeed,
    editRunsQuick,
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
  export let tryOnPhoto: ((model: { model_id: string }, fix: string) => void) | null = null;
  export let tryOnLabel = 'Try on this photo';
  export let tryOnPhotoOpen = true;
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
  let selectedOwnPath = '';
  let trialIds: string[] = [];
  let trialEstimates: TrialEstimate[] = [];
  let estimateKey = '';
  let estimateError = '';
  let runningTrials = false;

  $: models = available(snapshot.catalog.models).filter((model) => !isStepModel(model));
  // A step's own model (MI-GAN for Dust & scratches, BiRefNet for the background) is nothing to
  // choose: it is listed under Installed, where it can be read about and removed.
  $: installedStepModels = available(snapshot.catalog.models).filter(
    (model) => isStepModel(model) && model.installed,
  );
  $: videoModels = available(snapshot.catalog.video_models);
  $: videoUnavailable = videoAvailability(
    videoModels,
    snapshot.engine,
    snapshot.capabilities,
    settings.device_id,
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
  );
  $: jobBundles =
    context.slot === 'primary'
      ? listedPhotoModels(snapshot.catalog, context.task, snapshot.engine?.features ?? [])
      : [];
  $: photoUnavailable = Object.fromEntries(
    photoBundles.map((model) => [
      model.model_id,
      photoModelUnavailable(model, snapshot.engine, snapshot.capabilities, settings.device_id, {
        plan: photoPlans[model.model_id],
        liveAvailableRam: busy ? 0 : snapshot.runtime.live_system_ram_available,
      }),
    ]),
  );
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
  function soonRole(model: ComingSoonModel): string {
    if ('native_scale' in model) return model.role || model.description;
    if ('temporal_window' in model) return videoModelSummary(model);
    return model.role || editFamilySummary(model.family) || model.description || '';
  }
  function soonDescription(model: ComingSoonModel): string {
    if ('description' in model && model.description) return model.description;
    if ('family' in model && model.family) return editFamilySummary(model.family);
    return '';
  }
  function soonExpectedSize(model: ComingSoonModel): number {
    return model.expected_size_bytes && model.expected_size_bytes > 0
      ? model.expected_size_bytes
      : 0;
  }
  function soonAuthor(model: ComingSoonModel): string {
    return model.author?.trim() || 'LocalSR';
  }
  function soonLicense(model: ComingSoonModel): string {
    if ('licenses' in model && model.licenses?.length) return photoModelLicences(model);
    return model.license_name;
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
  $: editAddons = available(snapshot.edit.addons ?? []).filter((addon) =>
    (snapshot.engine?.features ?? []).includes(EDIT_LIGHTNING_FEATURE),
  );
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
    ...available(snapshot.catalog.models).map(subjectOfCatalog),
    ...videoModels.map(subjectOfVideo),
    ...photoBundles.map(subjectOfVideo),
    ...interpolationModels.map(subjectOfVideo),
    ...editModels.map((model) => subjectOfEdit(model, reflectionSizes)),
    ...available(snapshot.edit.addons ?? []).map((model) => subjectOfEdit(model)),
    ...reflectionSizes.map((model) => subjectOfEdit(model, reflectionSizes)),
  ];
  $: downloadMap = new Map(downloads.map((item) => [item.model_id, item]));
  $: failedEntries = Object.entries(downloadErrors).filter(
    ([id, message]) => Boolean(message) && !downloadMap.has(id),
  );
  $: runningDownloadCount = downloads.filter((item) => item.status === 'downloading').length;
  $: queuedDownloadCount = downloads.filter((item) => item.status === 'queued').length;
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
    if (model.cpu_only) return 'Uses system RAM';
    const need = editNeededMemory(model, editGpu, snapshot.capabilities, editExpertFor(model));
    if (need.where === 'gpu') return `Needs ${need.gb} GB of GPU memory`;
    return tooHeavy && need.where === 'unified'
      ? `Needs a Mac with ${need.gb} GB`
      : `Needs ${need.gb} GB of memory`;
  };
  $: editNeedsFact = (model: EditModel): string => {
    const need = editNeededMemory(model, editGpu, snapshot.capabilities, editExpertFor(model));
    if (need.where === 'gpu') return `${need.gb} GB GPU memory`;
    return need.gb ? `${need.gb} GB memory` : 'Not on a Mac';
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
  function familySizeRange(members: ReadonlyArray<{ total_size_bytes: number }>): string {
    if (!members.length) return '';
    const sizes = members.map((m) => m.total_size_bytes);
    const min = Math.min(...sizes);
    const max = Math.max(...sizes);
    if (min === max) return formatBytes(min);
    const minStr = formatBytes(min);
    const maxStr = formatBytes(max);
    const minMatch = /^([\d.]+)\s+(\S+)$/.exec(minStr);
    const maxMatch = /^([\d.]+)\s+(\S+)$/.exec(maxStr);
    if (minMatch && maxMatch && minMatch[2] === maxMatch[2]) {
      return `${minMatch[1]}–${maxMatch[1]} ${maxMatch[2]}`;
    }
    return `${minStr}–${maxStr}`;
  }

  interface VideoFamily {
    id: string;
    label: string;
    summary: string;
    engine_kind: string;
    members: CatalogVideoModel[];
  }

  function videoQuantChipLabel(model: CatalogVideoModel): string {
    const short = videoModelShortName(model);
    const match = /\b(Sharp\s+Q\d+|Q\d+\S*|FP8|FP16|BF16)\b/i.exec(short);
    if (match) return match[1];
    if (/full/i.test(model.variant ?? '')) return 'FP16';
    return model.variant || short;
  }

  function groupVideoFamilies(list: CatalogVideoModel[]): VideoFamily[] {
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
          label: only.name,
          summary: videoModelSummary(only),
          engine_kind: only.engine_kind,
          members,
        };
      }
      const baseLabel = videoModelShortName(members[0]).replace(
        /\s+(?:Sharp\s+Q\d+|Q\d+\S*|FP8|FP16|BF16)$/i,
        '',
      );
      const rawSummary = (
        members.find((m) => m.summary?.trim())?.summary?.trim() ??
        videoModelSummary(members[0]).replace(/\b(?:Sharp\s+)?Q\d+\s+/i, '')
      ).replace(/,\s*(?:Q\d+\S*|BF16|FP16|FP8)$/i, '');
      return {
        id,
        label: baseLabel,
        summary: rawSummary,
        engine_kind: members[0].engine_kind,
        members,
      };
    });
  }

  function videoFamilyRepresentative(family: VideoFamily): CatalogVideoModel {
    if (
      selectedVideo &&
      family.members.some((model) => model.model_id === selectedVideo?.model_id)
    ) {
      return selectedVideo;
    }
    const sorted = [...family.members].sort(
      (left, right) => left.total_size_bytes - right.total_size_bytes,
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
  $: trialReason = (model: CatalogModel): string => trialIncompatibility(model, settings);
  $: if (
    context.slot === 'try' &&
    `${trialIds.join('|')}#${snapshot.runtime.speed_revision ?? 0}` !== estimateKey
  )
    void estimateTrials(`${trialIds.join('|')}#${snapshot.runtime.speed_revision ?? 0}`);

  $: trialAnswer = (() => {
    if (!trialEstimates.length || trialEstimates.some((entry) => !entry.estimate)) return null;
    const answers = trialEstimates.map((entry) => entry.estimate!);
    const rank = { job: 0, probe: 1, benchmark: 1, anchor: 2, shared: 3, catalog: 4 } as const;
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
  $: seedVrModels = videoModels.filter(
    (model) => model.engine_kind !== 'flashvsr' && model.engine_kind !== 'kandinsky_vsr',
  );
  $: videoFamilies = groupVideoFamilies(videoModels);
  $: seedVrFamilies = groupVideoFamilies(seedVrModels);
  $: jobVideoFamilies = groupVideoFamilies(jobVideoModels);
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
            label: 'For this job',
            count: jobModels.length + jobVideoFamilies.length + jobBundleFamilies.length,
          },
        ]
      : []),
    {
      id: 'photos' as GroupId,
      label: 'Upscale photos',
      count:
        models.filter(
          (model) =>
            isUpscaler(model) &&
            (model.purposes.includes('photo') || model.purposes.includes('general')),
        ).length + listedBundleFamilies.length,
    },
    {
      id: 'illustration' as GroupId,
      label: 'Illustration',
      count: models.filter(
        (model) =>
          isUpscaler(model) &&
          (model.purposes.includes('illustration') || model.purposes.includes('anime')),
      ).length,
    },
    {
      id: 'fix' as GroupId,
      label: 'Fix noise, blur, JPEG, colour',
      count:
        models.filter((model) => model.native_scale === 1 && !model.purposes.includes('face'))
          .length + (reflectionShown.length ? 1 : 0),
    },
    {
      id: 'video' as GroupId,
      label: 'Video (Labs)',
      count: videoFamilies.length + interpolationModels.length,
    },
    ...(audioModels.length || soonAudio.length
      ? [{ id: 'audio' as GroupId, label: 'Audio', count: audioModels.length }]
      : []),
    {
      id: 'edit' as GroupId,
      label: 'Edit with a prompt',
      count: editFamilies.filter((family) => family.members.length > 0).length,
    },
    {
      id: 'installed' as GroupId,
      label: 'Installed',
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
    ...(context.slot === 'fix' ? [] : [{ id: 'own' as GroupId, label: 'Your own file', count: 0 }]),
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
  $: strictFaithfulRows = splitLegacy
    ? rows.filter((model) => isStrictFaithfulModel(model.model_id))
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
    runsOnAccelerator(settings, snapshot.capabilities, model.architecture);
  $: fitLines = new Map(
    models.map((model) => [
      model.model_id,
      fitLine(model, settings, snapshot.capabilities, device),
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

  function hostCell(
    estimate: import('./lib/types').Estimate | null,
    frames = false,
  ): TimeCell | undefined {
    if (!estimate) return undefined;
    const formatted = timeText(estimate, { form: 'cell', frames, modelName: modelLabel });
    const basis = [frames ? 'per frame' : '', formatted.label].filter(Boolean).join(' · ');
    return {
      text: formatted.text,
      basis,
      spoken: formatted.spoken,
      duration: formatted.spoken,
      title: formatted.title,
    };
  }

  function hostBundle(
    estimate: import('./lib/types').Estimate | null,
    frames = false,
  ): BundleEstimate | undefined {
    const cell = hostCell(estimate, frames);
    return cell && estimate
      ? {
          cell,
          job: frames ? 'per frame' : 'this model',
          basisText: timeText(estimate, { form: 'cell', frames, modelName: modelLabel }).title,
        }
      : undefined;
  }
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
  /** A classic model's time for the job its list is for, with the job. */
  $: timeOf = (model: CatalogModel) => {
    const videoFrameRef = classicForVideo ? (jobPhoto ?? { width: 1920, height: 1080 }) : undefined;
    const reference = referenceFor(
      model,
      classicForVideo ? videoFrameRef : group === 'job' ? jobPhoto : undefined,
    );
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
      ? timeCell(time, reference, { forVideo: classicForVideo })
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
    if (hostTimesSupported) return hostBundle(hostTimes.get(model.model_id) ?? null, !bundle);
    const run = runOf(speeds.runs, model.model_id);
    if (run) {
      const cell = runCell(run);
      return (
        cell && {
          cell,
          job: runJob(bundle ? 'photo_bundle' : 'video', run),
          basisText: runBasisText(run, device?.name ?? 'this device'),
        }
      );
    }
    const unavailable = bundle
      ? photoUnavailable[model.model_id]
      : videoUnavailable[model.model_id];
    if (unavailable && snapshot.engine !== null) {
      return undefined;
    }
    return hardwareBundleEstimate(
      bundle ? 'photo_bundle' : 'video',
      model.model_id,
      speedDevice,
      device?.name ?? 'this device',
      hardwareContext,
    );
  };
  $: interpolationEstimate = (model: CatalogVideoModel): BundleEstimate | undefined => {
    if (hostTimesSupported) return hostBundle(hostTimes.get(model.model_id) ?? null, true);
    const run = runOf(speeds.runs, model.model_id);
    if (run) {
      const cell = runCell(run);
      return (
        cell && {
          cell,
          job: runJob('interpolation', run),
          basisText: runBasisText(run, device?.name ?? 'this device'),
        }
      );
    }
    return hardwareBundleEstimate(
      'interpolation',
      model.model_id,
      speedDevice,
      device?.name ?? 'this device',
      hardwareContext,
    );
  };
  $: reflectionEstimate = (model: EditModel): BundleEstimate | undefined => {
    if (hostTimesSupported) return hostBundle(hostTimes.get(model.model_id) ?? null);
    if (dereflectSizeFit(model, snapshot.capabilities, reflectionDevice) === 'too_heavy')
      return undefined;
    const unitName = editHardwareLabel(snapshot.capabilities, editGpu, model);
    const run = runOf(editRuns, model.model_id);
    if (run) {
      const cell = runCell(run);
      return (
        cell && {
          cell,
          job: runJob('reflection', run),
          basisText: runBasisText(run, unitName),
        }
      );
    }
    return hardwareBundleEstimate(
      'reflection',
      model.model_id,
      editGpu?.id ?? speedDevice,
      unitName,
      editHardwareContext,
    );
  };
  $: editEstimate = (
    model: EditModel,
    speedMode: 'full' | 'lightning' = 'full',
  ): BundleEstimate | undefined => {
    if (model.model_id === '__custom__' || editFit(model) === 'too_heavy') return undefined;
    if (hostTimesSupported) return hostBundle(hostTimes.get(model.model_id) ?? null);
    const unitName = editHardwareLabel(snapshot.capabilities, editGpu, model);
    const run =
      model.kind === 'speed_addon' ? addonRun(model) : runOf(editRuns, model.model_id, speedMode);
    if (run) {
      const without = editRuns.find(
        (candidate) =>
          candidate.model_id === run.model_id &&
          candidate.detail.speed === 'full' &&
          candidate.detail.max_dimension === run.detail.max_dimension,
      );
      const cell = runCell(run);
      return (
        cell && {
          cell,
          job: runJob('edit', run),
          basisText: runBasisText(run, unitName, without),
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
    );
  };
  $: rowsHaveTimes = rows.some((model) => Boolean(timeOf(model).cell));
  $: listHead =
    group === 'job'
      ? rows.length && rowsHaveTimes && jobPhoto && !jobVideoModels.length
        ? 'sorted by quality · times for this photo'
        : 'sorted by quality'
      : rowsHaveTimes && (group === 'photos' || group === 'illustration' || group === 'fix')
        ? timesHead(group, false)
        : '';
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
  } satisfies FamilyContext;
  $: sizeLines = ((): SizeLine[] => {
    const shown = selectedEdit ?? selectedVideo ?? selectedInterpolation ?? selected;
    return shown ? familyOf(shown.model_id, snapshot, familyContext) : [];
  })();
  $: familyQuickEditFor = (model: EditModel) =>
    editRunsQuick(settings, model, editAddons, snapshot.engine?.features ?? []);
  function recommendedInFamily<T extends { model_id: string }>(
    members: readonly T[],
  ): T | undefined {
    const first = members[0];
    if (!first || !familyContext) return undefined;
    const lines = familyOf(first.model_id, snapshot, familyContext);
    const recId = recommendedSizeForFamily(lines, snapshot, {
      quality: context.quality === 'quick' ? 'quick' : 'best',
      device,
      editDevice: editGpu,
      quickEditFor: familyQuickEditFor,
    });
    return recId ? members.find((model) => model.model_id === recId) : undefined;
  }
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
      return fallback ? `Per frame with ${displayName(fallback)}` : 'Per frame';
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
      return fallback ? `Faithful with ${displayName(fallback)}` : 'Faithful';
    }
    if (kind === 'edit') return 'Fix';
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
  $: tryOnTitle = !tryOnPhotoOpen
    ? 'Open a photo first.'
    : selected && fitOf(selected) === 'too_heavy'
      ? (fitLines.get(selected.model_id)?.text ?? 'Too heavy for this computer.')
      : !selected?.installed
        ? 'Download the model first.'
        : undefined;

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
    return modelDisplayName(snapshot, modelId, true);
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

  function downloadButtonLabel(entry: ModelDownloadStatus | undefined, sizeBytes: number): string {
    if (!entry) return `Download ${formatBytes(sizeBytes)}`;
    if (entry.phase === 'preparing') return 'Preparing for this Mac, once';
    return entry.status === 'queued' ? 'Waiting…' : 'Downloading…';
  }

  function downloadRowStatus(entry: ModelDownloadStatus | undefined): string {
    if (!entry) return '';
    if (entry.phase === 'preparing') {
      const pct = Math.round(entry.progress ?? 0);
      return pct > 0 && pct < 100
        ? `Preparing for this Mac, once · ${pct}%`
        : 'Preparing for this Mac, once';
    }
    return entry.status === 'queued' ? 'Waiting' : 'Downloading';
  }

  function rightsLabel(model: CatalogModel): string {
    switch (
      model.rights_status ??
      (model.commercial_use_allowed === true ? 'verified' : 'unresolved')
    ) {
      case 'non_commercial':
        return 'Non-commercial';
      case 'unresolved':
        return 'Rights unresolved · your file';
      case 'attribution':
        return `${model.license_name} · attribution`;
      default:
        return model.license_name;
    }
  }

  function memoryLabel(model: CatalogModel): string {
    if (!model.vram_estimate_mb) return 'Not estimated';
    return model.vram_estimate_mb >= 1000
      ? `about ${(model.vram_estimate_mb / 1000).toFixed(model.vram_estimate_mb % 1000 ? 1 : 0)} GB`
      : `about ${model.vram_estimate_mb} MB`;
  }

  const POLYFORM_SHIELD_TIP =
    'PolyForm Shield lets you use the model and what it makes, also for paid work. It does not allow building a competing upscaler or restorer with it.';

  const TOO_HEAVY_DOWNLOAD_TITLE =
    'Too heavy for this computer. You can still download it, for example to move it to another one.';

  function isPolyFormShield(licenseName?: string): boolean {
    return Boolean(
      licenseName &&
      (licenseName.startsWith('PolyForm Shield') || licenseName.startsWith('PolyForm-Shield')),
    );
  }

  function stepFinderText(step: StepDefinition | undefined): string {
    if (!step?.downloads?.length) return '';
    const bytes = step.downloads.reduce((total, file) => total + file.size_bytes, 0);
    if (bytes <= 0) return '';
    const size = formatBytes(bytes, bytes >= 1_000_000 && bytes < 10_000_000 ? 1 : undefined);
    const kind =
      step.id === 'faces' ? 'face finder' : step.id === 'text' ? 'text finder' : 'finder';
    return `${size} ${kind}`;
  }

  function commercialUseLabel(model: {
    license_name?: string;
    commercial_use_allowed?: boolean | null;
    attribution_required?: boolean;
  }): string {
    if (isPolyFormShield(model.license_name)) {
      return 'Allowed, except in a product that competes with LocalSR';
    }
    return model.commercial_use_allowed === true
      ? model.attribution_required
        ? 'Allowed · attribution kept'
        : 'Allowed'
      : model.commercial_use_allowed === false
        ? 'Not allowed'
        : 'Rights unresolved';
  }

  function commercialUseTip(model: { license_name?: string }): string | undefined {
    return isPolyFormShield(model.license_name) ? POLYFORM_SHIELD_TIP : undefined;
  }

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
    if ('kind' in model && model.kind === 'speed_addon') return editAddonName(model);
    if ('native_scale' in model) return displayName(model);
    return model.name;
  }

  /** C32: a model a running or waiting job names stays; without it the job would fail at its turn. */
  const IN_QUEUE = 'A job in the queue uses this model.';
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
    } finally {
      removing = false;
    }
  }

  function handleEscape(): void {
    if (confirmingRemoveId) {
      cancelRemove();
      return;
    }
    close();
  }
</script>

<div class="modal-backdrop library-backdrop" role="presentation">
  <div
    class="sheet"
    role="dialog"
    aria-modal="true"
    aria-labelledby="library-title"
    tabindex="-1"
    use:modal={handleEscape}
  >
    <div class="sheet-head">
      <h2 id="library-title">Model library</h2>
      {#if context.slot === 'try'}
        <span class="sheet-context"
          >Try other {restoring ? 'restoration models' : 'upscalers'} on {trialMedia?.name ??
            'this photo'}</span
        >
      {:else if context.slot === 'edit'}
        <span class="sheet-context">Choosing for Edit</span>
      {:else if context.slot !== 'browse' && context.task}
        <span class="sheet-context"
          >Choosing for {context.task === 'video'
            ? restoring
              ? 'Video · Same size'
              : 'Video'
            : restoring
              ? 'Same size'
              : 'Upscale'}{fixing
            ? ` · ${FIX_LABELS[fixing]}`
            : context.slot === 'fix'
              ? ' · fix'
              : context.slot === 'face'
                ? ' · faces'
                : ` · ${context.quality === 'quick' ? 'Quick' : context.quality === 'best' ? 'Best' : 'Custom'}${restoring ? '' : ` · ${context.content === 'illustration' ? 'Illustration' : 'Photo'}`}`}</span
        >
      {/if}
      <div class="sheet-right">
        <span title={`Catalog ${snapshot.catalog.catalog_revision.slice(0, 7)}`}
          >{installedBytes ? `${formatBytes(installedBytes)} on this computer` : ''}</span
        >
        <button class="close" type="button" aria-label="Close model library" on:click={close}
          ><svg
            xmlns="http://www.w3.org/2000/svg"
            width="16"
            height="16"
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            stroke-width="2"
            stroke-linecap="round"
            stroke-linejoin="round"><path d="M18 6 6 18M6 6l12 12" /></svg
          ></button
        >
      </div>
    </div>
    {#if modelDirectoryMissing}
      <section class="library-downloads" role="alert" aria-label="Model folder unavailable">
        <div class="library-downloads-head">
          <span class="library-downloads-title">
            Model folder unavailable: {settings.model_directory}. Reconnect the drive, choose the
            folder again, or reset to default.
          </span>
          <div class="pair">
            <button
              class="button compact"
              type="button"
              disabled={folderLocked}
              on:click={chooseModelFolder}>Choose folder…</button
            >
            <button
              class="button compact"
              type="button"
              disabled={folderLocked}
              on:click={resetModelFolder}>Reset to default</button
            >
          </div>
        </div>
      </section>
    {/if}
    {#if downloads.length > 0 || failedEntries.length > 0}
      <section class="library-downloads" aria-label="Model downloads">
        <div class="library-downloads-head">
          <span class="library-downloads-title">
            {#if downloads.length > 0}
              {queuedDownloadCount > 0
                ? `Downloads · ${runningDownloadCount} active · ${queuedDownloadCount} waiting`
                : `Downloads · ${runningDownloadCount} active`}
            {:else}
              Downloads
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
                  on:click={() => selectByModelId(item.model_id)}>{name}</button
                >
                <span class="library-download-meta">
                  {#if item.status === 'queued'}
                    {item.total_bytes ? `Waiting · ${formatBytes(item.total_bytes)}` : 'Waiting'}
                  {:else}
                    {downloadDetails[item.model_id] ||
                      progressBytes(item.downloaded_bytes ?? 0, item.total_bytes ?? 0)}
                  {/if}
                </span>
                <button
                  class="link-button"
                  type="button"
                  aria-label={`Cancel ${name} download`}
                  on:click={() => void cancelDownload(item.model_id)}>Cancel</button
                >
              </div>
              {#if item.status === 'downloading'}
                <Progress
                  class="download-progress"
                  value={item.progress / 100}
                  label={`${name} download progress`}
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
                  on:click={() => selectByModelId(modelId)}>{name}</button
                >
                <div class="eyebrow-actions">
                  <button
                    class="link-button"
                    type="button"
                    disabled={busy}
                    aria-label={`Try ${name} again`}
                    on:click={() => void retryDownload(modelId)}>Try again</button
                  >
                  <button
                    class="link-button"
                    type="button"
                    aria-label={`Dismiss ${name} error`}
                    on:click={() => dismissDownloadError(modelId)}>Dismiss</button
                  >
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
      <nav class="rail" aria-label="Model groups">
        {#each context.slot === 'try' ? groups.filter((item) => item.id === 'job') : groups as item (item.id)}
          <button
            class="rail-item"
            class:active={group === item.id}
            type="button"
            aria-pressed={group === item.id}
            on:click={() => pickGroup(item.id)}
            ><span>{item.label}</span><small
              >{item.id === 'installed'
                ? `${item.count}${installedBytes ? ` · ${formatBytes(installedBytes)}` : ''}`
                : item.id === 'own'
                  ? ''
                  : item.count}</small
            ></button
          >
        {/each}
      </nav>

      <!-- svelte-ignore a11y_no_noninteractive_element_interactions -->
      <section
        class="list"
        aria-label="Models"
        bind:this={listEl}
        use:rovingModelList
        on:keydown={libraryListKeydown}
      >
        {#snippet timeCellView(cell: TimeCell | undefined)}
          <!-- The figures are drawn; the spoken form carries them with the job instead. -->
          <div class="right time" title={cell?.title}>
            {#if cell}<b aria-hidden="true">{cell.text}</b><span
                aria-hidden="true"
                class:long-edit-basis={cell.basis === 'per edit · rough estimate'}
                >{cell.basis}</span
              ><span class="visually-hidden">{cell.spoken}</span>{/if}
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
              <div class="name">{model.name}</div>
              <div class="role">{videoModelSummary(model)}</div>
              <div class="pills">
                <span class="pill labs">Labs</span><span class="pill"
                  >{bundle ? photoModelLicences(model) : model.license_name}</span
                >{#if chosen}<span class="pill quick">Chosen</span>{/if}{#if unavailable}<span
                    class="pill bad">{unavailable.tag}</span
                  >{/if}
              </div>
            </div>
            {@render timeCellView(bundleOrVideoEstimate(model)?.cell)}
            <div class="right">
              <b>{formatBytes(model.total_size_bytes)}</b>{#if dl}<span
                  class:downloading={dl.status === 'downloading'}>{downloadRowStatus(dl)}</span
                >{:else if dlError}<span class="error">Failed</span>{:else if model.installed}<span
                  class="ok">Installed</span
                >{:else}<span>Not downloaded</span>{/if}
            </div>
          </button>
        {/snippet}
        {#snippet videoFamilyRow(family: VideoFamily)}
          {#if family.members.length === 1}
            {@render videoRow(family.members[0])}
          {:else}
            {@const sorted = [...family.members].sort(
              (left, right) => left.total_size_bytes - right.total_size_bytes,
            )}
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
            {@const anyInstalled = family.members.some((model) => model.installed)}
            {@const activeDl = family.members
              .map((model) => downloadMap.get(model.model_id))
              .find(Boolean)}
            {@const activeErr = family.members
              .map((model) => downloadErrors[model.model_id])
              .find(Boolean)}
            <button
              class="row"
              type="button"
              class:selected={isSelected}
              aria-pressed={isSelected}
              on:click={() => selectRow(rep)}
            >
              <div>
                <div class="name">
                  {family.label}<small class="tech">{family.members.length} quantisations</small>
                </div>
                <div class="role">{family.summary}</div>
                <div class="quant-strip" aria-hidden="true">
                  {#each sorted as member (member.model_id)}
                    <!-- svelte-ignore a11y_click_events_have_key_events -->
                    <!-- svelte-ignore a11y_no_static_element_interactions -->
                    <span
                      class="quant-chip"
                      class:active={(isSelected && activeMember.model_id === member.model_id) ||
                        (bundle
                          ? chosenPhotoId === member.model_id
                          : isChosen && settings.selected_video_model_id === member.model_id)}
                      class:installed={member.installed}
                      class:dimmed={Boolean(unavailMap[member.model_id])}
                      title={`${videoModelShortName(member)} · ${formatBytes(member.total_size_bytes)}`}
                      on:click|stopPropagation={() => selectRow(member)}
                      >{videoQuantChipLabel(member)}</span
                    >
                  {/each}
                </div>
                <div class="pills">
                  <span class="pill labs">Labs</span><span class="pill"
                    >{bundle ? photoModelLicences(rep) : rep.license_name}</span
                  >{#if isChosen}<span class="pill quick">Chosen</span
                    >{/if}{#if unavailableTag}<span class="pill bad">{unavailableTag}</span>{/if}
                </div>
              </div>
              {@render timeCellView(bundleOrVideoEstimate(activeMember)?.cell)}
              <div class="right">
                <b>{familySizeRange(family.members)}</b>{#if activeDl}<span
                    class:downloading={activeDl.status === 'downloading'}
                    >{activeDl.status === 'queued' ? 'Waiting' : 'Downloading'}</span
                  >{:else if activeErr}<span class="error">Failed</span>{:else if anyInstalled}<span
                    class="ok">Installed</span
                  >{:else}<span class="quant-pick-hint">Pick quantisation</span>{/if}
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
              <div class="name">{model.name}</div>
              <div class="role">{videoModelSummary(model)}</div>
              <div class="pills">
                <span class="pill labs">Labs</span><span class="pill">{model.license_name}</span>
              </div>
            </div>
            {@render timeCellView(interpolationEstimate(model)?.cell)}
            <div class="right">
              <b>{formatBytes(model.total_size_bytes)}</b>{#if dl}<span
                  class:downloading={dl.status === 'downloading'}>{downloadRowStatus(dl)}</span
                >{:else if dlError}<span class="error">Failed</span>{:else if model.installed}<span
                  class="ok">Installed</span
                >{:else}<span>Not downloaded</span>{/if}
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
              <div class="role">{model.role || model.description}</div>
              {#if fitLines.get(model.model_id)}
                {@const line = fitLines.get(model.model_id)}
                <div class="fit row-fit" title={line?.text}>
                  <i aria-hidden="true" class:warn={line?.fit !== 'runs'}></i><span
                    >{line?.text}</span
                  >
                </div>
              {/if}
              <!-- Badges mark exceptions only: a license that limits use, a model that
                   will struggle here, a non-4x native scale, a strict faithful transformer, or a legacy model. -->
              {#if legacy || strictFaithful || (model.native_scale > 1 && model.native_scale !== 4) || model.model_id === quickId || model.model_id === bestId || model.support_tier === 'labs' || model.commercial_use_allowed !== true || ['heavy', 'too_heavy'].includes(fitOf(model))}
                <div class="pills">
                  {#if model.native_scale > 1 && model.native_scale !== 4}<span class="pill"
                      >{model.native_scale}× native</span
                    >{/if}
                  {#if strictFaithful}<span class="pill">Strict faithful</span>{/if}
                  {#if legacy}<span class="pill legacy">Legacy</span>{/if}
                  {#if model.model_id === quickId}<span class="pill quick">Quick</span>{/if}
                  {#if model.model_id === bestId}<span class="pill best">Best</span>{/if}
                  {#if model.support_tier === 'labs'}<span class="pill labs">Labs</span>{/if}
                  {#if model.commercial_use_allowed !== true}<span class="pill warn"
                      >{rightsLabel(model)}</span
                    >{/if}
                  {#if fitOf(model) === 'heavy'}<span class="pill warn">Heavy here</span
                    >{:else if fitOf(model) === 'too_heavy'}<span class="pill bad">Too heavy</span
                    >{/if}
                </div>
              {/if}
            </div>
            {@render timeCellView(timeOf(model).cell)}
            <div class="right">
              <b>{formatBytes(model.size_bytes)}</b>{#if downloadMap.get(model.model_id)}
                {@const dl = downloadMap.get(model.model_id)}<span
                  class:downloading={dl?.status === 'downloading'}>{downloadRowStatus(dl)}</span
                >{:else if downloadErrors[model.model_id]}<span class="error">Failed</span
                >{:else if model.installed}<span class="ok">Installed</span
                >{:else if !model.automated_download_allowed}<span>Your file</span>{/if}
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
            aria-label={`${name}, coming soon`}
            on:click={() => selectRow(model)}
          >
            <div>
              <div class="name">{name}</div>
              {#if role}<div class="role">{role}</div>{/if}
              <div class="pills">
                <span class="pill soon">Soon</span>{#if soonLicense(model)}<span class="pill"
                    >{soonLicense(model)}</span
                  >{/if}
              </div>
            </div>
            <span aria-hidden="true"></span>
            <div class="right"><span>Coming soon</span></div>
          </button>
        {/snippet}
        {#snippet soonSection(list: ComingSoonModel[])}
          {#if list.length}
            <div class="list-head">
              <div class="label-with-tip">
                Coming soon<HelpTip label="Coming soon" text={COMING_SOON_TIP} />
              </div>
            </div>
            {#each list as model (model.model_id)}
              {@render soonRow(model)}
            {/each}
          {/if}
        {/snippet}
        {#if context.slot === 'try'}
          <div class="list-head">For this job<span>Pick 2 to 4 installed models</span></div>
          {#if trialModels.filter((model) => model.installed && !trialReason(model)).length < 2}
            <p class="trial-hint" role="status">
              Comparing needs at least 2 installed models. Select a model, then use Download on the
              right.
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
                <div class="role">{reason || model.role || model.description}</div>
                {#if (model.native_scale > 1 && model.native_scale !== 4) || model.model_id === quickId || model.model_id === bestId || ['heavy', 'too_heavy'].includes(fitFor(model, device))}
                  <div class="pills">
                    {#if model.native_scale > 1 && model.native_scale !== 4}<span class="pill"
                        >{model.native_scale}× native</span
                      >{/if}
                    {#if model.model_id === quickId}<span class="pill quick">Quick</span>{/if}
                    {#if model.model_id === bestId}<span class="pill best">Best</span>{/if}
                    {#if fitFor(model, device) === 'heavy'}<span class="pill warn">Heavy here</span
                      >{:else if fitFor(model, device) === 'too_heavy'}<span class="pill bad"
                        >Too heavy</span
                      >{/if}
                  </div>
                {/if}
              </div>
              <div class="right">
                <b>{formatBytes(model.size_bytes)}</b>{#if model.installed}<span class="ok"
                    >Installed</span
                  >{:else}<span>Not installed</span>{/if}
              </div>
            </label>
          {/each}
        {:else if group === 'video'}
          {#if flashVsrModels.length}
            <div class="list-head">
              FlashVSR · Labs<span>fast multi-frame upscaler</span>
            </div>
            {#each flashVsrModels as model (model.model_id)}
              {@render videoRow(model)}
            {/each}
          {/if}
          {#if kandinskyVsrModels.length}
            <div class="list-head">
              Kandinsky VSR · Labs<span>two-step diffusion upscaler</span>
            </div>
            {#each kandinskyVsrModels as model (model.model_id)}
              {@render videoRow(model)}
            {/each}
          {/if}
          {#if seedVrFamilies.length}
            <div class="list-head">
              SeedVR2 · Labs<span
                >{seedVrFamilies.length === 1
                  ? '1 model'
                  : `${seedVrFamilies.length} models · multi-frame detail`}</span
              >
            </div>
            {#each seedVrFamilies as family (family.id)}
              {@render videoFamilyRow(family)}
            {/each}
          {/if}
          {#if interpolationModels.length}
            <div class="list-head">
              Frame interpolation · Labs<span
                >{interpolationModels.length === 1
                  ? '1 model'
                  : `${interpolationModels.length} models`}</span
              >
            </div>
            {#each interpolationModels as model (model.model_id)}
              {@render interpolationRow(model)}
            {/each}
          {/if}
          {@render soonSection(soonVideo)}
        {:else if group === 'audio'}
          {#if audioModels.length}
            <div class="list-head">
              Audio<span
                >{audioModels.length === 1 ? '1 model' : `${audioModels.length} models`}</span
              >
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
                <div class="role">{model.description}</div>
                <div class="pills">
                  <span class="pill">{model.license_name}</span>
                </div>
              </div>
              <div class="right">
                <b>{formatBytes(model.total_size_bytes)}</b>{#if dl}<span
                    class:downloading={dl.status === 'downloading'}
                    >{dl.status === 'queued' ? 'Waiting' : 'Downloading'}</span
                  >{:else if dlError}<span class="error">Failed</span
                  >{:else if model.installed}<span class="ok">Installed</span>{:else}<span
                    >Not downloaded</span
                  >{/if}
              </div>
            </button>
          {/each}
          {@render soonSection(soonAudio)}
        {:else if group === 'edit'}
          {#each editFamilies as family (family.id)}
            {@const visible =
              family.fitting.length > 0 || (showHeavyEdit && family.heavy.length > 0)}
            {@const rep = familyRepresentative(family)}
            {#if visible && rep}
              {@const pool = family.fitting.length > 0 ? family.fitting : family.heavy}
              {@const sortedMembers = [...family.members].sort(
                (left, right) => left.total_size_bytes - right.total_size_bytes,
              )}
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
              {@const anyInstalled = family.members.some((model) => model.installed)}
              {@const activeDl = family.members
                .map((model) => downloadMap.get(model.model_id))
                .find(Boolean)}
              {@const activeErr = family.members
                .map((model) => downloadErrors[model.model_id])
                .find(Boolean)}
              <button
                class="row"
                type="button"
                class:selected={isSelected}
                aria-pressed={isSelected}
                on:click={() => selectRow(rep)}
              >
                <div>
                  <div class="name">
                    {family.label}<small class="tech"
                      >{family.members.length > 1
                        ? `${family.members.length} quantisations`
                        : rep.quantization}</small
                    >
                  </div>
                  <div class="role">
                    {family.summary.split(' · ')[0]}
                  </div>
                  {#if family.members.length > 1}
                    <div class="quant-strip" aria-hidden="true">
                      {#each sortedMembers as member (member.model_id)}
                        {@const heavyMember = editCannotUse(member)}
                        <!-- svelte-ignore a11y_click_events_have_key_events -->
                        <!-- svelte-ignore a11y_no_static_element_interactions -->
                        <span
                          class="quant-chip"
                          class:active={(isSelected && activeEdit.model_id === member.model_id) ||
                            settings.edit_model_id === member.model_id}
                          class:installed={member.installed}
                          class:dimmed={heavyMember}
                          title={`${editVariantName(member)} · ${member.quantization} · ${formatBytes(member.total_size_bytes)}`}
                          on:click|stopPropagation={() => {
                            if (heavyMember) showHeavyEdit = true;
                            selectRow(member);
                          }}>{member.quantization}</span
                        >
                      {/each}
                    </div>
                  {/if}
                  {#if isChosen || family.addons.length > 0 || rep.terms_acceptance_required || rep.support_tier === 'labs'}
                    <div class="pills">
                      {#if isChosen}<span class="pill quick">Chosen</span>{/if}
                      {#if rep.support_tier === 'labs'}<span class="pill labs">Labs</span>{/if}
                      {#if family.addons.length > 0}<span class="pill">4-step Lightning</span>{/if}
                      {#if rep.terms_acceptance_required}<span class="pill warn"
                          >{rep.family === 'flux-3-image-klein'
                            ? 'FLUX Kommunity v1.0 · <$5M rev'
                            : rep.license_name}</span
                        >{/if}
                    </div>
                  {/if}
                </div>
                {@render timeCellView(editEstimate(activeEdit, 'full')?.cell)}
                <div class="right">
                  <b>{familySizeRange(pool)}</b>{#if activeDl}<span
                      class:downloading={activeDl.status === 'downloading'}
                      >{activeDl.status === 'queued' ? 'Waiting' : 'Downloading'}</span
                    >{:else if activeErr}<span class="error">Failed</span
                    >{:else if anyInstalled}<span class="ok">Installed</span
                    >{:else if family.members.length > 1}<span class="quant-pick-hint"
                      >Pick quantisation</span
                    >{/if}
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
              >{showHeavyEdit
                ? 'Hide models that need more memory'
                : `Show ${heavyEditFamiliesCount} more ${heavyEditFamiliesCount === 1 ? 'model that needs' : 'models that need'} more memory`}</button
            >
          {/if}
          {#if customEdit}
            <div class="list-head">Your own edit model</div>
            <button
              class="row"
              type="button"
              class:selected={selectedEdit?.model_id === customEdit.model_id}
              aria-pressed={selectedEdit?.model_id === customEdit.model_id}
              on:click={() => selectRow(customEdit)}
            >
              <div>
                <div class="name">
                  {editFamilyLabel(customEdit.family)}<small class="tech">Custom</small>
                </div>
                <div class="role">
                  {editNeedsLine(customEdit, false)}
                </div>
                {#if settings.edit_model_id === customEdit.model_id}
                  <div class="pills"><span class="pill quick">Chosen</span></div>
                {/if}
              </div>
              <div class="right">
                <b>{formatBytes(customEdit.total_size_bytes)}</b>
                <span class:ok={customEdit.installed} class:error={!customEdit.installed}
                  >{customEdit.installed ? 'Your files' : 'Missing file'}</span
                >
              </div>
            </button>
          {/if}
          <button class="list-more custom-edit-link" type="button" on:click={openCustomEdit}
            >Use your own edit model…</button
          >
          {@render soonSection(soonEdit)}
        {:else if group === 'own'}
          <div class="list-head">Your own file</div>
          {#each ownModels as model (model.path)}
            <div class="own-file">
              <div class="name">{model.name}</div>
              <div class="role">{model.path}</div>
              {#if renamingPath === model.path}
                <label>Model name <input aria-label="Model name" bind:value={customName} /></label>
                <button
                  class="button"
                  type="button"
                  on:click={() => {
                    renameCustomModel(model.path, customName);
                    renamingPath = '';
                  }}>Save name</button
                >
                <button class="button" type="button" on:click={() => (renamingPath = '')}
                  >Cancel</button
                >
              {:else}
                {#if context.slot === 'primary'}<button
                    class="button"
                    type="button"
                    on:click={() => selectCustomModel(model.path)}>Use {model.name}</button
                  >{/if}
                <button
                  class="button"
                  type="button"
                  aria-label={`Rename ${model.name}`}
                  on:click={() => {
                    renamingPath = model.path;
                    customName = model.name;
                  }}>Rename</button
                >
                {#if ownModels.length > 1}<button
                    class="button"
                    type="button"
                    aria-pressed={selectedOwn?.path === model.path}
                    on:click={() => (selectedOwnPath = model.path)}>Details</button
                  >{/if}
              {/if}
            </div>
          {/each}
          <div class="own-file">
            <p>
              Use a checkpoint you already have. Safetensors is strongly recommended; pickle-based
              files run the publisher's code inside the inference worker and need an explicit
              confirmation.
            </p>
            <div class="own-actions">
              <button class="button" type="button" on:click={() => void chooseCustom()}
                >Choose checkpoint…</button
              ><button class="link-button" type="button" on:click={() => void openTutorial()}
                >Watch the tutorial</button
              >
            </div>
            {#if tutorialNote}<p class="own-note">{tutorialNote}</p>{/if}
          </div>
        {:else}
          {#if group === 'installed' || group === 'job' || hasAvailableInGroup || !soonRows.length}
            <div class="list-head">
              {#if group === 'job' && jobVideoModels.length}<div class="label-with-tip">
                  Frame by frame<HelpTip label="Frame by frame" text={FRAME_BY_FRAME_TIP} />
                </div>{:else}{group === 'job'
                  ? 'For this job'
                  : group === 'installed'
                    ? `INSTALLED · ${formatBytes(installedBytes)}`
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
                      ? 'Used by Best'
                      : model.model_id === quickId
                        ? 'Used by Quick'
                        : (model.role ?? '')}
                  </div>
                  {#if model.native_scale > 1 && model.native_scale !== 4}
                    <div class="pills">
                      <span class="pill">{model.native_scale}× native</span>
                    </div>
                  {/if}
                </button>
                <div class="right">
                  <b>{formatBytes(model.size_bytes)}</b><span class="ok">Verified</span>
                </div>
                <button
                  class="link-button danger"
                  type="button"
                  disabled={busy || removing || inQueue(model)}
                  title={inQueue(model) ? IN_QUEUE : undefined}
                  aria-label={`Remove ${displayName(model)}`}
                  on:click={(event) => void askRemove(model, event)}>Remove</button
                >
              </div>
            {:else}
              {@render catalogRow(model, false)}
            {/if}
          {/each}
          {#if strictFaithfulRows.length}
            <div class="list-head">
              Strict faithful<span>non-inventing transformers · no added texture</span>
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
            {@const anyReflInstalled = reflectionShown.some((model) => model.installed)}
            {@const activeReflDl = reflectionShown
              .map((model) => downloadMap.get(model.model_id))
              .find(Boolean)}
            {@const activeReflErr = reflectionShown
              .map((model) => downloadErrors[model.model_id])
              .find(Boolean)}
            <div class="list-head">
              Reflections · Labs<span>{DEREFLECT_FAMILY.summary}</span>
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
                  {DEREFLECT_FAMILY.label}<small class="tech"
                    >{reflectionShown.length} quantisations</small
                  >
                </div>
                <div class="role">{DEREFLECT_FAMILY.summary}</div>
                <div class="quant-strip" aria-hidden="true">
                  {#each sortedRefl as member (member.model_id)}
                    {@const heavyRefl =
                      dereflectSizeFit(member, snapshot.capabilities, reflectionDevice) ===
                      'too_heavy'}
                    <!-- svelte-ignore a11y_click_events_have_key_events -->
                    <!-- svelte-ignore a11y_no_static_element_interactions -->
                    <span
                      class="quant-chip"
                      class:active={(isReflSelected && repRefl.model_id === member.model_id) ||
                        reflectionChosen?.model_id === member.model_id}
                      class:installed={member.installed}
                      class:dimmed={heavyRefl}
                      title={`${dereflectSizeName(member, reflectionSizes)} · ${dereflectTech(member)} · ${dereflectDownload(member)}`}
                      on:click|stopPropagation={() => selectRow(member)}
                      >{dereflectTech(member)}</span
                    >
                  {/each}
                </div>
                <div class="pills">
                  <span class="pill labs">Labs</span><span class="pill">{repRefl.license_name}</span
                  >{#if reflectionChosen}<span class="pill quick">Chosen</span>{/if}
                </div>
              </div>
              {@render timeCellView(reflectionEstimate(repRefl)?.cell)}
              <div class="right">
                <b>{familySizeRange(reflectionShown)}</b>{#if activeReflDl}<span
                    class:downloading={activeReflDl.status === 'downloading'}
                    >{activeReflDl.status === 'queued' ? 'Waiting' : 'Downloading'}</span
                  >{:else if activeReflErr}<span class="error">Failed</span
                  >{:else if anyReflInstalled}<span class="ok">Installed</span>{:else}<span
                    class="quant-pick-hint">Pick quantisation</span
                  >{/if}
              </div>
            </button>
          {/if}
          {#if (group === 'job' ? jobBundleFamilies : group === 'photos' ? listedBundleFamilies : []).length}
            <div class="list-head">
              <div class="label-with-tip">
                {GENERATIVE_HEAD}<HelpTip label="Generative" text={GENERATIVE_TIP} />
              </div>
              <span>{GENERATIVE_BLURB}</span>
            </div>
            {#each group === 'job' ? jobBundleFamilies : listedBundleFamilies as family (family.id)}
              {@render videoFamilyRow(family)}
            {/each}
          {/if}
          {#if group === 'job' && jobVideoFamilies.length}
            <div class="list-head">
              <div class="label-with-tip">
                Several frames at once · Labs<HelpTip
                  label="Several frames at once"
                  text={SEVERAL_FRAMES_TIP}
                />
              </div>
              <span>use neighbouring frames · much slower</span>
            </div>
            {#each jobVideoFamilies as family (family.id)}
              {@render videoFamilyRow(family)}
            {/each}
          {/if}
          {#if legacyRows.length}
            <div class="list-head">
              Legacy<span>older checkpoints kept for compatibility</span>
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
                  <div class="role">{videoModelSummary(model)}</div>
                </button>
                <div class="right">
                  <b>{formatBytes(model.total_size_bytes)}</b><span class="ok">Verified</span>
                </div>
                <button
                  class="link-button danger"
                  type="button"
                  disabled={busy || removing || inQueue(model)}
                  title={inQueue(model) ? IN_QUEUE : undefined}
                  aria-label={`Remove ${model.name}`}
                  on:click={(event) => void askRemove(model, event)}>Remove</button
                >
              </div>
            {/each}
            {#each installedVideoModels as model (model.model_id)}
              <div
                class="row installed-row"
                class:selected={selectedVideo?.model_id === model.model_id}
              >
                <button class="row-select" type="button" on:click={() => selectRow(model)}>
                  <div class="name">{model.name}</div>
                  <div class="role">Video · {videoEngineName(model.engine_kind)}</div>
                </button>
                <div class="right">
                  <b>{formatBytes(model.total_size_bytes)}</b><span class="ok">Verified</span>
                </div>
                <button
                  class="link-button danger"
                  type="button"
                  disabled={busy || removing || inQueue(model)}
                  title={inQueue(model) ? IN_QUEUE : undefined}
                  aria-label={`Remove ${model.name}`}
                  on:click={(event) => void askRemove(model, event)}>Remove</button
                >
              </div>
            {/each}
            {#each installedInterpolationModels as model (model.model_id)}
              <div
                class="row installed-row"
                class:selected={selectedInterpolation?.model_id === model.model_id}
              >
                <button class="row-select" type="button" on:click={() => selectRow(model)}>
                  <div class="name">{model.name}</div>
                  <div class="role">Frame interpolation</div>
                </button>
                <div class="right">
                  <b>{formatBytes(model.total_size_bytes)}</b><span class="ok">Verified</span>
                </div>
                <button
                  class="link-button danger"
                  type="button"
                  disabled={busy || removing || inQueue(model)}
                  title={inQueue(model) ? IN_QUEUE : undefined}
                  aria-label={`Remove ${model.name}`}
                  on:click={(event) => void askRemove(model, event)}>Remove</button
                >
              </div>
            {/each}
            {#each installedAudioModels as model (model.model_id)}
              <div
                class="row installed-row"
                class:selected={selectedAudio?.model_id === model.model_id}
              >
                <button class="row-select" type="button" on:click={() => selectRow(model)}>
                  <div class="name">{model.name}</div>
                  <div class="role">{model.summary ? `Audio · ${model.summary}` : 'Audio'}</div>
                </button>
                <div class="right">
                  <b>{formatBytes(model.total_size_bytes)}</b><span class="ok">Verified</span>
                </div>
                <button
                  class="link-button danger"
                  type="button"
                  disabled={busy || removing || inQueue(model)}
                  title={inQueue(model) ? IN_QUEUE : undefined}
                  aria-label={`Remove ${model.name}`}
                  on:click={(event) => void askRemove(model, event)}>Remove</button
                >
              </div>
            {/each}
            {#each installedEditModels as model (model.model_id)}
              <div
                class="row installed-row"
                class:selected={selectedEdit?.model_id === model.model_id}
              >
                <button class="row-select" type="button" on:click={() => selectRow(model)}>
                  <div class="name">
                    {model.kind === 'speed_addon' ? editAddonName(model) : model.name}
                  </div>
                  <div class="role">
                    {model.kind === 'step_model'
                      ? `Removes reflections · ${model.files.length} files`
                      : model.kind
                        ? 'Edit with a prompt · Lightning add-on'
                        : `Edit with a prompt · ${model.files.length} components`}
                  </div>
                </button>
                <div class="right">
                  <b>{formatBytes(model.total_size_bytes)}</b><span class="ok">Verified</span>
                </div>
                <button
                  class="link-button danger"
                  type="button"
                  disabled={busy || removing || inQueue(model)}
                  title={inQueue(model) ? IN_QUEUE : undefined}
                  aria-label={`Remove ${model.name}`}
                  on:click={(event) => void askRemove(model, event)}>Remove</button
                >
              </div>
            {/each}
          {/if}
          {#if !hasAvailableInGroup && !soonRows.length}
            <EmptyState
              class="library-empty"
              title="No models match"
              line="Nothing verified is listed here yet. Import your own file, or suggest a model on the project page."
            />
          {/if}
          {@render soonSection(soonRows)}
        {/if}
      </section>

      <aside class="detail" aria-label="Model details">
        {#snippet exampleOf(subject: ExampleSubject)}
          {@const choice = exampleChoice(subject, examplePool)}
          {#if choice}
            <ModelExample
              example={choice.example}
              caption={exampleCaption(choice, models)}
              modelLabel={choice.maker ?? subject.label}
              partner={choice.borrowed ? undefined : examplePartner(subject, examplePool)}
              openSource={openExampleSource}
            />
          {/if}
        {/snippet}
        {#snippet estFact(est: BundleEstimate | undefined)}
          <div>
            <dt>Time here</dt>
            <dd title={est ? (est.cell.title ?? est.job) : undefined}>
              {#if est}{est.cell.text}<small>{est.job}</small>{:else}No time yet{/if}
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
            <dt>License</dt>
            <dd>
              <button class="link-button" type="button" on:click={() => void openLicense(modelId)}
                >{licenseName} ↗</button
              >
            </dd>
          </div>
          <div>
            <dt>Source</dt>
            <dd class="source-value">
              {#if author}
                <button
                  class="link-button"
                  type="button"
                  title={sourceUrl}
                  aria-label={`${author} · model source`}
                  on:click={() => void openSource(modelId)}
                  >{author}<span class="source-link">{' · model source ↗'}</span></button
                >
              {:else}
                <button
                  class="link-button"
                  type="button"
                  title={sourceUrl}
                  on:click={() => void openSource(modelId)}>Model source ↗</button
                >
              {/if}
            </dd>
          </div>
        {/snippet}
        {#snippet integrityAndRights(commercialText: string, commercialTip?: string)}
          <div>
            <dt>Integrity</dt>
            <dd>SHA-256 checked before use</dd>
          </div>
          <div style={commercialTip ? 'position: relative' : undefined}>
            <dt class:label-with-tip={Boolean(commercialTip)}>
              Commercial use{#if commercialTip}<HelpTip
                  label="Commercial use"
                  text={commercialTip}
                />{/if}
            </dt>
            <dd class:rights-value={Boolean(commercialTip)}>{commercialText}</dd>
          </div>
        {/snippet}
        {#snippet removeAction(model: RemovableModel, warning: string, confirmNote = '')}
          {#if confirmingRemoveId === model.model_id}
            <p class="recipe-question">
              <b>Remove {removeHeadingName(model)}?</b>
              <span
                >{warning ||
                  confirmNote ||
                  `You can download it again later (${formatBytes(modelSizeBytes(model))}).`}</span
              >
            </p>
            <div class="pair">
              <button
                class="button danger"
                type="button"
                disabled={busy || removing}
                on:click={() => void confirmRemove(model)}>Remove</button
              >
              <button
                bind:this={cancelRemoveBtn}
                class="button"
                type="button"
                disabled={busy || removing}
                on:click={cancelRemove}>Cancel</button
              >
            </div>
          {:else}
            <button
              class="button danger"
              type="button"
              disabled={busy || removing || inQueue(model)}
              title={inQueue(model) ? IN_QUEUE : undefined}
              on:click={(event) => void askRemove(model, event)}>Remove from this computer</button
            >
            {#if warning}
              <p class="inline-warning">{warning}</p>
            {/if}
          {/if}
        {/snippet}
        {#if context.slot === 'try'}
          <div class="trial-summary">
            <h3>{trialIds.length === 1 ? '1 model picked' : `${trialIds.length} models picked`}</h3>
            <p>
              Each runs the full image with your current settings ({keptTrialSettings(settings)}).
            </p>
            {#if trialIds.length && trialEstimates.length === trialIds.length}
              {#if trialAnswer}
                {@const text = timeText(trialAnswer, { form: 'line' })}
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
                        ><span aria-hidden="true"
                          >{text.text}{text.label ? ` · ${text.label}` : ''} in total</span
                        ><span class="visually-hidden">{text.spoken} in total</span></span
                      ><span id="trial-estimate-description" class="visually-hidden"
                        >{text.title}</span
                      >{/if}
                    <ImproveEstimate
                      estimate={trialAnswer}
                      scope={trialScope}
                      progress={snapshot.runtime.speed_probe}
                      {busy}
                      modelName={(id) => modelLabel(id)}
                    />
                  </div>
                {:else}<p title={text.title} aria-describedby="trial-estimate-description">
                    <span aria-hidden="true"
                      >{text.text}{text.label ? ` · ${text.label}` : ''} in total</span
                    ><span class="visually-hidden">{text.spoken} in total</span><span
                      id="trial-estimate-description"
                      class="visually-hidden">{text.title}</span
                    >
                  </p>{/if}
              {:else}<p>{trialTime(trialEstimates)}</p>{/if}
            {/if}
            <p>
              {trialIds.length || 'No'} new file{trialIds.length === 1 ? '' : 's'} in
              <span class="path-text"
                >{trialBase?.output_directory || 'the LocalSR output folder'}</span
              >, named by model.
            </p>
            <button
              class="button"
              type="button"
              disabled={trialBusy || runningTrials || trialIds.length < 2 || trialIds.length > 4}
              on:click={() => void startTrials()}
              >{runningTrials
                ? 'Queueing…'
                : `Run ${trialIds.length} model${trialIds.length === 1 ? '' : 's'}`}</button
            >
            <p>Pick 2 to 4. Results appear under Showing in the preview.</p>
            {#if estimateError}<InlineMessage
                tone="warning"
                message={`Run time estimate unavailable: ${estimateError}`}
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
              <h3>{soonTitle}</h3>
              <span class="pill soon">Soon</span>
            </div>
            {#if soonRoleText}<div class="role" title={soonRoleText}>{soonRoleText}</div>{/if}
          </div>
          {#if soonDesc}<p class="model-description">{soonDesc}</p>{/if}
          <dl class="kv">
            <div style="position: relative">
              <dt class="label-with-tip">
                Status<HelpTip label="Status" text={COMING_SOON_TIP} />
              </dt>
              <dd>Coming soon</dd>
            </div>
            {#if soonLic}
              <div>
                <dt>License</dt>
                <dd>{soonLic}</dd>
              </div>
            {/if}
            {#if soonSize}
              <div>
                <dt>Size</dt>
                <dd>about {formatBytes(soonSize)}</dd>
              </div>
            {/if}
            <div>
              <dt>By</dt>
              <dd>{soonAuthor(selectedSoon)}</dd>
            </div>
          </dl>
        {:else if selectedVideo && group !== 'own'}
          <div>
            <h3>{selectedVideo.name}</h3>
            <div class="role">
              {selectedVideo.author} · {selectedIsBundle
                ? `${selectedVideo.files.length} files`
                : selectedVideo.license_name}
            </div>
          </div>
          {@render sizesOfModel()}
          {@render exampleOf(subjectOfVideo(selectedVideo))}
          <p class="model-description">{selectedVideo.description}</p>
          {@const videoEst = bundleOrVideoEstimate(selectedVideo)}
          {#if selectedIsBundle}
            {@const missingPhotoBytes = selectedSizeMissingBytes(
              selectedVideo.model_id,
              selectedVideo.total_size_bytes,
            )}
            <dl class="facts">
              {#if !photoUnavailable[selectedVideo.model_id]}{@render estFact(videoEst)}{/if}
              <div>
                <dt>Download</dt>
                <dd>
                  {selectedVideo.installed ? 'Installed' : formatBytes(missingPhotoBytes)}
                </dd>
              </div>
              {#if !selectedVideo.installed && missingPhotoBytes > 0 && missingPhotoBytes < selectedVideo.total_size_bytes}
                <div>
                  <dt>Total size</dt>
                  <dd>{formatBytes(selectedVideo.total_size_bytes)}</dd>
                </div>
              {/if}
              <div>
                <dt>Needs</dt>
                <dd>{photoModelRequirement(selectedVideo, settings.device_id)}</dd>
              </div>
              <div>
                <dt>Scale</dt>
                <dd>
                  {(selectedVideo.scales ?? [])
                    .map((scale) => (scale === 1 ? 'Same size' : `${scale}×`))
                    .join(', ')}
                </dd>
              </div>
              {#if selectedVideo.parameters?.includes('creativity')}
                <div>
                  <dt>Creativity</dt>
                  <dd>Three stops</dd>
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
                {timeText(null, { form: 'cell', deviceName: device?.name }).title}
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
                <dt>Download</dt>
                <dd>
                  {selectedVideo.installed ? 'Installed' : formatBytes(missingVideoBytes)}
                </dd>
              </div>
              {#if !selectedVideo.installed && missingVideoBytes > 0 && missingVideoBytes < selectedVideo.total_size_bytes}
                <div>
                  <dt>Total size</dt>
                  <dd>{formatBytes(selectedVideo.total_size_bytes)}</dd>
                </div>
              {/if}
              {#if formatFactMemory(selectedVideo)}
                <div>
                  <dt>Memory</dt>
                  <dd>{formatFactMemory(selectedVideo)}</dd>
                </div>
              {/if}
              <div>
                <dt>Engine</dt>
                <dd>{videoEngineName(selectedVideo.engine_kind)}</dd>
              </div>
              <div>
                <dt>Works on</dt>
                <dd>{selectedVideo.temporal_window} frames at once</dd>
              </div>
            </dl>
            {#if videoUnavailable[selectedVideo.model_id]}
              <div class="fit">
                <i aria-hidden="true" class="warn"></i>{videoUnavailable[selectedVideo.model_id]
                  ?.reason}
              </div>
              {#if selectedVideo.engine_kind === 'flashvsr' && snapshot.engines?.mlx_component?.available && !snapshot.engines.mlx_component.installed}
                {@const mlx = snapshot.engines.mlx_component}
                {@const mlxBusy = mlx.stage === 'downloading' || mlx.stage === 'installing'}
                <div class="actions">
                  <button
                    class="button"
                    type="button"
                    disabled={busy || mlxBusy}
                    on:click={() => void installMlxComponent()}
                    >{mlxBusy
                      ? mlx.stage === 'installing'
                        ? 'Installing MLX runtime…'
                        : `Downloading MLX runtime (${mlx.total > 0 ? Math.round((mlx.downloaded / mlx.total) * 100) : 0}%)…`
                      : `Download MLX runtime${mlx.size > 0 ? ` (${formatBytes(mlx.size)})` : ''}`}</button
                  >
                </div>
              {/if}
            {:else if videoEst}
              <p class="time-basis">{videoEst.basisText}</p>
              {@render improveModel(selectedVideo.model_id)}
            {:else if hostTimes.has(selectedVideo.model_id)}
              <p class="time-basis">
                {timeText(null, { form: 'cell', deviceName: device?.name }).title}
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
                      >{part.license_name} · {part.holder} ↗</button
                    >
                  </dd>
                </div>
              {/each}
              <div>
                <dt>Source</dt>
                <dd class="source-value">
                  <button
                    class="link-button"
                    type="button"
                    title={selectedVideo.source_url}
                    aria-label={`${selectedVideo.author} · model source`}
                    on:click={() => void openSource(selectedVideo.model_id)}
                    >{selectedVideo.author}<span class="source-link">{' · model source ↗'}</span
                    ></button
                  >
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
                <dt>File</dt>
                <dd><FileName name={selectedVideo.files[0].filename} /></dd>
              </div>
            {:else if selectedVideo.files.length > 1}
              <div>
                <dt>Files</dt>
                <dd>{selectedVideo.files.length} files</dd>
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
          {@const videoTooHeavy = Boolean(videoUnavail?.tag.startsWith('Needs '))}
          <div class="actions pin-main">
            {#if selectedVideo.installed}
              <div class="installed-badge">✓ Installed · integrity checked before use</div>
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
                  class="button primary"
                  type="button"
                  disabled={busy || Boolean(dl) || (Boolean(videoUnavail) && !videoTooHeavy)}
                  title={videoTooHeavy ? TOO_HEAVY_DOWNLOAD_TITLE : undefined}
                  on:click={() => void download(selectedVideo)}
                  >{downloadButtonLabel(dl, missingBytes)}</button
                >
              {/if}
              {#if selectedIsBundle && !isComingSoon(selectedVideo)}
                {#if context.slot === 'primary' && (context.task === 'upscale' || context.task === 'denoise') && jobBundles.some((item) => item.model_id === selectedVideo?.model_id)}
                  <button
                    class="button"
                    type="button"
                    disabled={busy || Boolean(photoUnavailable[selectedVideo.model_id])}
                    title={photoUnavailable[selectedVideo.model_id]?.reason}
                    on:click={() => usePhotoForJob(selectedVideo)}>Use for this job</button
                  >
                  {#if tryOnPhoto && tryOnFix === 'upscale'}
                    {@const bundleTryTitle = !tryOnPhotoOpen
                      ? 'Open a photo first.'
                      : !selectedVideo.installed
                        ? 'Download the model first.'
                        : undefined}
                    <button
                      class="button"
                      type="button"
                      disabled={busy ||
                        Boolean(bundleTryTitle) ||
                        Boolean(photoUnavailable[selectedVideo.model_id])}
                      title={bundleTryTitle ?? photoUnavailable[selectedVideo.model_id]?.reason}
                      on:click={() => tryOnPhoto?.(selectedVideo, tryOnFix)}>{tryOnLabel}</button
                    >
                  {/if}
                {/if}
              {:else if context.slot === 'primary' && context.task === 'video' && !restoring && !isComingSoon(selectedVideo)}
                <button
                  class="button"
                  type="button"
                  disabled={busy || Boolean(videoUnavailable[selectedVideo.model_id])}
                  title={videoUnavailable[selectedVideo.model_id]?.reason}
                  on:click={() => useVideoForJob(selectedVideo)}>Use for this job</button
                >
              {/if}
            </div>
            {#if selectedVideo.installed}
              {@render removeAction(
                selectedVideo,
                '',
                selectedVideo.model_id === chosenPhotoId ||
                  (settings.task === 'video' &&
                    selectedVideo.model_id === settings.selected_video_model_id)
                  ? `The current setup uses this model. Removing it means downloading ${formatBytes(selectedVideo.total_size_bytes)} again.`
                  : '',
              )}
            {/if}
          </div>
        {:else if selectedInterpolation && group !== 'own'}
          <div>
            <h3>{selectedInterpolation.name}</h3>
            <div class="role">
              {selectedInterpolation.author} · {selectedInterpolation.license_name}
            </div>
          </div>
          {@render exampleOf(subjectOfVideo(selectedInterpolation))}
          <p class="model-description">{selectedInterpolation.description}</p>
          {@const interpolationEst = interpolationEstimate(selectedInterpolation)}
          <dl class="facts">
            {@render estFact(interpolationEst)}
            <div>
              <dt>Download</dt>
              <dd>{formatBytes(selectedInterpolation.total_size_bytes)}</dd>
            </div>
            {#if formatFactMemory(selectedInterpolation)}
              <div>
                <dt>Memory</dt>
                <dd>{formatFactMemory(selectedInterpolation)}</dd>
              </div>
            {/if}
            <div>
              <dt>Works on</dt>
              <dd>{selectedInterpolation.temporal_window} frames at once</dd>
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
                <dt>File</dt>
                <dd><FileName name={selectedInterpolation.files[0].filename} /></dd>
              </div>
            {:else if selectedInterpolation.files.length > 1}
              <div>
                <dt>Files</dt>
                <dd>{selectedInterpolation.files.length} files</dd>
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
                  >{downloadButtonLabel(dl, selectedInterpolation.total_size_bytes)}</button
                >
              </div>
            {:else}
              <div class="installed-badge">✓ Installed · integrity checked before use</div>
              {@render removeAction(selectedInterpolation, '')}
            {/if}
          </div>
        {:else if selectedAudio && group !== 'own'}
          <div>
            <h3>{selectedAudio.name}</h3>
            <div class="role">
              {[selectedAudio.author, selectedAudio.summary].filter(Boolean).join(' · ')}
            </div>
          </div>
          <p class="model-description">{selectedAudio.description}</p>
          <dl class="facts">
            <div>
              <dt>Download</dt>
              <dd>{formatBytes(selectedAudio.total_size_bytes)}</dd>
            </div>
            <div>
              <dt>Memory while running</dt>
              <dd>about 100 MB</dd>
            </div>
            <div>
              <dt>Runs on</dt>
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
                <dt>File</dt>
                <dd><FileName name={selectedAudio.files[0].filename} /></dd>
              </div>
            {:else if selectedAudio.files.length > 1}
              <div>
                <dt>Files</dt>
                <dd>{selectedAudio.files.length} files</dd>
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
                  >{downloadButtonLabel(dl, selectedAudio.total_size_bytes)}</button
                >
              </div>
            {:else}
              <div class="installed-badge">✓ Installed · integrity checked before use</div>
              {@render removeAction(selectedAudio, '')}
            {/if}
          </div>
        {:else if selectedEdit && group !== 'own'}
          {@const isReflection = selectedEdit.kind === 'step_model'}
          {@const fit = isReflection
            ? dereflectSizeFit(selectedEdit, snapshot.capabilities, reflectionDevice)
            : editFit(selectedEdit)}
          {@const isCustomEdit = selectedEdit.model_id === '__custom__'}
          {@const isAddon = selectedEdit.kind === 'speed_addon'}
          {@const memory = editPreviews?.find((entry) => entry.model_id === selectedEdit.model_id)}
          {@const timed = !isCustomEdit && fit !== 'too_heavy'}
          {@const editEst = !timed
            ? undefined
            : isReflection
              ? reflectionEstimate(selectedEdit)
              : editEstimate(selectedEdit, isAddon ? 'lightning' : 'full')}
          <div>
            <h3>
              {isCustomEdit
                ? editFamilyLabel(selectedEdit.family)
                : isAddon
                  ? editAddonName(selectedEdit)
                  : selectedEdit.name}
            </h3>
            <div class="role">
              {#if isReflection}Removes reflections · {selectedEdit.files.length} files{:else if isAddon}{editFamilyLabel(
                  selectedEdit.family,
                )} · add-on{:else}{editFamilyLabel(selectedEdit.family)} · {selectedEdit.files
                  .length} components{/if}
            </div>
            {#if isReflection || selectedEdit.support_tier === 'labs'}<div class="pills">
                <span class="pill labs">Labs</span>
              </div>{/if}
          </div>
          {@render sizesOfModel()}
          {#if !isCustomEdit}{@render exampleOf(subjectOfEdit(selectedEdit, reflectionSizes))}{/if}
          <p class="model-description">
            {#if isReflection}
              Removes reflections from photos taken through glass, for the Reflections fix.
              WindowSeat is an add-on by its authors for Qwen Image Edit 2509; LocalSR merged the
              two and made three sizes of the result. It works without a prompt. Small may remove
              strong reflections only partly.
            {:else if isAddon}
              Lets {editFamilyLabel(selectedEdit.family)} finish an edit in {selectedEdit.default_steps}
              steps in place of 40 when Lightning is on. One file serves every size of the model.
            {:else if isCustomEdit}
              {editFamilySummary(selectedEdit.family)}. Local files stay where they are, and the
              memory check uses their real sizes.
            {:else}
              {editFamilySummary(selectedEdit.family)}. {editVariantName(selectedEdit)} size: smaller
              sizes download faster and need less memory, but can lose some edit fidelity.
            {/if}
          </p>
          <dl class="facts">
            {#if timed}{@render estFact(editEst)}{/if}
            <div>
              <dt>{isCustomEdit ? 'Size' : 'Download'}</dt>
              <dd>{formatBytes(selectedEdit.total_size_bytes)}</dd>
            </div>
            {#if isAddon}
              <div>
                <dt>Steps</dt>
                <dd>{selectedEdit.default_steps}</dd>
              </div>
            {:else}
              <div>
                <dt>Needs</dt>
                <dd>
                  {editNeedsFact(selectedEdit)}
                </dd>
              </div>
              {#if !isReflection}<div>
                  <dt>{editPreviews ? 'Edit size' : 'Largest edit here'}</dt>
                  <dd>{editLimit ? `${editLimit} px` : '—'}</dd>
                </div>{/if}
            {/if}
          </dl>
          {#if editPreviews && !isReflection && !isAddon}
            <div class="fit">
              <i class:warn={!memory?.plan}></i>
              {#if memory?.plan}
                {EDIT_FIT_LABELS.runs} · {memory.device === 'cpu'
                  ? 'CPU · slower'
                  : (snapshot.capabilities.devices.find((device) => device.id === memory.device)
                      ?.name ?? editRuntimeLabel(editGpu, selectedEdit))}
              {:else}
                {memory?.message || 'Can’t check memory. Use Fix.'}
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
              <i
                class:warn={fit !== 'runs' || Boolean(sysState?.exceedsAvailable) || systemTooHeavy}
              ></i>{#if systemTooHeavy}
                Too heavy for this computer · {editHardwareLabel(
                  snapshot.capabilities,
                  editGpu,
                  selectedEdit,
                  'system',
                )} (needs about {sysState?.neededGb} GB of system memory)
              {:else if overMinimum && sysState?.exceedsAvailable}
                Larger than this GPU · about {sysState.availableGbText} GB of system memory free right
                now
              {:else if overMinimum}
                Larger than this GPU · needs {need.gb} GB of GPU memory, the card has {cardGb} GB
              {:else if (fit === 'runs' || fit === 'heavy') && sysState?.exceedsAvailable}
                {EDIT_FIT_LABELS[fit]} · needs about {sysState.neededGb} GB of system memory, about {sysState.availableGbText}
                GB free right now
              {:else}
                {EDIT_FIT_LABELS[fit]} · {editHardwareLabel(
                  snapshot.capabilities,
                  editGpu,
                  selectedEdit,
                  needWhere,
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
                      <b>Lightning 4-step mode</b>
                      <small class="tech">Lightning LoRA</small>
                      <span class="addon-toggle-size"
                        >{formatBytes(familyAddon.total_size_bytes)}</span
                      >
                    </span>
                    <span class="addon-toggle-desc">
                      Finishes Lightning edits in {familyAddon.default_steps} steps instead of {selectedEdit.default_steps}.
                      One add-on works with every quantisation of {editFamilyLabel(
                        selectedEdit.family,
                      )}.
                    </span>
                  </span>
                </label>
                {#if addonErr}<InlineMessage raw={addonErr} context={modelLine(familyAddon)} />{/if}
                <div class="addon-toggle-actions">
                  {#if familyAddon.installed}
                    <span class="ok">✓ Installed</span>
                    <button
                      type="button"
                      class="link-button"
                      disabled={busy || removing || inQueue(familyAddon)}
                      title={inQueue(familyAddon) ? IN_QUEUE : undefined}
                      on:click={(event) => void askRemove(familyAddon, event)}>Remove add-on</button
                    >
                  {:else if addonDl}
                    <span class="downloading"
                      >{addonDl.status === 'queued'
                        ? 'Waiting…'
                        : `Downloading ${Math.round(addonDl.progress)}%`}</span
                    >
                    <button
                      type="button"
                      class="link-button"
                      on:click={() => void cancelDownload(familyAddon.model_id)}>Cancel</button
                    >
                  {:else}
                    <span class="addon-toggle-note"
                      >Downloads automatically on first Lightning edit</span
                    >
                    <button
                      type="button"
                      class="button compact"
                      disabled={busy}
                      on:click={() => void download(familyAddon)}
                      >Download {formatBytes(familyAddon.total_size_bytes)}</button
                    >
                  {/if}
                </div>
              </div>
            {/if}
          {/if}

          <dl class="kv">
            {#if isCustomEdit}
              <div>
                <dt>License</dt>
                <dd>Your own file</dd>
              </div>
              <div>
                <dt>Source</dt>
                <dd>Your own file</dd>
              </div>
              <div>
                <dt>Format</dt>
                <dd>Custom · {selectedEdit.files.length} files</dd>
              </div>
              <div>
                <dt>Runtime</dt>
                <dd>stable-diffusion.cpp · {editRuntimeLabel(editGpu, selectedEdit)}</dd>
              </div>
              <div>
                <dt>Storage</dt>
                <dd>Kept in place</dd>
              </div>
            {:else}
              {@render licenseAndSource(
                selectedEdit.model_id,
                selectedEdit.license_name,
                selectedEdit.author ?? '',
                selectedEdit.source_url,
              )}
              <div>
                <dt>Format</dt>
                <dd>
                  {#if isAddon}LoRA · safetensors · {selectedEdit.files.length} file{selectedEdit
                      .files.length === 1
                      ? ''
                      : 's'}{:else if isReflection}GGUF {dereflectTech(selectedEdit)} · {selectedEdit
                      .files.length} files{:else}GGUF {selectedEdit.quantization} · {selectedEdit
                      .files.length} files{/if}
                </dd>
              </div>
              {#if !isAddon && !isReflection}<div>
                  <dt>Runtime</dt>
                  <dd>stable-diffusion.cpp · {editRuntimeLabel(editGpu, selectedEdit)}</dd>
                </div>{/if}
              {@render integrityAndRights(
                selectedEdit.terms_acceptance_required
                  ? selectedEdit.family === 'flux-3-image-klein'
                    ? 'Non-commercial distribution · commercial outputs under US$5M rev · review terms'
                    : `${selectedEdit.license_name} · review the terms`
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
              This FLUX Model is licensed by Black Forest Labs Inc. under the FLUX Kommunity
              License. Copyright Black Forest Labs Inc. IN NO EVENT SHALL BLACK FOREST LABS INC. BE
              LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT,
              TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH USE OF THIS MODEL.
            </p>
          {/if}
          <div class="actions pin-main">
            {#if isCustomEdit}
              {#if selectedEdit.installed}
                <div class="installed-badge">✓ Ready · files stay in place</div>
              {:else}
                <InlineMessage
                  message="One or more files are missing. Choose them again."
                  context={modelLine(selectedEdit)}
                />
              {/if}
              <div class="pinned">
                {#if context.slot === 'edit' || context.task === 'edit'}
                  <button
                    class="button primary"
                    type="button"
                    disabled={busy || !selectedEdit.installed || editCannotUse(selectedEdit)}
                    on:click={() => useEditModel(selectedEdit)}>Use for this job</button
                  >
                {/if}
                <button class="button" type="button" disabled={busy} on:click={openCustomEdit}
                  >Choose files…</button
                >
              </div>
            {:else}
              {#if selectedEdit.installed}
                <div class="installed-badge">✓ Installed · integrity checked before use</div>
              {/if}
              <div class="pinned">
                {#if !selectedEdit.installed && !isComingSoon(selectedEdit)}
                  {@const dl = downloadMap.get(selectedEdit.model_id)}
                  {@const dlError = downloadErrors[selectedEdit.model_id]}
                  {#if selectedEdit.terms_acceptance_required}
                    <label class="terms"
                      ><input type="checkbox" bind:checked={termsAccepted} /> I reviewed the {selectedEdit.license_name}
                      {selectedEdit.family === 'flux-3-image-klein'
                        ? 'and Acceptable Use Policy'
                        : 'terms'} and accept them.</label
                    >
                  {/if}
                  {#if dlError}<InlineMessage
                      raw={dlError}
                      context={modelLine(selectedEdit)}
                    />{/if}
                  {@const editTooHeavy = isReflection
                    ? fit === 'too_heavy'
                    : editCannotUse(selectedEdit)}
                  <button
                    class="button primary"
                    type="button"
                    disabled={busy ||
                      Boolean(dl) ||
                      (Boolean(editPreviews) && !isAddon && !isReflection && !memory?.plan) ||
                      (selectedEdit.terms_acceptance_required && !termsAccepted)}
                    title={editTooHeavy ? TOO_HEAVY_DOWNLOAD_TITLE : undefined}
                    on:click={() => void download(selectedEdit, termsAccepted)}
                    >{downloadButtonLabel(
                      dl,
                      selectedSizeMissingBytes(
                        selectedEdit.model_id,
                        selectedEdit.total_size_bytes,
                      ),
                    )}</button
                  >
                {/if}
                {#if !isAddon && !isReflection && (context.slot === 'edit' || context.task === 'edit') && !isComingSoon(selectedEdit)}
                  <button
                    class="button"
                    type="button"
                    disabled={busy || editCannotUse(selectedEdit)}
                    title={editCannotUse(selectedEdit) ? 'Too heavy for this computer.' : undefined}
                    on:click={() => useEditModel(selectedEdit)}>Use for this job</button
                  >
                {/if}
              </div>
              {#if selectedEdit.installed}
                {@const editWarning =
                  isAddon && quickApplies && chosenAddon?.model_id === selectedEdit.model_id
                    ? `Lightning uses this file. Removing it means downloading ${formatBytes(
                        selectedEdit.total_size_bytes,
                      )} again.`
                    : isReflection && reflectionChosen?.model_id === selectedEdit.model_id
                      ? `Reflections uses this model. Removing it means downloading ${dereflectDownload(
                          selectedEdit,
                        )} again.`
                      : ''}
                {@render removeAction(
                  selectedEdit,
                  editWarning,
                  !isAddon && !isReflection && settings.edit_model_id === selectedEdit.model_id
                    ? `Edit uses this model. Removing it means downloading ${formatBytes(selectedEdit.total_size_bytes)} again.`
                    : '',
                )}
              {/if}
            {/if}
          </div>
        {:else if group !== 'own' && selected}
          {@const rating = timeOf(selected)}
          {@const roleText = selected.role || selected.name}
          {@const line = fitLines.get(selected.model_id)}
          {@const leg = legacyInfo(selected.model_id)}
          {@const strict = strictFaithfulInfo(selected.model_id)}
          {@const total = line?.total_memory ? Math.round(line.total_memory / 1024 ** 3) : 0}
          <div class="title-block">
            <div class="title-line">
              <h3>{displayName(selected)}</h3>
              {#if strict}<span class="pill">Strict faithful</span>{/if}
              {#if leg}<span class="pill legacy">Legacy</span>{/if}
              {#if selected.support_tier === 'labs'}<span class="pill labs">Labs</span>{/if}
            </div>
            <div class="role" title={roleText}>{roleText}</div>
          </div>
          {@render exampleOf(subjectOfCatalog(selected))}
          <p class="model-description">{selected.description}</p>
          {#if strict}
            <p class="legacy-note">{strict.summary}</p>
          {:else if leg}
            <p class="legacy-note">
              Legacy — superseded by {leg.replacedBy}. {leg.reason}.
            </p>
          {/if}
          {@const finderText = stepFinderText(selectedStep)}
          <dl class="facts">
            {#if !selectedStep && fitOf(selected) !== 'too_heavy'}
              <div>
                <dt>Time here</dt>
                <dd title={rating.cell ? (rating.cell.title ?? rating.reference.job) : undefined}>
                  {#if rating.cell}{rating.cell.text}<small
                      >{rating.time?.perRun ? 'per photo' : rating.reference.job}</small
                    >{:else}No time yet{/if}
                </dd>
              </div>
            {/if}
            {#if !selectedStep}
              <div>
                <dt>Memory</dt>
                <dd>
                  {memoryLabel(selected)}{selected.vram_estimate_mb && total
                    ? ` of ${total} GB`
                    : ''}
                </dd>
              </div>
              <div>
                <dt>Scale</dt>
                <dd>×{selected.native_scale}</dd>
              </div>
            {/if}
            <div>
              <dt>Download</dt>
              <dd>{formatBytes(selected.size_bytes)}{finderText ? ` + ${finderText}` : ''}</dd>
            </div>
            {#if !selectedStep && accelerator(selected)}
              <div>
                <dt>Runs on</dt>
                <dd>{accelerator(selected)}</dd>
              </div>
            {/if}
            {#if selectedStep && rating.cell}
              <div>
                <dt>Time here</dt>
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
                ? timeText(hostTimes.get(selected.model_id), {
                    form: 'cell',
                    modelName: modelLabel,
                    deviceName: device?.name,
                  }).title
                : timeBasisText(
                    rating.time,
                    line?.unit ?? device?.name ?? 'this device',
                    modelLabel(rating.time?.anchor ?? ''),
                  )}{hostTimesSupported && ['DDColor', 'BiRefNet'].includes(selected.architecture)
                ? " The time does not depend on the photo's size."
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
                <dt>Architecture</dt>
                <dd>{selected.architecture} · Spandrel</dd>
              </div>
            {/if}
            <div>
              <dt>File</dt>
              <dd><FileName name={selected.filename} /></dd>
            </div>
            {@render integrityAndRights(commercialUseLabel(selected), commercialUseTip(selected))}
          </dl>
          {@const selectedTooHeavy = fitOf(selected) === 'too_heavy'}
          <div class="actions pin-main">
            {#if selected.installed}
              <div class="installed-badge">✓ Installed · integrity checked before use</div>
            {/if}
            <div class="pinned">
              {#if !selected.installed && selected.automated_download_allowed && !isComingSoon(selected)}
                {@const dl = downloadMap.get(selected.model_id)}
                {@const dlError = downloadErrors[selected.model_id]}
                {#if selected.terms_acceptance_required}
                  <label class="terms"
                    ><input type="checkbox" bind:checked={termsAccepted} /> I reviewed the model license
                    and restrictions.</label
                  >
                {/if}
                {#if dlError}<InlineMessage raw={dlError} context={modelLine(selected)} />{/if}
                <button
                  class="button primary"
                  type="button"
                  disabled={busy ||
                    Boolean(dl) ||
                    (selected.terms_acceptance_required && !termsAccepted)}
                  title={selectedTooHeavy ? TOO_HEAVY_DOWNLOAD_TITLE : undefined}
                  on:click={() => void download(selected, termsAccepted)}
                  >{downloadButtonLabel(dl, selected.size_bytes)}</button
                >
              {:else if !selected.installed && !isComingSoon(selected)}
                <label class="terms"
                  ><input type="checkbox" bind:checked={termsAccepted} /> I understand that the checkpoint
                  rights are unresolved and will provide a copy I am permitted to use.</label
                >
                <button
                  class="button"
                  type="button"
                  disabled={busy || !termsAccepted}
                  on:click={() => void importFile(selected, termsAccepted)}
                  >Choose externally downloaded checkpoint…</button
                >
              {/if}
              {#if fixing && !isComingSoon(selected)}
                {@const problem = fixing}
                <div class="pair">
                  {#if canUseForJob(selected) && rightsAllowPreset(selected)}
                    <button
                      class="button"
                      type="button"
                      disabled={busy || selectedTooHeavy}
                      title={selectedTooHeavy
                        ? (line?.text ?? 'Too heavy for this computer.')
                        : undefined}
                      on:click={() => rememberFix(selected, problem)}
                      >Use for {FIX_LABELS[problem]}{context.quality === 'quick'
                        ? ' · Quick'
                        : context.quality === 'best'
                          ? ' · Best'
                          : ''}</button
                    >
                    {#if tryOnPhoto && tryOnFix}
                      <button
                        class="button"
                        type="button"
                        disabled={busy || Boolean(tryOnTitle) || selectedTooHeavy}
                        title={tryOnTitle}
                        on:click={() => tryOnPhoto?.(selected, tryOnFix)}>{tryOnLabel}</button
                      >
                    {/if}
                  {/if}
                  {#if rememberedFix}
                    <button
                      class="link-button"
                      type="button"
                      disabled={busy}
                      on:click={() => forgetFix(problem)}>Back to the default</button
                    >
                  {/if}
                </div>
              {:else if canUseForJob(selected) && !isComingSoon(selected)}
                <div class="pair">
                  <button
                    class="button"
                    type="button"
                    disabled={busy || selectedTooHeavy}
                    title={selectedTooHeavy
                      ? (line?.text ?? 'Too heavy for this computer.')
                      : undefined}
                    on:click={() => useForJob(selected)}>Use for this job</button
                  >
                  {#if tryOnPhoto && tryOnFix}
                    <button
                      class="button"
                      type="button"
                      disabled={busy || Boolean(tryOnTitle) || selectedTooHeavy}
                      title={tryOnTitle}
                      on:click={() => tryOnPhoto?.(selected, tryOnFix)}>{tryOnLabel}</button
                    >
                  {/if}
                  {#if canPin(selected)}
                    <button
                      class="button"
                      type="button"
                      disabled={busy || selectedTooHeavy}
                      title={selectedTooHeavy
                        ? (line?.text ?? 'Too heavy for this computer.')
                        : undefined}
                      on:click={() => pin(selected, context.quality === 'quick' ? 'quick' : 'best')}
                      >Make my {context.quality === 'quick' ? 'Quick' : 'Best'} · {context.content ===
                      'illustration'
                        ? 'Illustration'
                        : 'Photo'}</button
                    >
                  {/if}
                </div>
              {/if}
            </div>
            {#if selected.installed}
              {@const catalogWarning =
                selected.model_id === quickId || selected.model_id === bestId
                  ? `${selected.model_id === bestId ? 'Best' : 'Quick'} uses this model. Removing it means the preset needs a ${formatBytes(selected.size_bytes)} download again.`
                  : selectedStep && selectedStepTicked
                    ? `${selectedStep.label} uses this model. Removing it means downloading ${formatBytes(selected.size_bytes)} again.`
                    : ''}
              {@render removeAction(
                selected,
                catalogWarning,
                selected.model_id === settings.selected_model_id
                  ? `The current setup uses this model. Removing it means downloading ${formatBytes(selected.size_bytes)} again.`
                  : '',
              )}
            {/if}
          </div>
        {:else if selectedOwn}
          <div>
            <h3>{selectedOwn.name}</h3>
            <div class="role">Your own file</div>
          </div>
          <p class="model-description">
            You are responsible for the model's licence. LocalSR does not download or share it, and
            your file stays where it is.
          </p>
          <dl class="kv">
            <div>
              <dt>License</dt>
              <dd>Your own file</dd>
            </div>
            <div>
              <dt>Source</dt>
              <dd>Your own file</dd>
            </div>
            <div>
              <dt>File</dt>
              <dd><FileName name={ownFileName(selectedOwn.path)} /></dd>
            </div>
            <div>
              <dt>Storage</dt>
              <dd>Kept in place</dd>
            </div>
          </dl>
        {:else if group !== 'own'}
          <p class="model-description">
            Select a model to see what it is for and where it comes from.
          </p>
        {/if}
      </aside>
    </div>
  </div>
</div>
