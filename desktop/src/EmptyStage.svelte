<script lang="ts">
  import { onMount } from 'svelte';
  import EmptyState, { type EmptyStateAction } from './EmptyState.svelte';
  import { t } from './lib/i18n';
  import { themeColor } from './lib/themeColor';

  export let addFiles: () => void;
  export let addFolder: (() => void) | undefined = undefined;
  export let dropping = false;
  export let openWorkflows: () => void = () => {};
  export let openWhatsNew: (opener?: HTMLElement | null) => void = () => {};

  let wellEl: HTMLDivElement;
  let shot: HTMLSpanElement;
  let canvas: HTMLCanvasElement;
  let dividerLeft = 50;
  let bottomClearance = 0;
  let canvasPainted = false;

  // A small dusk landscape: sharp on the right of the divider, pixelated on the left.
  function paintScene(context: CanvasRenderingContext2D, width: number, height: number): void {
    const sky = context.createLinearGradient(0, 0, 0, height);
    sky.addColorStop(0, themeColor('--empty-sky-top'));
    sky.addColorStop(0.55, themeColor('--empty-sky-mid'));
    sky.addColorStop(1, themeColor('--empty-sky-bottom'));
    context.fillStyle = sky;
    context.fillRect(0, 0, width, height);
    context.fillStyle = themeColor('--empty-sun');
    context.beginPath();
    context.arc(width * 0.7, height * 0.46, height * 0.1, 0, Math.PI * 2);
    context.fill();
    const ridges: [string, number, number][] = [
      [themeColor('--empty-ridge-far'), 0.55, 0.18],
      [themeColor('--empty-ridge-mid'), 0.68, 0.14],
      [themeColor('--empty-ridge-near'), 0.82, 0.1],
    ];
    ridges.forEach(([color, base, amplitude], index) => {
      context.fillStyle = color;
      context.beginPath();
      context.moveTo(0, height);
      for (let x = 0; x <= width; x += width / 60) {
        const y =
          height * base -
          Math.sin((x / width) * (5 + index * 3) + index) * height * amplitude * 0.5 -
          Math.sin((x / width) * 17 + index * 2) * height * amplitude * 0.18;
        context.lineTo(x, y);
      }
      context.lineTo(width, height);
      context.fill();
    });
  }

  function paintCanvas(): void {
    if (canvasPainted || !canvas || !shot) return;
    const context = canvas.getContext('2d');
    // Headless test environments may provide a canvas without 2D drawing.
    if (!context || typeof context.createLinearGradient !== 'function') return;
    const scale = Math.min(2, window.devicePixelRatio || 1);
    const width = Math.round(shot.clientWidth * scale);
    const height = Math.round(shot.clientHeight * scale);
    if (width <= 0 || height <= 0) return;
    canvas.width = width;
    canvas.height = height;
    const sharp = document.createElement('canvas');
    sharp.width = width;
    sharp.height = height;
    const tiny = document.createElement('canvas');
    tiny.width = 26;
    tiny.height = 17;
    const sharpContext = sharp.getContext('2d');
    const tinyContext = tiny.getContext('2d');
    if (!sharpContext || !tinyContext) return;
    paintScene(sharpContext, width, height);
    paintScene(tinyContext, tiny.width, tiny.height);

    // The picture is still: the divider rests in the middle.
    const phase = 0.5;
    const x = width * phase;
    context.imageSmoothingEnabled = false;
    context.drawImage(tiny, 0, 0, width, height);
    context.save();
    context.beginPath();
    context.rect(x, 0, width - x, height);
    context.clip();
    context.drawImage(sharp, 0, 0);
    context.restore();
    dividerLeft = phase * 100;
    canvasPainted = true;
  }

  function measureWelcomeOverlap(): void {
    if (!wellEl) return;
    const notice = document.querySelector<HTMLElement>('.welcome-notice');
    if (!notice) {
      bottomClearance = 0;
      return;
    }
    const wellRect = wellEl.getBoundingClientRect();
    const noticeRect = notice.getBoundingClientRect();
    if (wellRect.height <= 0 || noticeRect.height <= 0) {
      bottomClearance = 0;
      return;
    }
    const horizontalOverlap = noticeRect.right > wellRect.left && noticeRect.left < wellRect.right;
    const overlap = Math.ceil(wellRect.bottom - noticeRect.top) + 12;
    bottomClearance =
      horizontalOverlap && overlap > 0
        ? Math.min(overlap, Math.max(0, Math.floor(wellRect.height - 72)))
        : 0;
  }

  onMount(() => {
    paintCanvas();
    measureWelcomeOverlap();

    let observedNotice: HTMLElement | null = null;
    const ro =
      typeof ResizeObserver !== 'undefined'
        ? new ResizeObserver(() => {
            measureWelcomeOverlap();
            paintCanvas();
          })
        : null;
    if (ro && wellEl) ro.observe(wellEl);

    const syncNoticeObserver = (): void => {
      const notice = document.querySelector<HTMLElement>('.welcome-notice');
      if (notice !== observedNotice) {
        if (ro && observedNotice) ro.unobserve(observedNotice);
        observedNotice = notice;
        if (ro && observedNotice) ro.observe(observedNotice);
      }
      measureWelcomeOverlap();
      paintCanvas();
    };
    syncNoticeObserver();

    const shell = wellEl?.closest('.app-shell');
    const mo =
      typeof MutationObserver !== 'undefined' && shell
        ? new MutationObserver(syncNoticeObserver)
        : null;
    mo?.observe(shell!, { childList: true });
    window.addEventListener('resize', measureWelcomeOverlap);

    return () => {
      ro?.disconnect();
      mo?.disconnect();
      window.removeEventListener('resize', measureWelcomeOverlap);
    };
  });

  $: actions = [
    { label: $t('shell.media.addFiles'), onClick: addFiles },
    ...(addFolder ? [{ label: $t('shell.media.addFolder'), onClick: addFolder }] : []),
  ] satisfies EmptyStateAction[];
</script>

<div class="empty-stage" class:dropping>
  <div class="well" bind:this={wellEl}>
    <svg class="edge" aria-hidden="true"><rect width="100%" height="100%" rx="4" /></svg>
    <div class="well-scroll" style={bottomClearance ? `bottom: ${bottomClearance}px` : undefined}>
      <EmptyState
        size="dropzone"
        title={dropping ? $t('viewer.empty.dropToAdd') : $t('viewer.empty.dropHere')}
        line={$t('viewer.empty.tagline')}
        {actions}
        quietAction={{ label: $t('viewer.empty.startFromWorkflow'), onClick: openWorkflows }}
        secondaryQuietAction={{
          label: $t('whatsNew.title'),
          onClick: (event) =>
            openWhatsNew(event?.currentTarget instanceof HTMLElement ? event.currentTarget : null),
        }}
      >
        {#snippet picture()}
          <span class="shot" bind:this={shot}>
            <canvas bind:this={canvas}></canvas>
            <span class="divider" style={`left: ${dividerLeft}%`}></span>
            <span class="chip before">{$t('modelExample.original')}</span>
            <span class="chip after">4×</span>
          </span>
        {/snippet}
      </EmptyState>
    </div>
  </div>
</div>

<style>
  .empty-stage {
    position: absolute;
    inset: 0;
    display: grid;
    place-items: center;
    overflow: hidden;
    text-align: center;
  }
  .well {
    position: absolute;
    inset: 22px;
    padding: 0;
    border: 0;
    border-radius: var(--radius-surface);
    background: transparent;
    color: inherit;
    font: inherit;
    text-align: center;
    overflow: hidden;
  }
  .well-scroll {
    position: absolute;
    inset: 0;
    display: grid;
    place-items: safe center;
    overflow-y: auto;
    overscroll-behavior: contain;
    container-type: size;
  }
  .edge {
    position: absolute;
    inset: 0.75px;
    width: calc(100% - 1.5px);
    height: calc(100% - 1.5px);
    overflow: visible;
    pointer-events: none;
  }
  .edge rect {
    fill: none;
    stroke: var(--dropzone-grid);
    stroke-width: 1.5;
    stroke-dasharray: 7 7;
  }
  .shot {
    display: block;
    position: relative;
    width: 144px;
    height: 96px;
    overflow: hidden;
    border-radius: var(--radius-surface);
    box-shadow: 0 0 0 1px var(--tint-subtle);
  }
  .shot canvas {
    position: absolute;
    inset: 0;
    width: 100%;
    height: 100%;
  }
  .divider {
    position: absolute;
    top: 0;
    bottom: 0;
    width: 2px;
    margin-left: -1px;
    background: var(--dropzone-badge);
  }
  .divider::after {
    content: '';
    position: absolute;
    top: 50%;
    left: 50%;
    width: 16px;
    height: 16px;
    margin: -8px 0 0 -8px;
    border: 1.5px solid var(--dropzone-ring);
    border-radius: 50%;
    background: var(--dropzone-pill-bg);
  }
  .chip {
    position: absolute;
    top: 6px;
    padding: var(--space-1) var(--space-2);
    border-radius: var(--radius);
    background: var(--badge-backdrop);
    color: var(--badge-text);
    font-size: var(--text-xs);
    font-weight: 600;
    line-height: 1;
  }
  .chip.before {
    left: 6px;
  }
  .chip.after {
    right: 6px;
  }
  .dropping .well {
    background: var(--sample-hover);
  }
  .dropping .edge rect {
    stroke: var(--accent);
    stroke-dasharray: none;
  }
  .dropping .shot {
    box-shadow: 0 0 0 2px var(--accent);
  }
  @container (max-height: 390px) {
    .well-scroll :global(.empty-state-picture) {
      display: none;
    }
  }
  @media (max-height: 520px) {
    .shot {
      display: none;
    }
  }
</style>
