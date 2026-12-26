<script lang="ts">
  /**
   * The Compare mode of the main pane: the picked items as a slider (slot 1 against 2) or
   * as boxes (up to four), with one zoom and pan for every box. Escape or Done leaves.
   */
  import { onDestroy, onMount, tick } from 'svelte';
  import {
    clipUnderCrop,
    cropStyle as formatCropStyle,
    regionHasAlpha,
    sameRegion,
    visibleRegion,
    type Region,
  } from './lib/compareRegions';
  import * as api from './lib/api';
  import type { CompareVideoSlot } from './lib/types';
  import {
    COMPARE_WINDOW_SECONDS,
    SingleVideoCompareSync,
    WindowedComparePlayer,
    type ComparePlayer,
  } from './lib/compare-video-sync';
  import { croppedBoxView, croppedSlotDraw, slotFrameSize } from './lib/compareVideoCrop';
  import { createCompareWebglRenderer, type CompareWebglRenderer } from './lib/compareVideoWebgl';
  import VideoTransport from './VideoTransport.svelte';
  import ViewerHud, { VIEWER_HEADER_ZOOM_MIN_WIDTH } from './ViewerHud.svelte';
  import SplitHandle from './SplitHandle.svelte';
  import CornerLabels from './CornerLabels.svelte';
  import EmptyState from './EmptyState.svelte';
  import type { ViewerBackground } from './lib/viewerBackground';
  import FileName from './FileName.svelte';
  import HelpTip from './HelpTip.svelte';
  import UnfinishedTiles from './UnfinishedTiles.svelte';
  import { comparisonFromKey, comparisonFromPointer } from './lib/comparison';
  import { formatNumber, t, type Translator } from './lib/i18n';
  import { isShortcutBlockedTarget, radioGroupKeydown } from './lib/keyboard';
  import {
    boxColumns,
    detailLines,
    sliderBlock,
    slotElapsedTime,
    visibleSlots,
    type CompareItem,
    type CompareViewState,
  } from './lib/compareOutputs';
  import { alignedFraming } from './lib/results';
  import { formatMediaTime } from './lib/video-sync';
  import {
    clampPan,
    comparisonGeometry,
    fitSize,
    panBounds,
    pointerCenteredPan,
    unscroll,
    zoomLimits,
  } from './lib/viewport';

  export let items: CompareItem[];
  export let showOutputs: (() => void) | undefined = undefined;
  export let generation = 0;
  export let generationPending = false;
  export let onRetry: (() => void) | undefined = undefined;
  export let engineBusy = false;
  export let prepareVideo: typeof api.prepareCompareVideo = (...args) =>
    api.prepareCompareVideo(...args);
  export let cancelVideo = api.cancelVideoComparison;

  export let requestRegions: (
    generation: number,
    regions: (Region | null)[],
  ) => Promise<void> = async () => {};
  export let clearRegions: () => Promise<void> = async () => {};
  export let layout: 'slider' | 'boxes' = 'slider';
  export let setLayout: (layout: 'slider' | 'boxes') => void;
  export let swapItems: (first: number, second: number) => void;
  export let removeItem: (key: string) => void;
  export let close: () => void;
  /** As a tab of the main area there is no Done: the tabs are the way out. */
  export let asTab = false;
  export let compactHidden = false;
  export let viewerBackground: ViewerBackground = 'checker';
  export let setViewerBackground: (value: ViewerBackground) => void = () => {};
  export let useWebgl = true;
  export let detailsFolded: boolean | undefined = undefined;
  export let setDetailsFolded: ((folded: boolean) => void) | undefined = undefined;
  export let showMediaToggle = false;
  export let mediaHidden = false;
  export let toggleMedia: (() => void) | undefined = undefined;
  export let photoFocus = false;
  export let onExitPhotoFocus: (() => void) | undefined = undefined;
  export let savedState: CompareViewState | null = null;
  export let onSaveState: ((state: CompareViewState) => void) | undefined = undefined;

  const BAR = 26;
  let well: HTMLDivElement | undefined;
  let canvasWidth = 1;
  let canvasHeight = 1;
  let zoom = savedState?.zoom ?? 1;
  let panX = savedState?.panX ?? 0;
  let panY = savedState?.panY ?? 0;
  let minZoom = 1;
  let maxZoom = 8;
  let actualPixelZoom = 1;
  let compare = savedState?.compare ?? 50;
  let dragging = false;
  let draggingLine = false;
  let dragStartX = 0;
  let dragStartY = 0;
  let panStartX = 0;
  let panStartY = 0;
  let hovering = false;
  let regionTimer: ReturnType<typeof setTimeout> | undefined;
  let regionKey = '';
  let regionQueue = Promise.resolve();
  let destroyed = false;

  type VideoState = {
    status: 'idle' | 'loading' | 'ready' | 'error';
    error: string;
    note: string;
    url: string;
    width: number;
    height: number;
    duration: number;
    slots: CompareVideoSlot[];
    loaded: boolean;
    /** The playback copy is the 10 s window from here of a timeline this long (lane 437). */
    windowStart?: number;
    fullDuration?: number;
  };
  const emptyVideoState = (): VideoState => ({
    status: 'idle',
    error: '',
    note: '',
    url: '',
    width: 0,
    height: 0,
    duration: 0,
    slots: [],
    loaded: false,
  });
  let videoState: VideoState = emptyVideoState();
  let combinedVideo: HTMLVideoElement | undefined;
  let audioElement: HTMLAudioElement | undefined;
  let stagingCanvas: HTMLCanvasElement | undefined;
  const canvases = new Map<number, HTMLCanvasElement>();
  const contexts = new WeakMap<HTMLCanvasElement, CanvasRenderingContext2D | null>();
  let sliderGl: CompareWebglRenderer | null = null;
  let sliderGlFailed = false;
  let lastPaintedUrl = '';
  let lastPaintedFrame: number | null = null;
  let lastPaintedTime = -1;
  let lastTransportAt = 0;
  let seekFrameId: number | undefined;
  let seekTimer: ReturnType<typeof setTimeout> | undefined;
  let preparedItemSet = '';
  let sync: SingleVideoCompareSync | undefined;
  /** What the clock plays: the combined video, or the window of the timeline it holds. */
  let clockVideo: ComparePlayer | undefined;
  let windowAudio: WindowedComparePlayer | undefined;
  /** The next window, made ahead of time while this one plays. */
  let windowPrefetch: {
    start: number;
    force: boolean;
    generation: number;
    id: string;
    descriptor: Promise<Awaited<ReturnType<typeof api.prepareCompareVideo>>>;
  } | null = null;
  let playing = false;
  let currentTime = savedState?.desiredTime ?? 0;
  let desiredTime = savedState?.desiredTime ?? 0;
  let wantedPlayback = false;
  let duration = 0;
  let playbackRate = savedState?.playbackRate ?? 1;
  // Frames of the clock's span and the one shown; an unfinished side can end the span early.
  let frames = 0;
  let frame = 0;
  let limited = false;
  /**
   * The side whose sound plays: a slot's key, or 'off'. Slot 1 at first; from then on the
   * choice belongs to that result and stays with it when the slots are swapped.
   */
  let audioChoice = savedState?.audioChoice ?? '';
  let preparationKey = '';
  let lastMediaKey = '';
  let preparationRevision = 0;
  let requestId = '';
  let frameId: number | undefined;
  let frameVideo: HTMLVideoElement | undefined;
  let animationId: number | undefined;
  let preparationQueue = Promise.resolve();
  let fallbackUsed = false;

  function updateTransport(force = true): void {
    const nextPlaying = sync?.requestedPlayback ?? wantedPlayback;
    const nextLimited = sync?.limited ?? false;
    const now = typeof performance !== 'undefined' ? performance.now() : Date.now();
    if (
      !force &&
      nextPlaying === playing &&
      nextLimited === limited &&
      now - lastTransportAt < 80
    ) {
      return;
    }
    lastTransportAt = now;
    if (sync && sync.duration > 0) {
      wantedPlayback = sync.requestedPlayback;
      desiredTime = sync.time;
    }
    playing = nextPlaying;
    currentTime = sync?.time ?? desiredTime;
    // While the next window loads, the timeline keeps its length.
    duration = sync?.duration ?? videoState.fullDuration ?? 0;
    frames = sync?.frames ?? 0;
    frame = sync?.frame ?? 0;
    limited = nextLimited;
  }
  function stopClock(): void {
    if (frameId !== undefined) frameVideo?.cancelVideoFrameCallback(frameId);
    if (animationId !== undefined) cancelAnimationFrame(animationId);
    frameId = animationId = undefined;
    frameVideo = undefined;
  }
  function getCanvasContext(canvas: HTMLCanvasElement): CanvasRenderingContext2D | null {
    let ctx = contexts.get(canvas);
    if (ctx === undefined) {
      ctx = canvas.getContext('2d', { alpha: false });
      contexts.set(canvas, ctx);
    }
    return ctx;
  }
  function paintCanvas(
    index: number,
    canvas: HTMLCanvasElement,
    source: CanvasImageSource,
    sourceFrame: { width: number; height: number },
  ): void {
    const slot = videoState.slots[index];
    if (!slot || slot.width <= 0 || slot.height <= 0) return;
    const draw = croppedSlotDraw(slot, sourceFrame);
    const dpr = typeof window !== 'undefined' ? Math.min(2, window.devicePixelRatio || 1) : 1;
    let targetW = draw.dw;
    let targetH = draw.dh;
    if (shownLayout === 'boxes' && cell.width > 1 && cell.height > 1) {
      const fit = fitSize(cell, { width: draw.dw, height: draw.dh }, 12);
      const scale = Math.min(
        1,
        Math.max(
          1 / Math.max(1, draw.dw, draw.dh),
          Math.min((fit.width * zoom * dpr) / draw.dw, (fit.height * zoom * dpr) / draw.dh),
        ),
      );
      targetW = Math.max(1, Math.round(draw.dw * scale));
      targetH = Math.max(1, Math.round(draw.dh * scale));
    }
    if (canvas.width !== targetW) canvas.width = targetW;
    if (canvas.height !== targetH) canvas.height = targetH;
    getCanvasContext(canvas)?.drawImage(
      source,
      draw.sx,
      draw.sy,
      draw.sw,
      draw.sh,
      0,
      0,
      targetW,
      targetH,
    );
  }
  function snapshotCombinedFrame(): {
    source: CanvasImageSource;
    frame: { width: number; height: number };
  } | null {
    if (!combinedVideo || combinedVideo.readyState < 2 || !videoState.loaded) return null;
    const frame = {
      width: combinedVideo.videoWidth || videoState.width || 1,
      height: combinedVideo.videoHeight || videoState.height || 1,
    };
    // Copy the live video element once into an offscreen staging canvas so every side
    // crops from the exact same decoded frame even when WebKit updates AVPlayer async.
    if (!stagingCanvas && typeof document !== 'undefined') {
      stagingCanvas = document.createElement('canvas');
    }
    const stagingCtx = stagingCanvas ? getCanvasContext(stagingCanvas) : null;
    if (stagingCanvas && stagingCtx) {
      if (stagingCanvas.width !== frame.width) stagingCanvas.width = frame.width;
      if (stagingCanvas.height !== frame.height) stagingCanvas.height = frame.height;
      stagingCtx.drawImage(combinedVideo, 0, 0, frame.width, frame.height);
      return { source: stagingCanvas, frame };
    }
    return { source: combinedVideo, frame };
  }
  function combinedSourceFrame(): { width: number; height: number } {
    return {
      width: combinedVideo?.videoWidth || videoState.width || 1,
      height: combinedVideo?.videoHeight || videoState.height || 1,
    };
  }
  function fallbackSliderTo2d(): void {
    sliderGl?.destroy();
    sliderGl = null;
    if (!sliderGlFailed) sliderGlFailed = true;
  }
  function drawSliderGl(): void {
    if (sliderGlFailed || !sliderGl || sliderGl.lost || sliderGl.failed || !videoState.loaded)
      return;
    const raw0 = videoState.slots[0];
    const raw1 = videoState.slots[1];
    const valid0 = raw0 && raw0.width > 0 && raw0.height > 0 ? raw0 : null;
    const valid1 = raw1 && raw1.width > 0 && raw1.height > 0 ? raw1 : null;
    if (!valid0 && !valid1) return;
    const dpr = typeof window !== 'undefined' ? Math.min(2, window.devicePixelRatio || 1) : 1;
    const maxW = Math.max(valid0?.width ?? 0, valid1?.width ?? 0);
    const maxH = Math.max(valid0?.height ?? 0, valid1?.height ?? 0);
    const scale = Math.min(
      1,
      Math.max(
        1 / Math.max(1, maxW, maxH),
        Math.min((fitted.width * zoom * dpr) / maxW, (fitted.height * zoom * dpr) / maxH),
      ),
    );
    const targetW = Math.max(1, Math.round(maxW * scale));
    const targetH = Math.max(1, Math.round(maxH * scale));
    const leftSlot = valid0 ?? valid1!;
    const rightSlot = valid0 && valid1 ? valid1 : null;
    sliderGl.draw(
      targetW,
      targetH,
      leftSlot,
      rightSlot,
      combinedSourceFrame(),
      geometry.imagePercent / 100,
    );
  }
  $: if (!sliderGlFailed && sliderGl && videoState.loaded && geometry && fitted && zoom) {
    drawSliderGl();
  }
  function paintAll(force = true, presentedFrames?: number): void {
    if (!combinedVideo || combinedVideo.readyState < 2 || !videoState.loaded) return;
    if (!force && lastPaintedUrl === videoState.url) {
      if (presentedFrames !== undefined) {
        if (presentedFrames === lastPaintedFrame) return;
      } else if (combinedVideo.currentTime === lastPaintedTime) {
        return;
      }
    }

    if (shownLayout === 'slider' && !sliderGlFailed) {
      if (sliderGl && !sliderGl.lost && !sliderGl.failed) {
        const upload = sliderGl.upload(combinedVideo);
        if (upload === 'not-ready') return;
        if (upload === 'error') {
          fallbackSliderTo2d();
          return;
        }
        lastPaintedUrl = videoState.url;
        lastPaintedFrame = presentedFrames ?? null;
        lastPaintedTime = combinedVideo.currentTime;
        drawSliderGl();
        return;
      }
      if (!sliderGl || sliderGl.lost || sliderGl.failed) {
        fallbackSliderTo2d();
        return;
      }
    }

    if (canvases.size === 0) return;
    const snap = snapshotCombinedFrame();
    if (!snap) return;
    lastPaintedUrl = videoState.url;
    lastPaintedFrame = presentedFrames ?? null;
    lastPaintedTime = combinedVideo.currentTime;
    for (const [index, canvas] of canvases) {
      paintCanvas(index, canvas, snap.source, snap.frame);
    }
  }
  function clock(): void {
    stopClock();
    if (!sync?.playing || destroyed) return;
    const master = combinedVideo && !combinedVideo.paused ? combinedVideo : undefined;
    if (master?.requestVideoFrameCallback) {
      // Drive paints strictly from decoded video frames (not 120 Hz rAF) so WebKit
      // doesn't hammer drawImage/texImage2D 4-5× per frame on ProMotion displays.
      frameVideo = master;
      frameId = master.requestVideoFrameCallback((_now, metadata) => {
        stopClock();
        sync?.tick();
        paintAll(false, metadata?.presentedFrames);
        updateTransport(false);
        prefetchWindow();
        clock();
      });
      return;
    }
    animationId = requestAnimationFrame(() => {
      stopClock();
      sync?.tick();
      paintAll(false);
      updateTransport(false);
      prefetchWindow();
      clock();
    });
  }
  /** Five seconds before a playing window ends, the next one is made ahead of time. */
  function prefetchWindow(): void {
    const player = clockVideo;
    if (!(player instanceof WindowedComparePlayer) || !player.continues || !sync?.playing) return;
    const start = player.start + COMPARE_WINDOW_SECONDS;
    // A running request is the host's active one; a prefetch would cancel it.
    if (requestId || windowPrefetch?.start === start || sync.time < player.end - 5) return;
    const id = crypto.randomUUID();
    const descriptor = prepareVideo(generation, id, fallbackUsed, engineBusy, start);
    // A prefetch that fails or is replaced costs nothing; the real request reports its own error.
    descriptor.catch(() => {});
    windowPrefetch = { start, force: fallbackUsed, generation, id, descriptor };
  }
  function dropWindowPrefetch(): void {
    if (windowPrefetch) void cancelVideo(windowPrefetch.id).catch(() => {});
    windowPrefetch = null;
  }
  /**
   * The clock left the loaded window (a seek, or playback reached its end): load the window
   * that holds `time` in place, then play on from there if it was playing.
   */
  function requestWindow(time: number, resume = sync?.requestedPlayback ?? wantedPlayback): void {
    if (destroyed) return;
    desiredTime = time;
    wantedPlayback = resume;
    // The old clock must not drive the element while it loads another window.
    sync = undefined;
    clockVideo = undefined;
    combinedVideo?.pause();
    audioElement?.pause();
    stopClock();
    stopSeekRepaint();
    updateTransport();
    const revision = preparationRevision;
    preparationQueue = preparationQueue
      .catch(() => {})
      .then(() => prepareCompare(revision, fallbackUsed, false, time));
  }
  function applyAudioSelection(): void {
    if (!sync) return;
    const slot = audioSlotIndex >= 0 ? videoState.slots[audioSlotIndex] : undefined;
    if (!audioKey || !slot?.audio_url || !audioElement) {
      sync.setAudio(null);
      return;
    }
    sync.setAudio(
      windowedAudio(audioElement),
      slot.duration || videoState.duration,
      slot.audio_url,
    );
  }
  /** A window's sound file starts where its window does. */
  function windowedAudio(audio: HTMLAudioElement): ComparePlayer {
    const start = videoState.windowStart;
    if (start === undefined) return audio;
    if (windowAudio?.start !== start) windowAudio = new WindowedComparePlayer(audio, start);
    return windowAudio;
  }
  function rebuild(): void {
    const time = sync && sync.duration > 0 ? sync.time : desiredTime;
    const resume = wantedPlayback;
    sync?.pause();
    stopClock();
    if (!combinedVideo || !videoState.loaded) {
      sync = undefined;
      clockVideo = undefined;
      updateTransport();
      return;
    }
    clockVideo =
      videoState.windowStart !== undefined && videoState.fullDuration
        ? new WindowedComparePlayer(
            combinedVideo,
            videoState.windowStart,
            videoState.fullDuration,
            requestWindow,
          )
        : combinedVideo;
    sync = new SingleVideoCompareSync(
      clockVideo,
      items.map((item, index) => {
        const slot = videoState.slots[index];
        return {
          fps: item.fps || slot?.fps || 0,
          duration: slot?.duration || videoState.duration || 0,
          kept: item.unfinished && {
            seconds: item.unfinished.seconds,
            frames: item.unfinished.frames,
          },
        };
      }),
    );
    sync.rate(playbackRate);
    sync.seek(time);
    applyAudioSelection();
    paintAll();
    updateTransport();
    if (resume && !destroyed) void start();
  }
  async function start(): Promise<void> {
    wantedPlayback = true;
    const pending = sync?.play();
    updateTransport();
    clock();
    try {
      await pending;
    } catch (error) {
      if (wantedPlayback) console.warn('Compare playback could not start', error);
    }
    paintAll();
    updateTransport();
    clock();
  }
  function togglePlayback(): void {
    if (playing) {
      wantedPlayback = false;
      sync?.pause();
      stopClock();
      paintAll();
      updateTransport();
    } else void start();
  }
  function seek(seconds: number): void {
    sync?.scrub(seconds);
    if (!combinedVideo?.seeking) paintAll();
    updateTransport();
    if (sync?.playing) clock();
  }
  function seekFrame(index: number): void {
    sync?.seekFrame(index);
    if (!combinedVideo?.seeking) paintAll();
    updateTransport();
    if (sync?.playing) clock();
  }
  function step(direction: -1 | 1): void {
    wantedPlayback = false;
    sync?.step(direction);
    stopClock();
    paintAll();
    updateTransport();
  }
  function chooseAudio(choice: string): void {
    audioChoice = choice;
    void tick().then(() => applyAudioSelection());
  }
  function nextRate(): void {
    const rates = [0.5, 1, 1.5, 2];
    playbackRate = rates[(rates.indexOf(playbackRate) + 1) % rates.length];
    sync?.rate(playbackRate);
    clock();
  }
  function release(media: HTMLMediaElement): void {
    media.pause();
    media.removeAttribute('src');
    media.load();
  }
  $: if (!useWebgl && !sliderGlFailed) {
    fallbackSliderTo2d();
  }
  function sliderWebglCanvas(canvas: HTMLCanvasElement) {
    if (!useWebgl) {
      sliderGlFailed = true;
      return { destroy() {} };
    }
    sliderGl = createCompareWebglRenderer(canvas, fallbackSliderTo2d);
    if (!sliderGl) {
      sliderGlFailed = true;
      return { destroy() {} };
    }
    if (combinedVideo && combinedVideo.readyState >= 2 && videoState.loaded) {
      const upload = sliderGl.upload(combinedVideo);
      if (upload === 'ok') drawSliderGl();
      else if (upload === 'error') fallbackSliderTo2d();
    }
    return {
      destroy() {
        sliderGl?.destroy();
        sliderGl = null;
      },
    };
  }
  function videoCanvas(canvas: HTMLCanvasElement, index: number) {
    let slotIndex = index;
    canvases.set(slotIndex, canvas);
    const snap = snapshotCombinedFrame();
    if (snap) paintCanvas(slotIndex, canvas, snap.source, snap.frame);
    return {
      update(nextIndex: number) {
        if (nextIndex !== slotIndex) {
          if (canvases.get(slotIndex) === canvas) canvases.delete(slotIndex);
          slotIndex = nextIndex;
          canvases.set(slotIndex, canvas);
        }
        const nextSnap = snapshotCombinedFrame();
        if (nextSnap) paintCanvas(slotIndex, canvas, nextSnap.source, nextSnap.frame);
      },
      destroy() {
        if (canvases.get(slotIndex) === canvas) canvases.delete(slotIndex);
      },
    };
  }
  function stopSeekRepaint(): void {
    if (seekFrameId !== undefined) {
      combinedVideo?.cancelVideoFrameCallback?.(seekFrameId);
      seekFrameId = undefined;
    }
    if (seekTimer !== undefined) {
      clearTimeout(seekTimer);
      seekTimer = undefined;
    }
  }
  function repaintAfterSeek(): void {
    stopSeekRepaint();
    if (destroyed || sync?.playing || !combinedVideo) return;
    const frameCallbacks = typeof combinedVideo.requestVideoFrameCallback === 'function';
    if (frameCallbacks) {
      seekFrameId = combinedVideo.requestVideoFrameCallback((_now, metadata) => {
        seekFrameId = undefined;
        if (!destroyed && !sync?.playing) paintAll(true, metadata?.presentedFrames);
      });
    }
    // GStreamer can still hand drawImage the previous frame when the frame callback runs, and a
    // seek that lands on the frame already shown presents no new frame at all: paint once more
    // after the seek has settled, so a paused comparison never keeps a stale frame.
    seekTimer = setTimeout(
      () => {
        seekTimer = undefined;
        if (!destroyed && !sync?.playing) paintAll(true);
      },
      frameCallbacks ? 250 : 120,
    );
  }
  function combinedPlayer(video: HTMLVideoElement) {
    const stalled = () => {
      if (!videoState.loaded) return;
      sync?.stall(clockVideo ?? video);
      updateTransport();
      clock();
    };
    const ready = (forcePaint: boolean) => {
      if (!videoState.loaded) return;
      paintAll(forcePaint);
      const pending = sync?.ready(clockVideo ?? video);
      // Linux WebKit (GStreamer) hands drawImage the previous frame for a moment after
      // a seek completes; paint again once the final seek has landed.
      if (!video.seeking) repaintAfterSeek();
      updateTransport();
      clock();
      void pending
        ?.then(() => {
          updateTransport();
          clock();
        })
        .catch(() => {});
    };
    const onCanPlay = () => ready(false);
    const onSeeked = () => ready(true);
    const loaded = () => {
      if (videoState.status !== 'ready') return;
      videoState = { ...videoState, loaded: true };
      rebuild();
    };
    const ended = () => {
      const player = clockVideo;
      if (
        player instanceof WindowedComparePlayer &&
        player.continues &&
        (sync?.playing || sync?.requestedPlayback)
      ) {
        // The end of the window is not the end of the videos: play on in the next one.
        requestWindow(player.start + COMPARE_WINDOW_SECONDS, true);
        return;
      }
      sync?.finish();
      paintAll();
      updateTransport();
      stopClock();
    };
    video.addEventListener('waiting', stalled);
    video.addEventListener('canplay', onCanPlay);
    video.addEventListener('seeked', onSeeked);
    video.addEventListener('loadeddata', loaded);
    video.addEventListener('ended', ended);
    return {
      destroy() {
        video.removeEventListener('waiting', stalled);
        video.removeEventListener('canplay', onCanPlay);
        video.removeEventListener('seeked', onSeeked);
        video.removeEventListener('loadeddata', loaded);
        video.removeEventListener('ended', ended);
        release(video);
      },
    };
  }
  function audioPlayer(audio: HTMLAudioElement) {
    const ready = () => {
      if (!videoState.loaded) return;
      applyAudioSelection();
    };
    audio.addEventListener('loadeddata', ready);
    audio.addEventListener('canplay', ready);
    return {
      destroy() {
        audio.removeEventListener('loadeddata', ready);
        audio.removeEventListener('canplay', ready);
        release(audio);
      },
    };
  }
  async function prepareCompare(
    revision: number,
    force = fallbackUsed,
    keepVideo = false,
    playhead = sync && sync.duration > 0 ? sync.time : desiredTime,
  ): Promise<void> {
    if (destroyed || revision !== preparationRevision) return;
    const window = Math.floor(Math.max(0, playhead) / COMPARE_WINDOW_SECONDS);
    const prefetched =
      windowPrefetch &&
      windowPrefetch.generation === generation &&
      windowPrefetch.force === force &&
      Math.floor(windowPrefetch.start / COMPARE_WINDOW_SECONDS) === window
        ? windowPrefetch
        : null;
    if (!prefetched) dropWindowPrefetch();
    windowPrefetch = null;
    const id = prefetched?.id ?? crypto.randomUUID();
    requestId = id;
    try {
      const descriptor = await (prefetched?.descriptor ??
        prepareVideo(generation, id, force, engineBusy, playhead));
      if (destroyed || revision !== preparationRevision) return;
      if (
        keepVideo &&
        videoState.loaded &&
        videoState.url &&
        descriptor.video_url === videoState.url
      ) {
        // Reordering slots (e.g. swapping 1 and 2) reuses the exact same combined atlas:
        // remap the slot rectangles and audio without tearing down live playback.
        videoState = {
          ...videoState,
          note: descriptor.playback_note || '',
          width: descriptor.width,
          height: descriptor.height,
          duration: descriptor.duration,
          slots: descriptor.slots,
          windowStart: descriptor.window_start,
          fullDuration: descriptor.full_duration,
        };
        void tick().then(() => {
          applyAudioSelection();
          paintAll(true);
          updateTransport(true);
        });
        return;
      }
      sliderGlFailed = false;
      videoState = {
        status: 'ready',
        error: '',
        note: descriptor.playback_note || '',
        url: descriptor.video_url,
        width: descriptor.width,
        height: descriptor.height,
        duration: descriptor.duration,
        slots: descriptor.slots,
        loaded: false,
        windowStart: descriptor.window_start,
        fullDuration: descriptor.full_duration,
      };
    } catch (error) {
      if (destroyed || revision !== preparationRevision) return;
      videoState = {
        ...emptyVideoState(),
        status: 'error',
        error: String(error),
      };
    } finally {
      if (requestId === id) requestId = '';
    }
  }
  function prepareVideos(key: string, entries: CompareItem[]): void {
    if (key === preparationKey) return;
    preparationKey = key;
    const revision = ++preparationRevision;
    if (requestId) void cancelVideo(requestId).catch(() => {});
    dropWindowPrefetch();
    const readyCount = entries.filter((item) => item.status === 'ready').length;
    const nextItemSet =
      entries.length >= 2 && readyCount > 0
        ? JSON.stringify(
            entries.map((item) => [item.key, item.status]).sort(([a], [b]) => a.localeCompare(b)),
          )
        : '';
    const sameSet = Boolean(
      nextItemSet &&
      nextItemSet === preparedItemSet &&
      videoState.status === 'ready' &&
      videoState.loaded &&
      videoState.url,
    );
    preparedItemSet = nextItemSet;
    if (sameSet) {
      preparationQueue = preparationQueue
        .catch(() => {})
        .then(() => prepareCompare(revision, fallbackUsed, true));
      return;
    }
    const nextMediaKey =
      entries.length >= 2
        ? [...new Set(entries.map((item) => item.pick.media_id))].sort().join('|')
        : '';
    const sameMedia = Boolean(nextMediaKey && nextMediaKey === lastMediaKey);
    if (sync && sync.duration > 0) desiredTime = sync.time;
    sync?.pause();
    stopClock();
    stopSeekRepaint();
    if (nextMediaKey) {
      if (!sameMedia) desiredTime = 0;
      lastMediaKey = nextMediaKey;
    } else if (!compactHidden) {
      desiredTime = 0;
      lastMediaKey = '';
    }
    wantedPlayback = false;
    fallbackUsed = false;
    sliderGlFailed = false;
    if (combinedVideo) release(combinedVideo);
    if (audioElement) release(audioElement);
    sync = undefined;
    videoState =
      entries.length >= 2 && readyCount > 0
        ? { ...emptyVideoState(), status: 'loading' }
        : emptyVideoState();
    updateTransport();
    if (entries.length < 2 || readyCount === 0) return;
    preparationQueue = preparationQueue.catch(() => {}).then(() => prepareCompare(revision));
  }
  function videoError(): void {
    if (destroyed || !videoState.url) return;
    const code = combinedVideo?.error?.code;
    if (combinedVideo) release(combinedVideo);
    if (audioElement) release(audioElement);
    const compatible = !fallbackUsed && (code === 3 || code === 4);
    videoState = {
      ...emptyVideoState(),
      status: compatible ? 'loading' : 'error',
      error: $t('viewer.deferred.title'),
    };
    rebuild();
    if (compatible) {
      fallbackUsed = true;
      const revision = preparationRevision;
      preparationQueue = preparationQueue
        .catch(() => {})
        .then(() => prepareCompare(revision, true));
    }
  }
  function slotOverlayMessage(
    item: CompareItem,
    index: number,
    current: VideoState,
    tr: Translator,
  ): string | null {
    if (item.status === 'loading') return tr('benchmark.leaderboard.loading');
    if (item.status === 'missing') return tr('compare.slot.fileMissing');
    if (item.status !== 'ready') return item.error || tr('viewer.deferred.title');
    if (current.status === 'error') return current.error || tr('viewer.deferred.title');
    if (current.status !== 'ready' || !current.loaded) return tr('benchmark.leaderboard.loading');
    const slot = current.slots[index];
    if (!slot || slot.width <= 0 || slot.height <= 0) return tr('viewer.deferred.title');
    return null;
  }
  $: videos = items[0]?.media_kind === 'video';
  $: if (audioChoice !== 'off' && !items.some((item) => item.key === audioChoice))
    audioChoice = items[0]?.key ?? '';
  $: audioKey = audioChoice === 'off' ? '' : audioChoice;
  $: audioSlotIndex = audioKey ? items.findIndex((item) => item.key === audioKey) : -1;
  $: hasAudioTrack =
    videoState.slots.length > 0
      ? videoState.slots.some((slot) => Boolean(slot.audio_url))
      : items.some((item) => item.has_audio !== false);
  $: activeAudioUrl =
    audioSlotIndex >= 0 ? (videoState.slots[audioSlotIndex]?.audio_url ?? '') : '';
  $: if (sync) {
    void audioSlotIndex;
    void activeAudioUrl;
    void tick().then(() => applyAudioSelection());
  }
  $: if (!generationPending) {
    prepareVideos(
      JSON.stringify([
        videos,
        compactHidden,
        generation,
        engineBusy,
        items.map((item) => [item.key, item.status]),
      ]),
      videos && !compactHidden ? items : [],
    );
  }

  function regionsFor(
    entries: CompareItem[],
    currentLayout: string,
    currentCell: { width: number; height: number },
    mainFit: { width: number; height: number },
    currentZoom: number,
    px: number,
    py: number,
  ): (Region | null)[] {
    if (entries[0]?.media_kind === 'video') return entries.map(() => null);
    if (entries.length < 2) return entries.map(() => null);
    return entries.map((item, index) => {
      if ((currentLayout === 'slider' && index >= 2) || item.status !== 'ready') return null;
      const fit =
        currentLayout === 'boxes'
          ? fitSize(currentCell, { width: item.width, height: item.height }, 12)
          : mainFit;
      const pan =
        currentLayout === 'boxes'
          ? clampPan(
              { x: (px * fit.width) / mainFit.width, y: (py * fit.height) / mainFit.height },
              panBounds(currentCell, fit, currentZoom),
            )
          : { x: px, y: py };
      return visibleRegion({
        image: { width: item.width, height: item.height },
        preview: { width: item.preview_width || 0, height: item.preview_height || 0 },
        cell: currentCell,
        fit,
        zoom: currentZoom,
        pan,
        pixelRatio: window.devicePixelRatio || 1,
      });
    });
  }

  function scheduleRegions(
    key: string,
    currentGeneration: number,
    regions: (Region | null)[],
  ): void {
    if (key === regionKey || !currentGeneration) return;
    regionKey = key;
    clearTimeout(regionTimer);
    regionTimer = setTimeout(() => {
      const send = () => (destroyed ? undefined : requestRegions(currentGeneration, regions));
      regionQueue = regionQueue
        .catch(() => {})
        .then(send)
        // A refused crop request left the zoom soft without a word (#230): say so, try once more.
        .catch((error) => {
          console.warn('LocalSR: the full-resolution crop was refused, trying again', error);
          return new Promise((resolve) => setTimeout(resolve, 400)).then(() =>
            regionKey === key ? send() : undefined,
          );
        })
        .catch((error) => console.warn('LocalSR: no full-resolution crop', error));
    }, 160);
  }

  function cropStyle(item: CompareItem): string {
    return formatCropStyle(item.region!.bounds, { width: item.width, height: item.height });
  }

  function currentCrop(item: CompareItem, index: number, desired: (Region | null)[]): boolean {
    return !!item.region && sameRegion(item.region.bounds, desired[index]);
  }

  /** The item's clip with a hole under its own crop, so a cut-out's crop does not show it twice. */
  function clipAroundCrop(
    item: CompareItem,
    index: number,
    desired: (Region | null)[],
    clip: string,
    band: { left: number; right: number },
  ): string {
    return clipUnderCrop(
      clip,
      band,
      currentCrop(item, index, desired) && item.region
        ? {
            bounds: item.region.bounds,
            image: { width: item.width, height: item.height },
            alpha: regionHasAlpha(item.region),
          }
        : null,
    );
  }

  function snapshotViewState(): CompareViewState {
    return {
      zoom,
      panX,
      panY,
      compare,
      hiddenKeys: [...hiddenKeys],
      desiredTime: sync && sync.duration > 0 ? sync.time : desiredTime,
      playbackRate,
      audioChoice,
    };
  }

  onDestroy(() => {
    onSaveState?.(snapshotViewState());
    destroyed = true;
    clearTimeout(detailsTimer);
    stopSeekRepaint();
    preparationRevision++;
    if (requestId) void cancelVideo(requestId).catch(() => {});
    dropWindowPrefetch();
    sync?.pause();
    stopClock();
    desiredTime = 0;
    wantedPlayback = false;
    if (combinedVideo) release(combinedVideo);
    if (audioElement) release(audioElement);
    clearTimeout(regionTimer);
    void regionQueue
      .catch(() => {})
      .then(() => clearRegions())
      .catch(() => {});
  });

  let hiddenKeys = new Set<string>(savedState?.hiddenKeys ?? []);
  let holdingOriginal = false;
  let localDetailsFolded =
    typeof window !== 'undefined' && window.innerHeight > 0 && window.innerHeight < 720;
  $: isDetailsFolded = detailsFolded ?? localDetailsFolded;
  function toggleDetails(): void {
    const next = !isDetailsFolded;
    if (setDetailsFolded) setDetailsFolded(next);
    else localDetailsFolded = next;
  }
  $: block = sliderBlock(
    items.map((item) => item.pick),
    videos ? 'video' : 'image',
    $t,
    items,
  );
  $: shownLayout =
    (videos && items.length > 2) || (layout === 'slider' && block) ? 'boxes' : layout;
  $: originalItems = items.filter((item) => item.pick.kind === 'original');
  $: originalItem = originalItems.length === 1 ? originalItems[0] : undefined;
  $: originalSlotIndex = originalItem ? items.indexOf(originalItem) : -1;
  $: canHideSlots = shownLayout === 'boxes' && items.length >= 2;
  $: {
    if (shownLayout !== 'boxes' || items.length < 2) {
      if (hiddenKeys.size > 0) hiddenKeys = new Set();
      holdingOriginal = false;
    } else if (hiddenKeys.size > 0) {
      const validKeys = new Set(items.map((item) => item.key));
      const pruned = new Set([...hiddenKeys].filter((key) => validKeys.has(key)));
      if (pruned.size >= items.length) {
        hiddenKeys = new Set();
      } else if (pruned.size !== hiddenKeys.size) {
        hiddenKeys = pruned;
      }
    }
  }
  $: canPeekBox = (item: CompareItem) =>
    Boolean(
      originalItem &&
      item.key !== originalItem.key &&
      item.pick.media_id === originalItem.pick.media_id &&
      alignedFraming(item, originalItem, item.framing_rounding ?? 1),
    );
  $: inputs = [...new Set(items.map((item) => item.media_name))];
  $: boxes = shownLayout === 'boxes' ? visibleSlots(items, hiddenKeys) : items.slice(0, 2);
  $: isSlotHidden = (key: string) => shownLayout === 'boxes' && hiddenKeys.has(key);
  $: isLastVisibleSlot = (key: string) =>
    shownLayout === 'boxes' && !hiddenKeys.has(key) && boxes.length <= 1;
  function toggleSlotVisibility(key: string): void {
    if (!canHideSlots) return;
    const next = new Set(hiddenKeys);
    if (next.has(key)) {
      next.delete(key);
    } else {
      if (boxes.length <= 1) return;
      next.add(key);
    }
    hiddenKeys = next;
  }
  function slotEyeLabel(item: CompareItem, hidden: boolean, tr: Translator): string {
    if (item.pick.kind === 'original') {
      return hidden ? tr('compare.slot.showOriginalAria') : tr('compare.slot.hideOriginalAria');
    }
    return hidden
      ? tr('compare.slot.showLabelAria', { label: item.label })
      : tr('compare.slot.hideLabelAria', { label: item.label });
  }
  function slotEyeTitle(
    item: CompareItem,
    hidden: boolean,
    lastVisible: boolean,
    tr: Translator,
  ): string {
    if (lastVisible) return tr('compare.slot.lastVisibleTitle');
    if (item.pick.kind === 'original') {
      return hidden ? tr('compare.slot.showOriginalTitle') : tr('compare.slot.hideOriginalTitle');
    }
    return hidden ? tr('compare.slot.showResultTitle') : tr('compare.slot.hideResultTitle');
  }
  $: fmtInt = (n: number) => formatNumber(n, { useGrouping: false });
  $: canPeekAny =
    shownLayout === 'boxes' &&
    !videos &&
    Boolean(originalItem) &&
    boxes.some((item) => canPeekBox(item));
  $: if (!canPeekAny || videos || compactHidden) holdingOriginal = false;
  $: main = boxes[0] ?? items[0];
  $: mainIndex = main ? Math.max(0, items.indexOf(main)) : 0;
  $: mainSize = slotSize(main, mainIndex, videoState.slots, videos);
  $: cols =
    shownLayout === 'boxes'
      ? boxColumns(boxes, canvasWidth, canvasHeight, mainSize.width / Math.max(1, mainSize.height))
      : 1;
  $: rows = Math.max(1, Math.ceil(boxes.length / cols));
  $: cell =
    shownLayout === 'boxes'
      ? {
          width: (canvasWidth - 2 * (cols - 1)) / cols,
          height: (canvasHeight - 2 * (rows - 1)) / rows - BAR,
        }
      : { width: canvasWidth, height: canvasHeight };
  function slotSize(
    item: CompareItem | undefined,
    index: number,
    videoSlots: CompareVideoSlot[],
    isVideo: boolean,
  ) {
    const fallback = { width: item?.width || 1, height: item?.height || 1 };
    return isVideo ? slotFrameSize(videoSlots[index], fallback) : fallback;
  }
  $: fitted = fitSize(cell, mainSize, shownLayout === 'boxes' ? 12 : 56);
  $: {
    const limits = zoomLimits(mainSize, fitted);
    minZoom = limits.min;
    maxZoom = Math.max(8, limits.max);
    actualPixelZoom = Math.max(minZoom, Math.min(maxZoom, limits.actual));
  }
  export function fitView(): void {
    zoom = 1;
    panX = 0;
    panY = 0;
  }
  export function actualSize(): void {
    setZoom(actualPixelZoom);
  }
  // Pan uses the first item's fitted coordinate system; each box clamps its own view.
  $: bounds =
    shownLayout === 'boxes'
      ? boxes.reduce(
          (acc, item) => {
            const slotIndex = items.indexOf(item);
            const fit = fitSize(cell, slotSize(item, slotIndex, videoState.slots, videos), 12);
            const b = panBounds(cell, fit, zoom);
            return {
              x: Math.max(acc.x, (b.x * fitted.width) / fit.width),
              y: Math.max(acc.y, (b.y * fitted.height) / fit.height),
            };
          },
          { x: 0, y: 0 },
        )
      : panBounds(cell, fitted, zoom);
  $: {
    const clamped = clampPan({ x: panX, y: panY }, bounds);
    if (clamped.x !== panX || clamped.y !== panY) {
      panX = clamped.x;
      panY = clamped.y;
    }
  }
  $: geometry = comparisonGeometry(
    { width: canvasWidth, height: canvasHeight },
    fitted,
    zoom,
    { x: panX, y: panY },
    compare,
  );
  // Item 1 under the divider ends where item 2 starts (cut-outs show the background).
  $: firstClip = `clip-path: inset(0 ${100 - geometry.imagePercent}% 0 0)`;
  $: desiredRegions = regionsFor(items, shownLayout, cell, fitted, zoom, panX, panY);
  $: desiredKey = JSON.stringify([generation, desiredRegions]);
  $: if (!videos) scheduleRegions(desiredKey, generation, desiredRegions);
  $: (shownLayout, items.length, hiddenKeys, isDetailsFolded, mediaHidden, tick().then(measure));

  onMount(() => {
    const observer =
      typeof ResizeObserver === 'undefined' ? undefined : new ResizeObserver(() => measure());
    if (well) observer?.observe(well);
    void tick().then(() => {
      measure();
      well?.focus();
    });
    return () => observer?.disconnect();
  });

  function measure(): void {
    if (!well) return;
    const rect = well.getBoundingClientRect();
    canvasWidth = Math.max(1, rect.width);
    canvasHeight = Math.max(1, rect.height);
  }

  /** A box's own fitted size and its share of the common pan. */
  function boxView(item: CompareItem, index: number, ...deps: unknown[]) {
    void deps;
    return croppedBoxView(
      cell,
      slotSize(item, index, videoState.slots, videos),
      fitted,
      zoom,
      { x: panX, y: panY },
      12,
    );
  }
  function boxStyle(item: CompareItem, index: number, ...deps: unknown[]): string {
    const { fit, pan } = boxView(item, index, ...deps);
    return `width:${fit.width}px;height:${fit.height}px;left:50%;top:50%;transform:translate(calc(-50% + ${pan.x}px), calc(-50% + ${pan.y}px)) scale(${zoom})`;
  }

  // An unfinished photo's mark shows its finished tiles while hovered or focused with the
  // keyboard; a click keeps them shown.
  let tilesHovered = '';
  let tilesPinned = '';
  $: tilesLit = (key: string) => tilesHovered === key || tilesPinned === key;

  // The details strip keeps its height: a fact that does not fit its line is cut, and the
  // full list opens above the strip on hover, on focus of More, or on a click of it.
  let clipped: Record<string, boolean> = {};
  let detailsHovered = '';
  let detailsPinned = '';
  let detailsTimer: ReturnType<typeof setTimeout> | undefined;
  // Every change of what a column shows is measured again; only the key is read.
  function clipWatch(node: HTMLElement, watched: { key: string; [shown: string]: unknown }) {
    let key = watched.key;
    const measure = () => {
      const cut = [...node.querySelectorAll<HTMLElement>('[data-clip]')].some(
        (element) => element.scrollWidth > element.clientWidth + 1,
      );
      if (Boolean(clipped[key]) !== cut) clipped = { ...clipped, [key]: cut };
    };
    const observer =
      typeof ResizeObserver === 'undefined' ? undefined : new ResizeObserver(measure);
    observer?.observe(node);
    measure();
    return {
      update(next: { key: string; [shown: string]: unknown }) {
        key = next.key;
        void tick().then(measure);
      },
      destroy() {
        observer?.disconnect();
      },
    };
  }
  function hoverDetails(key: string): void {
    clearTimeout(detailsTimer);
    if (!key) detailsHovered = '';
    else detailsTimer = setTimeout(() => (detailsHovered = key), 350);
  }

  function setZoom(
    next: number,
    clientX?: number,
    clientY?: number,
    target?: Element | null,
  ): void {
    const bounded = Math.max(minZoom, Math.min(maxZoom, next));
    if (bounded === zoom) return;
    const box = shownLayout === 'boxes' ? target?.closest('.box-well') : null;
    const rect = (box || well)?.getBoundingClientRect();
    if (!rect) return;
    const index = box ? Array.from(well!.querySelectorAll('.box-well')).indexOf(box) : -1;
    const item = boxes[index];
    const slotIndex = item ? items.indexOf(item) : -1;
    const fit = item
      ? fitSize(cell, slotSize(item, slotIndex, videoState.slots, videos), 12)
      : fitted;
    const kx = fit.width / fitted.width,
      ky = fit.height / fitted.height;
    const pointer = {
      x: ((clientX ?? rect.left + rect.width / 2) - rect.left - rect.width / 2) / kx,
      y: ((clientY ?? rect.top + rect.height / 2) - rect.top - rect.height / 2) / ky,
    };
    const nextBounds =
      shownLayout === 'boxes'
        ? boxes.reduce(
            (acc, entry) => {
              const slotIndex = items.indexOf(entry);
              const f = fitSize(cell, slotSize(entry, slotIndex, videoState.slots, videos), 12);
              const b = panBounds(cell, f, bounded);
              return {
                x: Math.max(acc.x, (b.x * fitted.width) / f.width),
                y: Math.max(acc.y, (b.y * fitted.height) / f.height),
              };
            },
            { x: 0, y: 0 },
          )
        : panBounds(cell, fitted, bounded);
    const nextPan = pointerCenteredPan({ x: panX, y: panY }, pointer, zoom, bounded, nextBounds);
    zoom = bounded;
    panX = nextPan.x;
    panY = nextPan.y;
  }

  function onWheel(event: WheelEvent): void {
    if (event.deltaY === 0) return;
    event.preventDefault();
    setZoom(
      zoom * (event.deltaY < 0 ? 1.12 : 1 / 1.12),
      event.clientX,
      event.clientY,
      event.target instanceof Element ? event.target : null,
    );
  }

  let lineDragBounds: { left: number; width: number } | null = null;

  function placeLine(clientX: number): void {
    if (!well) return;
    const rect = lineDragBounds ?? well.getBoundingClientRect();
    compare = comparisonGeometry(
      { width: canvasWidth, height: canvasHeight },
      fitted,
      zoom,
      { x: panX, y: panY },
      comparisonFromPointer(clientX, rect.left, rect.width),
    ).percent;
  }

  function pointerDown(event: PointerEvent): void {
    if (event.button !== 0) return;
    const target = event.target instanceof Element ? event.target : null;
    if (target?.closest('button')) return;
    if (shownLayout === 'slider' && target?.closest('.compare-line')) {
      if (well) {
        const rect = well.getBoundingClientRect();
        lineDragBounds = { left: rect.left, width: rect.width };
      }
      draggingLine = true;
      placeLine(event.clientX);
      (event.currentTarget as HTMLElement).setPointerCapture?.(event.pointerId);
      event.preventDefault();
      return;
    }
    if (bounds.x <= 0 && bounds.y <= 0) return;
    dragging = true;
    dragStartX = event.clientX;
    dragStartY = event.clientY;
    panStartX = panX;
    panStartY = panY;
    (event.currentTarget as HTMLElement).setPointerCapture?.(event.pointerId);
  }

  function pointerMove(event: PointerEvent): void {
    if (draggingLine) {
      placeLine(event.clientX);
      return;
    }
    if (!dragging) return;
    const next = clampPan(
      { x: panStartX + event.clientX - dragStartX, y: panStartY + event.clientY - dragStartY },
      bounds,
    );
    panX = next.x;
    panY = next.y;
  }

  function pointerUp(): void {
    dragging = false;
    draggingLine = false;
    lineDragBounds = null;
  }

  function lineKey(event: KeyboardEvent): void {
    const next = comparisonFromKey(100 - geometry.enhancedPercent, event.key, event.shiftKey);
    if (next === null) return;
    const x = geometry.left + ((geometry.right - geometry.left) * next) / 100;
    compare = (x / canvasWidth) * 100;
    event.preventDefault();
  }

  $: headerZoom = items.length >= 2 && !videos && canvasWidth >= VIEWER_HEADER_ZOOM_MIN_WIDTH;

  function windowKey(event: KeyboardEvent): void {
    if (compactHidden) return;
    if (
      !event.defaultPrevented &&
      !event.metaKey &&
      !event.ctrlKey &&
      !event.altKey &&
      !event.repeat &&
      !isShortcutBlockedTarget(event.target)
    ) {
      const lower = event.key.toLowerCase();
      if (lower === 'd' && items.length >= 2) {
        toggleDetails();
        event.preventDefault();
        return;
      }
      if (lower === 'l' && showMediaToggle && toggleMedia) {
        toggleMedia();
        event.preventDefault();
        return;
      }
    }
    if (
      canPeekAny &&
      !event.defaultPrevented &&
      !event.metaKey &&
      !event.ctrlKey &&
      !event.altKey &&
      event.key.toLowerCase() === 'm'
    ) {
      const target = event.target instanceof Element ? event.target : null;
      if (
        !target?.closest(
          'input, textarea, select, [contenteditable], [aria-modal="true"], [role="listbox"], [role="combobox"], [role="menu"]',
        )
      ) {
        holdingOriginal = true;
        event.preventDefault();
        return;
      }
    }
    if (videos && !event.defaultPrevented && !event.metaKey && !event.ctrlKey && !event.altKey) {
      const target = event.target instanceof Element ? event.target : null;
      // Also with the focus nowhere: WebKit leaves it there after a click on a button.
      if (
        target &&
        (target === document.body || target.closest('.compare-pane')) &&
        !target.closest(
          'button, input, textarea, select, [contenteditable], [role="slider"], [role="radiogroup"], [role="tablist"], [role="switch"], [role="checkbox"]',
        )
      ) {
        if (event.key === ' ') {
          event.preventDefault();
          togglePlayback();
          return;
        }
        if (event.key === 'ArrowLeft' || event.key === 'ArrowRight') {
          event.preventDefault();
          step(event.key === 'ArrowLeft' ? -1 : 1);
          return;
        }
      }
    }
    if (event.key !== 'Escape' || event.defaultPrevented) return;
    const target = event.target instanceof Element ? event.target : null;
    if (target?.closest('[aria-modal="true"], [role="listbox"]')) return;
    // An open list of details closes first, wherever the focus is: it opens on hover too,
    // and WebKit does not focus a button that is clicked.
    if (clipped[detailsHovered] || clipped[detailsPinned]) {
      event.preventDefault();
      hoverDetails('');
      detailsPinned = '';
      return;
    }
    close();
  }
  function windowKeyUp(event: KeyboardEvent): void {
    if (event.key.toLowerCase() === 'm') holdingOriginal = false;
  }
  /** A list kept open by a click on More closes with a click anywhere else. */
  function windowPointerDown(event: PointerEvent): void {
    if (!detailsPinned) return;
    const target = event.target instanceof Element ? event.target : null;
    if (!target?.closest('.details-more')) detailsPinned = '';
  }
</script>

<svelte:window
  on:keydown={windowKey}
  on:keyup={windowKeyUp}
  on:blur={() => (holdingOriginal = false)}
  on:pointerdown={windowPointerDown}
/>

<section class="preview-pane compare-pane" class:compact-hidden={compactHidden}>
  <div class="preview-header compare-header" data-tauri-drag-region>
    <slot name="tabs" />
    <span class="compare-names">
      <span class="names">
        {#if inputs.length > 2}{videos
            ? $t('compare.header.countVideos', {
                count: inputs.length,
                formatted: fmtInt(inputs.length),
              })
            : $t('compare.header.countImages', {
                count: inputs.length,
                formatted: fmtInt(inputs.length),
              })}{:else}{#each inputs as name, index (name)}{#if index}<span class="names-and">
                {$t('compare.header.and')}
              </span>{/if}<FileName {name} />{/each}{/if}
      </span><HelpTip label={$t('shell.mainTabs.compare')} text={$t('compare.header.helpTip')} />
    </span>
    <div class="compare-tools">
      <div class="view-switch seg-inline" role="radiogroup" aria-label={$t('compare.layout.aria')}>
        <button
          type="button"
          role="radio"
          aria-checked={shownLayout === 'slider'}
          class:active={shownLayout === 'slider'}
          tabindex={shownLayout === 'slider' ? 0 : -1}
          disabled={Boolean(block) || (videos && items.length > 2)}
          title={block || $t('compare.layout.sliderTitle')}
          on:keydown={radioGroupKeydown}
          on:click={() => setLayout('slider')}
        >
          {$t('compare.layout.slider')}
        </button>
        <button
          type="button"
          role="radio"
          aria-checked={shownLayout === 'boxes'}
          class:active={shownLayout === 'boxes'}
          tabindex={shownLayout === 'boxes' ? 0 : -1}
          title={$t('compare.layout.boxesTitle')}
          on:keydown={radioGroupKeydown}
          on:click={() => setLayout('boxes')}
        >
          {$t('compare.layout.boxes')}
        </button>
      </div>
      {#if items.length >= 2}
        <button
          type="button"
          class="compare-toggle"
          aria-pressed={!isDetailsFolded}
          aria-keyshortcuts="D"
          title={$t('compare.toggle.detailsTitle')}
          on:click={toggleDetails}
        >
          <svg
            class="compare-toggle-chevron"
            class:folded={isDetailsFolded}
            viewBox="0 0 16 16"
            width="12"
            height="12"
            fill="none"
            stroke="currentColor"
            stroke-width="1.75"
            stroke-linecap="round"
            stroke-linejoin="round"
            aria-hidden="true"
          >
            <path d="M4 10l4-4 4 4" />
          </svg>
          {$t('common.details')}
        </button>
      {/if}
      {#if showMediaToggle && toggleMedia}
        <button
          type="button"
          class="compare-toggle"
          aria-pressed={!mediaHidden}
          aria-keyshortcuts="L"
          title={$t('compare.toggle.mediaTitle')}
          on:click={toggleMedia}
        >
          <svg
            viewBox="0 0 16 16"
            width="13"
            height="13"
            fill="none"
            stroke="currentColor"
            stroke-width="1.5"
            stroke-linecap="round"
            stroke-linejoin="round"
            aria-hidden="true"
          >
            <rect x="2" y="3" width="12" height="10" rx="1.5" />
            <path d="M6 3v10" />
          </svg>
          {$t('shell.toolbar.media')}
        </button>
      {/if}
      {#if photoFocus && onExitPhotoFocus}
        <button
          type="button"
          class="compare-toggle photo-focus-restore"
          aria-keyshortcuts="F"
          title={$t('viewer.focus.showPanelsTitle')}
          on:click={onExitPhotoFocus}
        >
          {$t('viewer.focus.showPanels')}
        </button>
      {/if}
      {#if headerZoom}
        <ViewerHud
          placement="header"
          label={$t('compare.hud.zoomReadoutAria')}
          showMaxTitle={false}
          {zoom}
          {minZoom}
          {maxZoom}
          {actualPixelZoom}
          onZoomOut={() => setZoom(zoom / 1.25)}
          onZoomIn={() => setZoom(zoom * 1.25)}
          onFit={fitView}
          onActualSize={actualSize}
          {viewerBackground}
          {setViewerBackground}
        />
      {/if}
      {#if !asTab}<button
          class="button compact done"
          on:click={close}
          title={$t('compare.doneTitle')}
        >
          {$t('settings.footer.done')}
        </button>{/if}
    </div>
  </div>
  <div class="compare-slots-bar">
    <div
      class="compare-slots"
      class:two-up={items.length === 2 && !(block && layout === 'slider')}
      role="list"
      aria-label={$t('compare.slots.listAria')}
    >
      {#each items as item, index (item.key)}
        {@const hidden = isSlotHidden(item.key)}
        {@const lastVisible = isLastVisibleSlot(item.key)}
        <span class="compare-slot-item" role="listitem">
          <span
            class="compare-slot"
            class:resting={(shownLayout === 'slider' && index > 1) || hidden}
          >
            <b class="slot-number">{index + 1}</b>
            <span class="slot-label">{item.label}</span>
            {#if (items.length < 2 || (shownLayout === 'slider' && index > 1)) && item.status !== 'ready'}<span
                class="slot-meta"
                role="status"
              >
                {item.status === 'loading'
                  ? $t('benchmark.leaderboard.loading')
                  : item.status === 'missing'
                    ? $t('compare.slot.fileMissing')
                    : videos
                      ? videoState.error || $t('benchmark.leaderboard.loading')
                      : item.error || $t('viewer.deferred.title')}
              </span>{/if}
            {#if shownLayout !== 'boxes'}<span class="slot-meta">
                {item.meta}{#if inputs.length > 1}{item.meta ? ' · ' : ''}<FileName
                    name={item.media_name}
                  />{/if}
              </span>{/if}
            {#if index > 1 && !videos}<button
                class="slot-remove"
                aria-label={$t('compare.slots.moveToSlot2Aria', { label: item.label })}
                title={$t('compare.slots.moveToSlot2Title')}
                on:click={() => swapItems(1, index)}
              >
                ↥
              </button>{/if}
            {#if canHideSlots}<button
                type="button"
                class="slot-remove slot-rest"
                disabled={lastVisible}
                aria-pressed={hidden}
                aria-label={slotEyeLabel(item, hidden, $t)}
                title={slotEyeTitle(item, hidden, lastVisible, $t)}
                on:click={() => toggleSlotVisibility(item.key)}
              >
                {#if hidden}
                  <svg
                    viewBox="0 0 24 24"
                    width="13"
                    height="13"
                    fill="none"
                    stroke="currentColor"
                    stroke-width="2"
                    stroke-linecap="round"
                    stroke-linejoin="round"
                    aria-hidden="true"
                  >
                    <path
                      d="M10.73 5.08A10.43 10.43 0 0 1 12 5c6.5 0 10 7 10 7a13.16 13.16 0 0 1-1.67 2.68"
                    />
                    <path
                      d="M6.61 6.61A13.53 13.53 0 0 0 2 12s3.5 7 10 7a9.74 9.74 0 0 0 5.39-1.61"
                    />
                    <path d="M14.12 14.12a3 3 0 1 1-4.24-4.24" />
                    <path d="M3 3l18 18" />
                  </svg>
                {:else}
                  <svg
                    viewBox="0 0 24 24"
                    width="13"
                    height="13"
                    fill="none"
                    stroke="currentColor"
                    stroke-width="2"
                    stroke-linecap="round"
                    stroke-linejoin="round"
                    aria-hidden="true"
                  >
                    <path d="M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7-10-7-10-7Z" />
                    <circle cx="12" cy="12" r="3" />
                  </svg>
                {/if}
              </button>{/if}
            <button
              type="button"
              class="slot-remove"
              aria-label={$t('compare.slots.removeAria', { label: item.label })}
              on:click={async () => {
                removeItem(item.key);
                await tick();
                (
                  document.querySelector<HTMLButtonElement>(
                    '.compare-slot .slot-remove:not(:disabled)',
                  ) ||
                  document.querySelector<HTMLElement>(
                    '.compare-bar .button:not(:disabled), .outputs-list input:not(:disabled), .compare-pane .button.done:not(:disabled), .preview-pane button:not(:disabled)',
                  )
                )?.focus();
              }}
            >
              ×
            </button>
          </span>
          {#if index === 0 && items.length > 1}<button
              class="slot-remove compare-swap"
              aria-label={$t('compare.slots.swap12')}
              title={$t('compare.slots.swap12')}
              on:click={() => swapItems(0, 1)}
            >
              ⇄
            </button>{/if}
        </span>
      {/each}
    </div>
    {#if block && layout === 'slider'}<span class="compare-slots-note">{block}</span>{/if}
  </div>

  <div class:video-comparison={videos}>
    <div
      bind:this={well}
      class="canvas-well compare-well"
      class:panning={dragging}
      class:comparing={draggingLine}
      role="region"
      aria-label={$t('compare.canvas.aria')}
      tabindex="-1"
      on:scroll={unscroll}
      on:wheel={onWheel}
      on:pointerenter={() => (hovering = true)}
      on:pointerleave={() => (hovering = false)}
      on:pointerdown={pointerDown}
      on:pointermove={pointerMove}
      on:pointerup={pointerUp}
      on:pointercancel={pointerUp}
    >
      {#if videos && items.length >= 2}
        <!-- svelte-ignore a11y_media_has_caption -->
        <video
          class="compare-video-source"
          bind:this={combinedVideo}
          use:combinedPlayer
          crossorigin="anonymous"
          src={videoState.url || undefined}
          muted
          playsinline
          preload="auto"
          aria-hidden="true"
          on:error={videoError}
        ></video>
        <audio
          class="compare-audio-source"
          bind:this={audioElement}
          use:audioPlayer
          crossorigin="anonymous"
          src={activeAudioUrl || undefined}
          muted={!activeAudioUrl}
          preload="auto"
          aria-hidden="true"
        ></audio>
      {/if}
      {#if items.length < 2}
        <div class="canvas-empty">
          <EmptyState
            title={$t('compare.empty.title')}
            line={$t('compare.empty.line')}
            actions={showOutputs
              ? [{ label: $t('compare.empty.showOutputs'), onClick: showOutputs }]
              : []}
          />
        </div>
      {:else if shownLayout === 'slider'}
        <div
          class="image-stage"
          class:video-stage={videos}
          style={`width:${fitted.width}px;height:${fitted.height}px;left:50%;top:50%;transform:translate(calc(-50% + ${panX}px), calc(-50% + ${panY}px)) scale(${zoom})`}
        >
          {#if videos}
            {#if !sliderGlFailed}
              <canvas
                use:sliderWebglCanvas
                aria-label={$t('compare.slider.canvasAria', {
                  first: items[0].label,
                  second: items[1].label,
                })}
              ></canvas>
            {:else}
              {@const hasSlot0 = Boolean(
                videoState.slots[0] &&
                videoState.slots[0].width > 0 &&
                videoState.slots[0].height > 0,
              )}
              {#each items.slice(0, 2) as item, index (item.key)}
                <canvas
                  use:videoCanvas={index}
                  aria-label={`${index + 1}: ${item.label}`}
                  style={index && hasSlot0
                    ? `clip-path: inset(0 0 0 ${geometry.imagePercent}%)`
                    : ''}
                ></canvas>
              {/each}
            {/if}
          {:else}
            <!-- Item 1 ends at the divider, its crop too: a cut-out on the right shows the background. -->
            <img
              class="source-image"
              style={clipAroundCrop(items[0], 0, desiredRegions, firstClip, {
                left: 0,
                right: geometry.imagePercent,
              })}
              src={items[0].preview_data_url}
              alt={`1: ${items[0].label}`}
              decoding="async"
              draggable="false"
            />
            {#if currentCrop(items[0], 0, desiredRegions)}
              <div class="region-overlay" style={firstClip}>
                <img
                  class="region-image"
                  style={cropStyle(items[0])}
                  src={items[0].region?.data_url}
                  alt=""
                  decoding="async"
                  draggable="false"
                />
              </div>
            {/if}
            <img
              class="result-image"
              style={clipAroundCrop(
                items[1],
                1,
                desiredRegions,
                `clip-path: inset(0 0 0 ${geometry.imagePercent}%)`,
                { left: geometry.imagePercent, right: 100 },
              )}
              src={items[1].preview_data_url}
              alt={`2: ${items[1].label}`}
              decoding="async"
              draggable="false"
            />
            {#if currentCrop(items[1], 1, desiredRegions)}
              <div
                class="region-overlay"
                style={`clip-path: inset(0 0 0 ${geometry.imagePercent}%)`}
              >
                <img
                  class="region-image"
                  style={cropStyle(items[1])}
                  src={items[1].region?.data_url}
                  alt=""
                  decoding="async"
                  draggable="false"
                />
              </div>
            {/if}
          {/if}
        </div>
        {#if !videos}
          {#each items.slice(0, 2) as item, index (item.key)}
            {#if item.unfinished?.tiles && item.status === 'ready'}<UnfinishedTiles
                {...item.unfinished.tiles}
                fit={fitted}
                {zoom}
                pan={{ x: panX, y: panY }}
                clipLeft={index ? geometry.imagePercent : 0}
                clipRight={index ? 0 : 100 - geometry.imagePercent}
                lit={tilesLit(item.key)}
              />{/if}
          {/each}
        {/if}
        {#each items.slice(0, 2) as item, index (item.key)}
          {@const overlay = videos
            ? slotOverlayMessage(item, index, videoState, $t)
            : item.status !== 'ready'
              ? item.status === 'loading'
                ? $t('benchmark.leaderboard.loading')
                : item.status === 'missing'
                  ? $t('compare.slot.fileMissing')
                  : item.error || $t('viewer.deferred.title')
              : null}
          {#if overlay}<div class="slot-state" class:right-state={index === 1} role="status">
              <span>{item.label}: {overlay}</span>
              {#if !videos && item.status === 'error' && onRetry}<button
                  type="button"
                  class="button compact"
                  on:click|stopPropagation={onRetry}
                >
                  {$t('common.tryAgain')}
                </button>{/if}
            </div>{/if}
        {/each}
        <SplitHandle
          x={geometry.x}
          top={geometry.top}
          bottom={geometry.bottom}
          handleY={geometry.handleY}
          percent={Math.round(100 - geometry.enhancedPercent)}
          ariaLabel={$t('compare.slider.dividerAria')}
          ariaValuetext={$t('compare.slider.dividerValueText', {
            percent: fmtInt(Math.round(100 - geometry.enhancedPercent)),
            first: items[0].label,
            second: items[1].label,
          })}
          onKeyDown={lineKey}
        />
        <CornerLabels
          compare
          left={items[0].label}
          right={items[1].label}
          leftBadge="1"
          rightBadge="2"
          top={geometry.top + 10}
          leftOffset={geometry.left + 10}
          rightOffset={canvasWidth - geometry.right + 10}
        />
      {:else}
        <div class="boxes" style={`grid-template-columns: repeat(${cols}, minmax(0, 1fr));`}>
          {#each boxes as item (item.key)}
            {@const slotIndex = items.indexOf(item)}
            {@const peeking = holdingOriginal && canPeekBox(item)}
            {@const shown = peeking && originalItem ? originalItem : item}
            {@const shownIndex = peeking && originalItem ? originalSlotIndex : slotIndex}
            <div class="box">
              <div class="box-bar">
                <b class="slot-number">{slotIndex + 1}</b>
                <strong>{item.label}</strong>
                <span>{item.meta}{inputs.length > 1 ? ` · ${item.media_name}` : ''}</span>
              </div>
              <div class="box-well" on:scroll={unscroll}>
                {#if videos}
                  {@const overlay = slotOverlayMessage(item, slotIndex, videoState, $t)}
                  {#if overlay}<div class="slot-state" role="status">{overlay}</div>{/if}
                {:else if shown.status !== 'ready'}
                  <div class="slot-state" role="status">
                    <span>
                      {shown.status === 'loading'
                        ? $t('benchmark.leaderboard.loading')
                        : shown.status === 'missing'
                          ? $t('compare.slot.fileMissing')
                          : shown.error || $t('viewer.deferred.title')}
                    </span>
                    {#if shown.status === 'error' && onRetry}<button
                        type="button"
                        class="button compact"
                        on:click|stopPropagation={onRetry}
                      >
                        {$t('common.tryAgain')}
                      </button>{/if}
                  </div>
                {/if}
                <div
                  class="image-stage"
                  class:video-stage={videos}
                  style={boxStyle(
                    shown,
                    shownIndex,
                    fitted,
                    panX,
                    panY,
                    zoom,
                    cell,
                    videoState.slots,
                  )}
                >
                  {#if videos}
                    <canvas
                      use:videoCanvas={slotIndex}
                      aria-label={`${slotIndex + 1}: ${item.label}`}
                    ></canvas>
                  {:else}
                    <img
                      style={clipAroundCrop(shown, shownIndex, desiredRegions, '', {
                        left: 0,
                        right: 100,
                      }) || undefined}
                      src={shown.preview_data_url}
                      alt={`${slotIndex + 1}: ${shown.label}`}
                      decoding="async"
                      draggable="false"
                    />
                    {#if currentCrop(shown, shownIndex, desiredRegions)}
                      <img
                        class="region-image"
                        style={cropStyle(shown)}
                        src={shown.region?.data_url}
                        alt=""
                        decoding="async"
                        draggable="false"
                      />
                    {/if}
                  {/if}
                </div>
                {#if !videos && !peeking && item.unfinished?.tiles && item.status === 'ready'}<UnfinishedTiles
                    {...item.unfinished.tiles}
                    {...boxView(item, slotIndex, fitted, panX, panY, zoom, cell, videoState.slots)}
                    {zoom}
                    lit={tilesLit(item.key)}
                  />{/if}
              </div>
            </div>
          {/each}
        </div>
      {/if}
      {#if items.length >= 2 && !videos}
        <ViewerHud
          placement="hud"
          headerActive={headerZoom}
          shown={hovering}
          label={$t('compare.hud.zoomAria')}
          showMaxTitle={false}
          {zoom}
          {minZoom}
          {maxZoom}
          {actualPixelZoom}
          onZoomOut={() => setZoom(zoom / 1.25)}
          onZoomIn={() => setZoom(zoom * 1.25)}
          onFit={fitView}
          onActualSize={actualSize}
          {viewerBackground}
          {setViewerBackground}
        />
      {/if}
      <span class="visually-hidden" role="status">
        {holdingOriginal && canPeekAny ? $t('compare.peekingOriginalStatus') : ''}
      </span>
    </div>
    {#if videos}
      <div class="video-hud">
        <VideoTransport
          {playing}
          {currentTime}
          {duration}
          {playbackRate}
          toggle={togglePlayback}
          {seek}
          {nextRate}
          {step}
          {frames}
          {frame}
          {seekFrame}
        >
          {#if hasAudioTrack}
            <div
              class="transport-audio"
              role="radiogroup"
              aria-label={$t('modelLibrary.group.audio')}
            >
              <span aria-hidden="true">{$t('modelLibrary.group.audio')}</span>
              {#each boxes as item (item.key)}
                {@const slotIndex = items.indexOf(item)}
                <button
                  type="button"
                  role="radio"
                  aria-checked={audioKey === item.key}
                  class:active={audioKey === item.key}
                  aria-label={$t('compare.audio.slotAria', {
                    slot: fmtInt(slotIndex + 1),
                    label: item.label,
                  })}
                  title={$t('compare.audio.slotTitle', {
                    slot: fmtInt(slotIndex + 1),
                    label: item.label,
                  })}
                  on:click={() => chooseAudio(item.key)}
                >
                  {slotIndex + 1}
                </button>
              {/each}
              <button
                type="button"
                role="radio"
                aria-checked={!audioKey}
                class:active={!audioKey}
                aria-label={$t('compare.audio.none')}
                title={$t('compare.audio.none')}
                on:click={() => chooseAudio('off')}
              >
                {$t('common.off')}
              </button>
            </div>
          {/if}
        </VideoTransport>
        <ViewerHud
          placement="bar"
          label={$t('compare.hud.zoomAria')}
          showMaxTitle={false}
          {zoom}
          {minZoom}
          {maxZoom}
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
      {#if limited}<span class="compare-slots-note" role="status">
          {$t('compare.limitedNote', {
            duration:
              duration < 1
                ? $t('unfinished.frameCount', { count: frames, formatted: fmtInt(frames) })
                : formatMediaTime(duration),
          })}
        </span>{/if}
      {#if videoState.note}<span class="compare-slots-note">{videoState.note}</span>{/if}
    {/if}
  </div>
  {#if items.length >= 2}
    <div
      class="compare-details"
      class:folded={isDetailsFolded}
      aria-label={isDetailsFolded ? $t('compare.details.summaryAria') : undefined}
      style={isDetailsFolded
        ? undefined
        : `grid-template-columns: repeat(${boxes.length}, minmax(0, 1fr));`}
    >
      {#if isDetailsFolded}
        {#each boxes as item (item.key)}
          {@const slotIndex = items.indexOf(item)}
          {@const elapsed = slotElapsedTime(item)}
          <span class="details-folded-item">
            <b class="slot-number">{slotIndex + 1}</b>
            <strong>{item.label}</strong>{#if elapsed}<span>{' · '}{elapsed}</span>{/if}
          </span>
        {/each}
      {:else}
        {#each boxes as item, boxIndex (item.key)}
          {@const slotIndex = items.indexOf(item)}
          {@const facts = item.details ?? []}
          {@const mark = item.unfinished}
          {@const open = clipped[item.key] && [detailsHovered, detailsPinned].includes(item.key)}
          <!-- Hovering only opens what the More button opens too. -->
          <!-- svelte-ignore a11y_no_static_element_interactions -->
          <div
            class="details-column"
            class:end={boxIndex > 0 && boxIndex >= boxes.length / 2}
            use:clipWatch={{ key: item.key, facts, mark, label: item.label }}
            on:pointerenter={() => hoverDetails(item.key)}
            on:pointerleave={() => hoverDetails('')}
          >
            <div
              role="group"
              aria-label={$t('compare.details.slotAria', { slot: fmtInt(slotIndex + 1) })}
            >
              <div class="details-title">
                <b class="slot-number">{slotIndex + 1}</b>
                <strong data-clip>{item.label}</strong>
                {#if clipped[item.key]}<button
                    type="button"
                    class="link-button details-more"
                    aria-expanded={open}
                    aria-label={$t('compare.details.moreAria', { slot: fmtInt(slotIndex + 1) })}
                    on:focus={(event) => {
                      if (event.currentTarget.matches(':focus-visible')) detailsHovered = item.key;
                    }}
                    on:blur={() => {
                      detailsHovered = '';
                      detailsPinned = '';
                    }}
                    on:click={() => (detailsPinned = detailsPinned === item.key ? '' : item.key)}
                  >
                    {$t('compare.details.more')}
                  </button>{/if}
              </div>
              {#if mark}
                {#if mark.tiles && !videos}<button
                    type="button"
                    class="unfinished-mark"
                    data-clip
                    aria-pressed={tilesPinned === item.key}
                    aria-label={$t('viewer.unfinished.showTilesAria', { label: mark.label })}
                    title={$t('viewer.unfinished.showTilesTitle')}
                    on:pointerenter={() => {
                      // The tiles show on the canvas, where the list of details would open.
                      hoverDetails('');
                      tilesHovered = item.key;
                    }}
                    on:pointerleave={() => {
                      tilesHovered = '';
                      hoverDetails(item.key);
                    }}
                    on:focus={(event) => {
                      if (event.currentTarget.matches(':focus-visible')) tilesHovered = item.key;
                    }}
                    on:blur={() => (tilesHovered = '')}
                    on:click={() => (tilesPinned = tilesPinned === item.key ? '' : item.key)}
                  >
                    {mark.label}
                  </button>{:else}<span class="unfinished-mark" data-clip>{mark.label}</span>{/if}
              {/if}
              {#each detailLines(facts, mark ? 3 : 4) as line}<span class="details-line" data-clip>
                  {#each line as fact}<span>{fact}</span>{/each}
                </span>{/each}
            </div>
            {#if open}
              <div class="details-full">
                <strong>{item.label}</strong>
                {#if mark}<span>{mark.label}</span>{/if}
                {#each facts as fact}<span>{fact}</span>{/each}
              </div>
            {/if}
          </div>
        {/each}
      {/if}
    </div>
  {/if}
</section>

<style>
  .slot-state {
    position: absolute;
    z-index: 3;
    top: 50%;
    left: 10%;
    max-width: 38%;
    color: var(--text);
    background: var(--panel);
    padding: var(--space-4);
  }
  .right-state {
    left: auto;
    right: 10%;
  }
  .box-well .slot-state {
    left: 10%;
    max-width: 80%;
  }
  .compare-pane > div:nth-child(3) {
    position: relative;
    min-height: 0;
  }
  .compare-pane > .video-comparison {
    position: relative;
    inset: auto;
  }
  .compare-pane > div:nth-child(3):not(.video-comparison) > .compare-well {
    height: 100%;
  }
  .compare-pane {
    grid-template-rows: 52px auto minmax(0, 1fr) auto;
  }
  /* A title and at most four lines per slot, whatever the job recorded: a line that does
     not fit is cut, and the full list opens above the strip. */
  .compare-details {
    display: grid;
    min-height: 78px;
    border-top: 1px solid var(--hairline-faint);
    background: var(--header-bg);
    font-size: var(--text-sm);
    line-height: 1.3;
  }
  .compare-details.folded {
    display: flex;
    align-items: center;
    gap: var(--space-7);
    min-height: 22px;
    padding: var(--space-1) var(--space-6);
    overflow: hidden;
  }
  .details-folded-item {
    display: inline-flex;
    align-items: center;
    gap: var(--space-2);
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    color: var(--secondary);
  }
  .details-folded-item .slot-number {
    flex: none;
  }
  .details-folded-item strong {
    color: var(--text);
    font-weight: 500;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .compare-toggle {
    display: inline-flex;
    align-items: center;
    gap: var(--space-2);
    flex: none;
    min-height: var(--control-h-compact);
    padding: 0 var(--space-4);
    border: 1px solid var(--hairline);
    border-radius: var(--radius);
    background: var(--recess);
    color: var(--secondary);
    font-size: var(--text-sm);
    line-height: var(--leading-none);
    white-space: nowrap;
  }
  .compare-toggle:hover:not(:disabled) {
    background: var(--hover);
    color: var(--text);
  }
  .compare-toggle[aria-pressed='true'] {
    background: var(--raised);
    color: var(--text);
  }
  .compare-toggle-chevron {
    transition: transform var(--dur-1) var(--ease);
  }
  .compare-toggle-chevron.folded {
    transform: rotate(180deg);
  }
  @media (prefers-reduced-motion: reduce) {
    .compare-toggle-chevron {
      transition: none;
    }
  }
  .details-column {
    position: relative;
    min-width: 0;
    padding: var(--space-3) var(--space-6);
  }
  .details-column > [role='group'] {
    display: grid;
    grid-auto-rows: min-content;
    gap: var(--space-1);
    justify-items: start;
    min-width: 0;
  }
  .details-title {
    display: flex;
    align-items: center;
    gap: var(--space-3);
    width: 100%;
    min-width: 0;
  }
  .details-title strong,
  .details-line,
  .unfinished-mark {
    max-width: 100%;
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .details-title strong {
    flex: 0 1 auto;
  }
  .details-more {
    flex: none;
    margin-left: auto;
    color: var(--secondary);
    font-size: inherit;
  }
  .details-line {
    color: var(--secondary);
  }
  .details-line > span + span {
    margin-left: var(--space-5);
  }
  /* The same tag whether it is only a note (a video) or shows the finished tiles (a photo). */
  .unfinished-mark {
    padding: 0 5px;
    border: 1px solid var(--chip-border);
    border-radius: var(--radius);
    background: transparent;
    color: var(--text);
    font-size: inherit;
    line-height: inherit;
  }
  button.unfinished-mark {
    cursor: pointer;
  }
  button.unfinished-mark:hover,
  button.unfinished-mark[aria-pressed='true'] {
    border-color: var(--accent-line);
    background: var(--hover);
  }
  .details-full {
    position: absolute;
    z-index: 30;
    left: 8px;
    bottom: calc(100% + 4px);
    display: grid;
    gap: 3px;
    width: max-content;
    max-width: min(400px, calc(100vw - 48px));
    padding: var(--space-4) 10px;
    border: 1px solid var(--border);
    border-radius: var(--radius-surface);
    background: var(--raised);
    color: var(--text);
    font-size: calc(11.5px * var(--ui-scale));
    line-height: 1.45;
    overflow-wrap: anywhere;
    pointer-events: none;
  }
  .details-column.end .details-full {
    left: auto;
    right: 8px;
  }
  .details-full span {
    color: var(--secondary);
  }
  .compare-header span :global(.help-tip) {
    vertical-align: 0;
  }
  /* The help text is positioned inside this block, so it must not clip: only the
     file names truncate. */
  .compare-names {
    position: relative;
    flex: 1 1 auto;
    display: flex;
    align-items: center;
    min-width: 0;
    font-size: var(--text-md);
  }
  .compare-names .names {
    display: flex;
    gap: var(--space-2);
    min-width: 0;
    white-space: nowrap;
  }
  .compare-header :global(.help-tip) {
    flex: none;
  }
  .compare-header :global(.help-tip-text) {
    right: auto;
    width: min(300px, 60vw);
    white-space: normal;
  }
  .compare-tools {
    flex: none;
    display: flex;
    align-items: center;
    gap: var(--space-4);
    margin-left: auto;
  }
  .done {
    padding: var(--space-2) 10px;
    min-height: 0;
  }
  .compare-slots-bar {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: var(--space-3) var(--space-4);
    min-height: 36px;
    border-bottom: 1px solid var(--hairline-faint);
    background: var(--header-bg);
    font-size: var(--text-md);
  }
  .compare-slots {
    display: flex;
    flex: 1 1 auto;
    flex-wrap: wrap;
    align-items: center;
    gap: var(--space-3) var(--space-4);
    min-width: 0;
    padding: 5px var(--space-6);
  }
  .compare-slot-item {
    display: inline-flex;
    align-items: center;
    gap: var(--space-4);
    min-width: 0;
    max-width: 100%;
  }
  .compare-slots.two-up {
    position: relative;
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: 0;
    padding: 5px 0;
  }
  .compare-slots.two-up .compare-slot-item {
    justify-self: start;
    margin-left: var(--space-6);
    min-width: 0;
    max-width: calc(100% - 44px);
  }
  .compare-slots.two-up .compare-slot {
    min-width: 0;
    max-width: 100%;
  }
  /* The result's name gives way first; its scale and time stay whole and clear of the ×. */
  .compare-slots.two-up .slot-meta {
    flex: none;
  }
  .compare-slots.two-up .compare-swap {
    position: absolute;
    left: 50%;
    top: 50%;
    margin: -10px 0 0 -10px;
  }
  .compare-slot {
    display: inline-flex;
    align-items: center;
    gap: var(--space-3);
    max-width: 100%;
    padding: var(--space-1) var(--space-1) var(--space-1) 3px;
    border: 1px solid var(--border);
    border-radius: var(--radius);
    background: var(--recess);
  }
  .compare-slot.resting {
    color: var(--tertiary);
  }
  .compare-slot.resting b {
    background: var(--tertiary);
  }
  .slot-label {
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .slot-meta {
    display: inline-flex;
    min-width: 0;
    color: var(--secondary);
    font-size: var(--text-sm);
    white-space: nowrap;
  }
  .slot-remove {
    flex: none;
    width: 20px;
    height: 20px;
    padding: 0;
    border: 0;
    border-radius: var(--radius);
    background: transparent;
    color: var(--secondary);
    font-size: calc(14px * var(--ui-scale));
    line-height: 1;
  }
  .slot-remove:hover:not(:disabled) {
    background: var(--hover);
    color: var(--text);
  }
  .slot-remove:disabled {
    cursor: default;
    color: var(--tertiary);
  }
  .compare-slots-note {
    color: var(--tertiary);
    font-size: var(--text-sm);
  }
  /* Under the transport, in line with it. */
  .video-comparison > .compare-slots-note {
    padding: 0 var(--space-6) var(--space-3);
  }
  .compare-well .canvas-empty {
    max-width: 360px;
    text-align: center;
  }
  .boxes {
    position: absolute;
    inset: 0;
    display: grid;
    grid-auto-rows: minmax(0, 1fr);
    gap: var(--space-1);
    background: var(--border);
  }
  .box {
    position: relative;
    min-width: 0;
    min-height: 0;
    display: grid;
    grid-template-rows: 26px 1fr;
    background: var(--viewer-bg, var(--stage));
  }
  .box-bar {
    display: flex;
    align-items: center;
    gap: var(--space-4);
    min-width: 0;
    padding: 0 10px;
    background: var(--header-bg);
    font-size: var(--text-sm);
  }
  .box-bar strong {
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    font-weight: 500;
  }
  .box-bar span {
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    color: var(--secondary);
  }
  .box-well {
    position: relative;
    overflow: hidden;
    overflow: clip;
  }
  .box-well .image-stage {
    box-shadow: none;
  }
</style>
