<script lang="ts">
  import { createEventDispatcher, onDestroy, onMount } from 'svelte';
  const dispatch = createEventDispatcher<{ compatibilityneeded: void }>();
  import { comparisonFromKey, comparisonFromPointer } from './lib/comparison';
  import { formatNumber, t } from './lib/i18n';
  import { toLowerCaseLocale } from './lib/i18n/format';
  import CropGuide from './CropGuide.svelte';
  import ViewerHud from './ViewerHud.svelte';
  import SplitHandle from './SplitHandle.svelte';
  import CornerLabels from './CornerLabels.svelte';
  import InlineMessage from './InlineMessage.svelte';
  import type { ViewerBackground } from './lib/viewerBackground';
  import VideoTransport from './VideoTransport.svelte';
  import { commonDuration, synchronizationDecision } from './lib/video-sync';
  import { moveHandle, setIn, setOut, type SectionRange } from './lib/videoSection';
  import { createCompareWebglRenderer, type CompareWebglRenderer } from './lib/compareVideoWebgl';
  import type { CompareVideoSources } from './lib/types';
  import {
    clampPan,
    comparisonGeometry,
    fitSize,
    panBounds,
    pointerCenteredPan,
    zoomLimits,
  } from './lib/viewport';

  export let originalSrc: string;
  // Empty before a job has a result: the source plays alone, without a divider.
  export let enhancedSrc: string;
  /** Optional frame-paired single combined video for zero-drift Original/Enhanced playback. */
  export let combined: CompareVideoSources | undefined = undefined;
  export let frameMatched = false;
  // Probed source size; the original's own frame size replaces it once loaded.
  export let sourceWidth = 0;
  export let sourceHeight = 0;
  export let compare = 50;
  // Chosen in the preview header; holding M there shows the original.
  export let view: 'original' | 'split' | 'enhanced' = 'split';
  /** Frames per second of the result (or of the source alone); 0 hides the frame steps. */
  /** Stabilise's crop, a fraction of each edge, drawn over a clip that plays alone. */
  export let cropGuide: number | null = null;
  export let fps = 0;
  /** Image sequence playback mode: displays `frame i of n` and honours Source rate changes (W-20). */
  export let sequence = false;
  export let sequenceFrames = 0;
  /** What a stopped job kept, as the host measured it in the file: frames and seconds. */
  export let keptFrames = 0;
  export let keptSeconds = 0;
  /** The source's own frame count, for a source shown alone: a sub-second clip whose
   *  container runs longer than its frames is counted by them (GUI test R2 B2-10). */
  export let sourceFrames = 0;
  export let viewerBackground: ViewerBackground = 'checker';
  export let setViewerBackground: (value: ViewerBackground) => void = () => {};
  export let peeking = false;
  /** Label shown for the result side (model name or "Result"). */
  export let resultLabel = '';
  export let onCanvasPress: () => void = () => {};
  export let useWebgl = true;
  $: effectiveResultLabel = resultLabel || $t('modelExample.resultFallback');

  /**
   * The section the preview runs (seconds), drawn on the timeline. Playback loops inside it. The
   * frame rate of the source snaps its ends; the pane keeps the range and hears every change.
   */
  export let section: SectionRange | null = null;
  export let sectionFps = 0;
  export let onSectionChange: (range: SectionRange) => void = () => {};
  /**
   * The result is the clip of a section: the original is the whole video, and its time is the
   * clip's plus this many seconds. The clip plays over and over, starting by itself.
   */
  export let originalOffset = 0;
  export let loops = false;
  /** Where the player starts once it knows its length (seconds), and how fast: a player that comes back. */
  export let startTime = 0;
  export let startRate = 1;
  /** A compatible copy covers only this interval of the shared timeline. */
  export let windowStart: number | undefined = undefined;
  export let fullDuration: number | undefined = undefined;
  export let onWindowSeek: (time: number, rate: number) => void = () => {};
  /**
   * Playback reached the end of the window and the video goes on: the pane loads the window that
   * starts at `time` in place, and this player plays on from there.
   */
  export let onWindowContinue: (time: number, rate: number) => void = () => {};
  /** Playback is close to the end of the window: the pane can make the next one ahead of time. */
  export let onWindowPrefetch: (time: number) => void = () => {};
  $: localStart = windowStart ?? 0;
  $: windowed = useCombined && windowStart !== undefined;
  $: windowEnd = localStart + (combined?.duration ?? 0);
  // The host cuts windows at multiples of this many seconds (video_comparison_sources).
  const PREVIEW_WINDOW_SECONDS = 10;
  const PREFETCH_LEAD_SECONDS = 5;
  $: nextWindowStart =
    Math.floor(localStart / PREVIEW_WINDOW_SECONDS) * PREVIEW_WINDOW_SECONDS +
    PREVIEW_WINDOW_SECONDS;
  $: playbackEnd = section
    ? sequenceDuration > 0
      ? section.end * sequenceRateScale
      : section.end
    : duration;
  $: continuesIntoNextWindow = windowed && nextWindowStart < playbackEnd;
  let windowLoading = false;
  let windowResume = false;
  let windowPrefetched = false;

  const RATES = [0.5, 1, 1.5, 2];

  let viewport: HTMLDivElement;
  // Without a result, the source plays in the audible `enhanced` element,
  // which drives time and playback in both modes; `original` stays unset.
  let original: HTMLVideoElement | undefined;
  let enhanced: HTMLVideoElement;
  let combinedAudio: HTMLAudioElement | undefined;
  let combinedCanvasEl: HTMLCanvasElement | undefined;
  let combinedGl: CompareWebglRenderer | null = null;
  let combined2dCtx: CanvasRenderingContext2D | null = null;
  let combinedGlFailed = false;
  let combinedCanvasIs2d = false;
  let combinedPainted = false;
  let lastCombinedUrl = '';
  let combinedFrameId: number | undefined;
  let combinedRafId: number | undefined;
  let combinedSeekFrameId: number | undefined;
  type DirectSide = 'original' | 'enhanced';
  type CapturedFrame = { time: number; canvas: HTMLCanvasElement };
  let originalCanvas: HTMLCanvasElement;
  let enhancedCanvas: HTMLCanvasElement;
  let pairedTime: number | undefined;
  let pairWaitingSince = 0;
  let directFailed = false;
  /** When the two decoders last failed to present the same frame for a second while playing. */
  let directStalls: number[] = [];
  const directFrames: Record<DirectSide, CapturedFrame[]> = { original: [], enhanced: [] };
  const directCallbacks: Partial<Record<DirectSide, number>> = {};
  $: exactDirect =
    frameMatched &&
    !useCombined &&
    !single &&
    fps > 0 &&
    typeof HTMLVideoElement.prototype.requestVideoFrameCallback === 'function';
  let combinedSeekTimer: ReturnType<typeof setTimeout> | undefined;
  let lastCombinedFrame: number | null = null;
  let lastCombinedTime = -1;
  let playing = false;
  let currentTime = 0;
  let duration = 0;
  let playbackRate = 1;
  let playbackError = '';
  let originalLoaded = false;
  let enhancedLoaded = false;
  let loopAutoStarted = false;
  let pointerOver = false;

  // The same stage as a photo: fitted on the canvas, zoomed and panned as one
  // layer, with the divider in viewport coordinates so it keeps its place.
  let canvasWidth = 1;
  let canvasHeight = 1;
  let frameWidth = 0;
  let frameHeight = 0;
  let zoom = 1;
  let panX = 0;
  let panY = 0;
  let panning = false;
  let panMoved = false;
  let comparing = false;
  let panStart = { x: 0, y: 0, panX: 0, panY: 0 };

  $: frame = {
    width: frameWidth || sourceWidth || 16,
    height: frameHeight || sourceHeight || 9,
  };
  $: fitted = fitSize({ width: canvasWidth, height: canvasHeight }, frame);
  $: limits = zoomLimits(frame, fitted);
  $: actualPixelZoom = Math.max(limits.min, Math.min(limits.max, limits.actual));
  $: panLimit = panBounds({ width: canvasWidth, height: canvasHeight }, fitted, zoom);
  $: canPanViewport = panLimit.x > 0.5 || panLimit.y > 0.5;
  $: comparison = comparisonGeometry(
    { width: canvasWidth, height: canvasHeight },
    fitted,
    zoom,
    { x: panX, y: panY },
    compare,
  );
  $: single = !enhancedSrc;
  $: displayView = view;
  // A pair plays from its two slots; the source alone (no result yet) from a one-slot window.
  $: useCombined = Boolean(
    combined &&
    combined.video_url &&
    (single ? combined.slots.length === 1 : combined.slots.length >= 2),
  );
  $: if ((combined?.video_url ?? '') !== lastCombinedUrl) {
    // The next window replaces this one in place: start again from the pane's start time.
    clearPendingSeeks();
    if (lastCombinedUrl) {
      originalLoaded = false;
      enhancedLoaded = false;
    }
    if (lastCombinedUrl && windowLoading) {
      started = false;
      originalMeta = false;
      enhancedMeta = false;
    }
    windowPrefetched = false;
    lastCombinedUrl = combined?.video_url ?? '';
    combinedGlFailed = !useWebgl;
    combinedPainted = false;
    combinedAudioFallback = false;
    lastAudioSyncAt = 0;
    lastCombinedFrame = null;
    lastCombinedTime = -1;
  }
  let combinedAudioFallback = false;
  let lastAudioSyncAt = 0;
  $: primaryCombinedAudioUrl = useCombined ? combined?.slots[single ? 0 : 1]?.audio_url || '' : '';
  $: combinedAudioUrl =
    useCombined && primaryCombinedAudioUrl
      ? combinedAudioFallback && enhancedSrc && !windowed
        ? enhancedSrc
        : primaryCombinedAudioUrl
      : '';
  $: effectiveOriginalOffset = useCombined ? 0 : originalOffset;
  // Steps go by the result's frames. A kept part's length is kept_frames / fps when both
  // are known, so audio overhang in the container does not stretch the frame grid.
  $: keptDuration =
    keptFrames > 0 && fps > 0 ? keptFrames / fps : keptSeconds > 0 ? keptSeconds : 0;
  $: frameRate =
    keptFrames > 0 && fps > 0
      ? fps
      : keptFrames > 0 && keptSeconds > 0
        ? keptFrames / keptSeconds
        : keptFrames > 0 && duration > 0 && duration < 1
          ? keptFrames / duration
          : fps;
  $: frameCount =
    keptFrames > 0
      ? keptFrames
      : sequence && sequenceFrames > 0
        ? sequenceFrames
        : sourceFrames > 0 && duration > 0 && duration < 1
          ? sourceFrames
          : frameRate > 0 && duration > 0
            ? Math.max(1, Math.ceil(duration * frameRate - 1e-6))
            : 0;
  $: sequenceDuration =
    sequence && sequenceFrames > 0 && frameRate > 0 ? sequenceFrames / frameRate : 0;
  $: sequenceRateScale = sequenceDuration > 0 && duration > 0 ? duration / sequenceDuration : 1;
  $: effectivePlaybackRate = Math.max(0.0625, Math.min(16, playbackRate * sequenceRateScale));
  $: if (sequence && effectivePlaybackRate) {
    if (original && original.playbackRate !== effectivePlaybackRate) {
      original.playbackRate = effectivePlaybackRate;
    }
    if (enhanced && enhanced.playbackRate !== effectivePlaybackRate) {
      enhanced.playbackRate = effectivePlaybackRate;
    }
  }
  $: displayDuration = sequenceDuration > 0 ? sequenceDuration : duration;
  $: displayTime =
    sequenceDuration > 0 && sequenceRateScale > 0 ? currentTime / sequenceRateScale : currentTime;
  // At the very end the last frame shows: the index stays on it.
  $: frameIndex = Math.max(0, Math.min(frameCount - 1, Math.floor(displayTime * frameRate + 1e-6)));
  $: clip = single
    ? 0
    : displayView === 'original'
      ? 100
      : displayView === 'enhanced'
        ? 0
        : comparison.imagePercent;

  function currentPanBounds(scale = zoom) {
    return panBounds({ width: canvasWidth, height: canvasHeight }, fitted, scale);
  }

  function updateViewport(): void {
    if (!viewport) return;
    const bounds = viewport.getBoundingClientRect();
    canvasWidth = Math.max(1, bounds.width);
    canvasHeight = Math.max(1, bounds.height);
  }

  // Keep zoom and pan inside the limits whenever the canvas or frame changes.
  $: {
    const bounded = Math.max(limits.min, Math.min(limits.max, zoom));
    if (bounded !== zoom) zoom = bounded;
    const pan = clampPan(
      { x: panX, y: panY },
      panBounds({ width: canvasWidth, height: canvasHeight }, fitted, bounded),
    );
    if (pan.x !== panX) panX = pan.x;
    if (pan.y !== panY) panY = pan.y;
  }

  export function setZoom(next: number, clientX?: number, clientY?: number): void {
    const raw = Math.max(limits.min, Math.min(limits.max, next));
    const bounded = Math.abs(raw - 1) < 0.01 ? 1 : raw;
    if (bounded === zoom) return;
    if (bounded === 1 || !viewport) {
      zoom = bounded;
      panX = 0;
      panY = 0;
      return;
    }
    const bounds = viewport.getBoundingClientRect();
    const pan = pointerCenteredPan(
      { x: panX, y: panY },
      {
        x: (clientX ?? bounds.left + bounds.width / 2) - bounds.left - bounds.width / 2,
        y: (clientY ?? bounds.top + bounds.height / 2) - bounds.top - bounds.height / 2,
      },
      zoom,
      bounded,
      currentPanBounds(bounded),
    );
    zoom = bounded;
    panX = pan.x;
    panY = pan.y;
  }

  /** Fit keeps the divider where it was put. */
  export function fitView(): void {
    zoom = 1;
    panX = 0;
    panY = 0;
  }

  export function actualSize(): void {
    setZoom(actualPixelZoom);
  }

  function wheel(event: WheelEvent): void {
    if (event.deltaY === 0) return;
    event.preventDefault();
    setZoom(zoom * (event.deltaY < 0 ? 1.12 : 1 / 1.12), event.clientX, event.clientY);
  }

  let dragBounds: { left: number; width: number } | null = null;

  /** A new divider position, held on the visible part of the frame. */
  function updateComparison(clientX: number): void {
    const bounds = dragBounds ?? viewport.getBoundingClientRect();
    compare = comparisonGeometry(
      { width: canvasWidth, height: canvasHeight },
      fitted,
      zoom,
      { x: panX, y: panY },
      comparisonFromPointer(clientX, bounds.left, bounds.width),
    ).percent;
  }

  function pointerDown(event: PointerEvent): void {
    if (event.button !== 0) return;
    const target = event.target instanceof Element ? event.target : null;
    if (target?.closest('button, input, select, textarea')) return;
    onCanvasPress();
    if (!single && view === 'split' && target?.closest('.compare-line')) {
      const rect = viewport.getBoundingClientRect();
      dragBounds = { left: rect.left, width: rect.width };
      comparing = true;
      updateComparison(event.clientX);
      viewport.setPointerCapture?.(event.pointerId);
      event.preventDefault();
      event.stopPropagation();
      return;
    }
    const bounds = currentPanBounds();
    const canPan = bounds.x > 0 || bounds.y > 0;
    if (canPan) {
      panning = true;
      panMoved = false;
      panStart = { x: event.clientX, y: event.clientY, panX, panY };
      viewport.setPointerCapture?.(event.pointerId);
      event.preventDefault();
    }
  }

  function pointerMove(event: PointerEvent): void {
    if (comparing) {
      updateComparison(event.clientX);
      event.preventDefault();
      return;
    }
    if (!panning) return;
    const dx = event.clientX - panStart.x;
    const dy = event.clientY - panStart.y;
    if (!panMoved && Math.hypot(dx, dy) > 4) {
      panMoved = true;
    }
    const pan = clampPan(
      {
        x: panStart.panX + dx,
        y: panStart.panY + dy,
      },
      currentPanBounds(),
    );
    panX = pan.x;
    panY = pan.y;
  }

  function pointerUp(event: PointerEvent): void {
    panning = false;
    panMoved = false;
    comparing = false;
    dragBounds = null;
    if (viewport.hasPointerCapture?.(event.pointerId))
      viewport.releasePointerCapture?.(event.pointerId);
  }

  function compareKeyDown(event: KeyboardEvent): void {
    // Keys step through the visible frame, the range the slider reports.
    const next = comparisonFromKey(100 - comparison.enhancedPercent, event.key, event.shiftKey);
    if (next === null) return;
    const x = comparison.left + ((comparison.right - comparison.left) * next) / 100;
    compare = (x / canvasWidth) * 100;
    event.preventDefault();
  }

  function stopCombinedClock(): void {
    if (combinedFrameId !== undefined) enhanced?.cancelVideoFrameCallback?.(combinedFrameId);
    if (combinedRafId !== undefined) cancelAnimationFrame(combinedRafId);
    combinedFrameId = undefined;
    combinedRafId = undefined;
  }

  function stopCombinedSeekPaint(): void {
    if (combinedSeekFrameId !== undefined) {
      enhanced?.cancelVideoFrameCallback?.(combinedSeekFrameId);
      combinedSeekFrameId = undefined;
    }
    if (combinedSeekTimer !== undefined) {
      clearTimeout(combinedSeekTimer);
      combinedSeekTimer = undefined;
    }
  }

  function schedulePausedSeekPaint(): void {
    stopCombinedSeekPaint();
    if (!useCombined || !enhanced || playing) return;
    if (enhanced.requestVideoFrameCallback) {
      combinedSeekFrameId = enhanced.requestVideoFrameCallback((_now, metadata) => {
        combinedSeekFrameId = undefined;
        paintCombined(true, metadata?.presentedFrames);
      });
    } else {
      combinedSeekTimer = setTimeout(() => {
        combinedSeekTimer = undefined;
        if (!playing) paintCombined(true);
      }, 100);
    }
  }

  function combinedSourceFrame(): { width: number; height: number } {
    return {
      width: enhanced?.videoWidth || combined?.width || 1,
      height: enhanced?.videoHeight || combined?.height || 1,
    };
  }

  function fallbackCombinedTo2d(): void {
    combinedGl?.destroy();
    combinedGl = null;
    combined2dCtx = null;
    combinedCanvasIs2d = false;
    if (!combinedGlFailed) combinedGlFailed = true;
  }

  function drawCombinedFrame(): boolean {
    if (!useCombined || !combined || !enhancedLoaded) return false;
    const s0 = combined.slots[0];
    // The source alone fills both sides of the (hidden) divider.
    const s1 = combined.slots[1] ?? s0;
    if (!s0 || !s1 || s0.width <= 0 || s0.height <= 0 || s1.width <= 0 || s1.height <= 0)
      return false;
    const sourceFrame = combinedSourceFrame();
    const split = Math.max(0, Math.min(1, clip / 100));
    const maxW = Math.max(s0.width, s1.width);
    const maxH = Math.max(s0.height, s1.height);
    const dpr = typeof window !== 'undefined' ? Math.min(2, window.devicePixelRatio || 1) : 1;
    // Uniform scale keeps the backing aspect ratio identical to the fitted stage.
    const scale = Math.min(
      1,
      Math.max(
        1 / Math.max(1, maxW, maxH),
        Math.min((fitted.width * zoom * dpr) / maxW, (fitted.height * zoom * dpr) / maxH),
      ),
    );
    const targetW = Math.max(1, Math.round(maxW * scale));
    const targetH = Math.max(1, Math.round(maxH * scale));
    if (!combinedGlFailed && combinedGl && !combinedGl.lost && !combinedGl.failed) {
      const drew = combinedGl.draw(targetW, targetH, s0, s1, sourceFrame, split);
      if (drew) combinedPainted = true;
      return drew;
    }
    if (
      combinedGlFailed &&
      combinedCanvasIs2d &&
      combinedCanvasEl &&
      enhanced &&
      enhanced.readyState >= 2
    ) {
      if (!combined2dCtx) combined2dCtx = combinedCanvasEl.getContext('2d', { alpha: false });
      if (!combined2dCtx) return false;
      if (combinedCanvasEl.width !== targetW) combinedCanvasEl.width = targetW;
      if (combinedCanvasEl.height !== targetH) combinedCanvasEl.height = targetH;
      const splitPx = Math.round(targetW * split);
      if (splitPx > 0) {
        const sw0 = Math.max(1, Math.round((s0.width * splitPx) / targetW));
        combined2dCtx.drawImage(enhanced, s0.x, s0.y, sw0, s0.height, 0, 0, splitPx, targetH);
      }
      if (splitPx < targetW) {
        const sx1 = s1.x + Math.round((s1.width * splitPx) / targetW);
        const sw1 = Math.max(1, s1.x + s1.width - sx1);
        combined2dCtx.drawImage(
          enhanced,
          sx1,
          s1.y,
          sw1,
          s1.height,
          splitPx,
          0,
          targetW - splitPx,
          targetH,
        );
      }
      combinedPainted = true;
      return true;
    }
    return false;
  }

  function paintCombined(force = true, presentedFrames?: number): void {
    if (!useCombined || !enhanced || enhanced.readyState < 2 || !enhancedLoaded) return;
    if (!force) {
      if (presentedFrames !== undefined) {
        if (presentedFrames === lastCombinedFrame) return;
      } else if (enhanced.currentTime === lastCombinedTime) {
        return;
      }
    }
    if (!combinedGlFailed && combinedGl && !combinedGl.lost && !combinedGl.failed) {
      const upload = combinedGl.upload(enhanced);
      if (upload === 'not-ready') return;
      if (upload === 'error') {
        fallbackCombinedTo2d();
        return;
      }
      lastCombinedFrame = presentedFrames ?? null;
      lastCombinedTime = enhanced.currentTime;
      drawCombinedFrame();
      return;
    }
    if (!combinedGlFailed && (!combinedGl || combinedGl.lost || combinedGl.failed)) {
      fallbackCombinedTo2d();
      return;
    }
    lastCombinedFrame = presentedFrames ?? null;
    lastCombinedTime = enhanced.currentTime;
    drawCombinedFrame();
  }

  function stopDualClock(): void {
    for (const side of ['original', 'enhanced'] as const) {
      const id = directCallbacks[side];
      if (id !== undefined)
        (side === 'original' ? original : enhanced)?.cancelVideoFrameCallback?.(id);
      delete directCallbacks[side];
    }
  }

  function clearDirectFrames(): void {
    directFrames.original.length = 0;
    directFrames.enhanced.length = 0;
    pairedTime = undefined;
    pairWaitingSince = 0;
  }

  // Keep recent frames from both decoders and commit them together at the
  // same presentation timestamp. The tolerance covers container time-base
  // rounding and stays well below one frame interval, including VFR playback.
  function captureDirectFrame(side: DirectSide, video: HTMLVideoElement, time: number): void {
    if (
      !exactDirect ||
      directFailed ||
      !originalCanvas ||
      !enhancedCanvas ||
      video.seeking ||
      video.readyState < 2
    )
      return;
    const timestamp = time - (side === 'original' ? effectiveOriginalOffset : 0);
    const tolerance = Math.min(0.002, 0.25 / fps);
    const matches = (frame: CapturedFrame) => Math.abs(frame.time - timestamp) <= tolerance;
    const frames = directFrames[side];
    if (frames.some(matches)) return;
    const canvas = frames.length >= 2 ? frames.shift()!.canvas : document.createElement('canvas');
    if (canvas.width !== video.videoWidth) canvas.width = video.videoWidth;
    if (canvas.height !== video.videoHeight) canvas.height = video.videoHeight;
    const context = canvas.getContext('2d', { alpha: false });
    if (!canvas.width || !canvas.height) return;
    if (!context) {
      directFailed = true;
      dispatch('compatibilityneeded');
      return;
    }
    context.drawImage(video, 0, 0);
    frames.push({ time: timestamp, canvas });
    const other = directFrames[side === 'original' ? 'enhanced' : 'original'];
    const match = other.find(matches);
    if (!match) {
      // A file can pass canPlayType but present a different timing grid.
      // Switch to a bounded paired window if the decoders cannot agree. A paused
      // player, or a side that is still seeking or buffering, is not a stall.
      const other = side === 'original' ? enhanced : original;
      if (!playing || !other || other.seeking || other.readyState < 2) {
        pairWaitingSince = 0;
        return;
      }
      const now = performance.now();
      if (!pairWaitingSince) pairWaitingSince = now;
      else if (now - pairWaitingSince > 1000) {
        // One stall (a busy decoder, a slow disk) starts pairing again; only stalls that
        // keep coming switch the session to the paired copy.
        directStalls = [...directStalls.filter((at) => now - at < 60_000), now];
        if (directStalls.length >= 3) {
          directFailed = true;
          dispatch('compatibilityneeded');
          return;
        }
        clearDirectFrames();
      }
      return;
    }
    pairWaitingSince = 0;
    if (
      pairedTime !== undefined &&
      (Math.abs(timestamp - pairedTime) <= tolerance || (playing && timestamp < pairedTime))
    )
      return;
    const pair = side === 'original' ? [canvas, match.canvas] : [match.canvas, canvas];
    for (const [visible, captured] of [
      [originalCanvas, pair[0]],
      [enhancedCanvas, pair[1]],
    ] as const) {
      if (visible.width !== captured.width) visible.width = captured.width;
      if (visible.height !== captured.height) visible.height = captured.height;
      visible.getContext('2d', { alpha: false })?.drawImage(captured, 0, 0);
    }
    pairedTime = timestamp;
  }

  function scheduleDualClock(side: DirectSide): void {
    const video = side === 'original' ? original : enhanced;
    if (
      !exactDirect ||
      directFailed ||
      !video?.requestVideoFrameCallback ||
      directCallbacks[side] !== undefined
    )
      return;
    directCallbacks[side] = video.requestVideoFrameCallback((_now, metadata) => {
      delete directCallbacks[side];
      captureDirectFrame(side, video, metadata.mediaTime);
      scheduleDualClock(side);
    });
  }

  function syncCombinedAudio(): void {
    if (!useCombined || !combinedAudio || !combinedAudioUrl || !enhanced) return;
    const cap = finiteDuration(combinedAudio);
    const t = enhanced.currentTime || 0;
    if (enhanced.paused || enhanced.seeking || enhanced.readyState < 3 || (cap > 0 && t >= cap)) {
      if (!combinedAudio.paused) combinedAudio.pause();
      return;
    }
    if (combinedAudio.playbackRate !== effectivePlaybackRate)
      combinedAudio.playbackRate = effectivePlaybackRate;
    const nowMs = performance.now();
    const threshold = combinedAudio.paused ? 0.04 : 0.45;
    const cooldown = combinedAudio.paused ? 0 : 1500;
    if (
      !combinedAudio.seeking &&
      (cooldown === 0 || nowMs - lastAudioSyncAt >= cooldown) &&
      Math.abs(combinedAudio.currentTime - t) > threshold
    ) {
      lastAudioSyncAt = nowMs;
      combinedAudio.currentTime = cap > 0 ? Math.min(t, cap) : t;
    }
    if (combinedAudio.paused && combinedAudio.readyState >= 2) {
      void combinedAudio.play().catch(() => {});
    }
  }

  function scheduleCombinedClock(): void {
    stopCombinedClock();
    if (!useCombined || !playing || !enhanced || enhanced.paused) return;
    if (enhanced.requestVideoFrameCallback) {
      combinedFrameId = enhanced.requestVideoFrameCallback((_now, metadata) => {
        stopCombinedClock();
        paintCombined(false, metadata?.presentedFrames);
        syncCombinedAudio();
        scheduleCombinedClock();
      });
      return;
    }
    combinedRafId = requestAnimationFrame(() => {
      stopCombinedClock();
      paintCombined(false);
      syncCombinedAudio();
      scheduleCombinedClock();
    });
  }

  $: if (!useWebgl && !combinedGlFailed) {
    fallbackCombinedTo2d();
  }

  function combinedCanvasAction(canvas: HTMLCanvasElement) {
    combinedCanvasEl = canvas;
    combined2dCtx = null;
    if (useWebgl && !combinedGlFailed) {
      combinedCanvasIs2d = false;
      combinedGl = createCompareWebglRenderer(canvas, fallbackCombinedTo2d);
      if (!combinedGl) {
        combinedGlFailed = true;
      }
    } else {
      combinedGl = null;
      combinedCanvasIs2d = true;
    }
    paintCombined(true);
    return {
      destroy() {
        combinedGl?.destroy();
        combinedGl = null;
        combined2dCtx = null;
        if (combinedCanvasEl === canvas) {
          combinedCanvasEl = undefined;
          combinedCanvasIs2d = false;
        }
      },
    };
  }

  $: if (useCombined && enhancedLoaded && (clip >= 0 || fitted || zoom)) {
    drawCombinedFrame();
  }

  function retryPlayback(): void {
    playbackError = '';
    playing = false;
    wantedPlay = false;
    currentTime = 0;
    duration = 0;
    originalLoaded = false;
    enhancedLoaded = false;
    loopAutoStarted = false;
    combinedPainted = false;
    combinedGlFailed = !useWebgl;
    originalMeta = false;
    enhancedMeta = false;
    started = false;
    lastCombinedFrame = null;
    lastCombinedTime = -1;
    stopCombinedClock();
    stopCombinedSeekPaint();
    stopDualClock();
    clearDirectFrames();
    directFailed = false;
    directStalls = [];
    windowLoading = false;
    windowResume = false;
    clearPendingSeeks();
    for (const video of [original, enhanced]) {
      video?.pause();
      video?.load();
    }
    if (combinedAudio) {
      combinedAudio.pause();
      combinedAudio.load();
    }
  }

  let originalMeta = false;
  let enhancedMeta = false;
  function originalMetadata(): void {
    if (useCombined && combined) {
      frameWidth = combined.slots[0]?.width || sourceWidth || 0;
      frameHeight = combined.slots[0]?.height || sourceHeight || 0;
      originalMeta = true;
      enhancedMeta = true;
      updateDuration();
      return;
    }
    const source = original ?? enhanced;
    frameWidth = source.videoWidth || 0;
    frameHeight = source.videoHeight || 0;
    if (single) enhancedMeta = true;
    else originalMeta = true;
    // The original starts where the clip's part of it does.
    if (original && effectiveOriginalOffset > 0) {
      applyVideoSeek('original', original, currentTime + effectiveOriginalOffset);
    }
    updateDuration();
  }

  function enhancedMetadata(): void {
    if (useCombined && combined) {
      frameWidth = combined.slots[0]?.width || sourceWidth || 0;
      frameHeight = combined.slots[0]?.height || sourceHeight || 0;
      originalMeta = true;
    }
    enhancedMeta = true;
    updateDuration();
  }

  let started = false;
  function updateDuration(): void {
    const common = useCombined
      ? commonDuration(combined?.duration ?? 0, enhanced?.duration ?? 0)
      : commonDuration(
          original ? Math.max(0, (original.duration || 0) - effectiveOriginalOffset) : 0,
          enhanced?.duration ?? 0,
        );
    duration =
      windowed && fullDuration
        ? fullDuration
        : keptDuration > 0 && common > 0
          ? Math.min(common, keptDuration)
          : common || keptDuration;
    const bothMeta = single || useCombined ? enhancedMeta : originalMeta && enhancedMeta;
    if (!started && bothMeta && duration > 0 && (startTime > 0 || startRate !== 1 || windowed)) {
      started = true;
      setRate(startRate);
      if (
        windowed &&
        startTime < fullDurationOr(duration) &&
        (startTime < localStart || startTime >= windowEnd) &&
        windowFor(startTime) !== windowFor(localStart)
      ) {
        // A return time outside this window (back from a section preview): ask for its window.
        onWindowSeek(startTime, startRate);
        currentTime = startTime;
        return;
      }
      if (startTime > 0 || windowed)
        seek(Math.max(localStart, Math.min(startTime, windowed ? windowEnd - 0.001 : duration)));
      if (windowLoading) {
        windowLoading = false;
        if (windowResume) {
          windowResume = false;
          wantedPlay = true;
          wantedPlaySilent = true;
          if (!enhanced?.seeking && !original?.seeking) void commitPlay();
        }
      }
    }
  }

  function windowFor(time: number): number {
    return Math.floor(Math.max(0, time) / PREVIEW_WINDOW_SECONDS);
  }

  function fullDurationOr(fallback: number): number {
    return fullDuration && fullDuration > 0 ? fullDuration : fallback;
  }

  /** The window ended while playing and the video goes on: load the next one and play on. */
  function continueWindow(targetTime = nextWindowStart): void {
    windowLoading = true;
    windowResume = true;
    onWindowContinue(targetTime, playbackRate);
  }

  function toMediaTime(displaySeconds: number): number {
    return sequenceDuration > 0 ? displaySeconds * sequenceRateScale : displaySeconds;
  }

  function clampToDuration(video: HTMLMediaElement, seconds: number): number {
    const cap = finiteDuration(video);
    return cap > 0 ? Math.min(Math.max(0, seconds), cap) : Math.max(0, seconds);
  }
  $: if (keptDuration >= 0 && (originalLoaded || enhancedLoaded)) updateDuration();

  let wantedPlay = false;
  let wantedPlaySilent = false;

  async function commitPlay(): Promise<void> {
    if (!wantedPlay || enhanced.seeking || original?.seeking) return;
    wantedPlay = false;
    const silent = wantedPlaySilent;
    wantedPlaySilent = false;
    clearPendingSeeks();
    try {
      if (original) {
        original.playbackRate = effectivePlaybackRate;
        const target = clampToDuration(
          original,
          (enhanced.currentTime || 0) + effectiveOriginalOffset,
        );
        if (Math.abs(original.currentTime - target) > 0.02) {
          applyVideoSeek('original', original, target);
          if (original.seeking) {
            wantedPlay = true;
            wantedPlaySilent = silent;
            return;
          }
        }
      }
      enhanced.playbackRate = effectivePlaybackRate;
      await Promise.all([original?.play(), enhanced.play()]);
      playing = true;
      if (useCombined) {
        syncCombinedAudio();
        paintCombined(true);
        scheduleCombinedClock();
      }
    } catch (error) {
      original?.pause();
      enhanced.pause();
      combinedAudio?.pause();
      stopCombinedClock();
      playing = false;
      if (!silent) {
        playbackError = $t('viewer.video.playbackStartError', { error: String(error) });
      }
    }
  }

  function alignDualOnPause(): void {
    if (
      single ||
      useCombined ||
      !original ||
      !enhanced ||
      original.seeking ||
      enhanced.seeking ||
      Boolean(pendingSeek.enhanced)
    )
      return;
    const target = clampToDuration(original, (enhanced.currentTime || 0) + effectiveOriginalOffset);
    if (Number.isFinite(target) && Math.abs(original.currentTime - target) > 0.01) {
      applyVideoSeek('original', original, target);
    }
  }

  async function togglePlayback(): Promise<void> {
    playbackError = '';
    if (windowLoading) {
      // The next window is on its way: the button only decides whether it plays when it lands.
      windowResume = !windowResume;
      return;
    }
    if (!enhanced.paused || wantedPlay) {
      wantedPlay = false;
      wantedPlaySilent = false;
      clearPendingSeeks();
      enhanced.pause();
      original?.pause();
      combinedAudio?.pause();
      stopCombinedClock();
      playing = false;
      alignDualOnPause();
      if (useCombined) paintCombined(true);
      return;
    }
    // Playing from outside the section, or from its end, starts at its start.
    if (section) {
      if (displayTime < section.start || displayTime >= section.end - 0.02) {
        seekDisplay(section.start);
      }
    } else if (windowed && currentTime >= windowEnd - 0.02 && continuesIntoNextWindow) {
      clearPendingSeeks();
      continueWindow();
      return;
    } else if (windowed && (currentTime < localStart || currentTime >= windowEnd - 0.02)) {
      seek(localStart);
    } else if (duration > 0 && currentTime >= duration - 0.02) {
      seek(0);
    }
    wantedPlay = true;
    wantedPlaySilent = false;
    if (enhanced.seeking || original?.seeking) {
      ensureSeekWatchdog('enhanced', enhanced, currentTime - localStart);
      ensureSeekWatchdog('original', original, currentTime + effectiveOriginalOffset);
      return;
    }
    await commitPlay();
  }

  type PendingSeek = { target: number; retries: number; nudges: number } | null;
  const SEEK_STALL_MS = 600;
  const MAX_SEEK_RETRIES = 2;
  const MAX_SEEK_NUDGES = 3;
  let pendingSeek: Record<'original' | 'enhanced', PendingSeek> = {
    original: null,
    enhanced: null,
  };
  const seekWatchdogs: Partial<Record<'original' | 'enhanced', ReturnType<typeof setTimeout>>> = {};

  function clearSeekWatchdog(which: 'original' | 'enhanced'): void {
    const timer = seekWatchdogs[which];
    if (timer !== undefined) {
      clearTimeout(timer);
      delete seekWatchdogs[which];
    }
  }

  function clearSideSeek(which: 'original' | 'enhanced'): void {
    clearSeekWatchdog(which);
    pendingSeek[which] = null;
    const video = which === 'original' ? original : enhanced;
    if (video) delete video.dataset.seekTarget;
  }

  function clearPendingSeeks(): void {
    clearSideSeek('original');
    clearSideSeek('enhanced');
  }

  function ensureSeekWatchdog(
    which: 'original' | 'enhanced',
    video: HTMLVideoElement | undefined,
    fallbackTarget: number,
  ): void {
    if (!video || !video.seeking || seekWatchdogs[which] !== undefined) return;
    if (!pendingSeek[which]) {
      const cap = finiteDuration(video);
      const target =
        cap > 0 ? Math.min(Math.max(0, fallbackTarget), cap) : Math.max(0, fallbackTarget);
      pendingSeek[which] = { target, retries: 0, nudges: 0 };
      video.dataset.seekTarget = String(target);
    }
    armSeekWatchdog(which, video);
  }

  function armSeekWatchdog(which: 'original' | 'enhanced', video: HTMLVideoElement): void {
    clearSeekWatchdog(which);
    seekWatchdogs[which] = setTimeout(() => {
      delete seekWatchdogs[which];
      const pending = pendingSeek[which];
      const active = which === 'original' ? original : enhanced;
      if (!pending || active !== video || playing) return;
      if (!video.seeking) {
        ensureSeekLanded(which);
        return;
      }
      if (pending.nudges >= MAX_SEEK_NUDGES) {
        clearSideSeek(which);
        if (!playing) {
          wantedPlay = false;
          wantedPlaySilent = false;
        }
        return;
      }
      pending.nudges += 1;
      // WebKit can leave `seeking` true indefinitely under load; re-seeking to the intended
      // target (never the stale `video.currentTime`) nudges the decoder without snapping back.
      video.currentTime = pending.target;
      armSeekWatchdog(which, video);
    }, SEEK_STALL_MS);
  }

  function applyVideoSeek(
    which: 'original' | 'enhanced',
    video: HTMLVideoElement | undefined,
    seconds: number,
  ): void {
    if (!video) {
      clearSideSeek(which);
      return;
    }
    const target = clampToDuration(video, seconds);
    if (video.seeking || Math.abs(video.currentTime - target) > 0.005) {
      pendingSeek[which] = { target, retries: 0, nudges: 0 };
      video.dataset.seekTarget = String(target);
      video.currentTime = target;
      armSeekWatchdog(which, video);
    } else {
      clearSideSeek(which);
    }
  }

  function maybeStartLoop(): void {
    if (!loops || loopAutoStarted || playbackError) return;
    loopAutoStarted = true;
    void startLoop();
  }

  function markCombinedLoaded(requireReadyState = false): void {
    if (!useCombined || !enhanced) return;
    if (requireReadyState && enhanced.readyState < 2) return;
    originalLoaded = true;
    enhancedLoaded = true;
    paintCombined(true);
    maybeStartLoop();
  }

  function markSideLoaded(
    which: 'original' | 'enhanced',
    video: HTMLVideoElement | undefined,
  ): void {
    if (!video || video.readyState < 2) return;
    if (which === 'original') {
      if (originalLoaded) return;
      if (pictureMissingVideo($t('modelExample.original'), video)) return;
      originalLoaded = true;
      if (wantedPlay && enhancedLoaded && !original?.seeking && !enhanced?.seeking) {
        void commitPlay();
      }
      return;
    }
    if (enhancedLoaded) return;
    if (pictureMissingVideo(single ? '' : effectiveResultLabel, video)) return;
    enhancedLoaded = true;
    maybeStartLoop();
  }

  function seek(seconds: number): void {
    const maxTime = duration || sequenceDuration || 0;
    const target = maxTime > 0 ? Math.max(0, Math.min(maxTime, seconds)) : Math.max(0, seconds);
    currentTime = target;
    if (windowed && (target < localStart || (target >= windowEnd && windowEnd < duration))) {
      onWindowSeek(target, playbackRate);
      return;
    }
    if (exactDirect) clearDirectFrames();
    const localTarget = target - localStart;
    applyVideoSeek('original', original, target + effectiveOriginalOffset);
    applyVideoSeek('enhanced', enhanced, localTarget);
    if (useCombined && combinedAudio && combinedAudioUrl) {
      const cap = finiteDuration(combinedAudio);
      if (cap > 0 && localTarget >= cap) combinedAudio.pause();
      else if (Math.abs(combinedAudio.currentTime - localTarget) > 0.01) {
        combinedAudio.currentTime = cap > 0 ? Math.min(localTarget, cap) : localTarget;
      }
    }
    if (useCombined) paintCombined(true);
  }

  function ensureSeekLanded(which: 'original' | 'enhanced'): void {
    const video = which === 'original' ? original : enhanced;
    if (useCombined && which === 'enhanced') {
      markCombinedLoaded(true);
      paintCombined(true);
      schedulePausedSeekPaint();
    } else if (video && video.readyState >= 2) {
      markSideLoaded(which, video);
    }
    if (playing) {
      clearSideSeek(which);
      return;
    }
    const pending = pendingSeek[which];
    if (!video || video.seeking) return;
    if (pending && duration > 0) {
      if (
        Math.abs(video.currentTime - pending.target) > 0.02 &&
        pending.retries < MAX_SEEK_RETRIES
      ) {
        pending.retries += 1;
        video.currentTime = pending.target;
        armSeekWatchdog(which, video);
        return;
      }
      clearSideSeek(which);
    } else {
      clearSideSeek(which);
    }
    if (wantedPlay && !enhanced.seeking && !original?.seeking) {
      void commitPlay();
    }
  }

  function seekDisplay(seconds: number): void {
    seek(sequenceDuration > 0 ? seconds * sequenceRateScale : seconds);
  }

  /** The middle of a frame, so both sides show the frame that holds this time. */
  function seekFrame(index: number): void {
    if (!frameCount) return;
    seekDisplay((Math.max(0, Math.min(frameCount - 1, Math.round(index))) + 0.5) / frameRate);
  }

  function step(direction: -1 | 1): void {
    wantedPlay = false;
    wantedPlaySilent = false;
    clearPendingSeeks();
    enhanced.pause();
    original?.pause();
    combinedAudio?.pause();
    stopCombinedClock();
    playing = false;
    seekFrame(frameIndex + direction);
  }

  function finiteDuration(video: HTMLMediaElement): number {
    return Number.isFinite(video.duration) && video.duration > 0 ? video.duration : 0;
  }

  function updateTime(): void {
    if (enhanced.seeking) return;
    const pending = pendingSeek.enhanced;
    if (!playing && pending && Math.abs((enhanced.currentTime || 0) - pending.target) > 0.02) {
      return;
    }
    currentTime = Math.min(
      (enhanced.currentTime || 0) + localStart,
      duration || Number.POSITIVE_INFINITY,
    );
    if (
      continuesIntoNextWindow &&
      playing &&
      !windowPrefetched &&
      currentTime >= windowEnd - PREFETCH_LEAD_SECONDS
    ) {
      windowPrefetched = true;
      onWindowPrefetch(nextWindowStart);
    }
    if (
      !enhanced.paused &&
      !(enhanced.ended && (Boolean(section) || loops)) &&
      duration > 0 &&
      currentTime >= duration
    ) {
      if (section || loops) {
        if (!enhanced.seeking) {
          const loopStart = section ? toMediaTime(section.start) : 0;
          if (
            windowed &&
            (loopStart < localStart || (loopStart >= windowEnd && windowEnd < duration))
          ) {
            clearPendingSeeks();
            enhanced.pause();
            combinedAudio?.pause();
            stopCombinedClock();
            playing = false;
            continueWindow(loopStart);
          } else {
            seek(loopStart);
          }
        }
        return;
      }
      enhanced.pause();
      original?.pause();
      combinedAudio?.pause();
      stopCombinedClock();
      playing = false;
      if (keptDuration > 0 && frameCount > 0) seekFrame(frameCount - 1);
      else seek(duration);
      return;
    }
    if (useCombined) {
      syncCombinedAudio();
      return;
    }
    if (!original || original.seeking) return;
    const decision = synchronizationDecision(
      enhanced.currentTime,
      original.currentTime - effectiveOriginalOffset,
      enhanced.paused,
      effectivePlaybackRate,
      exactDirect ? fps : 0,
    );
    if (decision.seekTo !== null)
      original.currentTime = clampToDuration(original, decision.seekTo + effectiveOriginalOffset);
    if (original.playbackRate !== decision.playbackRate) {
      original.playbackRate = decision.playbackRate;
    }
  }

  /** What the pane remembers when it opens the section: where the player is and how fast. */
  export function playerState(): {
    time: number;
    rate: number;
    duration: number;
    displayDuration: number;
  } {
    return { time: liveTime(), rate: playbackRate, duration, displayDuration };
  }

  /** The time the video element has now; `currentTime` follows it a few times a second. */
  function liveTime(): number {
    const now = enhanced?.currentTime;
    return typeof now === 'number' && Number.isFinite(now) ? now + localStart : currentTime;
  }

  function liveDisplayTime(): number {
    const time = liveTime();
    return sequenceDuration > 0 && sequenceRateScale > 0 ? time / sequenceRateScale : time;
  }

  /** The time of the frame the player shows, on the source's frame grid. */
  export function frameTime(): number {
    const time = liveDisplayTime();
    return sectionFps > 0
      ? Math.floor(time * sectionFps + 1e-6) / sectionFps
      : Math.round(time * 100) / 100;
  }

  export function pausePlayer(): void {
    wantedPlay = false;
    wantedPlaySilent = false;
    enhanced?.pause();
    original?.pause();
    combinedAudio?.pause();
    stopCombinedClock();
    playing = false;
    alignDualOnPause();
    clearPendingSeeks();
  }

  export function goTo(seconds: number): void {
    seek(seconds);
  }

  export function setRate(rate: number): void {
    playbackRate = rate;
    const applied = Math.max(0.0625, Math.min(16, rate * sequenceRateScale));
    if (original) original.playbackRate = applied;
    if (enhanced) enhanced.playbackRate = applied;
    if (combinedAudio) combinedAudio.playbackRate = applied;
  }

  function sectionHandle(handle: 'start' | 'end', range: SectionRange): void {
    onSectionChange(range);
    // The middle of the frame that starts (or follows) the end, so the picture is that frame.
    seekDisplay(range[handle] + (sectionFps > 0 ? 0.5 / sectionFps : 0));
  }

  /** I and O: the end at the frame the player shows. */
  export function markSection(handle: 'start' | 'end'): void {
    if (!section || !(displayDuration > 0)) return;
    const time = frameTime();
    onSectionChange(
      handle === 'start'
        ? setIn(section, time, displayDuration, sectionFps)
        : setOut(section, time, displayDuration, sectionFps),
    );
  }

  /** Shift+I and Shift+O: the player goes to an end. */
  export function jumpToSection(handle: 'start' | 'end'): void {
    if (section) seekDisplay(section[handle]);
  }

  /** A handle dragged: the range follows and the picture shows that frame. */
  function dragSection(handle: 'start' | 'end', time: number): void {
    if (!section || !(displayDuration > 0)) return;
    sectionHandle(
      handle,
      handle === 'start'
        ? setIn(section, time, displayDuration, sectionFps)
        : setOut(section, time, displayDuration, sectionFps),
    );
  }

  function stepSection(handle: 'start' | 'end', direction: -1 | 1, by: 'frame' | 'second'): void {
    if (!section || !(displayDuration > 0)) return;
    sectionHandle(handle, moveHandle(section, handle, direction, by, displayDuration, sectionFps));
  }

  // Playback stays inside the section: at its end it goes back to its start and plays on.
  let watching = 0;
  $: if (section && playing && !watching) watching = requestAnimationFrame(watchSection);
  function watchSection(): void {
    watching = 0;
    if (!section || !playing || !enhanced || windowLoading) return;
    // Leave natural media-end (`ended` / `paused`) to `on:ended`, or seeking would clear `ended`.
    if (
      !enhanced.seeking &&
      !enhanced.ended &&
      !enhanced.paused &&
      (liveDisplayTime() >= section.end - 0.001 || liveDisplayTime() < section.start - 0.5)
    ) {
      const loopStart = toMediaTime(section.start);
      if (
        windowed &&
        (loopStart < localStart || (loopStart >= windowEnd && windowEnd < duration))
      ) {
        clearPendingSeeks();
        windowLoading = true;
        windowResume = true;
        enhanced.pause();
        combinedAudio?.pause();
        stopCombinedClock();
        playing = false;
        onWindowContinue(loopStart, playbackRate);
        return;
      }
      seek(loopStart);
    }
    watching = requestAnimationFrame(watchSection);
  }

  /** A clip starts by itself; a browser that refuses leaves it paused, without an error. */
  async function startLoop(): Promise<void> {
    if (
      !single &&
      !useCombined &&
      effectiveOriginalOffset > 0 &&
      (!originalMeta || original?.seeking)
    ) {
      wantedPlay = true;
      wantedPlaySilent = true;
      return;
    }
    try {
      clearPendingSeeks();
      if (original) {
        original.playbackRate = effectivePlaybackRate;
        const target = clampToDuration(
          original,
          (enhanced.currentTime || 0) + effectiveOriginalOffset,
        );
        if (Math.abs(original.currentTime - target) > 0.02) original.currentTime = target;
      }
      if (enhanced) enhanced.playbackRate = effectivePlaybackRate;
      await Promise.all([original?.play(), enhanced.play()]);
      playing = true;
      if (useCombined) {
        syncCombinedAudio();
        paintCombined(true);
        scheduleCombinedClock();
      }
    } catch {
      original?.pause();
      enhanced.pause();
      combinedAudio?.pause();
      stopCombinedClock();
      playing = false;
    }
  }

  function nextRate(): void {
    playbackRate = RATES[(RATES.indexOf(playbackRate) + 1) % RATES.length];
    const applied = Math.max(0.0625, Math.min(16, playbackRate * sequenceRateScale));
    if (original) original.playbackRate = applied;
    enhanced.playbackRate = applied;
    if (combinedAudio) combinedAudio.playbackRate = applied;
  }

  // Space plays and pauses while the comparison (or nothing in particular) has focus.
  function windowKeyDown(event: KeyboardEvent): void {
    if (event.key !== ' ' || event.metaKey || event.ctrlKey || event.altKey) return;
    // The preview square may have taken this Space (it toggles On/Off).
    if (event.defaultPrevented) return;
    const pane = viewport?.closest('.preview-pane');
    if (viewport?.closest('.compact-hidden') || (pane && getComputedStyle(pane).display === 'none'))
      return;
    const target = event.target instanceof Element ? event.target : null;
    if (target && target !== document.body && !viewport?.parentElement?.contains(target)) return;
    if (
      target?.closest(
        'button, input, textarea, select, [contenteditable], [role="slider"], [role="switch"], [role="checkbox"], [role="radio"]',
      )
    )
      return;
    if (playbackError) return;
    event.preventDefault();
    void togglePlayback();
  }

  function mediaError(which: string, event: Event): void {
    const video = event.currentTarget as HTMLVideoElement;
    playbackFailed(which, video.error?.code ?? 0);
  }

  /**
   * A file whose sound plays but whose picture this webview cannot decode loads with no
   * picture size and fires no error (PA-07: HEVC in WebView2 without the HEVC Video Extensions,
   * H.264/HEVC in the Linux AppImage). It is treated as the unsupported format it is
   * (MEDIA_ERR_SRC_NOT_SUPPORTED): the preview asks for a compatible copy.
   */
  function pictureMissingVideo(which: string, video: HTMLVideoElement): boolean {
    if (video.readyState < 2 || (video.videoWidth > 0 && video.videoHeight > 0)) return false;
    playbackFailed(which, 4);
    return true;
  }

  function pictureMissing(which: string, event: Event): boolean {
    return pictureMissingVideo(which, event.currentTarget as HTMLVideoElement);
  }

  function playbackFailed(which: string, code: number): void {
    playing = false;
    wantedPlay = false;
    wantedPlaySilent = false;
    windowLoading = false;
    windowResume = false;
    clearPendingSeeks();
    original?.pause();
    enhanced.pause();
    combinedAudio?.pause();
    stopCombinedClock();
    stopCombinedSeekPaint();
    stopDualClock();
    clearDirectFrames();
    if (code === 3 || code === 4) dispatch('compatibilityneeded');
    const formattedCode = formatNumber(code, { useGrouping: false });
    playbackError = single
      ? $t('viewer.video.singleMediaError', { code: formattedCode })
      : $t('viewer.video.sideMediaError', { side: which, code: formattedCode });
  }

  onMount(() => {
    updateViewport();
    const observer =
      typeof ResizeObserver === 'undefined' ? undefined : new ResizeObserver(updateViewport);
    observer?.observe(viewport);
    // WebKit can reach readyState >= 2 on cached/data URLs before listeners run.
    if (useCombined) {
      markCombinedLoaded(true);
    } else {
      if (!single) markSideLoaded('original', original);
      markSideLoaded('enhanced', enhanced);
    }
    return () => observer?.disconnect();
  });

  onDestroy(() => {
    if (watching) cancelAnimationFrame(watching);
    clearPendingSeeks();
    stopCombinedClock();
    stopDualClock();
    stopCombinedSeekPaint();
    combinedGl?.destroy();
    combinedGl = null;
    for (const video of [original, enhanced]) {
      if (!video) continue;
      video.pause();
      video.removeAttribute('src');
      video.load();
    }
    if (combinedAudio) {
      combinedAudio.pause();
      combinedAudio.removeAttribute('src');
      combinedAudio.load();
    }
  });
</script>

<svelte:window
  on:keydown={windowKeyDown}
  on:blur={() => {
    panning = false;
    panMoved = false;
    comparing = false;
  }}
/>

<div
  class="video-comparison"
  role="region"
  aria-label={single
    ? $t('viewer.video.playbackRegionAria')
    : $t('viewer.video.comparisonRegionAria')}
  on:pointerenter={() => (pointerOver = true)}
  on:pointerleave={() => (pointerOver = false)}
  on:pointerdown|stopPropagation
  on:pointermove|stopPropagation
  on:pointerup|stopPropagation
  on:wheel|stopPropagation
>
  <div
    bind:this={viewport}
    class="video-viewport"
    class:panning={panning && panMoved}
    class:comparing
    role="application"
    aria-label={$t('viewer.video.viewportAria')}
    on:wheel={wheel}
    on:pointerdown={pointerDown}
    on:pointermove={pointerMove}
    on:pointerup={pointerUp}
    on:pointercancel={pointerUp}
  >
    {#if useCombined && combined}
      <!-- svelte-ignore a11y_media_has_caption -->
      <video
        class="compare-video-source"
        bind:this={enhanced}
        crossorigin="anonymous"
        src={combined.video_url}
        muted
        playsinline
        preload="auto"
        aria-hidden="true"
        on:loadedmetadata={enhancedMetadata}
        on:loadeddata={() => markCombinedLoaded(false)}
        on:canplay={() => {
          markCombinedLoaded(true);
          paintCombined(true);
          syncCombinedAudio();
          if (wantedPlay && !enhanced.seeking) void commitPlay();
        }}
        on:waiting={() => combinedAudio?.pause()}
        on:seeking={() => combinedAudio?.pause()}
        on:playing={() => {
          syncCombinedAudio();
          scheduleCombinedClock();
        }}
        on:seeked={() => ensureSeekLanded('enhanced')}
        on:timeupdate={updateTime}
        on:ended={() => {
          const continues = (playing || wantedPlay) && continuesIntoNextWindow;
          const shouldLoop = (playing || wantedPlay) && (Boolean(section) || loops);
          playing = false;
          wantedPlay = false;
          wantedPlaySilent = false;
          combinedAudio?.pause();
          stopCombinedClock();
          paintCombined(true);
          if (continues) {
            continueWindow();
          } else if (shouldLoop) {
            const loopStart = section ? toMediaTime(section.start) : 0;
            if (
              windowed &&
              (loopStart < localStart || (loopStart >= windowEnd && windowEnd < duration))
            ) {
              continueWindow(loopStart);
            } else {
              seek(loopStart);
              if (enhanced.seeking) {
                wantedPlay = true;
                wantedPlaySilent = true;
              } else {
                void startLoop();
              }
            }
          }
        }}
        on:pause={() => {
          if (
            windowLoading ||
            (enhanced.ended &&
              (playing || wantedPlay) &&
              (Boolean(section) || loops || continuesIntoNextWindow))
          )
            return;
          wantedPlay = false;
          wantedPlaySilent = false;
          playing = false;
          clearPendingSeeks();
          combinedAudio?.pause();
          stopCombinedClock();
          paintCombined(true);
        }}
        on:play={() => {
          playing = true;
          syncCombinedAudio();
          scheduleCombinedClock();
        }}
        on:error={(event) => mediaError(effectiveResultLabel, event)}
      ></video>
      <audio
        class="compare-audio-source"
        bind:this={combinedAudio}
        crossorigin="anonymous"
        src={combinedAudioUrl || undefined}
        muted={!combinedAudioUrl}
        preload="auto"
        aria-hidden="true"
        on:canplay={() => syncCombinedAudio()}
        on:error={() => {
          if (!windowed && !combinedAudioFallback && primaryCombinedAudioUrl && enhancedSrc) {
            combinedAudioFallback = true;
          }
        }}
      ></audio>
    {/if}
    <div
      class="image-stage video-stage"
      class:pannable={canPanViewport}
      style={`width:${fitted.width}px;height:${fitted.height}px;left:50%;top:50%;transform:translate(calc(-50% + ${panX}px), calc(-50% + ${panY}px)) scale(${zoom})`}
    >
      {#if useCombined && combined}
        {#key combinedGlFailed}
          <canvas use:combinedCanvasAction aria-label={$t('viewer.video.combinedCanvasAria')}
          ></canvas>
        {/key}
      {:else}
        {#if !single}
          <video
            bind:this={original}
            class:direct-clock={exactDirect}
            src={originalSrc}
            muted
            playsinline
            preload="auto"
            on:loadedmetadata={() => {
              originalMetadata();
              scheduleDualClock('original');
              if (wantedPlay && enhancedLoaded && !original?.seeking && !enhanced?.seeking) {
                void commitPlay();
              }
            }}
            on:loadeddata={(event) => {
              if (pictureMissing($t('modelExample.original'), event)) return;
              originalLoaded = true;
              if (wantedPlay && enhancedLoaded && !original?.seeking && !enhanced?.seeking) {
                void commitPlay();
              }
            }}
            on:canplay={() => markSideLoaded('original', original)}
            on:seeked={() => ensureSeekLanded('original')}
            on:error={(event) => mediaError($t('modelExample.original'), event)}
          ></video>
          {#if exactDirect}
            <canvas bind:this={originalCanvas} aria-hidden="true"></canvas>
          {/if}
        {/if}
        <div class="enhanced-clip" style={`clip-path: inset(0 0 0 ${clip}%)`}>
          <!-- Captions remain embedded in user media; LocalSR does not invent an external track URL. -->
          <!-- svelte-ignore a11y_media_has_caption -->
          <video
            bind:this={enhanced}
            class:direct-clock={exactDirect}
            src={single ? originalSrc : enhancedSrc}
            playsinline
            preload="auto"
            on:loadedmetadata={() => {
              if (single) originalMetadata();
              else enhancedMetadata();
              scheduleDualClock('enhanced');
            }}
            on:loadeddata={(event) => {
              if (pictureMissing(single ? '' : effectiveResultLabel, event)) return;
              enhancedLoaded = true;
              maybeStartLoop();
            }}
            on:canplay={() => markSideLoaded('enhanced', enhanced)}
            on:seeked={() => ensureSeekLanded('enhanced')}
            on:timeupdate={updateTime}
            on:ended={() => {
              const shouldLoop = (playing || wantedPlay) && (Boolean(section) || loops);
              playing = false;
              wantedPlay = false;
              wantedPlaySilent = false;
              original?.pause();
              // A section that reaches the end of the video, and a clip, loop from their start.
              if (shouldLoop) {
                seek(section ? toMediaTime(section.start) : 0);
                if (enhanced.seeking || original?.seeking) {
                  wantedPlay = true;
                  wantedPlaySilent = true;
                } else {
                  void startLoop();
                }
              }
            }}
            on:pause={() => {
              // Natural media-end fires `pause` right before `ended`; keep `playing` for `on:ended` to loop.
              if (enhanced.ended && (playing || wantedPlay) && (Boolean(section) || loops)) return;
              // Also when paused from outside, such as the keyboard's media keys.
              wantedPlay = false;
              wantedPlaySilent = false;
              playing = false;
              original?.pause();
              alignDualOnPause();
              clearPendingSeeks();
            }}
            on:playing={() => {
              scheduleDualClock('enhanced');
              if (original && original.paused && !original.seeking) {
                if (original.playbackRate !== effectivePlaybackRate)
                  original.playbackRate = effectivePlaybackRate;
                void original.play().catch(() => undefined);
              }
            }}
            on:play={() => {
              playing = true;
              scheduleDualClock('enhanced');
            }}
            on:error={(event) => mediaError(effectiveResultLabel, event)}
          ></video>
          {#if exactDirect}
            <canvas bind:this={enhancedCanvas} aria-hidden="true"></canvas>
          {/if}
        </div>
      {/if}
      {#if single && cropGuide !== null}<CropGuide fraction={cropGuide} />{/if}
    </div>
    {#if !single}
      <SplitHandle
        x={comparison.x}
        top={comparison.top}
        bottom={comparison.bottom}
        handleY={comparison.handleY}
        percent={Math.round(100 - comparison.enhancedPercent)}
        hidden={displayView !== 'split'}
        ariaLabel={$t('viewer.video.comparisonRegionAria')}
        ariaValuetext={$t('viewer.video.dividerValueText', {
          originalPercent: formatNumber(Math.round(100 - comparison.enhancedPercent), {
            useGrouping: false,
          }),
          resultPercent: formatNumber(Math.round(comparison.enhancedPercent), {
            useGrouping: false,
          }),
          resultLabel: toLowerCaseLocale(effectiveResultLabel),
        })}
        onKeyDown={compareKeyDown}
      />
    {/if}
    {#if !single && displayView === 'split' && !peeking}
      <CornerLabels left={$t('modelExample.original')} right={effectiveResultLabel} />
    {:else if !single && (displayView === 'original' || (peeking && displayView === 'enhanced'))}
      <CornerLabels
        single={displayView === 'enhanced' ? effectiveResultLabel : $t('modelExample.original')}
      />
    {/if}
  </div>
  <div class="video-hud">
    <VideoTransport
      playing={playing || wantedPlay || (windowLoading && windowResume)}
      currentTime={displayTime}
      duration={displayDuration}
      {playbackRate}
      label={single
        ? $t('viewer.video.defaultTargetVideo')
        : $t('viewer.video.defaultTargetComparison')}
      toggle={togglePlayback}
      seek={seekDisplay}
      {nextRate}
      step={frameCount ? step : undefined}
      frames={frameCount}
      frame={frameIndex}
      {seekFrame}
      {sequence}
      {section}
      onSectionDrag={dragSection}
      onSectionStep={stepSection}
      onSectionSet={markSection}
    />
    <ViewerHud
      placement="bar"
      label={$t('viewer.video.zoomAria')}
      {zoom}
      minZoom={limits.min}
      maxZoom={limits.max}
      {actualPixelZoom}
      onZoomOut={() => setZoom(zoom / 1.25)}
      onZoomIn={() => setZoom(zoom * 1.25)}
      onFit={fitView}
      onActualSize={actualSize}
      {viewerBackground}
      {setViewerBackground}
      stopEvents={false}
    />
  </div>
  {#if playbackError}
    <InlineMessage
      class="viewer-inline-message video-error"
      overlay
      raw={playbackError}
      onTryAgain={retryPlayback}
    />
  {:else if windowLoading}
    <div class="video-loading" role="status">
      <i aria-hidden="true"></i>{$t('viewer.video.loadingNextWindow')}
    </div>
  {:else if (!single && !originalLoaded) || !enhancedLoaded || (useCombined && !combinedPainted)}
    <div class="video-loading" role="status">
      <i aria-hidden="true"></i>{single
        ? $t('viewer.video.loadingVideo')
        : $t('viewer.video.loadingComparison')}
    </div>
  {/if}
</div>

<style>
  .direct-clock {
    opacity: 0.004;
  }

  .video-loading {
    position: absolute;
    z-index: 7;
    left: 50%;
    top: 50%;
    transform: translate(-50%, -50%);
    display: flex;
    align-items: center;
    gap: 10px;
    padding: var(--space-5) var(--space-6);
    border-radius: var(--radius);
    background: var(--overlay-pill-bg);
    color: var(--overlay-text);
    pointer-events: none;
  }
  .video-loading i {
    width: 16px;
    height: 16px;
    border: 2px solid var(--spinner-track);
    border-top-color: var(--spinner-head);
    border-radius: 50%;
    animation: loading-spin 1s linear infinite;
  }
  @keyframes loading-spin {
    to {
      transform: rotate(360deg);
    }
  }
  @media (prefers-reduced-motion: reduce) {
    .video-loading i {
      animation: none;
    }
  }
</style>
