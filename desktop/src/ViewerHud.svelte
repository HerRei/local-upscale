<script context="module" lang="ts">
  /** Viewer container width (px) at and above which readout, Fit and 1:1 sit in the header. */
  export const VIEWER_HEADER_ZOOM_MIN_WIDTH = 560;
</script>

<script lang="ts">
  import BackgroundSwitch from './BackgroundSwitch.svelte';
  import type { ViewerBackground } from './lib/viewerBackground';

  /** `header`: readout + Fit + 1:1 in the viewer header. `hud`: canvas overlay. `bar`: video bar. */
  export let placement: 'header' | 'hud' | 'bar' = 'hud';
  /** True while the header owns readout, Fit and 1:1; the HUD keeps only −, + and background. */
  export let headerActive = false;
  export let shown = false;
  export let label = 'Preview zoom';
  export let zoom: number;
  export let minZoom: number;
  export let maxZoom: number;
  export let showMaxTitle = true;
  export let actualPixelZoom: number | undefined = undefined;
  export let onZoomOut: () => void;
  export let onZoomIn: () => void;
  export let onFit: () => void;
  export let onActualSize: (() => void) | undefined = undefined;
  export let viewerBackground: ViewerBackground = 'checker';
  export let setViewerBackground: (value: ViewerBackground) => void = () => {};
  export let stopEvents = true;

  $: percent = Math.round(zoom * 100);
  $: readoutTitle = showMaxTitle ? `Dynamic maximum ${Math.round(maxZoom * 100)}%` : undefined;
  $: isFit = Math.abs(zoom - 1) < 0.001;
  $: isActual = actualPixelZoom !== undefined && Math.abs(zoom - actualPixelZoom) < 0.001;

  function stopIfNeeded(event: Event): void {
    if (stopEvents) event.stopPropagation();
  }
</script>

{#if placement === 'header'}
  <div class="viewer-zoom-header" role="group" aria-label={label}>
    <span class="zoom-readout" title={readoutTitle}>{percent}%</span>
    <button type="button" class:active={isFit} on:click={onFit}>Fit</button>
    {#if onActualSize}
      <button
        type="button"
        class:active={isActual}
        title="One source pixel per screen pixel"
        on:click={onActualSize}
      >
        1:1
      </button>
    {/if}
  </div>
{:else if placement === 'bar'}
  <div class="zoom-hud zoom-hud-bar" role="group" aria-label={label}>
    <button type="button" aria-label="Zoom out" disabled={zoom <= minZoom} on:click={onZoomOut}>
      −
    </button>
    <span class="zoom-readout" title={readoutTitle}>{percent}%</span>
    <button type="button" aria-label="Zoom in" disabled={zoom >= maxZoom} on:click={onZoomIn}>
      +
    </button>
    <button type="button" class:active={isFit} on:click={onFit}>Fit</button>
    {#if onActualSize}
      <button
        type="button"
        class:active={isActual}
        title="One source pixel per screen pixel"
        on:click={onActualSize}
      >
        1:1
      </button>
    {/if}
    <BackgroundSwitch value={viewerBackground} set={setViewerBackground} />
  </div>
{:else}
  <div
    class="zoom-hud"
    class:shown
    class:split-header={headerActive}
    role="group"
    aria-label={label}
    on:pointerdown={stopIfNeeded}
    on:wheel={stopIfNeeded}
  >
    {#if headerActive}
      <button type="button" aria-label="Zoom out" disabled={zoom <= minZoom} on:click={onZoomOut}>
        −
      </button>
      <button type="button" aria-label="Zoom in" disabled={zoom >= maxZoom} on:click={onZoomIn}>
        +
      </button>
      <BackgroundSwitch value={viewerBackground} set={setViewerBackground} />
    {:else}
      <div class="zoom-hud-actions">
        <button type="button" aria-label="Zoom out" disabled={zoom <= minZoom} on:click={onZoomOut}>
          −
        </button>
      </div>
      <span class="zoom-readout" title={readoutTitle}>{percent}%</span>
      <div class="zoom-hud-actions">
        <button type="button" aria-label="Zoom in" disabled={zoom >= maxZoom} on:click={onZoomIn}>
          +
        </button>
        <button type="button" class:active={isFit} on:click={onFit}>Fit</button>
        {#if onActualSize}
          <button
            type="button"
            class:active={isActual}
            title="One source pixel per screen pixel"
            on:click={onActualSize}
          >
            1:1
          </button>
        {/if}
        <BackgroundSwitch value={viewerBackground} set={setViewerBackground} />
      </div>
    {/if}
  </div>
{/if}
