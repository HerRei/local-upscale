<script lang="ts">
  /*
   * The split layout: one stage, the reference under a divider and Showing
   * over it, each side labelled. Both sides fill the same source-shaped stage,
   * so a 1×, 2× and 4× result line up in source coordinates. The source image,
   * the live tiles and anything else below the comparison come in through the
   * slot; the Original stays bound to the real source there, under the
   * reference layer, and holding M uncovers it.
   *
   * Another layout (side by side, flip, grid) can replace this component and
   * keep PreviewPane's viewport and the same side descriptions.
   */
  import { clipUnderCrop, cropStyle, regionHasAlpha } from './lib/compareRegions';
  import { formatNumber, t, type Translator } from './lib/i18n';
  import type { ComparisonSide } from './lib/results';
  import CornerLabels from './CornerLabels.svelte';
  import SplitHandle from './SplitHandle.svelte';

  export let stageStyle: string;
  /** Two sides and a divider; false for a single result in its own framing. */
  export let split: boolean;
  export let view: 'original' | 'split' | 'enhanced';
  export let peeking: boolean;
  /** Percent of the Showing layer hidden from the left. */
  export let resultClip: number;
  export let showing: ComparisonSide;
  /** A saved result under the divider; undefined when the reference is the Original. */
  export let reference: ComparisonSide | undefined = undefined;
  export let showingAlt = '';
  export let divider: { x: number; top: number; bottom: number; handleY: number; percent: number };
  export let dividerDown: (event: PointerEvent) => void;
  export let dividerMove: (event: PointerEvent) => void;
  export let dividerUp: (event: PointerEvent) => void;
  export let dividerKey: (event: KeyboardEvent) => void;
  /** A crop image that did not load: the pane asks for it again (#230). */
  export let cropFailed: () => void = () => {};

  $: originalWord = $t('modelExample.original');
  $: resultWord = $t('modelExample.resultFallback');
  $: resolvedShowingAlt = showingAlt || resultWord;
  $: referenceLabel = reference?.label ?? originalWord;
  $: showingLabel = showing.label || resultWord;
  $: chip = peeking
    ? view === 'enhanced' && !reference
      ? showingLabel
      : originalWord
    : split && view === 'original'
      ? referenceLabel
      : '';
  // The reference ends at the divider, its crop too: a cut-out shows the background there.
  $: referenceClip =
    showing.src && resultClip < 100 ? `clip-path: inset(0 ${100 - resultClip}% 0 0)` : '';
  $: showingClip = `clip-path: inset(0 0 0 ${resultClip}%)`;
  // Under its own crop a side is not drawn, or a cut-out's crop shows it twice.
  $: referenceImageClip = clipUnderCrop(
    referenceClip,
    { left: 0, right: showing.src && resultClip < 100 ? resultClip : 100 },
    cropOf(reference),
  );
  $: showingImageClip = clipUnderCrop(
    showingClip,
    { left: resultClip, right: 100 },
    cropOf(showing),
  );

  function cropOf(side: ComparisonSide | undefined) {
    return side?.region && side.width && side.height
      ? {
          bounds: side.region.bounds,
          image: { width: side.width, height: side.height },
          alpha: regionHasAlpha(side.region),
        }
      : null;
  }
  $: sideLabels = split && view === 'split' && !peeking && Boolean(showing.label);

  function placeholder(side: ComparisonSide, tr: Translator): string {
    return side.state === 'error'
      ? tr('viewer.split.sideError', {
          label: side.label,
          error: side.error || tr('viewer.split.previewDecodeError'),
        })
      : tr('viewer.split.loadingSide', { label: side.label });
  }
</script>

<div class="image-stage" style={stageStyle}>
  <slot />
  {#if reference && !peeking}
    {#if reference.src}
      <img
        class="reference-image"
        style={referenceImageClip}
        src={reference.src}
        alt={$t('viewer.split.referenceAlt', { label: reference.label })}
        decoding="async"
        draggable="false"
      />
      {#if reference.region && reference.width && reference.height}
        <div class="region-overlay" style={referenceClip}>
          <img
            class="region-image"
            style={cropStyle(reference.region.bounds, {
              width: reference.width,
              height: reference.height,
            })}
            src={reference.region.data_url}
            alt=""
            decoding="async"
            draggable="false"
            on:error={cropFailed}
          />
        </div>
      {/if}
    {:else}
      <div class="side-placeholder" class:failed={reference.state === 'error'} role="status">
        <span>{placeholder(reference, $t)}</span>
      </div>
    {/if}
  {/if}
  {#if showing.src}
    <img
      class="result-image"
      style={showingImageClip}
      src={showing.src}
      alt={resolvedShowingAlt}
      decoding="async"
      draggable="false"
    />
    {#if showing.region && showing.width && showing.height}
      <div class="region-overlay" style={showingClip}>
        <img
          class="region-image"
          style={cropStyle(showing.region.bounds, {
            width: showing.width,
            height: showing.height,
          })}
          src={showing.region.data_url}
          alt=""
          decoding="async"
          draggable="false"
          on:error={cropFailed}
        />
      </div>
    {/if}
  {:else if showing.state !== 'ready' && !peeking}
    <div
      class="side-placeholder showing-placeholder"
      class:failed={showing.state === 'error'}
      style={`clip-path: inset(0 0 0 ${resultClip}%)`}
      role="status"
    >
      <span>{placeholder(showing, $t)}</span>
    </div>
  {/if}
</div>
{#if split}
  <SplitHandle
    x={divider.x}
    top={divider.top}
    bottom={divider.bottom}
    handleY={divider.handleY}
    percent={divider.percent}
    hidden={view !== 'split' || peeking}
    ariaLabel={$t('viewer.split.dividerAria')}
    ariaValuetext={$t('viewer.split.dividerValueText', {
      leftPercent: formatNumber(divider.percent, { useGrouping: false }),
      leftLabel: referenceLabel,
      rightPercent: formatNumber(100 - divider.percent, { useGrouping: false }),
      rightLabel: showingLabel,
    })}
    onPointerDown={dividerDown}
    onPointerMove={dividerMove}
    onPointerUp={dividerUp}
    onKeyDown={dividerKey}
  />
  {#if sideLabels}
    <CornerLabels left={referenceLabel} right={showing.label} />
  {/if}
{/if}
{#if chip}<CornerLabels single={chip} />{/if}
