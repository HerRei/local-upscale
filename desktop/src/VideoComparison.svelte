<script lang="ts">
  import { createEventDispatcher, onDestroy, onMount } from 'svelte';
  const dispatch = createEventDispatcher<{ compatibilityneeded: void }>();
  import { comparisonFromKey, comparisonFromPointer } from './lib/comparison';
  import CropGuide from './CropGuide.svelte';
  import BackgroundSwitch from './BackgroundSwitch.svelte';
  import type { ViewerBackground } from './lib/viewerBackground';
  import VideoTransport from './VideoTransport.svelte';
  import { commonDuration, synchronizationDecision } from './lib/video-sync';
  import { moveHandle, setIn, setOut, type SectionRange } from './lib/videoSection';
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
  /** What a stopped job kept, as the host measured it in the file: frames and seconds. */
  export let keptFrames = 0;
  export let keptSeconds = 0;
  export let viewerBackground: ViewerBackground = 'checker';
  export let setViewerBackground: (value: ViewerBackground) => void = () => {};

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

  const RATES = [0.5, 1, 1.5, 2];

  let viewport: HTMLDivElement;
  // Without a result, the source plays in the audible `enhanced` element,
  // which drives time and playback in both modes; `original` stays unset.
  let original: HTMLVideoElement | undefined;
  let enhanced: HTMLVideoElement;
  let playing = false;
  let currentTime = 0;
  let duration = 0;
  let playbackRate = 1;
  let playbackError = '';
  let originalLoaded = false;
  let enhancedLoaded = false;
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
  let comparing = false;
  let panStart = { x: 0, y: 0, panX: 0, panY: 0 };

  $: frame = {
    width: frameWidth || sourceWidth || 16,
    height: frameHeight || sourceHeight || 9,
  };
  $: fitted = fitSize({ width: canvasWidth, height: canvasHeight }, frame);
  $: limits = zoomLimits(frame, fitted);
  $: actualPixelZoom = Math.max(limits.min, Math.min(limits.max, limits.actual));
  $: comparison = comparisonGeometry(
    { width: canvasWidth, height: canvasHeight },
    fitted,
    zoom,
    { x: panX, y: panY },
    compare,
  );
  $: single = !enhancedSrc;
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
      : frameRate > 0 && duration > 0
        ? Math.max(1, Math.ceil(duration * frameRate - 1e-6))
        : 0;
  // At the very end the last frame shows: the index stays on it.
  $: frameIndex = Math.max(0, Math.min(frameCount - 1, Math.floor(currentTime * frameRate + 1e-6)));
  $: clip = single
    ? 0
    : view === 'original'
      ? 100
      : view === 'enhanced'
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
    const bounded = Math.max(limits.min, Math.min(limits.max, next));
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
    event.preventDefault();
    setZoom(zoom * (event.deltaY < 0 ? 1.12 : 1 / 1.12), event.clientX, event.clientY);
  }

  function nearComparison(event: PointerEvent): boolean {
    if (single || view !== 'split') return false;
    const bounds = viewport.getBoundingClientRect();
    const y = event.clientY - bounds.top;
    return (
      y >= comparison.top &&
      y <= comparison.bottom &&
      Math.abs(event.clientX - bounds.left - comparison.x) <= 32
    );
  }

  /** A new divider position, held on the visible part of the frame. */
  function updateComparison(clientX: number): void {
    const bounds = viewport.getBoundingClientRect();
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
    if (target?.closest('.compare-line') || nearComparison(event)) {
      comparing = true;
      updateComparison(event.clientX);
    } else {
      const bounds = currentPanBounds();
      if (bounds.x <= 0 && bounds.y <= 0) return;
      panning = true;
      panStart = { x: event.clientX, y: event.clientY, panX, panY };
    }
    viewport.setPointerCapture?.(event.pointerId);
    event.preventDefault();
  }

  function pointerMove(event: PointerEvent): void {
    if (comparing) {
      updateComparison(event.clientX);
      event.preventDefault();
      return;
    }
    if (!panning) return;
    const pan = clampPan(
      {
        x: panStart.panX + (event.clientX - panStart.x),
        y: panStart.panY + (event.clientY - panStart.y),
      },
      currentPanBounds(),
    );
    panX = pan.x;
    panY = pan.y;
  }

  function pointerUp(event: PointerEvent): void {
    panning = false;
    comparing = false;
    if (viewport.hasPointerCapture?.(event.pointerId))
      viewport.releasePointerCapture?.(event.pointerId);
  }

  function compareKeyDown(event: KeyboardEvent): void {
    // Keys step through the visible frame, the range the slider reports.
    const next = comparisonFromKey(100 - comparison.enhancedPercent, event.key);
    if (next === null) return;
    const x = comparison.left + ((comparison.right - comparison.left) * next) / 100;
    compare = (x / canvasWidth) * 100;
    event.preventDefault();
  }

  function retryPlayback(): void {
    playbackError = '';
    playing = false;
    wantedPlay = false;
    currentTime = 0;
    duration = 0;
    originalLoaded = false;
    enhancedLoaded = false;
    originalMeta = false;
    enhancedMeta = false;
    started = false;
    clearPendingSeeks();
    for (const video of [original, enhanced]) {
      video?.pause();
      video?.load();
    }
  }

  let originalMeta = false;
  let enhancedMeta = false;
  function originalMetadata(): void {
    const source = original ?? enhanced;
    frameWidth = source.videoWidth || 0;
    frameHeight = source.videoHeight || 0;
    if (single) enhancedMeta = true;
    else originalMeta = true;
    // The original starts where the clip's part of it does.
    if (original && originalOffset > 0) {
      original.currentTime = Math.min(currentTime + originalOffset, finiteDuration(original));
    }
    updateDuration();
  }

  function enhancedMetadata(): void {
    enhancedMeta = true;
    updateDuration();
  }

  let started = false;
  function updateDuration(): void {
    const common = commonDuration(
      original ? Math.max(0, (original.duration || 0) - originalOffset) : 0,
      enhanced?.duration ?? 0,
    );
    duration =
      keptDuration > 0 && common > 0 ? Math.min(common, keptDuration) : common || keptDuration;
    const bothMeta = single ? enhancedMeta : originalMeta && enhancedMeta;
    if (!started && bothMeta && duration > 0 && (startTime > 0 || startRate !== 1)) {
      started = true;
      setRate(startRate);
      if (startTime > 0) seek(startTime);
    }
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
      if (original) original.playbackRate = playbackRate;
      enhanced.playbackRate = playbackRate;
      await Promise.all([original?.play(), enhanced.play()]);
      playing = true;
    } catch (error) {
      original?.pause();
      enhanced.pause();
      playing = false;
      if (!silent) {
        playbackError = `Playback could not start. Retry the comparison or open the saved file: ${String(error)}`;
      }
    }
  }

  async function togglePlayback(): Promise<void> {
    playbackError = '';
    if (!enhanced.paused || wantedPlay) {
      wantedPlay = false;
      wantedPlaySilent = false;
      enhanced.pause();
      original?.pause();
      playing = false;
      return;
    }
    clearPendingSeeks();
    // Playing from outside the section, or from its end, starts at its start.
    if (section) {
      if (currentTime < section.start || currentTime >= section.end - 0.02) {
        seek(section.start);
      }
    } else if (duration > 0 && currentTime >= duration - 0.02) {
      seek(0);
    }
    wantedPlay = true;
    wantedPlaySilent = false;
    if (enhanced.seeking || original?.seeking) return;
    await commitPlay();
  }

  type PendingSeek = { target: number; retried: boolean } | null;
  let pendingSeek: Record<'original' | 'enhanced', PendingSeek> = {
    original: null,
    enhanced: null,
  };

  function clearPendingSeeks(): void {
    pendingSeek = { original: null, enhanced: null };
  }

  function applyVideoSeek(
    which: 'original' | 'enhanced',
    video: HTMLVideoElement | undefined,
    seconds: number,
  ): void {
    if (!video) {
      pendingSeek[which] = null;
      return;
    }
    const target = Math.min(seconds, finiteDuration(video));
    if (video.seeking || Math.abs(video.currentTime - target) > 0.005) {
      pendingSeek[which] = { target, retried: false };
      video.currentTime = target;
    } else {
      pendingSeek[which] = null;
    }
  }

  function seek(seconds: number): void {
    const target = Math.max(0, Math.min(duration || 0, seconds));
    currentTime = target;
    applyVideoSeek('original', original, target + originalOffset);
    applyVideoSeek('enhanced', enhanced, target);
  }

  function ensureSeekLanded(which: 'original' | 'enhanced'): void {
    if (playing) {
      pendingSeek[which] = null;
      return;
    }
    const video = which === 'original' ? original : enhanced;
    const pending = pendingSeek[which];
    if (!video || video.seeking) return;
    if (pending && duration > 0) {
      if (Math.abs(video.currentTime - pending.target) > 0.02 && !pending.retried) {
        pending.retried = true;
        video.currentTime = pending.target;
        return;
      }
      pendingSeek[which] = null;
    }
    if (wantedPlay && !enhanced.seeking && !original?.seeking) {
      void commitPlay();
    }
  }

  /** The middle of a frame, so both sides show the frame that holds this time. */
  function seekFrame(index: number): void {
    if (!frameCount) return;
    seek((Math.max(0, Math.min(frameCount - 1, Math.round(index))) + 0.5) / frameRate);
  }

  function step(direction: -1 | 1): void {
    wantedPlay = false;
    enhanced.pause();
    original?.pause();
    playing = false;
    seekFrame(frameIndex + direction);
  }

  function finiteDuration(video: HTMLVideoElement): number {
    return Number.isFinite(video.duration) && video.duration > 0 ? video.duration : 0;
  }

  function updateTime(): void {
    if (enhanced.seeking) return;
    currentTime = Math.min(enhanced.currentTime || 0, duration || Number.POSITIVE_INFINITY);
    if (
      !enhanced.paused &&
      !(enhanced.ended && (Boolean(section) || loops)) &&
      duration > 0 &&
      (enhanced.currentTime || 0) >= duration
    ) {
      if (section) {
        if (!enhanced.seeking) seek(section.start);
        return;
      }
      if (loops) {
        if (!enhanced.seeking) seek(0);
        return;
      }
      enhanced.pause();
      original?.pause();
      playing = false;
      if (keptDuration > 0 && frameCount > 0) seekFrame(frameCount - 1);
      else seek(duration);
      return;
    }
    if (!original || original.seeking) return;
    const decision = synchronizationDecision(
      enhanced.currentTime,
      original.currentTime - originalOffset,
      enhanced.paused,
      playbackRate,
    );
    if (decision.seekTo !== null)
      original.currentTime = Math.min(decision.seekTo + originalOffset, finiteDuration(original));
    original.playbackRate = decision.playbackRate;
  }

  /** What the pane remembers when it opens the section: where the player is and how fast. */
  export function playerState(): { time: number; rate: number; duration: number } {
    return { time: liveTime(), rate: playbackRate, duration };
  }

  /** The time the video element has now; `currentTime` follows it a few times a second. */
  function liveTime(): number {
    const now = enhanced?.currentTime;
    return typeof now === 'number' && Number.isFinite(now) ? now : currentTime;
  }

  /** The time of the frame the player shows, on the source's frame grid. */
  export function frameTime(): number {
    const time = liveTime();
    return sectionFps > 0
      ? Math.floor(time * sectionFps + 1e-6) / sectionFps
      : Math.round(time * 100) / 100;
  }

  export function pausePlayer(): void {
    wantedPlay = false;
    enhanced?.pause();
    original?.pause();
    playing = false;
  }

  export function goTo(seconds: number): void {
    seek(seconds);
  }

  export function setRate(rate: number): void {
    playbackRate = rate;
    if (original) original.playbackRate = rate;
    if (enhanced) enhanced.playbackRate = rate;
  }

  function sectionHandle(handle: 'start' | 'end', range: SectionRange): void {
    onSectionChange(range);
    // The middle of the frame that starts (or follows) the end, so the picture is that frame.
    seek(range[handle] + (sectionFps > 0 ? 0.5 / sectionFps : 0));
  }

  /** I and O: the end at the frame the player shows. */
  export function markSection(handle: 'start' | 'end'): void {
    if (!section || !(duration > 0)) return;
    const time = frameTime();
    onSectionChange(
      handle === 'start'
        ? setIn(section, time, duration, sectionFps)
        : setOut(section, time, duration, sectionFps),
    );
  }

  /** Shift+I and Shift+O: the player goes to an end. */
  export function jumpToSection(handle: 'start' | 'end'): void {
    if (section) seek(section[handle]);
  }

  /** A handle dragged: the range follows and the picture shows that frame. */
  function dragSection(handle: 'start' | 'end', time: number): void {
    if (!section || !(duration > 0)) return;
    sectionHandle(
      handle,
      handle === 'start'
        ? setIn(section, time, duration, sectionFps)
        : setOut(section, time, duration, sectionFps),
    );
  }

  function stepSection(handle: 'start' | 'end', direction: -1 | 1, by: 'frame' | 'second'): void {
    if (!section || !(duration > 0)) return;
    sectionHandle(handle, moveHandle(section, handle, direction, by, duration, sectionFps));
  }

  // Playback stays inside the section: at its end it goes back to its start and plays on.
  let watching = 0;
  $: if (section && playing && !watching) watching = requestAnimationFrame(watchSection);
  function watchSection(): void {
    watching = 0;
    if (!section || !playing || !enhanced) return;
    // Leave natural media-end (`ended` / `paused`) to `on:ended`, or seeking would clear `ended`.
    if (
      !enhanced.seeking &&
      !enhanced.ended &&
      !enhanced.paused &&
      (enhanced.currentTime >= section.end - 0.001 || enhanced.currentTime < section.start - 0.5)
    ) {
      seek(section.start);
    }
    watching = requestAnimationFrame(watchSection);
  }

  /** A clip starts by itself; a browser that refuses leaves it paused, without an error. */
  async function startLoop(): Promise<void> {
    try {
      clearPendingSeeks();
      if (original) original.playbackRate = playbackRate;
      if (enhanced) enhanced.playbackRate = playbackRate;
      await Promise.all([original?.play(), enhanced.play()]);
      playing = true;
    } catch {
      original?.pause();
      enhanced.pause();
      playing = false;
    }
  }

  function nextRate(): void {
    playbackRate = RATES[(RATES.indexOf(playbackRate) + 1) % RATES.length];
    if (original) original.playbackRate = playbackRate;
    enhanced.playbackRate = playbackRate;
  }

  // Space plays and pauses while the comparison (or nothing in particular) has focus.
  function windowKeyDown(event: KeyboardEvent): void {
    if (event.key !== ' ' || event.metaKey || event.ctrlKey || event.altKey) return;
    const pane = viewport?.closest('.preview-pane');
    if (viewport?.closest('.compact-hidden') || (pane && getComputedStyle(pane).display === 'none'))
      return;
    const target = event.target instanceof Element ? event.target : null;
    if (target && target !== document.body && !viewport?.parentElement?.contains(target)) return;
    if (target?.closest('button, input, textarea, select, [contenteditable]')) return;
    event.preventDefault();
    void togglePlayback();
  }

  function mediaError(which: string, event: Event): void {
    const video = event.currentTarget as HTMLVideoElement;
    const code = video.error?.code ?? 0;
    playing = false;
    original?.pause();
    enhanced.pause();
    if (code === 3 || code === 4) dispatch('compatibilityneeded');
    playbackError = `${single ? 'The' : which} video could not be loaded in this player (media error ${code}). Retry the comparison or open the saved file.`;
  }

  onMount(() => {
    updateViewport();
    const observer =
      typeof ResizeObserver === 'undefined' ? undefined : new ResizeObserver(updateViewport);
    observer?.observe(viewport);
    return () => observer?.disconnect();
  });

  onDestroy(() => {
    if (watching) cancelAnimationFrame(watching);
    for (const video of [original, enhanced]) {
      if (!video) continue;
      video.pause();
      video.removeAttribute('src');
      video.load();
    }
  });
</script>

<svelte:window on:keydown={windowKeyDown} />

<div
  class="video-comparison"
  role="region"
  aria-label={single ? 'Video playback' : 'Video before and after comparison'}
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
    class:pannable={zoom > 1}
    class:panning
    class:comparing
    role="application"
    aria-label="Video comparison viewport · scroll to zoom, drag to pan"
    on:wheel={wheel}
    on:pointerdown={pointerDown}
    on:pointermove={pointerMove}
    on:pointerup={pointerUp}
    on:pointercancel={pointerUp}
  >
    <div
      class="image-stage video-stage"
      style={`width:${fitted.width}px;height:${fitted.height}px;left:50%;top:50%;transform:translate(calc(-50% + ${panX}px), calc(-50% + ${panY}px)) scale(${zoom})`}
    >
      {#if !single}
        <video
          bind:this={original}
          src={originalSrc}
          muted
          playsinline
          preload="auto"
          on:loadedmetadata={originalMetadata}
          on:loadeddata={() => (originalLoaded = true)}
          on:seeked={() => ensureSeekLanded('original')}
          on:error={(event) => mediaError('Original', event)}
        ></video>
      {/if}
      <div class="enhanced-clip" style={`clip-path: inset(0 0 0 ${clip}%)`}>
        <!-- Captions remain embedded in user media; LocalSR does not invent an external track URL. -->
        <!-- svelte-ignore a11y_media_has_caption -->
        <video
          bind:this={enhanced}
          src={single ? originalSrc : enhancedSrc}
          playsinline
          preload="auto"
          on:loadedmetadata={single ? originalMetadata : enhancedMetadata}
          on:loadeddata={() => {
            enhancedLoaded = true;
            if (loops) void startLoop();
          }}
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
              seek(section?.start ?? 0);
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
          }}
          on:playing={() => {
            if (original?.paused) void original.play().catch(() => undefined);
          }}
          on:play={() => (playing = true)}
          on:error={(event) => mediaError('Enhanced', event)}
        ></video>
      </div>
      {#if single && cropGuide !== null}<CropGuide fraction={cropGuide} />{/if}
    </div>
    {#if !single}<div
        class="compare-line"
        class:held={view !== 'split'}
        role="slider"
        tabindex={view === 'split' ? 0 : -1}
        aria-hidden={view !== 'split'}
        aria-label="Video before and after comparison"
        aria-valuemin="0"
        aria-valuemax="100"
        aria-valuenow={Math.round(100 - comparison.enhancedPercent)}
        aria-valuetext={`${Math.round(100 - comparison.enhancedPercent)}% original, ${Math.round(comparison.enhancedPercent)}% enhanced`}
        style={`left:${comparison.x}px;top:${comparison.top}px;height:${comparison.bottom - comparison.top}px;--handle-top:${comparison.handleY - comparison.top}px`}
        on:keydown={compareKeyDown}
      >
        <span aria-hidden="true">↔</span>
      </div>{/if}
    {#if view === 'original' && !single}<span class="original-chip" role="status">Original</span
      >{/if}
  </div>
  <div class="video-hud">
    <VideoTransport
      playing={playing || wantedPlay}
      {currentTime}
      {duration}
      {playbackRate}
      label={single ? 'video' : 'comparison'}
      toggle={togglePlayback}
      {seek}
      {nextRate}
      step={frameCount ? step : undefined}
      frames={frameCount}
      frame={frameIndex}
      {seekFrame}
      {section}
      onSectionDrag={dragSection}
      onSectionStep={stepSection}
      onSectionSet={markSection}
    />
    <div class="zoom-hud" class:shown={pointerOver} role="group" aria-label="Video zoom">
      <button
        type="button"
        aria-label="Zoom out"
        disabled={zoom <= limits.min}
        on:click={() => setZoom(zoom / 1.25)}>−</button
      >
      <span title={`Dynamic maximum ${Math.round(limits.max * 100)}%`}
        >{Math.round(zoom * 100)}%</span
      >
      <button
        type="button"
        aria-label="Zoom in"
        disabled={zoom >= limits.max}
        on:click={() => setZoom(zoom * 1.25)}>+</button
      >
      <button type="button" class:active={Math.abs(zoom - 1) < 0.001} on:click={fitView}>Fit</button
      >
      <button
        type="button"
        class:active={Math.abs(zoom - actualPixelZoom) < 0.001}
        title="One source pixel per screen pixel"
        on:click={actualSize}>1:1</button
      >
      <BackgroundSwitch value={viewerBackground} set={setViewerBackground} />
    </div>
  </div>
  {#if playbackError}
    <div class="video-error" role="alert">
      <p>{playbackError}</p>
      <button class="button" type="button" on:click={retryPlayback}
        >{single ? 'Retry' : 'Retry comparison'}</button
      >
    </div>
  {:else if (!single && !originalLoaded) || !enhancedLoaded}
    <div class="video-loading" role="status">
      <i aria-hidden="true"></i>{single ? 'Loading video…' : 'Loading video comparison…'}
    </div>
  {/if}
</div>

<style>
  .video-error p {
    margin: 0 0 8px;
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
    padding: 12px 16px;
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
