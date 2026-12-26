<script context="module" lang="ts">
  /** Viewer container width (px) at and above which readout, Fit and 1:1 sit in the header. */
  export const VIEWER_HEADER_ZOOM_MIN_WIDTH = 560;
</script>

<script lang="ts">
  import BackgroundSwitch from './BackgroundSwitch.svelte';
  import { formatNumber, t } from './lib/i18n';
  import type { ViewerBackground } from './lib/viewerBackground';

  /** `header`: readout + Fit + 1:1 in the viewer header. `hud`: canvas overlay. `bar`: video bar. */
  export let placement: 'header' | 'hud' | 'bar' = 'hud';
  /** True while the header owns readout, Fit and 1:1; the HUD keeps only −, + and background. */
  export let headerActive = false;
  export let shown = false;
  export let label = '';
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

  $: groupLabel = label || $t('viewer.hud.previewZoomAria');
  $: percent = formatNumber(Math.round(zoom * 100), { useGrouping: false });
  $: readoutTitle = showMaxTitle
    ? $t('viewer.hud.dynamicMaxTitle', {
        percent: formatNumber(Math.round(maxZoom * 100), { useGrouping: false }),
      })
    : undefined;
  $: isFit = Math.abs(zoom - 1) < 0.001;
  $: isActual = actualPixelZoom !== undefined && Math.abs(zoom - actualPixelZoom) < 0.001;

  function stopIfNeeded(event: Event): void {
    if (stopEvents) event.stopPropagation();
  }

  function syncInert(node: HTMLElement, active: boolean) {
    const apply = (on: boolean) => {
      (node as HTMLElement & { inert?: boolean }).inert = on;
      if (on) node.setAttribute('inert', '');
      else node.removeAttribute('inert');
    };
    apply(active);
    return { update: apply };
  }
</script>

{#if placement === 'header'}
  <div class="viewer-zoom-header" role="group" aria-label={groupLabel}>
    <span class="zoom-readout" title={readoutTitle}>{percent}%</span>
    <button type="button" class:active={isFit} on:click={onFit}>{$t('viewer.hud.fit')}</button>
    {#if onActualSize}
      <button
        type="button"
        class:active={isActual}
        title={$t('viewer.hud.actualPixelsTitle')}
        on:click={onActualSize}
      >
        1:1
      </button>
    {/if}
  </div>
{:else if placement === 'bar'}
  <div class="zoom-hud zoom-hud-bar" role="group" aria-label={groupLabel}>
    <button
      type="button"
      aria-label={$t('viewer.hud.zoomOutAria')}
      disabled={zoom <= minZoom}
      title={zoom <= minZoom ? $t('viewer.hud.zoomMinTitle') : undefined}
      on:click={onZoomOut}
    >
      −
    </button>
    <span class="zoom-readout" title={readoutTitle}>{percent}%</span>
    <button
      type="button"
      aria-label={$t('viewer.hud.zoomInAria')}
      disabled={zoom >= maxZoom}
      title={zoom >= maxZoom ? $t('viewer.hud.zoomMaxTitle') : undefined}
      on:click={onZoomIn}
    >
      +
    </button>
    <button type="button" class:active={isFit} on:click={onFit}>{$t('viewer.hud.fit')}</button>
    {#if onActualSize}
      <button
        type="button"
        class:active={isActual}
        title={$t('viewer.hud.actualPixelsTitle')}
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
    aria-label={groupLabel}
    on:pointerdown={stopIfNeeded}
    on:wheel={stopIfNeeded}
  >
    {#if headerActive}
      <button
        type="button"
        aria-label={$t('viewer.hud.zoomOutAria')}
        disabled={zoom <= minZoom}
        title={zoom <= minZoom ? $t('viewer.hud.zoomMinTitle') : undefined}
        on:click={onZoomOut}
      >
        −
      </button>
      <button
        type="button"
        aria-label={$t('viewer.hud.zoomInAria')}
        disabled={zoom >= maxZoom}
        title={zoom >= maxZoom ? $t('viewer.hud.zoomMaxTitle') : undefined}
        on:click={onZoomIn}
      >
        +
      </button>
      <BackgroundSwitch value={viewerBackground} set={setViewerBackground} />
    {:else}
      <div class="zoom-hud-actions" use:syncInert={!shown}>
        <button
          type="button"
          aria-label={$t('viewer.hud.zoomOutAria')}
          disabled={zoom <= minZoom}
          title={zoom <= minZoom ? $t('viewer.hud.zoomMinTitle') : undefined}
          on:click={onZoomOut}
        >
          −
        </button>
      </div>
      <span class="zoom-readout" title={readoutTitle}>{percent}%</span>
      <div class="zoom-hud-actions" use:syncInert={!shown}>
        <button
          type="button"
          aria-label={$t('viewer.hud.zoomInAria')}
          disabled={zoom >= maxZoom}
          title={zoom >= maxZoom ? $t('viewer.hud.zoomMaxTitle') : undefined}
          on:click={onZoomIn}
        >
          +
        </button>
        <button type="button" class:active={isFit} on:click={onFit}>{$t('viewer.hud.fit')}</button>
        {#if onActualSize}
          <button
            type="button"
            class:active={isActual}
            title={$t('viewer.hud.actualPixelsTitle')}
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
