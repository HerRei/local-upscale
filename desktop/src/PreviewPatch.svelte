<script lang="ts">
  /*
   * The preview patch: a framed square drawn in place over the photo, and the bar at the top of
   * the viewer with the step chips and the state. The frame lives in a stage of its own that
   * follows the viewer's zoom and pan, so the picture and the 1 px line sit exactly on the
   * source pixels. The bar shows whenever the preview is on; the frame only when its picture
   * can be placed.
   */
  import { onDestroy } from 'svelte';
  import PatchBar, { type PatchBarState } from './PatchBar.svelte';
  import type { StepChip } from './lib/jobSteps';
  import { cropStyle } from './lib/compareRegions';
  import {
    matchedSteps,
    frameOnScreen,
    movePatch,
    patchChips,
    resultZoom,
    runningText as formatRunningText,
    shownStep,
    sideComplete,
    sideMark,
    viewInsideFrame,
    type PatchArrow,
    type PatchPlanEntry,
  } from './lib/previewPatch';
  import type { PatchRegion, PatchState } from './lib/types';

  export let media: { id?: string; width: number; height: number };
  /** The viewer's own stage transform, so the frame zooms and pans with the photo. */
  export let stageStyle: string;
  export let zoom = 1;
  /** The viewer's canvas, its fitted stage and its pan, to tell where the square is on screen. */
  export let canvas = { width: 0, height: 0 };
  export let stage = { width: 0, height: 0 };
  export let pan = { x: 0, y: 0 };
  /** The viewer zooms to this (relative to Fit) and centres on the square. */
  export let onZoomTo: (zoom: number) => void = () => {};
  /** Where the patch is, in source pixels. */
  export let region: PatchRegion;
  /** The frame is drawn: its picture or the original can be placed on the photo. */
  export let showFrame = true;
  /** The photo is still loading: only Original, and no frame. */
  export let loadingPhoto = false;
  export let patch: PatchState | null = null;
  /** Two models: variant B's state and the names of both sides; null without a comparison. */
  export let patchB: PatchState | null = null;
  /** Per slot: the picture is of earlier settings, and the host has not reported the new run. */
  export let pending = { a: false, b: false };
  export let compare: {
    kind?: 'model' | 'plan';
    label?: string;
    groupLabel?: string;
    aName: string;
    bName: string;
    /** The plan slot B replaces (`noise`, `upscale`) and the model it runs there. */
    fix?: string;
    modelId?: string;
    bEntries?: PatchPlanEntry[];
    useTitle?: string;
    keepTitle?: string;
    error?: string;
    tip?: string;
  } | null = null;
  /** The side the frame shows. */
  export let side: 'a' | 'b' = 'a';
  export let onUseB: () => void = () => {};
  export let onKeepA: () => void = () => {};
  /** The plan line's names, one per step. */
  export let plan: PatchPlanEntry[] = [];
  /** A chip the user pressed (`original` or a step key); null follows the newest step. */
  export let picked: string | null = null;
  /** `M` is held: the patch shows the original. */
  export let holdingOriginal = false;
  /** Size shown on the download button, such as `30 MB`; empty when not known. */
  export let downloadSize = '';
  /** The panel's line for a plan with nothing in it. */
  export let emptyReason = 'Nothing to run. Pick what to fix, or choose a larger size.';
  /** The row that opened the preview on a page of its own (1024 px): the bar names it. */
  export let backTo = '';
  export let onBack: () => void = () => {};
  /** The Enhance panel is a page of its own: a step that needs a file can lead there. */
  export let openEnhance = false;
  export let onOpenEnhance: () => void = () => {};
  export let onMove: (region: PatchRegion) => void = () => {};
  /** `Update preview`: ask again and run even when the host would wait. */
  export let onUpdate: () => void = () => {};
  export let onDownload: () => void = () => {};
  export let onRetry: () => void = () => {};
  export let onShowSquare: () => void = () => {};
  export let onClose: () => void = () => {};

  const MOVE_DELAY = 250;

  let moving: PatchRegion | null = null;
  let moveTimer: ReturnType<typeof setTimeout> | undefined;
  let now = Date.now();
  let runningSince = 0;
  let runningKey = '';
  let clock: ReturnType<typeof setInterval> | undefined;
  let bar: PatchBar | undefined;

  export function focusSquare(): void {
    bar?.focusSquare();
  }

  // Both sides compare one square of the photo; the side shown owns the chips, the picture and
  // the state text.
  $: current = compare && side === 'b' ? patchB : patch;
  $: bEntries = compare
    ? compare.bEntries
      ? compare.bEntries
      : compare.fix && compare.modelId
        ? plan.map((entry) =>
            entry.key === compare.fix
              ? { ...entry, modelId: compare.modelId, modelName: compare.bName }
              : entry,
          )
        : plan
    : plan;
  $: slotPlan = compare && side === 'b' ? bEntries : plan;
  $: image = { width: Math.max(1, media.width), height: Math.max(1, media.height) };
  $: shown = moving ?? region;
  // A picture belongs to the position it was made for: while the patch moves, or the host has
  // not answered for the new position yet, the frame shows the original.
  $: pictureHere = Boolean(
    current?.region &&
    current.region.x === shown.x &&
    current.region.y === shown.y &&
    current.region.width === shown.width,
  );
  $: failed = current?.state === 'failed';
  $: steps = failed ? [] : matchedSteps(current, slotPlan);
  $: chips = failed ? patchChips(null, []) : patchChips(current, slotPlan);
  $: pickedOriginal = picked === 'original';
  $: shownIndex = pickedOriginal ? -1 : shownStep(steps, picked);
  $: showOriginal = holdingOriginal || moving !== null || !pictureHere || shownIndex < 0;
  $: picture = showOriginal ? null : (steps[shownIndex] ?? null);
  // The square is dashed while its picture is not of the current settings: while it waits for a
  // click, or while it runs and the picture on it is the last one of earlier settings.
  // `Zoom to N%`: the pressed step is an upscale, and the viewer is below its own pixels.
  $: pictureScale = picture && picture.kind === 'upscale' ? picture.width / shown.width : 0;
  $: resultTarget = stage.width > 0 ? resultZoom(image, stage, pictureScale) : null;
  $: zoomToPercent =
    resultTarget !== null && zoom < resultTarget - 0.005 ? Math.round(resultTarget * 100) : null;
  // `Inside the square`: the view lies wholly inside it, so no edge of its frame can be seen.
  $: insideSquare =
    canvas.width > 0 &&
    viewInsideFrame(frameOnScreen(shown, image, stage, zoom, pan, canvas), canvas);
  $: waiting = current?.state === 'stale';
  $: olderPicture = picture !== null && picture.state !== 'done';
  $: keptPicture = steps.some((step) => step.url !== '' && step.state !== 'done');
  $: stalePicture =
    (compare && side === 'b' ? pending.b : pending.a) &&
    picture !== null &&
    !loadingPhoto &&
    !failed;
  $: dashed = waiting || (current?.state === 'running' && olderPicture) || stalePicture;
  $: outOfDate =
    (waiting ? keptPicture : current?.state === 'running' && olderPicture) || stalePicture;
  $: runningIndex = steps.findIndex((step) => step.state === 'running');
  $: nextIndex =
    runningIndex >= 0 ? runningIndex : steps.findIndex((step) => step.state === 'waiting');
  $: missingIndex = steps.findIndex((step) => step.state === 'missing');
  $: missingEntry = missingIndex >= 0 ? slotPlan[missingIndex] : undefined;

  $: stepChips = chips.map((chip): StepChip => {
    const missing = chip.state === 'missing';
    return {
      id: chip.id,
      label: missing ? chip.label.replace(/^↓ /, '') : chip.label,
      pressed: chip.index === shownIndex,
      disabled: chip.disabled,
      skipped: chip.state === 'skipped',
      running: chip.state === 'running',
      missing,
      title: chip.title,
    };
  });
  // Loading, a failed request and an empty plan have nothing to show but the original.
  $: onlyOriginal = loadingPhoto || failed || slotPlan.length === 0;
  $: barChips = onlyOriginal ? stepChips.slice(0, 1) : stepChips;

  // Whole seconds of the running step, counted here because the host reports a time only at
  // the step's end.
  $: {
    const key = current?.state === 'running' && runningIndex >= 0 ? `${runningIndex}` : '';
    if (key !== runningKey) {
      runningKey = key;
      runningSince = Date.now();
      now = runningSince;
    }
  }
  $: if (runningKey && !clock) {
    clock = setInterval(() => (now = Date.now()), 1000);
  } else if (!runningKey && clock) {
    clearInterval(clock);
    clock = undefined;
  }
  $: elapsed = Math.max(
    runningIndex >= 0 ? Math.floor(steps[runningIndex]?.seconds ?? 0) : 0,
    Math.floor((now - runningSince) / 1000),
  );
  $: runningText =
    current?.state === 'running' && nextIndex >= 0 && slotPlan[nextIndex]
      ? formatRunningText(steps[nextIndex], slotPlan[nextIndex].name, elapsed)
      : '';
  $: staleSeconds = current?.estimate_seconds
    ? Math.max(1, Math.round(current.estimate_seconds))
    : 0;

  function settle(next: PatchRegion): void {
    moving = next;
    clearTimeout(moveTimer);
    moveTimer = setTimeout(() => {
      moveTimer = undefined;
      const done = moving;
      moving = null;
      if (done) onMove(done);
    }, MOVE_DELAY);
  }

  /** A move still waiting out its delay is reported now: what the bar does next is for that square. */
  export function flushMove(): void {
    if (moveTimer === undefined) return;
    clearTimeout(moveTimer);
    moveTimer = undefined;
    const done = moving;
    moving = null;
    if (done) onMove(done);
  }

  /** The square goes to `next`: it shows the original at once and the request follows. */
  export function moveTo(next: PatchRegion): void {
    settle(next);
  }

  function moveKey(key: PatchArrow, shift: boolean): void {
    settle(movePatch(moving ?? region, key, shift, image));
  }

  /** What the bar says between the chips and Show square. */
  $: barState = ((): PatchBarState => {
    if (loadingPhoto) return { kind: 'idle' };
    if (failed) return { kind: 'failed', error: current?.error ?? '' };
    if (slotPlan.length === 0) return { kind: 'empty', reason: emptyReason };
    if (missingIndex >= 0 && current?.state !== 'running') {
      return missingEntry?.needsPanel
        ? { kind: 'needsFile', name: missingEntry.name, openEnhance }
        : { kind: 'missing', size: downloadSize };
    }
    if (current?.state === 'stale') return { kind: 'waiting', seconds: staleSeconds };
    if (runningText) return { kind: 'running', text: runningText };
    return { kind: 'idle' };
  })();

  const nameIn = (entries: readonly PatchPlanEntry[]) => (id: string) =>
    entries.find((entry) => entry.modelId === id)?.modelName ?? id;

  $: aMark = compare && plan.length > 0 ? sideMark(patch, pending.a, nameIn(plan)) : '';
  $: bMark = compare ? sideMark(patchB, pending.b, nameIn(bEntries)) : '';
  $: aComplete =
    !compare ||
    plan.length === 0 ||
    sideComplete(patch, media.id ?? patch?.media_id ?? '', region, pending.a);
  $: bComplete =
    !compare || sideComplete(patchB, media.id ?? patchB?.media_id ?? '', region, pending.b);
  $: barCompare = compare
    ? {
        label: compare.label ?? 'Compare models',
        groupLabel: compare.groupLabel,
        aName: compare.aName,
        bName: compare.bName,
        side,
        bReady: aComplete && bComplete,
        aMark,
        bMark,
        useTitle: compare.useTitle,
        keepTitle: compare.keepTitle,
        error: compare.error,
        tip: compare.tip,
      }
    : null;

  function flipKey(event: KeyboardEvent): void {
    if (!compare || event.key.toLowerCase() !== 'x' || event.repeat) return;
    if (event.metaKey || event.ctrlKey || event.altKey) return;
    const target = event.target instanceof Element ? event.target : null;
    if (target?.closest('input, textarea, select, [contenteditable], [aria-modal="true"]')) return;
    event.preventDefault();
    side = side === 'a' ? 'b' : 'a';
  }

  function pick(id: string): void {
    picked = id;
  }

  onDestroy(() => {
    clearTimeout(moveTimer);
    clearInterval(clock);
  });
</script>

<svelte:window on:keydown={flipKey} />

{#if showFrame && !loadingPhoto}
  <div class="patch-layer">
    <div class="patch-stage" style={stageStyle}>
      <div
        class="patch-frame"
        class:dashed
        style={`${cropStyle({ ...shown, target_width: shown.width, target_height: shown.height }, image)};--zoom:${zoom}`}
        data-testid="patch-frame"
      >
        {#if picture?.url}<img src={picture.url} alt="" decoding="async" draggable="false" />{/if}
      </div>
    </div>
  </div>
{/if}
<PatchBar
  bind:this={bar}
  chips={barChips}
  state={barState}
  {outOfDate}
  {insideSquare}
  zoomTo={zoomToPercent}
  onZoomTo={() => resultTarget !== null && onZoomTo(resultTarget)}
  {backTo}
  compare={barCompare}
  onPick={pick}
  onShowSquare={() => {
    flushMove();
    onShowSquare();
  }}
  onMove={moveKey}
  onUpdate={() => {
    flushMove();
    onUpdate();
  }}
  {onDownload}
  onRetry={() => {
    flushMove();
    onRetry();
  }}
  {onClose}
  {onBack}
  {onOpenEnhance}
  onSide={(next) => (side = next)}
  {onUseB}
  {onKeepA}
/>
