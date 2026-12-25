<script lang="ts">
  import { formatTimelineEnd } from './lib/format';
  import { formatNumber, t } from './lib/i18n';
  import { formatMediaTime } from './lib/video-sync';
  import { sectionTime, type SectionRange } from './lib/videoSection';
  export let playing = false;
  export let currentTime = 0;
  export let duration = 0;
  export let playbackRate = 1;
  export let label = '';
  export let toggle: () => void;
  export let seek: (seconds: number) => void;
  export let nextRate: () => void;
  /** One frame back or on; without it the transport has no step buttons. */
  export let step: ((direction: -1 | 1) => void) | undefined = undefined;
  /**
   * The length in frames and the frame shown (from 0), where a frame rate is known; 0
   * frames where it is not. A clip of under a second is then counted in frames, with a
   * seek by frame, instead of read as a clock.
   */
  export let frames = 0;
  export let frame = 0;
  export let seekFrame: ((index: number) => void) | undefined = undefined;
  /** Image sequences show `frame i of n` to the right of the end time (W-20). */
  export let sequence = false;
  /**
   * The section the preview runs, drawn on the timeline with a handle at each end, and the two
   * buttons that set its ends at the playhead. Without it the transport is as it was.
   */
  export let section: SectionRange | null = null;
  export let onSectionDrag: ((handle: 'start' | 'end', time: number) => void) | undefined =
    undefined;
  export let onSectionStep:
    ((handle: 'start' | 'end', direction: -1 | 1, by: 'frame' | 'second') => void) | undefined =
    undefined;
  export let onSectionSet: ((handle: 'start' | 'end') => void) | undefined = undefined;
  $: counted = !sequence && frames > 0 && duration > 0 && duration < 1 && Boolean(seekFrame);

  /**
   * The arrow keys on the timeline go one frame, like the step buttons. Its own step of a
   * hundredth of a second is less than a frame, and a seek that settles on a frame would
   * put the thumb back where it was.
   */
  function scrubberKey(event: KeyboardEvent): void {
    if (!step) return;
    const direction =
      event.key === 'ArrowRight' || event.key === 'ArrowUp'
        ? 1
        : event.key === 'ArrowLeft' || event.key === 'ArrowDown'
          ? -1
          : 0;
    if (!direction) return;
    event.preventDefault();
    step(direction);
  }
  $: fractional = duration > 0 && duration < 1;
  $: marked = section !== null && duration > 0 && !counted;

  let track: HTMLDivElement | undefined;
  // The thumb of the scrubber is 10 px wide: its centre runs from 5 px to 5 px short of the end.
  const THUMB = 10;
  const place = (time: number): string =>
    `calc(${THUMB / 2}px + (100% - ${THUMB}px) * ${Math.min(1, Math.max(0, time / (duration || 1)))})`;

  function timeAt(clientX: number): number {
    const box = track?.getBoundingClientRect();
    if (!box || box.width <= THUMB) return 0;
    const fraction = (clientX - box.left - THUMB / 2) / (box.width - THUMB);
    return Math.min(duration, Math.max(0, fraction * duration));
  }

  let dragging: 'start' | 'end' | null = null;
  let scrubbing = false;
  let scrubTime = 0;
  let scrubFrame = 0;

  function beginScrubTime(event: PointerEvent): void {
    if (event.button !== 0) return;
    scrubbing = true;
    scrubTime = Number((event.currentTarget as HTMLInputElement).value);
  }

  function beginScrubFrame(event: PointerEvent): void {
    if (event.button !== 0) return;
    scrubbing = true;
    scrubFrame = Math.max(0, Number((event.currentTarget as HTMLInputElement).value) - 1);
  }

  function endScrub(): void {
    scrubbing = false;
  }

  function handleDown(event: PointerEvent, handle: 'start' | 'end'): void {
    if (event.button !== 0) return;
    dragging = handle;
    (event.currentTarget as HTMLElement).setPointerCapture?.(event.pointerId);
    event.preventDefault();
    event.stopPropagation();
  }

  function handleMove(event: PointerEvent): void {
    if (dragging) onSectionDrag?.(dragging, timeAt(event.clientX));
  }

  function handleUp(event: PointerEvent): void {
    dragging = null;
    const target = event.currentTarget as HTMLElement;
    if (target.hasPointerCapture?.(event.pointerId))
      target.releasePointerCapture?.(event.pointerId);
  }

  /** Arrow keys on a handle: one frame, with Shift one second. */
  function handleKey(event: KeyboardEvent, handle: 'start' | 'end'): void {
    const direction =
      event.key === 'ArrowRight' || event.key === 'ArrowUp'
        ? 1
        : event.key === 'ArrowLeft' || event.key === 'ArrowDown'
          ? -1
          : 0;
    if (!direction) return;
    event.preventDefault();
    event.stopPropagation();
    onSectionStep?.(handle, direction, event.shiftKey ? 'second' : 'frame');
  }
  $: shownTime = scrubbing ? scrubTime : currentTime;
  // The last frame reads as the end time, not one second short of it (GUI test R2 B2-20).
  $: shownClock =
    duration > 0 && shownTime >= duration - Math.min(0.05, duration / 2)
      ? formatTimelineEnd(duration, fractional)
      : formatMediaTime(shownTime, fractional);
  $: shownFrame = scrubbing ? scrubFrame : frame;
  $: played = counted
    ? frames > 1
      ? (shownFrame / (frames - 1)) * 100
      : 100
    : duration > 0
      ? Math.min(100, (shownTime / duration) * 100)
      : 0;
  $: targetLabel = label || $t('viewer.video.defaultTargetComparison');
  $: fmtInt = (n: number) => formatNumber(n, { useGrouping: false });
</script>

<svelte:window on:pointerup={endScrub} on:pointercancel={endScrub} />

<div class="video-transport" role="group" aria-label={$t('viewer.video.controlsAria')}>
  <button
    type="button"
    class="transport-play"
    title={$t('viewer.video.playPauseTitle')}
    aria-label={playing
      ? $t('viewer.video.pauseLabel', { label: targetLabel })
      : $t('viewer.video.playLabel', { label: targetLabel })}
    on:click={toggle}
  >
    {#if playing}
      <svg viewBox="0 0 16 16" aria-hidden="true">
        <rect x="4" y="3" width="3" height="10" /><rect x="9" y="3" width="3" height="10" />
      </svg>
    {:else}
      <svg viewBox="0 0 16 16" aria-hidden="true"><path d="M5 3l8 5-8 5z" /></svg>
    {/if}
  </button>
  {#if step}
    <!-- At an end a step button stays focusable: a disabled one would swallow the next key. -->
    <button
      type="button"
      class="transport-step"
      title={$t('viewer.video.previousFrame')}
      aria-label={$t('viewer.video.previousFrame')}
      aria-disabled={frames > 0 && frame <= 0}
      on:click={() => step?.(-1)}
    >
      <svg viewBox="0 0 16 16" aria-hidden="true">
        <rect x="3" y="4" width="2" height="8" /><path d="M13 4l-6 4 6 4z" />
      </svg>
    </button>
    <button
      type="button"
      class="transport-step"
      title={$t('viewer.video.nextFrame')}
      aria-label={$t('viewer.video.nextFrame')}
      aria-disabled={frames > 0 && frame >= frames - 1}
      on:click={() => step?.(1)}
    >
      <svg viewBox="0 0 16 16" aria-hidden="true">
        <path d="M3 4l6 4-6 4z" /><rect x="11" y="4" width="2" height="8" />
      </svg>
    </button>
  {/if}
  {#if counted}
    <span class="transport-time">
      {$t('viewer.video.frameLabel', { frame: fmtInt(shownFrame + 1) })}
    </span>
    <input
      class="transport-scrubber"
      aria-label={$t('viewer.video.frameScrubberAria')}
      aria-valuetext={$t('viewer.video.frameOf', {
        frame: fmtInt(shownFrame + 1),
        total: fmtInt(frames),
      })}
      type="range"
      min="1"
      max={frames}
      step="1"
      value={shownFrame + 1}
      disabled={frames < 2}
      style={`--played:${played}%`}
      on:pointerdown={beginScrubFrame}
      on:change={endScrub}
      on:blur={endScrub}
      on:keydown={scrubberKey}
      on:input={(event) => {
        const index = Number(event.currentTarget.value) - 1;
        if (scrubbing) scrubFrame = index;
        seekFrame?.(index);
      }}
    />
    <span class="transport-time">
      {$t('unfinished.frameCount', { count: frames, formatted: fmtInt(frames) })}
    </span>
  {:else}
    <span class="transport-time">{shownClock}</span>
    <div class="transport-track" bind:this={track}>
      <input
        class="transport-scrubber"
        aria-label={$t('viewer.video.positionScrubberAria')}
        aria-valuetext={$t('viewer.video.positionOf', {
          time: shownClock,
          total: formatTimelineEnd(duration, fractional),
        })}
        type="range"
        min="0"
        max={duration || 0}
        step="0.001"
        value={shownTime}
        style={`--played:${played}%`}
        on:pointerdown={beginScrubTime}
        on:change={endScrub}
        on:blur={endScrub}
        on:keydown={scrubberKey}
        on:input={(event) => {
          const next = Number(event.currentTarget.value);
          if (scrubbing) scrubTime = next;
          seek(next);
        }}
      />
      {#if marked && section}
        <span
          class="section-band"
          aria-hidden="true"
          style={`left:${place(section.start)};right:calc(100% - ${place(section.end)})`}
        ></span>
        {#each ['start', 'end'] as const as handle (handle)}
          {@const time = section[handle]}
          <span
            class="section-handle"
            class:end={handle === 'end'}
            class:dragging={dragging === handle}
            role="slider"
            tabindex="0"
            aria-label={handle === 'start'
              ? $t('viewer.video.sectionStart')
              : $t('viewer.video.sectionEnd')}
            aria-orientation="horizontal"
            aria-valuemin={0}
            aria-valuemax={duration}
            aria-valuenow={time}
            aria-valuetext={sectionTime(time)}
            title={handle === 'start'
              ? $t('viewer.video.sectionStartTitle')
              : $t('viewer.video.sectionEndTitle')}
            style={`left:${place(time)}`}
            on:pointerdown={(event) => handleDown(event, handle)}
            on:pointermove={handleMove}
            on:pointerup={handleUp}
            on:pointercancel={handleUp}
            on:keydown={(event) => handleKey(event, handle)}
          ></span>
        {/each}
      {/if}
    </div>
    <span class="transport-time">{formatTimelineEnd(duration, fractional)}</span>
    {#if sequence && frames > 0}
      <span class="transport-frame">
        {$t('viewer.video.frameOfLower', {
          frame: fmtInt(shownFrame + 1),
          total: fmtInt(frames),
        })}
      </span>
    {/if}
  {/if}
  <button
    type="button"
    class="transport-rate"
    title={$t('viewer.video.playbackSpeed')}
    aria-label={$t('viewer.video.playbackSpeed')}
    on:click={nextRate}
  >
    {playbackRate}×
  </button>
  {#if section && onSectionSet}
    <button
      type="button"
      class="transport-mark"
      title={$t('viewer.video.setSectionStartTitle')}
      aria-label={$t('viewer.video.setSectionStartAria')}
      on:click={() => onSectionSet?.('start')}
    >
      [
    </button>
    <button
      type="button"
      class="transport-mark"
      title={$t('viewer.video.setSectionEndTitle')}
      aria-label={$t('viewer.video.setSectionEndAria')}
      on:click={() => onSectionSet?.('end')}
    >
      ]
    </button>
  {/if}
  <slot />
</div>
