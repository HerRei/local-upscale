<script lang="ts">
  /*
   * The paint of Dust & scratches over the photo. The strokes live in an <svg> laid out like the
   * viewer's stage, its viewBox in source pixels, so they zoom and pan with the picture and stay
   * sharp; a tinted rectangle shows through a mask made of them. The brush ring stays in screen
   * space so it keeps its line width at every zoom.
   */
  import { formatNumber, t, type Translator } from './lib/i18n';
  import { addPoint, roomFor, strokeMode, strokePath, type RepairStroke } from './lib/maskPaint';
  import { linePath } from './lib/textLines';
  import type { FoundMark, StampRegion } from './lib/types';
  import type { Point, Size } from './lib/viewport';

  /** The photo's size in source pixels, as the host draws the mask. */
  export let media: Size;
  /** The viewer's own stage transform. */
  export let stageStyle: string;
  export let stage: Size;
  export let zoom = 1;
  export let pan: Point = { x: 0, y: 0 };
  /** The canvas the pointer is read against. */
  export let well: HTMLElement | undefined = undefined;
  export let strokes: readonly RepairStroke[] = [];
  /** Brush width in source pixels. */
  export let size = 12;
  export let mode: RepairStroke['mode'] = 'paint';
  export let allowExclude = false;
  /** `M` is held: the paint hides. */
  export let hidden = false;
  /** Read-only peek layer: no brush ring and no stroke input. */
  export let readonly = false;
  /** Where the ring is, in canvas pixels; null hides it (the pointer is elsewhere, or Space is held). */
  export let ring: Point | null = null;
  export let onStroke: (stroke: RepairStroke) => void = () => {};
  /** The marks the engine found, as a PNG data URL the photo's size (white where a mark is). */
  export let found = '';
  /** Found lines of text (`[[x0, y0, ...], ...]`), drawn as closed outlines. */
  export let textLines: readonly number[][] = [];
  /** Found date stamps and text regions for Remove objects, clickable to leave out. */
  export let foundRegions: readonly StampRegion[] = [];
  export let omittedRegions: ReadonlySet<number> = new Set();
  export let onToggleRegion: (index: number) => void = () => {};
  /** Current Dust & scratches mark highlighted by `N` / `Shift+N`. */
  export let currentMark: FoundMark | null = null;

  // Under this width on screen the ring becomes a crosshair.
  const RING_MIN = 6;
  let current: RepairStroke | null = null;
  const maskId = `mask-paint-${Math.random().toString(36).slice(2)}`;
  const excludeId = `${maskId}-exclude`;
  const hatchId = `${maskId}-hatch`;
  const foundId = `${maskId}-found`;
  const darkId = `${maskId}-dark`;
  const lightId = `${maskId}-light`;

  $: image = { width: Math.max(1, media.width), height: Math.max(1, media.height) };
  $: screenScale = Math.max(0.01, (stage.width / image.width) * zoom);
  $: ringWidth = size * screenScale;
  $: hatchStep = 8 / screenScale;
  $: hatchStroke = 1.8 / screenScale;
  $: shown = current ? [...strokes, current] : strokes;
  $: hasExclude = shown.some((stroke) => stroke.mode === 'exclude');
  // An erase stroke takes found marks off at once; paint strokes draw their own tint.
  $: erased = shown.filter((stroke) => stroke.mode === 'erase');
  // The halo is drawn whenever the found layer is.
  $: outlined = found !== '';

  $: markRingStyle = currentMark
    ? (() => {
        const sx = (stage.width / image.width) * zoom;
        const sy = (stage.height / image.height) * zoom;
        const left = pan.x + (currentMark[0] * sx - (stage.width * zoom) / 2) - 6;
        const top = pan.y + (currentMark[1] * sy - (stage.height * zoom) / 2) - 6;
        const width = Math.max(1, currentMark[2] - currentMark[0]) * sx + 12;
        const height = Math.max(1, currentMark[3] - currentMark[1]) * sy + 12;
        return `left:calc(50% + ${left}px);top:calc(50% + ${top}px);width:${width}px;height:${height}px`;
      })()
    : '';

  function regionLabel(
    region: StampRegion,
    index: number,
    omitted: boolean,
    tr: Translator,
  ): string {
    const kind = region.kind === 'date' ? tr('paint.mask.dateStamp') : tr('paint.mask.textLine');
    const formattedIndex = formatNumber(index + 1, { useGrouping: false });
    return omitted
      ? tr('paint.mask.regionLeftOut', { kind, index: formattedIndex })
      : tr('paint.mask.regionIncluded', { kind, index: formattedIndex });
  }

  function regionKeyDown(event: KeyboardEvent, index: number): void {
    if (event.key === 'Enter') {
      event.preventDefault();
      event.stopPropagation();
      onToggleRegion(index);
    } else if (event.key === ' ') {
      event.preventDefault();
      event.stopPropagation();
    }
  }

  function regionKeyUp(event: KeyboardEvent, index: number): void {
    if (event.key === ' ') {
      event.preventDefault();
      event.stopPropagation();
      onToggleRegion(index);
    }
  }

  /** A pointer position in source pixels: the stage's transform undone. */
  function toSource(event: PointerEvent): Point {
    const box = well?.getBoundingClientRect();
    const left = box?.left ?? 0;
    const top = box?.top ?? 0;
    const x = event.clientX - left - (box?.width ?? 0) / 2 - pan.x;
    const y = event.clientY - top - (box?.height ?? 0) / 2 - pan.y;
    return {
      x: (x / zoom + stage.width / 2) * (image.width / Math.max(1, stage.width)),
      y: (y / zoom + stage.height / 2) * (image.height / Math.max(1, stage.height)),
    };
  }

  /** A press starts a stroke; Alt held erases (or swaps Text ↔ Not text when exclude is allowed). */
  export function begin(event: PointerEvent): void {
    if (readonly) return;
    const point = toSource(event);
    current = addPoint(
      { mode: strokeMode(mode, event.altKey, allowExclude), size, points: [] },
      point.x,
      point.y,
      image,
    );
  }

  export function extend(event: PointerEvent): void {
    if (readonly || !current) return;
    const point = toSource(event);
    const next = addPoint(current, point.x, point.y, image);
    if (next !== current && roomFor(strokes, next)) current = next;
  }

  /** The stroke is done: it goes to the photo's list when the host can still take it. */
  export function end(): void {
    if (readonly) return;
    const stroke = current;
    current = null;
    if (stroke && roomFor(strokes, stroke)) onStroke(stroke);
  }

  export function stroking(): boolean {
    return current !== null;
  }
</script>

<svg
  class="mask-paint"
  class:hidden
  style={stageStyle}
  viewBox={`0 0 ${image.width} ${image.height}`}
  preserveAspectRatio="none"
  aria-hidden="true"
>
  <defs>
    <mask id={maskId}>
      {#each shown as stroke, index (index)}
        <path
          d={strokePath(stroke)}
          fill="none"
          stroke={stroke.mode === 'paint' ? 'white' : 'black'}
          stroke-width={stroke.size}
          stroke-linecap="round"
          stroke-linejoin="round"
        />
      {/each}
    </mask>
    {#if hasExclude}
      <mask id={excludeId}>
        {#each shown as stroke, index (index)}
          <path
            d={strokePath(stroke)}
            fill="none"
            stroke={stroke.mode === 'exclude' ? 'white' : 'black'}
            stroke-width={stroke.size}
            stroke-linecap="round"
            stroke-linejoin="round"
          />
        {/each}
      </mask>
      <pattern
        id={hatchId}
        patternUnits="userSpaceOnUse"
        width={hatchStep}
        height={hatchStep}
        patternTransform="rotate(45)"
      >
        <line
          class="exclude-hatch-edge"
          x1={hatchStep / 2}
          y1="0"
          x2={hatchStep / 2}
          y2={hatchStep}
          stroke-width={hatchStroke * 1.7}
        />
        <line
          class="exclude-hatch"
          x1={hatchStep / 2}
          y1="0"
          x2={hatchStep / 2}
          y2={hatchStep}
          stroke-width={hatchStroke}
        />
      </pattern>
    {/if}
    {#if found}
      <mask id={foundId} class="found-mask">
        <image
          href={found}
          x="0"
          y="0"
          width={image.width}
          height={image.height}
          preserveAspectRatio="none"
        />
        {#each erased as stroke, index (index)}
          <path
            d={strokePath(stroke)}
            fill="none"
            stroke="black"
            stroke-width={stroke.size}
            stroke-linecap="round"
            stroke-linejoin="round"
          />
        {/each}
      </mask>
    {/if}
    {#if outlined}
      <!-- The halo: a dark line directly outside the found shape and a light one outside that,
           each one screen pixel wide, so it reads on any picture. -->
      <filter
        id={darkId}
        filterUnits="userSpaceOnUse"
        x="0"
        y="0"
        width={image.width}
        height={image.height}
        color-interpolation-filters="sRGB"
      >
        <feMorphology in="SourceAlpha" operator="dilate" radius={1 / screenScale} result="wide" />
        <feComposite in="wide" in2="SourceAlpha" operator="out" />
      </filter>
      <filter
        id={lightId}
        filterUnits="userSpaceOnUse"
        x="0"
        y="0"
        width={image.width}
        height={image.height}
        color-interpolation-filters="sRGB"
      >
        <feMorphology in="SourceAlpha" operator="dilate" radius={1 / screenScale} result="one" />
        <feMorphology in="SourceAlpha" operator="dilate" radius={2 / screenScale} result="two" />
        <feComposite in="two" in2="one" operator="out" />
      </filter>
    {/if}
  </defs>
  {#if found}
    <rect class="found-tint" width={image.width} height={image.height} mask={`url(#${foundId})`} />
    {#if outlined}
      <g filter={`url(#${lightId})`}>
        <rect
          class="found-halo-light"
          width={image.width}
          height={image.height}
          mask={`url(#${foundId})`}
        />
      </g>
      <g filter={`url(#${darkId})`}>
        <rect
          class="found-halo-dark"
          width={image.width}
          height={image.height}
          mask={`url(#${foundId})`}
        />
      </g>
    {/if}
  {/if}
  {#if hasExclude}
    <rect
      class="exclude-tint"
      width={image.width}
      height={image.height}
      fill={`url(#${hatchId})`}
      mask={`url(#${excludeId})`}
    />
  {/if}
  <rect class="mask-tint" width={image.width} height={image.height} mask={`url(#${maskId})`} />
  {#if textLines.length > 0}
    <g class="text-outlines">
      {#each textLines as corners, index (index)}
        <path class="text-line-outline" d={linePath(corners)} vector-effect="non-scaling-stroke" />
      {/each}
    </g>
  {/if}
</svg>{#if foundRegions.length > 0}
  <svg
    class="mask-paint found-regions-layer"
    class:hidden
    style={stageStyle}
    viewBox={`0 0 ${image.width} ${image.height}`}
    preserveAspectRatio="none"
    role="group"
    aria-label={$t('paint.mask.foundRegionsAria')}
  >
    {#each foundRegions as region, index (index)}
      {@const omitted = omittedRegions.has(index)}
      <path
        class="text-line-outline found-region-outline"
        class:omitted
        d={linePath(region.corners)}
        vector-effect="non-scaling-stroke"
        role="button"
        tabindex={readonly ? -1 : 0}
        aria-pressed={!omitted}
        aria-label={regionLabel(region, index, omitted, $t)}
        on:click|stopPropagation={() => {
          if (!readonly) onToggleRegion(index);
        }}
        on:keydown={(event) => {
          if (!readonly) regionKeyDown(event, index);
        }}
        on:keyup={(event) => {
          if (!readonly) regionKeyUp(event, index);
        }}
      />
    {/each}
  </svg>
{/if}{#if currentMark && !hidden}
  <div class="current-mark-ring" aria-hidden="true" style={markRingStyle}></div>
{/if}
{#if ring && !readonly}
  {#if ringWidth < RING_MIN}
    <div
      class="brush-ring crosshair"
      aria-hidden="true"
      style={`left:${ring.x}px;top:${ring.y}px`}
    ></div>
  {:else}
    <div
      class="brush-ring"
      aria-hidden="true"
      style={`left:${ring.x}px;top:${ring.y}px;width:${ringWidth}px;height:${ringWidth}px`}
    ></div>
  {/if}
{/if}
