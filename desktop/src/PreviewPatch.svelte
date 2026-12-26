<script lang="ts">
  /*
   * The preview patch: a framed square drawn in place over the photo, with one small pill of
   * controls above it (Move, the On/Off switch, A/B while comparing, Close) and one status pill
   * below it. The frame lives in a stage of its own that follows the viewer's zoom and pan, so
   * the picture and the 1 px line sit exactly on the source pixels. A comparison uses the same
   * pill as the single square (the owner's pick 2026-12-07: one look for every preview).
   */
  import { afterUpdate, onDestroy } from 'svelte';
  import { claimPatchKeysHint } from './lib/holdMHint';
  import { cropStyle } from './lib/compareRegions';
  import { activeLocale, formatNumber, t, translateTemplate } from './lib/i18n';
  import { radioGroupKeydown } from './lib/keyboard';
  import { plainError } from './lib/plainError';
  import {
    matchedSteps,
    frameOnScreen,
    movePatch,
    runningText as formatRunningText,
    shownStep,
    sideComplete,
    sideMark,
    snapRegion,
    type PatchArrow,
    type PatchPlanEntry,
  } from './lib/previewPatch';
  import Progress from './Progress.svelte';
  import type { PatchRegion, PatchState } from './lib/types';

  export let media: { id?: string; width: number; height: number };
  /** The viewer's own stage transform, so the frame zooms and pans with the photo. */
  export let stageStyle: string;
  export let zoom = 1;
  /** The viewer's canvas, its fitted stage and its pan, to tell where the square is on screen. */
  export let canvas = { width: 0, height: 0 };
  export let stage = { width: 0, height: 0 };
  export let pan = { x: 0, y: 0 };
  /** Where the patch is, in source pixels. */
  export let region: PatchRegion;
  /** Video frame index being previewed (`-1` for photos). */
  export let frameIndex = -1;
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
  } | null = null;
  /** The side the frame shows. */
  export let side: 'a' | 'b' = 'a';
  export let onUseB: () => void = () => {};
  /** The plan line's names, one per step. */
  export let plan: PatchPlanEntry[] = [];
  /** A chip the user pressed (`original` or a step key); null follows the newest step. */
  export let picked: string | null = null;
  /** `M` is held: the patch shows the original. */
  export let holdingOriginal = false;
  /** Pointer is over the viewer canvas or patch frame: M-hint only shows on pointer-over. */
  export let pointerOver = false;
  /** Space is held for canvas panning: let pointer events pass through the square. */
  export let spacePanning = false;
  /** The photo is being painted on: Space pans there, so it does not toggle the square. */
  export let painting = false;
  /**
   * Whether a key press belongs to the viewer (`PreviewPane`'s focus rule). Space toggles the
   * square only then; by default, with focus on nothing or inside the viewer.
   */
  export let keyInViewer: (event: KeyboardEvent) => boolean = (event) => {
    const target = event.target instanceof Element ? event.target : null;
    return (
      !target ||
      target === document.body ||
      target === document.documentElement ||
      target.closest('.patch-layer, .preview-pane') !== null
    );
  };
  /** Aggregate download progress for this square's missing models; null when not downloading. */
  export let downloadProgress: {
    phase: 'downloading' | 'verifying' | 'preparing';
    percent: number;
  } | null = null;
  /** Expected patch duration in seconds from device speed estimates, for 8s+ ETA display. */
  export let expectedSeconds = 0;
  /** The panel's line for a plan with nothing in it. */
  export let emptyReason = '';
  /** The row that opened the preview on a page of its own (1024 px): the bar names it. */
  export let backTo = '';
  export let onBack: () => void = () => {};
  /** Set when a comparison ends because settings changed; shown in the status pill for 4 s. */
  export let compareEnded = '';
  /** The Enhance panel is a page of its own: a step that needs a file can lead there. */
  export let openEnhance = false;
  export let onOpenEnhance: () => void = () => {};
  export let onMove: (region: PatchRegion) => void = () => {};
  /** `Update preview`: ask again and run even when the host would wait. */
  export let onUpdate: () => void = () => {};
  export let onRetry: () => void = () => {};
  export let onClose: () => void = () => {};

  const MOVE_DELAY = 250;
  const MOVE_THRESHOLD_PX = 10;

  let moving: PatchRegion | null = null;
  let moveTimer: ReturnType<typeof setTimeout> | undefined;
  let frameDrag: {
    pointerId: number;
    startX: number;
    startY: number;
    origin: PatchRegion;
    active: boolean;
    moved: boolean;
  } | null = null;
  let handleEl: HTMLButtonElement | undefined;
  let viewSwitchEl: HTMLDivElement | undefined;
  let originalViewBtn: HTMLButtonElement | undefined;
  let resultViewBtn: HTMLButtonElement | undefined;
  let sideGroupEl: HTMLDivElement | undefined;
  let sideABtn: HTMLButtonElement | undefined;
  let sideBBtn: HTMLButtonElement | undefined;
  let windowWidth = typeof window !== 'undefined' ? window.innerWidth : 1440;
  let compareEndedNotice = '';
  let compareEndedTimer: ReturnType<typeof setTimeout> | undefined;
  let lastCompareEnded = '';
  let now = Date.now();
  let runningSince = 0;
  let runningKey = '';
  let patchRunSince = 0;
  let wasComputing = false;
  let lastStaleEstimate = 0;
  let etaAnchorRemaining = 0;
  let etaAnchorAtMs = 0;
  let lastAnchorFrac = 0;
  let lastPrior = 0;
  let lastShownPct = 0;
  let holdMHintVisible = false;
  let holdMHintTimer: ReturnType<typeof setTimeout> | undefined;
  let holdMHintClaimedHere = false;
  let localPointerOver = false;
  let clock: ReturnType<typeof setInterval> | undefined;
  /** The pill's width, so it stays inside the canvas when the square is near an edge. */
  let pillWidth = 184;
  let pillEl: HTMLDivElement | undefined;
  afterUpdate(() => {
    const width = pillEl?.offsetWidth ?? 0;
    if (width > 0 && width !== pillWidth) pillWidth = width;
  });

  export function focusSquare(): void {
    handleEl?.focus();
  }

  /** Dismiss the one-time hold-M hint at once (e.g. on canvas press or M keydown). */
  export function dismissHint(): void {
    holdMHintVisible = false;
    clearTimeout(holdMHintTimer);
    holdMHintTimer = undefined;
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
    current.region.width === shown.width &&
    (frameIndex < 0 || current.frame_index === undefined || current.frame_index === frameIndex),
  );
  $: failed = current?.state === 'failed';
  $: steps = failed ? [] : matchedSteps(current, slotPlan);
  $: slotPending = compare && side === 'b' ? pending.b : pending.a;
  $: missingIndex = steps.findIndex((step) => step.state === 'missing');
  $: missingEntry = missingIndex >= 0 ? slotPlan[missingIndex] : undefined;
  $: targetCount =
    !compare && current && current.steps.length > 0 && current.steps.length < slotPlan.length
      ? current.steps.length
      : steps.length;
  $: targetSteps = steps.slice(0, targetCount);
  $: allStepsDone =
    targetSteps.length > 0 &&
    targetSteps.every((step) => step.state === 'done' || step.state === 'skipped');
  $: finalDoneIndex = (() => {
    if (!allStepsDone) return -1;
    for (let index = targetSteps.length - 1; index >= 0; index--) {
      if (targetSteps[index].state === 'done' && Boolean(targetSteps[index].url)) return index;
    }
    return -1;
  })();
  $: keptFinalIndex = (() => {
    if (missingIndex >= 0 || failed || loadingPhoto || !pictureHere) return -1;
    for (let index = targetSteps.length - 1; index >= 0; index--) {
      if (targetSteps[index].state === 'skipped') continue;
      return Boolean(targetSteps[index].url) ? index : -1;
    }
    return -1;
  })();
  $: endResultReady =
    !downloadProgress &&
    !slotPending &&
    current?.state === 'ready' &&
    pictureHere &&
    missingIndex < 0 &&
    finalDoneIndex >= 0;
  $: patchPointerOver = pointerOver || localPointerOver;
  $: if (endResultReady && patchPointerOver && !holdingOriginal) {
    if (!holdMHintClaimedHere && claimPatchKeysHint()) {
      holdMHintClaimedHere = true;
      holdMHintVisible = true;
      clearTimeout(holdMHintTimer);
      holdMHintTimer = setTimeout(() => {
        holdMHintVisible = false;
      }, 4000);
    }
  } else if (!endResultReady) {
    holdMHintClaimedHere = false;
    dismissHint();
  } else if (!patchPointerOver || holdingOriginal) {
    dismissHint();
  }
  $: pickedOriginal = picked === 'original';
  $: shownIndex = pickedOriginal
    ? -1
    : compare
      ? shownStep(steps, picked)
      : endResultReady
        ? finalDoneIndex
        : keptFinalIndex;
  $: peekResultIndex = compare ? shownStep(steps, null) : endResultReady ? finalDoneIndex : -1;
  $: showOriginal =
    moving !== null ||
    Boolean(downloadProgress) ||
    !pictureHere ||
    (holdingOriginal ? !pickedOriginal || peekResultIndex < 0 : shownIndex < 0);
  $: picture = showOriginal
    ? null
    : (steps[holdingOriginal && pickedOriginal ? peekResultIndex : shownIndex] ?? null);
  // The square is dashed while its picture is not of the current settings: while it waits for a
  // click, or while it runs and the picture on it is the last one of earlier settings.
  $: screenRect =
    canvas.width > 0 && stage.width > 0
      ? frameOnScreen(shown, image, stage, zoom, pan, canvas)
      : null;
  $: if (compare) {
    compareEndedNotice = '';
    clearTimeout(compareEndedTimer);
    compareEndedTimer = undefined;
  }
  $: if (compareEnded !== lastCompareEnded) {
    lastCompareEnded = compareEnded;
    clearTimeout(compareEndedTimer);
    compareEndedTimer = undefined;
    compareEndedNotice = compareEnded;
    if (compareEnded) {
      compareEndedTimer = setTimeout(() => {
        compareEndedNotice = '';
        compareEndedTimer = undefined;
      }, 4000);
    }
  }
  $: compactBack = windowWidth > 0 && windowWidth < 1100;

  $: handlePos = (() => {
    if (!screenRect || canvas.width <= 0 || canvas.height <= 0) return null;
    const centerX = (screenRect.left + screenRect.right) / 2;
    const half = Math.min(canvas.width / 2, pillWidth / 2 + 12);
    const clampedX = Math.max(half, Math.min(canvas.width - half, centerX));
    const preferredTop = screenRect.top - 32;
    const top =
      preferredTop >= 12
        ? Math.max(12, Math.min(canvas.height - 40, preferredTop))
        : Math.max(12, Math.min(canvas.height - 40, screenRect.top + 8));
    return { x: clampedX, y: top };
  })();
  $: statusPos = (() => {
    if (!screenRect || canvas.width <= 0 || canvas.height <= 0) return null;
    const centerX = (screenRect.left + screenRect.right) / 2;
    const clampedX = Math.max(108, Math.min(canvas.width - 108, centerX));
    const bottomClearance = frameIndex >= 0 ? 88 : 44;
    const preferredTop = screenRect.bottom + 8;
    const top =
      preferredTop <= canvas.height - bottomClearance
        ? Math.max(46, preferredTop)
        : Math.max(46, Math.min(canvas.height - bottomClearance, screenRect.bottom - 38));
    return { x: clampedX, y: top };
  })();
  $: waiting = current?.state === 'stale';
  $: olderPicture = picture !== null && picture.state !== 'done';
  $: keptPicture = steps.some((step) => step.url !== '' && step.state !== 'done');
  $: stalePicture = slotPending && picture !== null && !loadingPhoto && !failed;
  $: dashed = compare
    ? waiting || (current?.state === 'running' && olderPicture) || stalePicture
    : !endResultReady || moving !== null || (holdingOriginal && !pickedOriginal);
  $: outOfDate =
    (waiting ? keptPicture : current?.state === 'running' && olderPicture) || stalePicture;
  $: runningIndex = steps.findIndex((step) => step.state === 'running');
  $: nextIndex =
    runningIndex >= 0 ? runningIndex : steps.findIndex((step) => step.state === 'waiting');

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
  $: elapsed = Math.max(
    runningIndex >= 0 ? Math.floor(steps[runningIndex]?.seconds ?? 0) : 0,
    Math.floor((now - runningSince) / 1000),
  );
  $: runningText =
    current?.state === 'running' && nextIndex >= 0 && slotPlan[nextIndex]
      ? formatRunningText(steps[nextIndex], slotPlan[nextIndex].name, elapsed, $t)
      : '';
  $: staleSeconds = current?.estimate_seconds
    ? Math.max(1, Math.round(current.estimate_seconds))
    : 0;
  $: if (current?.state === 'stale' && (current?.estimate_seconds ?? 0) > 0) {
    lastStaleEstimate = current.estimate_seconds;
  } else if (
    current?.state === 'ready' ||
    current?.state === 'failed' ||
    current?.state === 'idle'
  ) {
    lastStaleEstimate = 0;
  }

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

  $: totalSteps = Math.max(1, slotPlan.length);
  $: doneSteps = steps.filter((step) => step.state === 'done' || step.state === 'skipped').length;
  $: runningStep = runningIndex >= 0 ? steps[runningIndex] : undefined;
  $: stepHasGranularProgress = Boolean(runningStep && (runningStep.total ?? 0) > 0);
  $: stepFraction = stepHasGranularProgress
    ? Math.max(0, Math.min(1, (runningStep?.done ?? 0) / Math.max(1, runningStep?.total ?? 1)))
    : 0;
  $: completedUnits = Math.min(totalSteps, doneSteps + stepFraction);
  $: patchComputing = Boolean(
    !loadingPhoto &&
    !downloadProgress &&
    !failed &&
    slotPlan.length > 0 &&
    (missingIndex < 0 || current?.state === 'running') &&
    current?.state !== 'stale' &&
    current?.state !== 'idle' &&
    current?.state !== 'busy' &&
    (current?.state === 'running' ||
      slotPending ||
      (current?.state !== 'ready' && !pictureHere && !frameDrag?.active)),
  );
  $: if (patchComputing && !wasComputing) {
    wasComputing = true;
    patchRunSince = Date.now();
    now = patchRunSince;
    if (picked === 'original') picked = null;
  } else if (!patchComputing && wasComputing) {
    wasComputing = false;
    patchRunSince = 0;
  }
  $: needClock = Boolean(runningKey) || patchComputing;
  $: if (needClock && !clock) {
    clock = setInterval(() => (now = Date.now()), 1000);
  } else if (!needClock && clock) {
    clearInterval(clock);
    clock = undefined;
  }
  function formatClock(totalSeconds: number): string {
    const whole = Math.max(0, Math.floor(totalSeconds));
    const hours = Math.floor(whole / 3600);
    const minutes = Math.floor((whole % 3600) / 60);
    const seconds = whole % 60;
    if (hours > 0) {
      return `${hours}:${minutes.toString().padStart(2, '0')}:${seconds.toString().padStart(2, '0')}`;
    }
    return `${minutes}:${seconds.toString().padStart(2, '0')}`;
  }

  function syncEtaAnchor(
    computing: boolean,
    stepFrac: number,
    hasGranular: boolean,
    priorSec: number,
    stepKey: string,
  ): void {
    if (!computing) {
      etaAnchorRemaining = 0;
      etaAnchorAtMs = 0;
      lastAnchorFrac = 0;
      lastPrior = 0;
      lastShownPct = 0;
      return;
    }
    const stamp = Date.now();
    const startMs = patchRunSince > 0 ? patchRunSince : stamp;
    const totalSpent = Math.max(0, (stamp - startMs) / 1000);
    if (priorSec > 0 && priorSec !== lastPrior && lastAnchorFrac === 0) {
      lastPrior = priorSec;
      etaAnchorRemaining = Math.max(1, priorSec - totalSpent);
      etaAnchorAtMs = stamp;
    }
    if (!hasGranular || !stepKey) return;
    const stepSpent = Math.max(0, (stamp - (runningSince > 0 ? runningSince : startMs)) / 1000);
    if (stepFrac > lastAnchorFrac + 0.005) {
      lastAnchorFrac = stepFrac;
      if (stepFrac >= 0.06 && stepSpent >= 0.6) {
        const observedStepRem = (stepSpent * (1 - stepFrac)) / stepFrac;
        if (priorSec > 0 && totalSteps === 1) {
          const priorRem = Math.max(0.5, priorSec - totalSpent);
          const weight = Math.min(1, stepFrac * 1.4);
          etaAnchorRemaining = (1 - weight) * priorRem + weight * observedStepRem;
        } else {
          const remainingSteps = Math.max(0, totalSteps - doneSteps - 1);
          const remainingPrior =
            priorSec > 0 && totalSteps > 1 ? priorSec * (remainingSteps / totalSteps) : 0;
          etaAnchorRemaining = Math.max(0.5, observedStepRem + remainingPrior);
        }
        etaAnchorAtMs = stamp;
      }
    }
  }

  $: progressDeterminate =
    slotPlan.length === 1
      ? Boolean(stepHasGranularProgress && (runningStep?.done ?? 0) > 0)
      : completedUnits > 0 && completedUnits < totalSteps;
  $: progressMax =
    slotPlan.length === 1 && stepHasGranularProgress ? (runningStep?.total ?? 1) : totalSteps;
  $: progressVal =
    slotPlan.length === 1 && stepHasGranularProgress ? (runningStep?.done ?? 0) : completedUnits;
  $: rawFraction = totalSteps > 0 ? Math.max(0, Math.min(0.99, completedUnits / totalSteps)) : 0;
  $: priorEstimate = Math.max(
    expectedSeconds,
    (current?.run_estimate_seconds && current.run_estimate_seconds > 0
      ? current.run_estimate_seconds
      : 0) ||
      (current?.estimate_seconds && current.estimate_seconds > 0 ? current.estimate_seconds : 0) ||
      lastStaleEstimate ||
      0,
  );
  $: if (runningKey === '') lastAnchorFrac = 0;
  $: syncEtaAnchor(
    patchComputing,
    stepFraction,
    stepHasGranularProgress,
    priorEstimate,
    runningKey,
  );
  $: patchElapsed =
    patchComputing && patchRunSince > 0 ? Math.max(0, Math.floor((now - patchRunSince) / 1000)) : 0;
  $: rawCountdown =
    patchComputing && etaAnchorRemaining > 0
      ? etaAnchorRemaining - Math.max(0, (now - etaAnchorAtMs) / 1000)
      : null;
  $: etaOverran = rawCountdown !== null && rawCountdown <= 1;
  $: etaRemaining =
    rawCountdown !== null && rawCountdown > 1 ? Math.max(2, Math.round(rawCountdown)) : null;
  $: showLongRunHud = Boolean(
    patchComputing &&
    (priorEstimate >= 8 ||
      patchElapsed >= 8 ||
      etaOverran ||
      (etaRemaining !== null && patchElapsed + etaRemaining >= 8)),
  );
  $: approxPercent = (() => {
    if (!patchComputing || !progressDeterminate) {
      lastShownPct = 0;
      return null;
    }
    const cap = stepHasGranularProgress ? 98 : 88;
    const pct = Math.min(cap, Math.max(lastShownPct, Math.round(rawFraction * 100)));
    lastShownPct = pct;
    return pct;
  })();
  $: activeStepOrdinal = Math.min(totalSteps, doneSteps + 1);
  $: fmtInt = (n: number) => formatNumber(n, { useGrouping: false });
  $: pctHeadline =
    totalSteps > 1
      ? approxPercent !== null
        ? $t('viewer.patch.stepHeadlinePercent', {
            step: fmtInt(activeStepOrdinal),
            total: fmtInt(totalSteps),
            percent: fmtInt(approxPercent),
          })
        : $t('viewer.patch.stepHeadline', {
            step: fmtInt(activeStepOrdinal),
            total: fmtInt(totalSteps),
          })
      : approxPercent !== null
        ? `~${fmtInt(approxPercent)}%`
        : $t('viewer.patch.working');
  $: timerText = formatClock(patchElapsed);
  // The estimate has run out: only the last step of the plan is the end of the work.
  $: etaText =
    etaRemaining !== null
      ? $t('viewer.patch.etaRemaining', { time: formatClock(etaRemaining) })
      : etaOverran
        ? activeStepOrdinal >= totalSteps
          ? $t('viewer.patch.finishing')
          : $t('viewer.patch.stillWorking')
        : '';
  type HintSegment = { kind: 'text'; text: string } | { kind: 'kbd'; text: string };
  $: holdMHintSegments = ((): HintSegment[] => {
    const template = translateTemplate(
      painting
        ? pickedOriginal
          ? 'viewer.holdM.forResult'
          : 'viewer.holdM.forOriginal'
        : pickedOriginal
          ? 'viewer.patch.keysHint.forResult'
          : 'viewer.patch.keysHint.forOriginal',
      undefined,
      $activeLocale,
    );
    const spaceLabel = $t('viewer.patch.spaceKey');
    const segments: HintSegment[] = [];
    for (const part of template.split(/(\{\{space\}\}|\{\{key\}\})/)) {
      if (part === '{{space}}') segments.push({ kind: 'kbd', text: spaceLabel });
      else if (part === '{{key}}') segments.push({ kind: 'kbd', text: 'M' });
      else if (part) segments.push({ kind: 'text', text: part });
    }
    return segments;
  })();
  $: barDeterminate = progressDeterminate;
  $: barMax = progressMax;
  $: barVal = progressVal;

  $: canDragHandle = !spacePanning;

  function togglePreviewResult(): void {
    if (loadingPhoto || failed || slotPlan.length === 0 || (!compare && !endResultReady)) return;
    dismissHint();
    picked = pickedOriginal ? null : 'original';
  }

  function selectPreviewOriginal(showOriginal: boolean): void {
    if (loadingPhoto || failed || slotPlan.length === 0 || (!compare && !endResultReady)) return;
    dismissHint();
    picked = showOriginal ? 'original' : null;
  }

  function handlePointerDown(event: PointerEvent): void {
    if (event.button !== 0 || !canDragHandle) return;
    if (stage.width <= 0 || stage.height <= 0 || zoom <= 0) return;
    event.stopPropagation();
    event.preventDefault();
    clearTimeout(moveTimer);
    moveTimer = undefined;
    frameDrag = {
      pointerId: event.pointerId,
      startX: event.clientX,
      startY: event.clientY,
      origin: moving ?? region,
      active: false,
      moved: false,
    };
    (event.currentTarget as HTMLElement).setPointerCapture?.(event.pointerId);
  }

  function handlePointerMove(event: PointerEvent): void {
    if (!frameDrag || event.pointerId !== frameDrag.pointerId) return;
    event.stopPropagation();
    const screenDist = Math.hypot(
      event.clientX - frameDrag.startX,
      event.clientY - frameDrag.startY,
    );
    if (!frameDrag.active) {
      if (screenDist < MOVE_THRESHOLD_PX) return;
      frameDrag = { ...frameDrag, active: true };
    }
    const pxPerSourceX = (stage.width * zoom) / image.width;
    const pxPerSourceY = (stage.height * zoom) / image.height;
    if (!(pxPerSourceX > 0) || !(pxPerSourceY > 0)) return;
    const dx = (event.clientX - frameDrag.startX) / pxPerSourceX;
    const dy = (event.clientY - frameDrag.startY) / pxPerSourceY;
    const next = snapRegion({ x: frameDrag.origin.x + dx, y: frameDrag.origin.y + dy }, image);
    if (next.x !== frameDrag.origin.x || next.y !== frameDrag.origin.y) {
      frameDrag.moved = true;
    }
    moving = next;
  }

  function handlePointerUp(event: PointerEvent): void {
    if (!frameDrag || event.pointerId !== frameDrag.pointerId) return;
    event.stopPropagation();
    const drag = frameDrag;
    frameDrag = null;
    const element = event.currentTarget as HTMLElement;
    if (element.hasPointerCapture?.(event.pointerId)) {
      element.releasePointerCapture?.(event.pointerId);
    }
    const done = moving;
    moving = null;
    if (drag.active && done && (drag.moved || done.x !== region.x || done.y !== region.y)) {
      onMove(done);
    }
  }

  function handleKeydown(event: KeyboardEvent): void {
    if (
      event.key === 'ArrowUp' ||
      event.key === 'ArrowDown' ||
      event.key === 'ArrowLeft' ||
      event.key === 'ArrowRight'
    ) {
      event.preventDefault();
      moveKey(event.key, event.shiftKey);
    }
  }

  /** What the status pill under the square says. */
  type SquareState =
    | { kind: 'idle' }
    | { kind: 'downloading'; phase: 'downloading' | 'verifying' | 'preparing'; percent: number }
    | { kind: 'running'; text: string }
    | { kind: 'waiting'; seconds: number }
    | { kind: 'missing'; name: string }
    | { kind: 'needsFile'; name: string; openEnhance: boolean }
    | { kind: 'failed'; error: string }
    | { kind: 'empty'; reason: string };
  $: barState = ((): SquareState => {
    if (loadingPhoto) return { kind: 'idle' };
    if (downloadProgress) {
      return {
        kind: 'downloading',
        phase: downloadProgress.phase,
        percent: Math.max(0, Math.min(100, Math.round(downloadProgress.percent))),
      };
    }
    if (failed) {
      return {
        kind: 'failed',
        error: current?.error ? plainError(current.error, '', $t).message : '',
      };
    }
    if (slotPlan.length === 0)
      return { kind: 'empty', reason: emptyReason || $t('viewer.patch.emptyReasonDefault') };
    if (missingIndex >= 0 && current?.state !== 'running') {
      return missingEntry?.needsPanel
        ? { kind: 'needsFile', name: missingEntry.name, openEnhance }
        : {
            kind: 'missing',
            name:
              missingEntry?.modelName || missingEntry?.name || $t('viewer.patch.sideModelFallback'),
          };
    }
    if (current?.state === 'stale') return { kind: 'waiting', seconds: staleSeconds };
    if (runningText) return { kind: 'running', text: runningText };
    return { kind: 'idle' };
  })();

  const nameIn = (entries: readonly PatchPlanEntry[]) => (id: string) =>
    entries.find((entry) => entry.modelId === id)?.modelName ?? id;

  $: aMark = compare && plan.length > 0 ? sideMark(patch, pending.a, nameIn(plan), $t) : '';
  $: bMark = compare ? sideMark(patchB, pending.b, nameIn(bEntries), $t) : '';
  $: aComplete =
    !compare ||
    plan.length === 0 ||
    sideComplete(patch, media.id ?? patch?.media_id ?? '', region, pending.a);
  $: bComplete =
    !compare || sideComplete(patchB, media.id ?? patchB?.media_id ?? '', region, pending.b);
  // `Use B` waits until both sides show their last step for this place.
  $: bReady = aComplete && bComplete;
  // The switch shows what the square shows: holding M flips it for as long as M is down.
  $: originalNow = holdingOriginal ? !pickedOriginal : pickedOriginal;
  $: switchOn = endResultReady && !originalNow;

  /**
   * Space shows the original or the result, as the switch does (GUI check 18 Dec, item 5): once
   * per press, only with focus in the viewer, never while painting (Space pans there). A focused
   * control answers Space itself, so the switch is not toggled twice.
   */
  function spaceKey(event: KeyboardEvent, target: Element | null): void {
    if (painting || spacePanning || event.defaultPrevented) return;
    if (!showFrame || loadingPhoto || !endResultReady) return;
    if (!keyInViewer(event)) return;
    if (
      target?.closest(
        'button, a[href], [role="button"], [role="switch"], [role="slider"], [role="checkbox"], [role="radio"], [role="tab"]',
      ) &&
      !target.closest('.patch-move-handle, .patch-view-btn')
    )
      return;
    event.preventDefault();
    if (event.repeat) return;
    dismissHint();
    const active = document.activeElement;
    const focusInsideSwitch = Boolean(
      (viewSwitchEl && active instanceof Node && viewSwitchEl.contains(active)) ||
      target?.closest('.patch-view-btn'),
    );
    const nextOriginal = !pickedOriginal;
    togglePreviewResult();
    if (focusInsideSwitch) {
      (nextOriginal ? originalViewBtn : resultViewBtn)?.focus();
    }
  }

  function flipKey(event: KeyboardEvent): void {
    if (event.metaKey || event.ctrlKey || event.altKey) return;
    const target = event.target instanceof Element ? event.target : null;
    if (
      target?.closest(
        'input, textarea, select, [contenteditable], [aria-modal="true"], [role="listbox"], [role="combobox"], [role="menu"]',
      )
    )
      return;
    if (event.key.toLowerCase() === 'm') {
      dismissHint();
      return;
    }
    if (event.key === ' ') {
      spaceKey(event, target);
      return;
    }
    if (event.repeat || event.defaultPrevented) return;
    if (compare && compare.kind !== 'plan' && event.key.toLowerCase() === 'x') {
      event.preventDefault();
      const nextSide = side === 'a' ? 'b' : 'a';
      const active = document.activeElement;
      const focusInside = Boolean(
        sideGroupEl && active instanceof Node && sideGroupEl.contains(active),
      );
      side = nextSide;
      if (focusInside) (nextSide === 'a' ? sideABtn : sideBBtn)?.focus();
    }
  }

  onDestroy(() => {
    clearTimeout(moveTimer);
    clearTimeout(holdMHintTimer);
    clearTimeout(compareEndedTimer);
    clearInterval(clock);
  });
</script>

<svelte:window bind:innerWidth={windowWidth} on:keydown={flipKey} />

{#if showFrame && !loadingPhoto}
  <div class="patch-layer">
    <div class="patch-stage" style={stageStyle}>
      <!-- svelte-ignore a11y_no_static_element_interactions -->
      <div
        class="patch-frame"
        class:dashed={dashed || (pickedOriginal && !holdingOriginal) || Boolean(frameDrag?.active)}
        class:computing={patchComputing}
        class:dragging={Boolean(frameDrag?.active)}
        class:unmeasured={!screenRect}
        role="group"
        aria-label={$t('viewer.patch.squareAria')}
        style={cropStyle(
          { ...shown, target_width: shown.width, target_height: shown.height },
          image,
        )}
        data-testid="patch-frame"
        on:pointerenter={() => (localPointerOver = true)}
        on:pointerleave={() => (localPointerOver = false)}
      >
        {#if picture?.url}<img src={picture.url} alt="" decoding="async" draggable="false" />{/if}
      </div>
    </div>
    {#if screenRect}
      <div
        class="patch-frame-outline"
        class:dashed={dashed || (pickedOriginal && !holdingOriginal) || Boolean(frameDrag?.active)}
        class:computing={patchComputing}
        aria-hidden="true"
        style={`left:${screenRect.left}px;top:${screenRect.top}px;width:${Math.max(0, screenRect.right - screenRect.left)}px;height:${Math.max(0, screenRect.bottom - screenRect.top)}px`}
      ></div>
    {/if}
    <!-- One pill for every preview: Move, On/Off, A/B only for two models, Close. -->
    {#if handlePos}
      <div
        class="patch-handle-bar"
        class:dragging={Boolean(frameDrag?.active)}
        role="group"
        aria-label={$t('viewer.patch.controlsAria')}
        style={`left:${handlePos.x}px;top:${handlePos.y}px`}
        bind:this={pillEl}
        on:pointerdown|stopPropagation
      >
        {#if backTo && compactBack}
          <button
            type="button"
            class="patch-status-btn patch-back-btn patch-back-icon"
            aria-label={$t('viewer.patch.backTo', { target: backTo })}
            title={$t('viewer.patch.backTo', { target: backTo })}
            on:click={onBack}
          >
            <svg
              aria-hidden="true"
              width="12"
              height="12"
              viewBox="0 0 12 12"
              fill="none"
              stroke="currentColor"
              stroke-width="1.6"
              stroke-linecap="round"
              stroke-linejoin="round"
            >
              <path d="M9.5 6H2.5M5.5 3 2.5 6l3 3" />
            </svg>
          </button>
          <span class="patch-handle-sep" aria-hidden="true"></span>
        {/if}
        <button
          bind:this={handleEl}
          type="button"
          class="patch-move-handle"
          aria-label={$t('viewer.patch.moveAria')}
          title={$t('viewer.patch.moveTitle')}
          on:pointerdown={handlePointerDown}
          on:pointermove={handlePointerMove}
          on:pointerup={handlePointerUp}
          on:pointercancel={handlePointerUp}
          on:keydown={handleKeydown}
        >
          <svg aria-hidden="true" width="10" height="10" viewBox="0 0 12 12" fill="currentColor">
            <circle cx="3" cy="2.5" r="1.15" />
            <circle cx="9" cy="2.5" r="1.15" />
            <circle cx="3" cy="6" r="1.15" />
            <circle cx="9" cy="6" r="1.15" />
            <circle cx="3" cy="9.5" r="1.15" />
            <circle cx="9" cy="9.5" r="1.15" />
          </svg>
          <span>
            {frameDrag?.active ? $t('viewer.patch.dropToPlace') : $t('viewer.patch.move')}
          </span>
        </button>
        <span class="patch-handle-sep" aria-hidden="true"></span>
        <div
          bind:this={viewSwitchEl}
          class="patch-view-switch"
          role="radiogroup"
          aria-label={$t('viewer.patch.toggleAria')}
        >
          <button
            bind:this={originalViewBtn}
            type="button"
            role="radio"
            class="patch-view-btn"
            class:active={endResultReady ? originalNow : true}
            aria-checked={endResultReady ? originalNow : true}
            tabindex={originalNow || !endResultReady ? 0 : -1}
            disabled={!endResultReady}
            aria-keyshortcuts={painting ? undefined : 'Space'}
            title={!endResultReady
              ? patchComputing
                ? $t('viewer.patch.generatingTitle')
                : $t('viewer.patch.notReadyTitle')
              : $t('viewer.patch.showOriginalPeekTitle')}
            on:keydown={radioGroupKeydown}
            on:click={() => selectPreviewOriginal(true)}
          >
            {$t('modelExample.original')}
          </button>
          <button
            bind:this={resultViewBtn}
            type="button"
            role="radio"
            class="patch-view-btn"
            class:active={switchOn}
            aria-checked={switchOn}
            tabindex={switchOn ? 0 : -1}
            disabled={!endResultReady}
            aria-keyshortcuts={painting ? undefined : 'Space'}
            title={!endResultReady
              ? patchComputing
                ? $t('viewer.patch.generatingTitle')
                : $t('viewer.patch.notReadyTitle')
              : $t('viewer.patch.showResultPeekTitle')}
            on:keydown={radioGroupKeydown}
            on:click={() => selectPreviewOriginal(false)}
          >
            {$t('modelExample.resultFallback')}
          </button>
        </div>
        {#if compare && compare.kind !== 'plan'}
          <!-- A suggestion's Preview shows the suggestion; On/Off compares it with the original.
               Two models cannot be said with On/Off, so a model comparison keeps A/B and Use B. -->
          <span class="patch-handle-sep" aria-hidden="true"></span>
          <div
            bind:this={sideGroupEl}
            class="patch-side-group"
            role="group"
            aria-label={compare.groupLabel ?? $t('viewer.patch.compareModelsAria')}
            title={$t('viewer.patch.flipTitle')}
          >
            <button
              bind:this={sideABtn}
              type="button"
              class="patch-side-btn"
              class:incomplete={Boolean(aMark)}
              aria-pressed={side === 'a'}
              title={aMark || `A: ${compare.aName}`}
              on:click={() => (side = 'a')}
            >
              <b>A</b>
              {compare.aName}
            </button>
            <button
              bind:this={sideBBtn}
              type="button"
              class="patch-side-btn"
              class:incomplete={Boolean(bMark)}
              aria-pressed={side === 'b'}
              title={bMark || `B: ${compare.bName}`}
              on:click={() => (side = 'b')}
            >
              <b>B</b>
              {compare.bName}
            </button>
          </div>
          <!-- A model tried from the library has no card, so its pill says Use B. Close keeps A. -->
          <span class="patch-handle-sep" aria-hidden="true"></span>
          <button
            type="button"
            class="patch-status-btn patch-back-btn"
            disabled={!bReady}
            title={bReady
              ? $t('viewer.patch.useBTitle', { name: compare.bName })
              : $t('viewer.patch.useBDisabledTitle')}
            on:click={onUseB}
          >
            {$t('viewer.patch.useB')}
          </button>
        {/if}
        {#if backTo && !compactBack}
          <span class="patch-handle-sep" aria-hidden="true"></span>
          <button
            type="button"
            class="patch-status-btn patch-back-btn"
            title={$t('viewer.patch.backTo', { target: backTo })}
            on:click={onBack}
          >
            {$t('viewer.patch.backTo', { target: backTo })}
          </button>
        {/if}
        <span class="patch-handle-sep" aria-hidden="true"></span>
        <button
          type="button"
          class="patch-close-btn"
          aria-label={$t('viewer.section.closeAria')}
          title={$t('viewer.patch.closeTitle')}
          on:click={onClose}
        >
          <svg
            aria-hidden="true"
            width="10"
            height="10"
            viewBox="0 0 12 12"
            fill="none"
            stroke="currentColor"
            stroke-width="1.8"
            stroke-linecap="round"
          >
            <path d="M2.5 2.5 9.5 9.5M9.5 2.5 2.5 9.5" />
          </svg>
        </button>
      </div>
    {/if}
    {#if statusPos && !frameDrag?.active}
      {#if patchComputing}
        <div
          class="patch-status-pill loading"
          class:with-eta={showLongRunHud}
          class:with-notice={Boolean(compareEndedNotice)}
          role="status"
          aria-live="off"
          aria-label={$t('viewer.patch.previewingAria')}
          style={`left:${statusPos.x}px;top:${statusPos.y}px`}
          on:pointerdown|stopPropagation
        >
          {#if compareEndedNotice}
            <span class="patch-status-text">{compareEndedNotice}</span>
          {/if}
          <Progress
            class="patch-progress"
            label={$t('viewer.patch.progressAria')}
            value={barDeterminate && barMax > 0 ? barVal / barMax : null}
          />
          {#if showLongRunHud}
            <div class="patch-progress-meta">
              <span class="patch-pct-text">{pctHeadline}</span>
              <span class="patch-eta-text">{timerText}{etaText ? ` · ${etaText}` : ''}</span>
            </div>
          {/if}
        </div>
      {:else if barState.kind === 'downloading'}
        <div
          class="patch-status-pill"
          role="status"
          aria-live="off"
          style={`left:${statusPos.x}px;top:${statusPos.y}px`}
          on:pointerdown|stopPropagation
        >
          <span class="patch-status-text">
            {barState.phase === 'verifying'
              ? $t('download.phase.verifying')
              : barState.phase === 'preparing'
                ? $t('modelLibrary.download.preparingMacPercent', {
                    percent: fmtInt(barState.percent),
                  })
                : $t('viewer.patch.downloadingPercent', {
                    percent: fmtInt(barState.percent),
                  })}
          </span>
        </div>
      {:else if barState.kind === 'waiting'}
        <div
          class="patch-status-pill"
          role="group"
          aria-label={$t('viewer.patch.updateAria')}
          style={`left:${statusPos.x}px;top:${statusPos.y}px`}
          on:pointerdown|stopPropagation
        >
          <button
            type="button"
            class="patch-status-btn"
            on:click={() => {
              flushMove();
              onUpdate();
            }}
          >
            {staleSeconds
              ? $t('viewer.patch.updateButtonEta', { seconds: fmtInt(staleSeconds) })
              : $t('viewer.patch.updateButton')}
          </button>
        </div>
      {:else if barState.kind === 'missing'}
        <div
          class="patch-status-pill"
          role="status"
          style={`left:${statusPos.x}px;top:${statusPos.y}px`}
          on:pointerdown|stopPropagation
        >
          <span class="patch-status-text">
            {$t('viewer.patch.sideNotDownloaded', { name: barState.name })}
          </span>
        </div>
      {:else if barState.kind === 'needsFile'}
        <div
          class="patch-status-pill"
          role="status"
          style={`left:${statusPos.x}px;top:${statusPos.y}px`}
          on:pointerdown|stopPropagation
        >
          <span class="patch-status-text">
            {$t('viewer.patch.needsYourFile', { name: barState.name })}
          </span>
          {#if barState.openEnhance}
            <button type="button" class="patch-status-btn" on:click={onOpenEnhance}>
              {$t('viewer.patch.openEnhance')}
            </button>
          {/if}
        </div>
      {:else if barState.kind === 'empty'}
        <div
          class="patch-status-pill"
          role="status"
          style={`left:${statusPos.x}px;top:${statusPos.y}px`}
          on:pointerdown|stopPropagation
        >
          <span class="patch-status-text">{barState.reason}</span>
        </div>
      {:else if barState.kind === 'failed'}
        <div
          class="patch-status-pill error"
          role="alert"
          style={`left:${statusPos.x}px;top:${statusPos.y}px`}
          on:pointerdown|stopPropagation
        >
          <span class="patch-status-text">{barState.error || $t('viewer.patch.failed')}</span>
          <button
            type="button"
            class="patch-status-btn"
            on:click={() => {
              flushMove();
              onRetry();
            }}
          >
            {$t('common.retry')}
          </button>
        </div>
      {:else if compareEndedNotice}
        <div
          class="patch-status-pill notice"
          role="status"
          style={`left:${statusPos.x}px;top:${statusPos.y}px`}
          on:pointerdown|stopPropagation
        >
          <span class="patch-status-text">{compareEndedNotice}</span>
        </div>
      {:else if holdMHintVisible && endResultReady}
        <div
          class="viewer-note hold-m-hint patch-hold-m-hint"
          aria-hidden="true"
          style={`left:${statusPos.x}px;top:${statusPos.y}px;bottom:auto`}
        >
          {#each holdMHintSegments as seg}{#if seg.kind === 'kbd'}<kbd>
                {seg.text}
              </kbd>{:else}{seg.text}{/if}{/each}
        </div>
      {/if}
    {/if}
  </div>
{/if}
