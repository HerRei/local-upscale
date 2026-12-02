<script lang="ts">
  import { onDestroy, tick } from 'svelte';
  import AmountSlider from './AmountSlider.svelte';
  import HelpTip from './HelpTip.svelte';
  import Popover from './Popover.svelte';
  import StepArea from './StepArea.svelte';
  import { revealInScroller } from './lib/revealInScroller';
  import { mayBeUnstable } from './lib/fixStages';
  import {
    DEREFLECT_FAMILY,
    DEREFLECT_FEATURE,
    DEREFLECT_STEP,
    dereflectChosen,
    dereflectDefault,
    dereflectDownload,
    dereflectMissing,
    dereflectFit,
    dereflectModels,
    dereflectNeed,
    dereflectNeeds,
    dereflectSizeFit,
    dereflectSizeName,
    dereflectStage,
  } from './lib/dereflect';
  import { EDIT_FIT_LABELS, editDevice } from './lib/editing';
  import {
    displayName,
    fitFor,
    FIT_LABELS,
    libraryModelsForTask,
    rightsAllowPreset,
  } from './lib/plan';
  import type { FixStageKind } from './lib/steps';
  import type { EnhancePanelActions } from './lib/enhancePanel';
  import {
    choiceShown,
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
    areasTitle,
    areasValue,
    marksTitle,
    marksValue,
    REMOVE_FEATURE,
    REMOVE_STEP,
    REPAIR_STEP,
    SETTING_ROWS,
    smoothingOf,
    smoothingStop,
    splitFixRows,
    STABILISE_STEP,
    STRENGTH_FEATURE,
    strengthOf,
    TEMPORAL_DEFAULT,
    TEMPORAL_FEATURE,
    TEMPORAL_STEP,
    withStrength,
    type FixRow,
    type MediaFacts,
  } from './lib/fixRows';
  import { formatBytes } from './lib/format';
  import { NO_AREAS, takesArea, type AreaFacts } from './lib/maskPaint';
  import { FINISH_ENGINE_REASON } from './lib/finishRows';
  import { repairModel, withStepStage } from './lib/stepRows';
  import type { PlanStage } from './lib/plan';
  import type { ChangedPick } from './lib/picks';
  import { pickerOptions } from './lib/modelPicker';
  import ModelPicker from './ModelPicker.svelte';
  import type {
    CapabilityInfo,
    CatalogModel,
    DeviceInfo,
    EditModel,
    FixKind,
    ModelDownloadStatus,
    StepStageSelection,
    UiSettings,
  } from './lib/types';

  export let settings: UiSettings;
  export let mediaKind: 'image' | 'video';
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
  export let paintArea: EnhancePanelActions['paintArea'] = () => {};
  export let clearArea: EnhancePanelActions['clearArea'] = () => {};
  export let moreOpen = false;
  /** The video is written in 10-bit: De-flicker and Colour work on 8-bit pictures and are off. */
  export let highDepth = false;
  /** A model chosen in a row's list for this job (a pick, nothing saved). */
  export let pickFixModel: EnhancePanelActions['pickFixModel'] = () => {};
  /** The model Quick or Best uses for a fix here, with the saved pins. */
  export let presetFixModel: (
    fix: Exclude<FixKind, 'faces'>,
    quality: 'quick' | 'best',
  ) => string | undefined = () => undefined;
  /** The models chosen for this job in a row's list that differ from the pressed preset's. */
  export let changedPicks: readonly ChangedPick[] = [];
  /** The pressed preset's name (`Quick`, `Best`) for the marked rows' titles. */
  export let qualityName = '';

  const STABILISE_FEATURE = 'video_stabilise';
  const REPAIR_FEATURE = 'image_repair';
  $: stabiliseEntry = (settings.step_stages ?? []).find(
    (selection) => selection.step === STABILISE_STEP,
  );
  $: storedSteps = (settings.step_stages ?? [])
    .map((selection) => selection.step)
    .filter(
      (step) =>
        step === STABILISE_STEP ||
        step === REPAIR_STEP ||
        step === REMOVE_STEP ||
        step === DEREFLECT_STEP ||
        step === LOWLIGHT_STEP ||
        step === TEMPORAL_STEP,
    );
  $: repairFill = repairModel(models, features);
  $: lowModel = lowLightModel(models);
  $: lowEntry = (settings.step_stages ?? []).find((selection) => selection.step === LOWLIGHT_STEP);
  $: lowListed = features.includes(LOWLIGHT_FEATURE);
  $: lowDevice = lowLightDevice(activeDevice, devices);
  $: lowFits = lowLightFits(lowModel, lowDevice);
  $: lowNeed = lowLightNeed(lowModel, lowDevice);
  $: lowMissing = Boolean(lowModel && !lowModel.installed && !downloadMap.has(lowModel.model_id));
  $: reflectionSizes = dereflectModels({ step_models: [...stepModels] });
  $: reflectionEntry = (settings.step_stages ?? []).find(
    (selection) => selection.step === DEREFLECT_STEP,
  );
  $: reflectionListed = features.includes(DEREFLECT_FEATURE);
  $: reflectionDevice = editDevice(capabilities, settings);
  $: reflectionFits = dereflectFit(reflectionSizes, capabilities, reflectionDevice) === 'some';
  $: reflectionNeed = dereflectNeed(reflectionSizes, reflectionDevice);
  $: reflectionChosen = dereflectChosen(reflectionSizes, reflectionEntry);
  $: reflectionChosenFit = reflectionChosen
    ? dereflectSizeFit(reflectionChosen, capabilities, reflectionDevice)
    : 'unknown';
  $: reflectionMissing = Boolean(
    reflectionChosen && !reflectionChosen.installed && !downloadMap.has(reflectionChosen.model_id),
  );
  $: rows = fixRows(mediaKind, features, undefined, undefined, storedSteps, [
    ...(repairFill ? [REPAIR_STEP] : []),
    ...(reflectionSizes.length > 0 ? [DEREFLECT_STEP] : []),
    ...(lowModel ? [LOWLIGHT_STEP] : []),
  ]);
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
        step: TEMPORAL_STEP,
        params: { ...temporalEntry?.params, strength: value },
      }),
    });
    temporalDraft = null;
  }

  let stabiliseOpen = false;
  $: if (!stabiliseEntry || preservingHdr || mediaKind !== 'video') stabiliseOpen = false;
  $: showCropGuide(stabiliseOpen ? smoothingStop(smoothingOf(stabiliseEntry)).crop : null);
  onDestroy(() => {
    showCropGuide(null);
    endLowDraft();
  });
  $: preservingHdr = settings.video_hdr_mode === 'preserve';
  $: areasShown = areas.offered && mediaKind === 'image';
  $: areaPainted = (step: string): boolean => areasShown && (areas.painted[step] ?? 0) > 0;

  function isRowTicked(row: FixRow, currentSettings: UiSettings, hdrPreserved: boolean): boolean {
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

  /** De-flicker and Colour of a video, which 10-bit output turns off (a ticked one can still go). */
  function lockedByDepth(row: FixRow, ticked: boolean): boolean {
    return (
      highDepth &&
      !ticked &&
      mediaKind === 'video' &&
      (row.id === 'deflicker' || row.id === 'colour')
    );
  }

  function isRowDisabled(row: FixRow, hdrPreserved: boolean, ticked: boolean): boolean {
    if (lockedByDepth(row, ticked)) return true;
    // A stored step stays tickable off, so it can still be removed.
    if (row.id === LOWLIGHT_STEP) return !ticked && !lowFits;
    if (row.id === DEREFLECT_STEP) return !ticked && !reflectionFits;
    return (
      (row.id === 'deflicker' || row.id === STABILISE_STEP || row.id === TEMPORAL_STEP) &&
      hdrPreserved
    );
  }

  function rowTitle(row: FixRow, hdrPreserved: boolean, ticked: boolean): string {
    if (lockedByDepth(row, ticked)) return 'Not available with 10-bit output.';
    if (row.id === DEREFLECT_STEP) {
      if (!reflectionFits) {
        return `Not available on ${reflectionNeed.where}: Reflections needs ${reflectionNeed.need}.`;
      }
      if (!reflectionListed) return 'This engine cannot remove reflections. Update LocalSR.';
      if (ticked && reflectionChosen && reflectionChosenFit === 'too_heavy') {
        return `${dereflectSizeName(reflectionChosen, reflectionSizes)} ${dereflectNeeds(reflectionChosen, reflectionDevice)}. Choose a smaller size.`;
      }
      if (ticked && reflectionMissing && reflectionChosen) {
        return `${row.title.replace(/\.$/, '')} · ${dereflectDownload(reflectionChosen)} download`;
      }
      return row.title;
    }
    if (row.id === LOWLIGHT_STEP) {
      if (!lowFits) return `Not available on ${lowNeed.where}: Low light needs ${lowNeed.need}.`;
      if (!lowListed) return 'This engine cannot brighten dark photos. Update LocalSR.';
      if (ticked && lowMissing && lowModel) {
        return `${row.title.replace(/\.$/, '')} · ${formatBytes(lowModel.size_bytes)} download`;
      }
      return row.title;
    }
    if (
      (row.id === 'deflicker' || row.id === STABILISE_STEP || row.id === TEMPORAL_STEP) &&
      hdrPreserved
    ) {
      return 'Not available while HDR is preserved.';
    }
    if (row.id === TEMPORAL_STEP && !temporalListed) return FINISH_ENGINE_REASON;
    if (row.id === STABILISE_STEP && !features.includes(STABILISE_FEATURE)) {
      return 'This engine cannot stabilise. Update LocalSR.';
    }
    if (row.id === REMOVE_STEP && !features.includes(REMOVE_FEATURE)) {
      return 'This engine cannot remove objects. Update LocalSR.';
    }
    if (row.id === REPAIR_STEP && !features.includes(REPAIR_FEATURE)) {
      return 'This engine cannot repair marks. Update LocalSR.';
    }
    if (row.id === REPAIR_STEP && repairDownload && repairFill) {
      return `${row.title.replace(/\.$/, '')} · ${formatBytes(repairFill.size_bytes)} download`;
    }
    return row.title;
  }

  function paintTitle(facts: MediaFacts, locked: boolean, objects = false): string {
    if (locked) return 'Available when the job finishes.';
    if (!facts.open) return 'Open a photo first.';
    return objects ? areasTitle(facts) : marksTitle(facts);
  }

  function toggleRow(row: FixRow, checked: boolean): void {
    if (row.source === 'fix_stage') {
      toggleFix(row.id as FixKind);
      return;
    }
    if (row.source === 'step_stage') {
      updateSettings({
        step_stages: withStepStage(
          settings.step_stages,
          row.id,
          !checked
            ? null
            : row.id === TEMPORAL_STEP && row.amount
              ? { step: row.id, params: { [row.amount.param]: row.amount.fallback } }
              : row.id === REMOVE_STEP
                ? { step: row.id, params: { remove_method: 'auto' } }
                : row.choice
                  ? { step: row.id, params: { [row.choice.param]: row.choice.fallback } }
                  : row.amount && lowModel
                    ? lowLightStage(lowModel, row.amount.fallback)
                    : row.sizes
                      ? reflectionTick()
                      : { step: row.id },
        ),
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
  function sizeFacts(size: EditModel, missing: boolean): string {
    const fit = dereflectSizeFit(size, capabilities, reflectionDevice);
    return [
      'Labs',
      missing ? `${dereflectDownload(size)} download` : '',
      fit === 'too_heavy' ? EDIT_FIT_LABELS.too_heavy : dereflectNeeds(size, reflectionDevice),
      fit === 'heavy' ? EDIT_FIT_LABELS.heavy : '',
    ]
      .filter(Boolean)
      .join(' · ');
  }

  /** A size's `title`: its download or `Installed`, what it needs, and what Small gives up. */
  function sizeTitle(size: EditModel): string {
    const fit = dereflectSizeFit(size, capabilities, reflectionDevice);
    if (fit === 'too_heavy' && size.model_id !== reflectionChosen?.model_id) {
      return `${dereflectMissing(size, reflectionDevice)}.`;
    }
    return [
      size.installed ? 'Installed' : `${dereflectDownload(size)} download`,
      dereflectNeeds(size, reflectionDevice),
      dereflectSizeName(size, reflectionSizes) === 'Small'
        ? 'may remove strong reflections only partly'
        : '',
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

  $: ({ shown, hiddenCount } = splitFixRows(
    rows,
    (row) => isRowTicked(row, settings, preservingHdr),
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
  $: fixTip = fixTipFor(
    mediaKind,
    strengthListed,
    features.includes(STABILISE_FEATURE),
    features.includes(REPAIR_FEATURE),
    rows.some((row) => row.id === LOWLIGHT_STEP),
    lowFits,
    lowNeed,
    rows.some((row) => row.id === DEREFLECT_STEP),
    reflectionFits,
    reflectionNeed,
    reflectionDevice?.id === 'mps',
    rows.some((row) => row.id === TEMPORAL_STEP),
  );

  function fixTipFor(
    media: 'image' | 'video',
    strengthOffered: boolean,
    stabilise: boolean,
    repair: boolean,
    lowlight: boolean,
    lowlightFits: boolean,
    lowlightNeed: { where: string; need: string },
    reflections: boolean,
    reflectionsFit: boolean,
    reflectionsNeed: { where: string; need: string },
    onMac: boolean,
    temporal: boolean,
  ): string {
    const thing = media === 'video' ? 'video' : 'picture';
    const unit = media === 'video' ? 'frame' : 'picture';
    const intro = `Tick what is wrong with the ${thing}. Each problem gets its own fix at the original size, before the ${thing} is enlarged. Quick picks a fast model for each problem, Best the most careful one.`;
    const middle = strengthOffered
      ? ` A ticked row names its model. Click the name for another model, or for how strongly the fix is applied: Light and Medium mix the fixed ${unit} with the ${unit} before the fix, so more of its grain and texture stays.`
      : ' A ticked row names its model; click the name to choose another one for this job. Pressing Quick or Best again goes back to their models.';
    return `${intro}${middle} The plan line at the bottom shows the order and lets you change it.${stabilise && media === 'video' ? ' Stabilise runs first: it follows how the camera moves from frame to frame, evens that path out, and enlarges the picture a little so the edges that move in and out stay hidden. The video keeps its size. Wobble from a rolling shutter and blur that the shake left in single frames stay.' : ''}${temporal && media === 'video' ? ' Temporal denoise compares each frame with the frames around it and runs before the other fixes; cuts and motion are followed. It can be ticked together with Noise.' : ''}${media === 'video' ? ' De-flicker runs after the frames are processed.' : ''}${reflections && media === 'image' ? ` Reflections (Labs) removes what a pane of glass reflects in a photo taken through it: a shop window, a car window, a museum case, a picture frame. It runs before the other fixes, and the brightness of the photo can change a little. A photo of a reflection itself, in a mirror or on water, is left mostly as it is. The Small size may remove strong reflections only partly.${reflectionsFit ? (onMac ? ' Measured on a 16 GB Mac with Small: about 2 minutes 40 seconds for each part of the photo; most photos take two parts.' : ' Measured on a 16 GB graphics card: about 12 seconds for each part of the photo; most photos take two parts.') : ` It is not available on ${reflectionsNeed.where}: it needs ${reflectionsNeed.need}.`}` : ''}${lowlight && media === 'image' ? ` Low light (Labs) brightens a photo taken in too little light before the other fixes work on it. At 50 % a night photo stays a night photo; a photo that is already bright changes little.${lowlightFits ? '' : ` It is not available on ${lowlightNeed.where}: it needs ${lowlightNeed.need}.`}` : ''}${repair && media === 'image' ? ' Dust & scratches repairs only the places you paint over.' : ''}`;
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

<div class="panel-key fix-head" bind:this={headEl}>
  <span class="panel-label" id="fix-label">Fix</span><HelpTip label="Fix" text={fixTip} />
</div>
<div class="fix-list" role="group" aria-label="Fix" bind:this={listEl}>
  {#each shown as row (row.id)}
    {@const ticked = isRowTicked(row, settings, preservingHdr)}
    {@const rowDisabled = isRowDisabled(row, preservingHdr, ticked)}
    {@const title = rowTitle(row, preservingHdr, ticked)}
    {@const entry = settings.fix_stages.find((selection) => selection.fix === row.id)}
    {@const showStrength = ticked && choiceShown(row, features, entry)}
    {@const parts =
      ticked && row.source === 'fix_stage'
        ? fixRowValueParts(row, plan, settings, models, downloadMap, showStrength)
        : undefined}
    {@const pick = changedPicks.find((entry) => entry.key === row.id)}
    {@const value = parts?.text ?? ''}
    {@const valueTitle = pick
      ? `Chosen by you.${pick.preset ? ` ${qualityName} uses ${displayName(pick.preset)}.` : ''}`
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
          stage?.remembered ? 'Your pick' : '',
          model.support_tier === 'labs' ? 'Labs' : '',
          model.commercial_use_allowed === false ? 'Non-commercial' : '',
          ['heavy', 'too_heavy'].includes(fitFor(model, activeDevice))
            ? FIT_LABELS[fitFor(model, activeDevice)]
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
          )
        : []}
    {@const listed = libraryList.length > 1}
    {@const options = listed
      ? pickerOptions({
          models: libraryList,
          quickId: presetFixModel(row.id as Exclude<FixKind, 'faces'>, 'quick'),
          bestId: presetFixModel(row.id as Exclude<FixKind, 'faces'>, 'best'),
          chosenId: model?.model_id ?? (stage?.custom !== undefined ? '__custom__' : ''),
          own:
            stage?.custom !== undefined
              ? { id: '__custom__', name: parts?.name ?? '', line: 'Your own file' }
              : undefined,
          device: activeDevice,
          scale: 1,
          blocked: (candidate) => (rightsAllowPreset(candidate) ? '' : 'Not offered for a preset'),
        })
      : []}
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
        <span class="fix-tag">{row.tag}</span>
      {/if}
      {#if ticked && row.paints}
        {@const objects = row.id === REMOVE_STEP}
        {@const facts = objects ? removeFacts : mediaFacts}
        <button
          type="button"
          class="fix-value"
          data-paints={row.id}
          disabled={settingsLocked ||
            !features.includes(objects ? REMOVE_FEATURE : REPAIR_FEATURE) ||
            !facts.open}
          title={paintTitle(facts, settingsLocked, objects)}
          on:click={objects ? paintRemove : paintRepair}
          ><span class="fix-value-text"
            >{facts.open
              ? objects
                ? areasValue(facts.marks)
                : marksValue(facts.marks)
              : 'Paint…'}</span
          ></button
        >
      {/if}
      {#if ticked && row.source === 'step_stage' && row.choice}
        {@const listed = features.includes(STABILISE_FEATURE)}
        {@const current = smoothingOf(stabiliseEntry)}
        <Popover
          label={`${row.label} options`}
          triggerClass="fix-value"
          triggerTitle={smoothingStop(current).title}
          disabled={settingsLocked || !listed}
          bind:open={stabiliseOpen}
        >
          <svelte:fragment slot="trigger">
            <span class="fix-value-text">{smoothingStop(current).label}</span><svg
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
          <div class="fix-pop-head">{row.label}</div>
          <div class="seg-inline strength-switch" role="radiogroup" aria-label={row.choice.name}>
            {#each row.choice.options as option (option.value)}
              <button
                type="button"
                role="radio"
                aria-checked={option.value === current}
                class:active={option.value === current}
                title={option.title}
                on:keydown={radioGroupKeydown}
                on:click={() => setSmoothing(row, option.value)}>{option.label}</button
              >
            {/each}
          </div>
        </Popover>
      {/if}
      {#if ticked && row.source === 'step_stage' && row.id === LOWLIGHT_STEP && row.amount}
        {@const lowSize = lowMissing && lowModel ? ` · ${formatBytes(lowModel.size_bytes)}` : ''}
        {@const lowValue = `${lowLightPercent(lowPercent / 100)}${lowSize}`}
        <Popover
          label={`${row.label} options`}
          triggerLabel={`${row.label} options, ${lowValue}${areaPainted(row.id) ? ', on a painted area' : ''}`}
          triggerClass="fix-value"
          triggerTitle={`${lowLightPercent(lowPercent / 100)}${lowModel ? ` · ${displayName(lowModel)}` : ''}${lowSize}`}
          disabled={settingsLocked || !lowListed || !lowFits || !lowModel}
          bind:open={lowOpen}
        >
          <svelte:fragment slot="trigger">
            {#if areaPainted(row.id)}<span class="area-mark" aria-hidden="true"></span>{/if}<span
              class="fix-value-text">{lowValue}</span
            ><svg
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
          <div class="fix-pop-head">{row.label}</div>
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
            <span>Model</span><strong>{lowModel ? displayName(lowModel) : ''}</strong>
          </div>
          {#if lowModel?.support_tier === 'labs'}<p class="fix-pop-note">Labs</p>{/if}
          <p class="fix-pop-note">
            At 100 % a night scene looks lit by day. Grain in the dark parts gets a little stronger:
            tick Noise if it shows.
          </p>
          {#if areasShown && takesArea(row.id)}
            <StepArea
              painted={areaPainted(row.id)}
              photoOpen={areas.open}
              paint={() => {
                lowOpen = false;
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
                on:click={() => seeFixOnPhoto(LOWLIGHT_STEP)}>See it on this photo</button
              >
            </div>
          {/if}
        </Popover>
      {/if}
      {#if ticked && row.id === TEMPORAL_STEP && row.amount}
        {@const temporalValue = `${temporalPercent}%`}
        <Popover
          label={`${row.label} options`}
          triggerLabel={`${row.label} options, ${temporalValue}`}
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
              stroke-linejoin="round"><path d="m6 9 6 6 6-6" /></svg
            >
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
        </Popover>
      {/if}
      {#if ticked && row.source === 'step_stage' && row.sizes}
        {@const reflectionSize =
          reflectionMissing && reflectionChosen ? ` · ${dereflectDownload(reflectionChosen)}` : ''}
        {@const reflectionValue = `${DEREFLECT_FAMILY.label}${reflectionSize}`}
        <Popover
          label={`${row.label} options`}
          triggerLabel={`${row.label} options, ${reflectionValue}`}
          triggerClass="fix-value"
          triggerTitle={`${DEREFLECT_FAMILY.label}${reflectionChosen ? ` · ${dereflectSizeName(reflectionChosen, reflectionSizes)}` : ''}${reflectionSize}`}
          disabled={settingsLocked || !reflectionListed || !reflectionFits}
        >
          <svelte:fragment slot="trigger">
            <span class="fix-value-text">{reflectionValue}</span><svg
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
          <div class="fix-pop-head">{row.label}</div>
          <div class="fix-pop-model">
            <span>Model</span><strong>{DEREFLECT_FAMILY.label}</strong>
          </div>
          <div class="seg-inline strength-switch" role="radiogroup" aria-label="Model size">
            {#each reflectionSizes as size (size.model_id)}
              {@const chosen = size.model_id === reflectionChosen?.model_id}
              <button
                type="button"
                role="radio"
                aria-checked={chosen}
                class:active={chosen}
                disabled={!chosen &&
                  dereflectSizeFit(size, capabilities, reflectionDevice) === 'too_heavy'}
                title={sizeTitle(size)}
                on:keydown={radioGroupKeydown}
                on:click={() => setReflectionSize(size)}
                >{dereflectSizeName(size, reflectionSizes)}</button
              >
            {/each}
          </div>
          {#if reflectionChosen}<p class="fix-pop-note">
              {sizeFacts(reflectionChosen, reflectionMissing)}
            </p>{/if}
          <p class="fix-pop-note">
            Removes what the glass reflects: you, the room, buildings behind you. The brightness of
            the photo can change a little.{reflectionChosen &&
            dereflectSizeName(reflectionChosen, reflectionSizes) === 'Small'
              ? ' Small may remove strong reflections only partly.'
              : ''}
          </p>
          {#if patchLink === 'photo'}
            <div class="fix-pop-change">
              <button
                class="link-button"
                type="button"
                on:click={() => seeFixOnPhoto(DEREFLECT_STEP)}>See it on this photo</button
              >
            </div>
          {/if}
        </Popover>
      {/if}
      {#if ticked && row.source === 'fix_stage' && value}
        <Popover
          label={`${row.label} options`}
          triggerClass={`fix-value${value === 'Needs your file' || value === 'No model for this fix' ? ' warn' : ''}`}
          triggerTitle={valueTitle}
          disabled={settingsLocked}
          width={listed ? 308 : 230}
          let:close
        >
          <svelte:fragment slot="trigger">
            {#if pick}<span class="pick-mark" aria-hidden="true"
              ></span>{/if}{#if areaPainted(row.id)}<span class="area-mark" aria-hidden="true"
              ></span>{/if}<span class="fix-value-text fix-value-split"
              ><span class="fix-value-name">{parts?.name}</span>{#if parts?.strength}<span
                  class="fix-value-strength">{` · ${parts.strength}`}</span
                >{/if}{#if pick}<span class="visually-hidden">, chosen by you</span
                >{/if}{#if areaPainted(row.id)}<span class="visually-hidden"
                  >, on a painted area</span
                >{/if}</span
            ><svg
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
          <div class="fix-pop-head">{row.label}</div>
          {#if showStrength && row.choice}
            {@const current = strengthOf(entry)}
            <div
              class="seg-inline strength-switch"
              role="radiogroup"
              aria-label={row.choice.name}
              title={strengthListed
                ? undefined
                : "This engine cannot change a fix's strength. Update LocalSR."}
            >
              {#each row.choice.options as option (option.value)}
                <button
                  type="button"
                  role="radio"
                  aria-checked={Math.abs(Number(option.value) - current) <= 0.005}
                  class:active={Math.abs(Number(option.value) - current) <= 0.005}
                  data-autofocus={Math.abs(Number(option.value) - current) <= 0.005
                    ? ''
                    : undefined}
                  disabled={!strengthListed &&
                    Number(option.value) < 1 &&
                    Math.abs(Number(option.value) - current) > 0.005}
                  title={option.title}
                  on:keydown={radioGroupKeydown}
                  on:click={() => setStrength(row, Number(option.value))}>{option.label}</button
                >
              {/each}
            </div>
          {/if}
          {#if listed}
            <ModelPicker
              {options}
              menuName={`Model for ${row.label}`}
              choose={(modelId) => {
                const chosen = models.find((candidate) => candidate.model_id === modelId);
                if (chosen) pickFixModel(chosen, row.id as Exclude<FixKind, 'faces'>);
              }}
            />
          {:else}
            <div class="fix-pop-model">
              <span>Model</span><strong>{model ? displayName(model) : value}</strong>
            </div>
            {#if model?.role}<p class="fix-pop-note">{model.role}</p>{/if}
            {#if meta}<p class="fix-pop-note">{meta}</p>{/if}
          {/if}
          {#if model && mayBeUnstable(model)}<p class="fix-pop-note">
              Can add artifacts to sharp pictures and line art. Skipped if the result is unstable.
            </p>{/if}
          {#if row.id === 'colour'}<p class="fix-pop-note">
              {mediaKind === 'video'
                ? "Adds colour to black-and-white videos. Colours are the model's guess and are carried between frames so they stay steady."
                : "Adds colour to black-and-white photos. The colours are the model's guess. A photo that already has colour is recoloured too."}
            </p>{/if}
          {#if areasShown && takesArea(row.id)}
            <StepArea
              painted={areaPainted(row.id)}
              photoOpen={areas.open}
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
                  }}>See it on this {mediaKind === 'video' ? 'frame' : 'photo'}</button
                >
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
                  }}>See an example</button
                >
              {/if}
            {:else}<span></span>{/if}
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
                  );
              }}>{listed ? `All ${libraryList.length} models…` : 'Open in the library…'}</button
            >
          </div>
        </Popover>
      {/if}
    </div>
  {/each}
  {#if hiddenCount > 0}
    <button
      type="button"
      class="link-button fix-more"
      aria-expanded={moreOpen}
      on:click={toggleMore}
    >
      {moreOpen ? 'Fewer fixes' : `More fixes (${hiddenCount})`}
    </button>
  {/if}
</div>
