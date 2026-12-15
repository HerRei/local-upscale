<script lang="ts">
  import { onDestroy, tick } from 'svelte';
  import AmountSlider from './AmountSlider.svelte';
  import HelpTip from './HelpTip.svelte';
  import Popover from './Popover.svelte';
  import StepArea from './StepArea.svelte';
  import StepModelSelect from './StepModelSelect.svelte';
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
    resolveAudioModel,
    rightsAllowPreset,
  } from './lib/plan';
  import type { FixStageKind } from './lib/steps';
  import type { EnhancePanelActions } from './lib/enhancePanel';
  import {
    AUDIO_STEP,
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
    strengthOf,
    TEMPORAL_DEFAULT,
    TEMPORAL_FEATURE,
    TEMPORAL_STEP,
    withStrength,
    type FixRow,
    type MediaFacts,
  } from './lib/fixRows';
  import { formatBytes } from './lib/format';
  import { NO_AREAS, PAINT_CLOSED, takesArea, type AreaFacts } from './lib/maskPaint';
  import { FINISH_ENGINE_REASON } from './lib/finishRows';
  import {
    repairModel,
    STEP_MODEL_TIPS,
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
  export let highDepthReason = 'Not available with 10-bit output.';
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
  export let heading = 'Fix';
  export let hideHead = false;
  /** Show every row in this group without hiding behind `More`. */
  export let showAll = false;
  /** Expand tool options inline in a recessed tray beneath each ticked row instead of a floating popover. */
  export let inlineExpand = false;
  /** The pressed preset's name (`Quick`, `Best`) for the marked rows' titles. */
  export let qualityName = '';
  export let audioDisabled = false;
  export let slowMotion = false;
  export let audioModels: readonly CatalogVideoModel[] = [];
  export let selectedAudioModel: CatalogVideoModel | undefined = undefined;
  export let audioWarning = '';

  let expandedRow: string | null = null;
  async function revealExpanded(id: string): Promise<void> {
    await tick();
    if (expandedRow !== id) return;
    const row = listEl?.querySelector<HTMLElement>(`.fix-row[data-step="${id}"]`);
    const tray = row?.parentElement?.querySelector<HTMLElement>('.inline-tray');
    if (row && tray) revealInScroller(row, tray);
  }
  function toggleExpanded(id: string): void {
    expandedRow = expandedRow === id ? null : id;
    if (expandedRow) void revealExpanded(id);
  }
  function closeInlineOnEscape(event: KeyboardEvent): void {
    if (!inlineExpand || !expandedRow || event.key !== 'Escape') return;
    const target = event.target;
    if (!(target instanceof HTMLElement) || !listEl?.contains(target)) return;
    const trigger = listEl.querySelector<HTMLButtonElement>(
      `.fix-row[data-step="${expandedRow}"] button.fix-value`,
    );
    expandedRow = null;
    trigger?.focus();
    event.stopPropagation();
  }
  $: if (inlineExpand) {
    if (settingsLocked) {
      expandedRow = null;
    } else if (expandedRow) {
      const active = rows.find((candidate) => candidate.id === expandedRow);
      if (!active || !isRowTicked(active, settings, preservingHdr, audioDisabled, slowMotion)) {
        expandedRow = null;
      }
    }
    lowOpen = expandedRow === LOWLIGHT_STEP;
    stabiliseOpen = expandedRow === STABILISE_STEP;
    temporalOpen = expandedRow === TEMPORAL_STEP;
    deflickerOpen = expandedRow === 'deflicker';
  }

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

  function formatModelMeta(option: ReturnType<typeof pickerOptions>[number] | undefined): string {
    if (!option) return '';
    return [
      ...option.presets.map((preset) => (preset === 'quick' ? 'Quick' : 'Best')),
      ...(option.disabledReason ? [option.disabledReason] : option.notes),
    ]
      .filter(Boolean)
      .join(' · ');
  }

  function formatModelOption(option: ReturnType<typeof pickerOptions>[number]): string {
    const meta = formatModelMeta(option);
    return meta ? `${option.name} (${meta})` : option.name;
  }

  function inlineFixSummary(
    parts: { name: string; strength: string } | undefined,
    showStrength: boolean,
    entry: UiSettings['fix_stages'][number] | undefined,
    row: FixRow,
  ): string {
    if (!parts) return '';
    if (!showStrength || !row.choice) return parts.name;
    const strength =
      parts.strength ||
      row.choice.options.find((opt) => Math.abs(Number(opt.value) - strengthOf(entry)) <= 0.005)
        ?.label ||
      '';
    const shortName = parts.name.split(' ')[0] || parts.name;
    return strength ? `${strength} · ${shortName}` : parts.name;
  }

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
        step === RAW_DENOISE_STEP ||
        step === REPAIR_STEP ||
        step === REMOVE_STEP ||
        step === DEREFLECT_STEP ||
        step === LOWLIGHT_STEP ||
        step === TEMPORAL_STEP,
    );
  $: repairFill = repairModel(models, features);
  $: lowModel = lowLightModel(models);
  $: rawModel = rawDenoiseModel(models);
  $: rawDownload = plan.find((stage) => stage.kind === RAW_DENOISE_STEP)?.sizeBytes ?? 0;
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
  $: allRows = fixRows(mediaKind, features, undefined, undefined, storedSteps, [
    ...(repairFill ? [REPAIR_STEP] : []),
    ...(reflectionSizes.length > 0 ? [DEREFLECT_STEP] : []),
    ...(lowModel ? [LOWLIGHT_STEP] : []),
    ...(rawModel ? [RAW_DENOISE_STEP] : []),
  ]);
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
  $: deflickerValue = deflickerChosenModel ? displayName(deflickerChosenModel) : 'Standard';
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
  });
  $: preservingHdr = settings.video_hdr_mode === 'preserve';
  $: areasShown = areas.offered && mediaKind === 'image';
  $: areaPainted = (step: string): boolean => areasShown && (areas.painted[step] ?? 0) > 0;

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
    return (
      (row.id === 'deflicker' || row.id === STABILISE_STEP || row.id === TEMPORAL_STEP) &&
      hdrPreserved
    );
  }

  function rowTitle(row: FixRow, hdrPreserved: boolean, ticked: boolean): string {
    if (row.id === AUDIO_STEP) {
      if (audioDisabled) return 'This video has no audio track.';
      if (slowMotion) return 'Slow motion has no sound.';
      if (ticked && audioMissingDownload && resolvedAudioModel) {
        return `${row.title.replace(/\.$/, '')} · ${formatBytes(resolvedAudioModel.total_size_bytes)} download`;
      }
      return row.title;
    }
    if (lockedByDepth(row, ticked)) return highDepthReason;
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
    if (row.id === RAW_DENOISE_STEP && ticked && rawDownload) {
      return `${row.title.replace(/\.$/, '')} · ${formatBytes(rawDownload)} download`;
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
    if (paintClosed) return PAINT_CLOSED;
    if (!facts.open) return 'Open a photo first.';
    return objects ? areasTitle(facts) : marksTitle(facts);
  }

  function toggleRow(row: FixRow, checked: boolean): void {
    if (inlineExpand) {
      if (
        checked &&
        !row.paints &&
        (row.id !== 'deflicker' || deflickerCandidates.length > 0) &&
        (row.id !== AUDIO_STEP || audioModels.length > 1)
      ) {
        expandedRow = row.id;
        void revealExpanded(row.id);
      } else if (!checked && expandedRow === row.id) {
        expandedRow = null;
      }
    }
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
                : row.id === RAW_DENOISE_STEP && rawModel
                  ? { step: row.id, model_id: rawModel.model_id }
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
  $: fixTip = inlineExpand
    ? mediaKind === 'video'
      ? 'Tick what is wrong with the video so each fix runs before enlarging, and detail steps run after. Click a ticked row to change its model or strength.'
      : 'Tick what is wrong with the photo so each fix runs at the original size before enlarging. Click a ticked row to change its model, strength, or painted area, and reorder fixes under Advanced settings.'
    : fixTipFor(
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

  function inlineRowTip(row: FixRow): string {
    const base = row.tip || row.title;
    if (row.id === AUDIO_STEP && audioWarning) return `${audioWarning}\n\n${base}`;
    if (row.id === LOWLIGHT_STEP && !lowFits) {
      return `${base} Not available on ${lowNeed.where}, because it needs ${lowNeed.need}.`;
    }
    if (row.id === DEREFLECT_STEP) {
      return `${base}${
        reflectionFits
          ? reflectionDevice?.id === 'mps'
            ? ' On a 16 GB Mac with Small, each part takes about 2 minutes 40 seconds.'
            : ' On a 16 GB graphics card, each part takes about 12 seconds.'
          : ` Not available on ${reflectionNeed.where}, because it needs ${reflectionNeed.need}.`
      }`;
    }
    return base;
  }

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
    const intro = `Tick what is wrong with the ${thing}. Each problem gets its own fix at the original size, before the ${thing} is enlarged. Quick picks a fast model for each problem, and Best picks the most careful one.`;
    const middle = strengthOffered
      ? ` A ticked row names its model. Click the name for another model, or for how strongly the fix is applied: Light and Medium mix the fixed ${unit} with the ${unit} before the fix, so more of its grain and texture stays.`
      : ' A ticked row names its model, and clicking the name chooses another one for this job. Pressing Quick or Best again goes back to their models.';
    return `${intro}${middle} Advanced settings shows the order and lets you change it.${stabilise && media === 'video' ? ' Stabilise runs first and crops moving edges out slightly so the frame stays full.' : ''}${temporal && media === 'video' ? ' Temporal denoise compares each frame with the frames around it and runs before the other fixes, following cuts and motion. It can be ticked together with Noise.' : ''}${media === 'video' ? ' De-flicker runs after the frames are processed.' : ''}${reflections && media === 'image' ? ` Reflections (Labs) removes glass reflections in a photo taken through a window or case.${reflectionsFit ? (onMac ? ' On a 16 GB Mac with Small, each part takes about 2 minutes 40 seconds.' : ' On a 16 GB graphics card, each part takes about 12 seconds.') : ` Not available on ${reflectionsNeed.where}, because it needs ${reflectionsNeed.need}.`}` : ''}${lowlight && media === 'image' ? ` Low light (Labs) lifts dark shadows before other fixes run.${lowlightFits ? '' : ` Not available on ${lowlightNeed.where}, because it needs ${lowlightNeed.need}.`}` : ''}${repair && media === 'image' ? ' Dust & scratches repairs only the places you paint over.' : ''}`;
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

<svelte:window on:keydown={closeInlineOnEscape} />

{#if !hideHead}
  <div class="panel-head fix-head" bind:this={headEl}>
    <span class="panel-head-title" id="fix-label">{heading}</span><HelpTip
      label={heading}
      text={fixTip}
    />
  </div>
{/if}
<div class="fix-list" role="group" aria-label={heading} bind:this={listEl}>
  {#each shown as row (row.id)}
    {@const ticked = isRowTicked(row, settings, preservingHdr, audioDisabled, slowMotion)}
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
    {@const expanded = inlineExpand && expandedRow === row.id}
    <div class="fix-item" class:expanded>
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
        {#if (inlineExpand || row.id === AUDIO_STEP) && (row.tip || row.title)}
          {@const isAudioWarn = row.id === AUDIO_STEP && Boolean(audioWarning)}
          <HelpTip
            label={row.label}
            tone={isAudioWarn ? 'warning' : 'help'}
            text={inlineRowTip(row)}
          />
        {/if}
        {#if row.id === AUDIO_STEP}
          {#if audioDisabled}
            <span class="fix-value muted"><span class="fix-value-text">No audio track</span></span>
          {:else if slowMotion}
            <span class="fix-value muted"
              ><span class="fix-value-text">No sound in slow motion</span></span
            >
          {:else if ticked && (audioNeedsFile || audioShortName)}
            {@const audioValue = audioNeedsFile ? 'Needs your file' : audioShortName}
            {#if audioModels.length > 1}
              {#if inlineExpand}
                <button
                  type="button"
                  class={`fix-value${audioNeedsFile ? ' warn' : ''}`}
                  class:expanded
                  aria-expanded={expanded}
                  aria-label={`${row.label} options, ${audioValue}`}
                  title={resolvedAudioModel?.name ?? audioValue}
                  disabled={settingsLocked}
                  on:click={() => toggleExpanded(row.id)}
                >
                  <span class="fix-value-text">{audioValue}</span><svg
                    class="pop-chevron tray-chevron"
                    class:open={expanded}
                    aria-hidden="true"
                    xmlns="http://www.w3.org/2000/svg"
                    width="12"
                    height="12"
                    viewBox="0 0 24 24"
                    fill="none"
                    stroke="currentColor"
                    stroke-width="2.25"
                    stroke-linecap="round"
                    stroke-linejoin="round"><path d="m9 6 6 6-6 6" /></svg
                  >
                </button>
              {:else}
                <Popover
                  label={`${row.label} options`}
                  triggerLabel={`${row.label} options, ${audioValue}`}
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
                      stroke-linejoin="round"><path d="m6 9 6 6 6-6" /></svg
                    >
                  </svelte:fragment>
                  <div class="fix-pop-head">{row.label}</div>
                  <div class="tray-radio-list" role="radiogroup" aria-label="Audio model">
                    {#each audioModels as model, index (model.model_id)}
                      {@const chosen = model.model_id === resolvedAudioModel?.model_id}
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
                          {#if model.summary}<span class="tray-radio-summary">{model.summary}</span
                            >{/if}
                        </span>
                      </button>
                    {/each}
                  </div>
                </Popover>
              {/if}
            {:else}
              <span class={`fix-value${audioNeedsFile ? ' warn' : ''}`}
                ><span class="fix-value-text">{audioValue}</span></span
              >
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
          {#if inlineExpand}
            <button
              type="button"
              class="fix-value"
              class:expanded
              aria-expanded={expanded}
              disabled={settingsLocked || !listed}
              title={smoothingStop(current).title}
              on:click={() => toggleExpanded(row.id)}
            >
              <span class="fix-value-text">{smoothingStop(current).label}</span><svg
                class="pop-chevron tray-chevron"
                class:open={expanded}
                aria-hidden="true"
                xmlns="http://www.w3.org/2000/svg"
                width="12"
                height="12"
                viewBox="0 0 24 24"
                fill="none"
                stroke="currentColor"
                stroke-width="2.25"
                stroke-linecap="round"
                stroke-linejoin="round"><path d="m9 6 6 6-6 6" /></svg
              >
            </button>
          {:else}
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
              <div
                class="seg-inline strength-switch"
                role="radiogroup"
                aria-label={row.choice.name}
              >
                {#each row.choice.options as option (option.value)}
                  <button
                    type="button"
                    role="radio"
                    aria-checked={option.value === current}
                    tabindex={option.value === current ? 0 : -1}
                    class:active={option.value === current}
                    title={option.title}
                    on:keydown={radioGroupKeydown}
                    on:click={() => setSmoothing(row, option.value)}>{option.label}</button
                  >
                {/each}
              </div>
            </Popover>
          {/if}
        {/if}
        {#if ticked && row.source === 'step_stage' && row.id === LOWLIGHT_STEP && row.amount}
          {@const lowSize = lowMissing && lowModel ? ` · ${formatBytes(lowModel.size_bytes)}` : ''}
          {@const lowValue = `${lowLightPercent(lowPercent / 100)}${lowSize}`}
          {#if inlineExpand}
            <button
              type="button"
              class="fix-value"
              class:expanded
              aria-expanded={expanded}
              aria-label={`${row.label} options, ${lowValue}${areaPainted(row.id) ? ', on a painted area' : ''}`}
              title={`${lowLightPercent(lowPercent / 100)}${lowModel ? ` · ${displayName(lowModel)}` : ''}${lowSize}`}
              disabled={settingsLocked || !lowListed || !lowFits || !lowModel}
              on:click={() => toggleExpanded(row.id)}
            >
              {#if areaPainted(row.id)}<span class="area-mark" aria-hidden="true"></span>{/if}<span
                class="fix-value-text">{lowValue}</span
              ><svg
                class="pop-chevron tray-chevron"
                class:open={expanded}
                aria-hidden="true"
                xmlns="http://www.w3.org/2000/svg"
                width="12"
                height="12"
                viewBox="0 0 24 24"
                fill="none"
                stroke="currentColor"
                stroke-width="2.25"
                stroke-linecap="round"
                stroke-linejoin="round"><path d="m9 6 6 6-6 6" /></svg
              >
            </button>
          {:else}
            <Popover
              label={`${row.label} options`}
              triggerLabel={`${row.label} options, ${lowValue}${areaPainted(row.id) ? ', on a painted area' : ''}`}
              triggerClass="fix-value"
              triggerTitle={`${lowLightPercent(lowPercent / 100)}${lowModel ? ` · ${displayName(lowModel)}` : ''}${lowSize}`}
              disabled={settingsLocked || !lowListed || !lowFits || !lowModel}
              bind:open={lowOpen}
            >
              <svelte:fragment slot="trigger">
                {#if areaPainted(row.id)}<span class="area-mark" aria-hidden="true"
                  ></span>{/if}<span class="fix-value-text">{lowValue}</span><svg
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
                At 100 % a night scene looks lit by day. Grain in the dark parts gets a little
                stronger: tick Noise if it shows.
              </p>
              {#if areasShown && takesArea(row.id)}
                <StepArea
                  painted={areaPainted(row.id)}
                  photoOpen={areas.open}
                  {paintClosed}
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
        {/if}
        {#if ticked && row.id === TEMPORAL_STEP && row.amount}
          {@const temporalValue = `${temporalPercent}%`}
          {#if inlineExpand}
            <button
              type="button"
              class="fix-value"
              class:expanded
              aria-expanded={expanded}
              aria-label={`${row.label} options, ${temporalValue}`}
              title={temporalValue}
              disabled={settingsLocked || !temporalListed}
              on:click={() => toggleExpanded(row.id)}
            >
              <span class="fix-value-text">{temporalValue}</span><svg
                class="pop-chevron tray-chevron"
                class:open={expanded}
                aria-hidden="true"
                xmlns="http://www.w3.org/2000/svg"
                width="12"
                height="12"
                viewBox="0 0 24 24"
                fill="none"
                stroke="currentColor"
                stroke-width="2.25"
                stroke-linecap="round"
                stroke-linejoin="round"><path d="m9 6 6 6-6 6" /></svg
              >
            </button>
          {:else}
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
              <StepModelSelect
                step={TEMPORAL_STEP}
                {models}
                {settings}
                {updateSettings}
                label="Method"
                tip={STEP_MODEL_TIPS.temporal_denoise}
                disabled={settingsLocked || !temporalListed}
                device={activeDevice}
              />
            </Popover>
          {/if}
        {/if}
        {#if ticked && row.id === 'deflicker' && deflickerCandidates.length > 0}
          {#if inlineExpand}
            <button
              type="button"
              class="fix-value"
              class:expanded
              aria-expanded={expanded}
              aria-label={`${row.label} options, ${deflickerValue}`}
              title={deflickerValue}
              disabled={settingsLocked}
              on:click={() => toggleExpanded(row.id)}
            >
              <span class="fix-value-text">{deflickerValue}</span><svg
                class="pop-chevron tray-chevron"
                class:open={expanded}
                aria-hidden="true"
                xmlns="http://www.w3.org/2000/svg"
                width="12"
                height="12"
                viewBox="0 0 24 24"
                fill="none"
                stroke="currentColor"
                stroke-width="2.25"
                stroke-linecap="round"
                stroke-linejoin="round"><path d="m9 6 6 6-6 6" /></svg
              >
            </button>
          {:else}
            <Popover
              label={`${row.label} options`}
              triggerLabel={`${row.label} options, ${deflickerValue}`}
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
                  stroke-linejoin="round"><path d="m6 9 6 6 6-6" /></svg
                >
              </svelte:fragment>
              <div class="fix-pop-head">{row.label}</div>
              <StepModelSelect
                step="deflicker"
                {models}
                {settings}
                {updateSettings}
                label="Method"
                tip={STEP_MODEL_TIPS.deflicker}
                disabled={settingsLocked}
                device={activeDevice}
              />
            </Popover>
          {/if}
        {/if}
        {#if ticked && row.source === 'step_stage' && row.sizes}
          {@const reflectionSize =
            reflectionMissing && reflectionChosen
              ? ` · ${dereflectDownload(reflectionChosen)}`
              : ''}
          {@const reflectionValue = `${DEREFLECT_FAMILY.label}${reflectionSize}`}
          {#if inlineExpand}
            <button
              type="button"
              class="fix-value"
              class:expanded
              aria-expanded={expanded}
              aria-label={`${row.label} options, ${DEREFLECT_FAMILY.label}${reflectionChosen ? ` · ${dereflectSizeName(reflectionChosen, reflectionSizes)}` : ''}${reflectionSize}`}
              title={`${DEREFLECT_FAMILY.label}${reflectionChosen ? ` · ${dereflectSizeName(reflectionChosen, reflectionSizes)}` : ''}${reflectionSize}`}
              disabled={settingsLocked || !reflectionListed || !reflectionFits}
              on:click={() => toggleExpanded(row.id)}
            >
              <span class="fix-value-text"
                >{reflectionChosen
                  ? `${dereflectSizeName(reflectionChosen, reflectionSizes)}${reflectionSize}`
                  : reflectionValue}</span
              ><svg
                class="pop-chevron tray-chevron"
                class:open={expanded}
                aria-hidden="true"
                xmlns="http://www.w3.org/2000/svg"
                width="12"
                height="12"
                viewBox="0 0 24 24"
                fill="none"
                stroke="currentColor"
                stroke-width="2.25"
                stroke-linecap="round"
                stroke-linejoin="round"><path d="m9 6 6 6-6 6" /></svg
              >
            </button>
          {:else}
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
                {#each reflectionSizes as size, index (size.model_id)}
                  {@const chosen = size.model_id === reflectionChosen?.model_id}
                  <button
                    type="button"
                    role="radio"
                    aria-checked={chosen}
                    tabindex={chosen || (!reflectionChosen && index === 0) ? 0 : -1}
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
                Removes what the glass reflects: you, the room, buildings behind you. The brightness
                of the photo can change a little.{reflectionChosen &&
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
        {/if}
        {#if ticked && row.source === 'fix_stage' && value}
          {#if inlineExpand}
            <button
              type="button"
              class={`fix-value${value === 'Needs your file' || value === 'No model for this fix' ? ' warn' : ''}`}
              class:expanded
              aria-expanded={expanded}
              title={valueTitle}
              disabled={settingsLocked}
              on:click={() => toggleExpanded(row.id)}
            >
              {#if pick}<span class="pick-mark" aria-hidden="true"
                ></span>{/if}{#if areaPainted(row.id)}<span class="area-mark" aria-hidden="true"
                ></span>{/if}<span class="fix-value-text"
                >{inlineFixSummary(parts, showStrength, entry, row)}{#if pick}<span
                    class="visually-hidden">, chosen by you</span
                  >{/if}{#if areaPainted(row.id)}<span class="visually-hidden"
                    >, on a painted area</span
                  >{/if}</span
              ><svg
                class="pop-chevron tray-chevron"
                class:open={expanded}
                aria-hidden="true"
                xmlns="http://www.w3.org/2000/svg"
                width="12"
                height="12"
                viewBox="0 0 24 24"
                fill="none"
                stroke="currentColor"
                stroke-width="2.25"
                stroke-linecap="round"
                stroke-linejoin="round"><path d="m9 6 6 6-6 6" /></svg
              >
            </button>
          {:else}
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
                  Can add artifacts to sharp pictures and line art. Skipped if the result is
                  unstable.
                </p>{/if}
              {#if row.id === 'colour'}<p class="fix-pop-note">
                  {mediaKind === 'video'
                    ? "Adds colour to black-and-white videos. Colours are the model's guess and are carried between frames so they stay steady."
                    : 'Adds guessed colour to black-and-white or near-grey photos. Do not use on faded colour photos: it replaces any remaining colour.'}
                </p>{/if}
              {#if areasShown && takesArea(row.id)}
                <StepArea
                  painted={areaPainted(row.id)}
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
        {/if}
      </div>
      {#if expanded && ticked}
        <div class="inline-tray" role="group" aria-label={`${row.label} options`}>
          {#if row.source === 'step_stage' && row.choice}
            {@const current = smoothingOf(stabiliseEntry)}
            <div class="tray-grid-row">
              <span class="tray-key">{row.choice.name}</span>
              <div class="seg-inline" role="radiogroup" aria-label={row.choice.name}>
                {#each row.choice.options as option (option.value)}
                  <button
                    type="button"
                    role="radio"
                    aria-checked={option.value === current}
                    tabindex={option.value === current ? 0 : -1}
                    class:active={option.value === current}
                    title={option.title}
                    on:keydown={radioGroupKeydown}
                    on:click={() => setSmoothing(row, option.value)}>{option.label}</button
                  >
                {/each}
              </div>
            </div>
          {:else if row.source === 'step_stage' && row.id === LOWLIGHT_STEP && row.amount}
            <div class="tray-grid-row">
              <label class="tray-key" for="lowlight-strength-inline">Lift</label>
              <div class="tray-slider">
                <input
                  id="lowlight-strength-inline"
                  type="range"
                  min={row.amount.min}
                  max={row.amount.max}
                  step={row.amount.step}
                  value={lowPercent}
                  aria-valuetext={`${lowPercent} %`}
                  on:input={(event) => dragLowLight(Number(event.currentTarget.value))}
                  on:change={(event) => setLowLight(Number(event.currentTarget.value))}
                  on:pointerup={() => setTimeout(endLowDraft, 0)}
                  on:pointercancel={endLowDraft}
                />
                <span class="tray-slider-num">{lowPercent}%</span>
              </div>
            </div>
            {#if lowModel}
              <div class="tray-grid-row tray-model-row">
                <span class="tray-key">Model</span>
                <span class="tray-static">{displayName(lowModel)}</span>
              </div>
            {/if}
            {#if areasShown && takesArea(row.id)}
              <div class="tray-grid-row">
                <span class="tray-key">Area</span>
                <div class="tray-area">
                  <span class:painted={areaPainted(row.id)}
                    >{areaPainted(row.id) ? 'Painted area' : 'Whole photo'}</span
                  >
                  <div class="tray-area-btns">
                    <button
                      type="button"
                      class="button tray-btn"
                      disabled={!areas.open || paintClosed}
                      title={paintClosed
                        ? PAINT_CLOSED
                        : areas.open
                          ? 'Paint where this step should work'
                          : 'Open a photo first.'}
                      on:click={() => paintArea(row.id, row.label)}
                      >{areaPainted(row.id) ? 'Edit…' : 'Paint mask…'}</button
                    >
                    {#if areaPainted(row.id)}
                      <button
                        type="button"
                        class="link-button muted"
                        disabled={!areas.open}
                        on:click={() => clearArea(row.id)}>Clear</button
                      >
                    {/if}
                  </div>
                </div>
              </div>
            {/if}
            <p class="tray-note">
              At 100 % a night scene looks lit by day. Tick Noise if dark grain shows.
            </p>
            {#if patchLink === 'photo'}
              <div class="tray-foot">
                <button
                  class="link-button muted"
                  type="button"
                  on:click={() => seeFixOnPhoto(LOWLIGHT_STEP)}>See on photo</button
                >
              </div>
            {/if}
          {:else if row.id === TEMPORAL_STEP && row.amount}
            <div class="tray-grid-row">
              <label class="tray-key" for="temporal-strength-inline">Strength</label>
              <div class="tray-slider">
                <input
                  id="temporal-strength-inline"
                  type="range"
                  min={row.amount.min}
                  max={row.amount.max}
                  step={row.amount.step}
                  value={temporalPercent}
                  aria-valuetext={`${temporalPercent} %`}
                  on:input={(event) => (temporalDraft = Number(event.currentTarget.value))}
                  on:change={(event) => setTemporal(Number(event.currentTarget.value))}
                  on:pointerup={() => (temporalDraft = null)}
                  on:pointercancel={() => (temporalDraft = null)}
                />
                <span class="tray-slider-num">{temporalPercent}%</span>
              </div>
            </div>
            <StepModelSelect
              step={TEMPORAL_STEP}
              {models}
              {settings}
              {updateSettings}
              label="Method"
              tip={STEP_MODEL_TIPS.temporal_denoise}
              disabled={settingsLocked || !temporalListed}
              device={activeDevice}
            />
          {:else if row.id === 'deflicker' && deflickerCandidates.length > 0}
            <StepModelSelect
              step="deflicker"
              {models}
              {settings}
              {updateSettings}
              label="Method"
              tip={STEP_MODEL_TIPS.deflicker}
              disabled={settingsLocked}
              device={activeDevice}
            />
          {:else if row.source === 'step_stage' && row.sizes}
            <div class="tray-grid-row">
              <span class="tray-key">Size</span>
              <div class="seg-inline" role="radiogroup" aria-label="Model size">
                {#each reflectionSizes as size, index (size.model_id)}
                  {@const chosen = size.model_id === reflectionChosen?.model_id}
                  <button
                    type="button"
                    role="radio"
                    aria-checked={chosen}
                    tabindex={chosen || (!reflectionChosen && index === 0) ? 0 : -1}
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
            </div>
            {#if reflectionChosen}
              <p class="tray-note">{sizeFacts(reflectionChosen, reflectionMissing)}</p>
            {/if}
            {#if patchLink === 'photo'}
              <div class="tray-foot">
                <button
                  class="link-button muted"
                  type="button"
                  on:click={() => seeFixOnPhoto(DEREFLECT_STEP)}>See on photo</button
                >
              </div>
            {/if}
          {:else if row.source === 'fix_stage' && value}
            {#if showStrength && row.choice}
              {@const current = strengthOf(entry)}
              <div class="tray-grid-row">
                <span class="tray-key">Strength</span>
                <div
                  class="seg-inline"
                  role="radiogroup"
                  aria-label={row.choice.name}
                  title={strengthListed
                    ? undefined
                    : "This engine cannot change a fix's strength. Update LocalSR."}
                >
                  {#each row.choice.options as option (option.value)}
                    {@const active = Math.abs(Number(option.value) - current) <= 0.005}
                    <button
                      type="button"
                      role="radio"
                      aria-checked={active}
                      tabindex={active ? 0 : -1}
                      class:active
                      disabled={!strengthListed && Number(option.value) < 1 && !active}
                      title={option.title}
                      on:keydown={radioGroupKeydown}
                      on:click={() => setStrength(row, Number(option.value))}>{option.label}</button
                    >
                  {/each}
                </div>
              </div>
            {/if}
            {@const selectedOption = options.find((option) => option.chosen)}
            {@const selectedMeta = formatModelMeta(selectedOption)}
            <div class="tray-grid-row tray-model-row">
              {#if listed}
                <div class="tray-model-head">
                  <label class="tray-key" for={`model-select-${row.id}`}>Model</label>
                  {#if selectedMeta}<span class="tray-model-meta">{selectedMeta}</span>{/if}
                </div>
                <select
                  id={`model-select-${row.id}`}
                  class="tray-select"
                  aria-label={`Model for ${row.label}`}
                  title={selectedOption ? formatModelOption(selectedOption) : undefined}
                  value={model?.model_id ?? (stage?.custom !== undefined ? '__custom__' : '')}
                  on:change={(event) => {
                    const chosen = models.find(
                      (candidate) => candidate.model_id === event.currentTarget.value,
                    );
                    if (chosen) pickFixModel(chosen, row.id as Exclude<FixKind, 'faces'>);
                  }}
                >
                  {#each options as option (option.modelId)}
                    <!-- The chosen one shows its name only, so the closed field is not cut; its tags
                         stand above it. The others keep their tags in the open list. -->
                    <option value={option.modelId} disabled={option.disabled}
                      >{option.chosen ? option.name : formatModelOption(option)}</option
                    >
                  {/each}
                </select>
              {:else}
                <span class="tray-key">Model</span>
                <span class="tray-static">{model ? displayName(model) : value}</span>
              {/if}
            </div>
            {#if areasShown && takesArea(row.id)}
              <div class="tray-grid-row">
                <span class="tray-key">Area</span>
                <div class="tray-area">
                  <span class:painted={areaPainted(row.id)}
                    >{areaPainted(row.id) ? 'Painted area' : 'Whole photo'}</span
                  >
                  <div class="tray-area-btns">
                    <button
                      type="button"
                      class="button tray-btn"
                      disabled={!areas.open || paintClosed}
                      title={paintClosed
                        ? PAINT_CLOSED
                        : areas.open
                          ? 'Paint where this step should work'
                          : 'Open a photo first.'}
                      on:click={() => paintArea(row.id, row.label)}
                      >{areaPainted(row.id) ? 'Edit…' : 'Paint mask…'}</button
                    >
                    {#if areaPainted(row.id)}
                      <button
                        type="button"
                        class="link-button muted"
                        disabled={!areas.open}
                        on:click={() => clearArea(row.id)}>Clear</button
                      >
                    {/if}
                  </div>
                </div>
              </div>
            {/if}
            {#if model && mayBeUnstable(model)}
              <p class="tray-note warn">
                <span class="tray-note-dot" aria-hidden="true">!</span>Can add artifacts to sharp
                pictures and line art; skipped if unstable.
              </p>
            {:else if row.id === 'colour'}
              <p class="tray-note">
                {mediaKind === 'video'
                  ? 'Adds colour to black-and-white videos, carried steady between frames.'
                  : 'Adds guessed colour to black-and-white or near-grey photos. Do not use on faded colour photos.'}
              </p>
            {:else if !listed && meta}
              <p class="tray-note">{meta}</p>
            {/if}
            <div class="tray-foot">
              {#if patchLink}
                {#if model && stage?.installed && patchLink === 'photo'}
                  <button
                    class="link-button muted"
                    type="button"
                    on:click={() => seeFixOnPhoto(row.id as FixKind)}
                    >See on {mediaKind === 'video' ? 'frame' : 'photo'}</button
                  >
                {:else}
                  <button
                    class="link-button muted"
                    type="button"
                    on:click={() => {
                      if (row.id === 'colour') openLibrary('browse', undefined, model?.model_id);
                      else
                        openLibrary(
                          stage?.role === 'primary' ? 'primary' : 'fix',
                          row.id as FixStageKind,
                          model?.model_id,
                        );
                    }}>See example</button
                  >
                {/if}
              {:else}<span></span>{/if}
              <button
                class="link-button"
                type="button"
                on:click={() => {
                  if (row.id === 'colour') openLibrary('browse', undefined, model?.model_id);
                  else
                    openLibrary(
                      stage?.role === 'primary' ? 'primary' : 'fix',
                      row.id as FixStageKind,
                    );
                }}>{listed ? `All ${libraryList.length} models…` : 'Open in library…'}</button
              >
            </div>
          {:else if row.id === AUDIO_STEP && audioModels.length > 1}
            <div class="tray-radio-list" role="radiogroup" aria-label="Audio model">
              {#each audioModels as model, index (model.model_id)}
                {@const chosen = model.model_id === resolvedAudioModel?.model_id}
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
                    {#if model.summary}<span class="tray-radio-summary">{model.summary}</span>{/if}
                  </span>
                </button>
              {/each}
            </div>
            {#if resolvedAudioModel && !resolvedAudioModel.installed && !downloadMap.has(resolvedAudioModel.model_id)}
              <p class="tray-note">
                {resolvedAudioModel.automated_download_allowed
                  ? `${formatBytes(resolvedAudioModel.total_size_bytes)} download`
                  : 'Needs your file'}
              </p>
            {/if}
          {/if}
        </div>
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
