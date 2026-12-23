<script lang="ts">
  /*
   * Expand mode on the viewer: the new size as a frame round the photo, eight handles, the new
   * area as one flat fill and a readout while an edge moves. It holds no state of its own: the
   * pane keeps the sides. Geometry is lib/expand.ts.
   */
  import { tick } from 'svelte';
  import { formatNumber, t } from './lib/i18n';
  import {
    canSlide,
    clampSides,
    moveEdge,
    newSize,
    nudgeEdge,
    placePhoto,
    placeReadout,
    readout,
    sideLimit,
    type Edge,
    type Shape,
    type Sides,
  } from './lib/expand';

  export let media: { width: number; height: number };
  export let stageStyle = '';
  /** Screen pixels per source pixel (stage width * zoom / media width). */
  export let scale = 1;
  export let sides: Sides;
  export let shape: Shape = 'free';
  /** Show the frame and handles (expand mode) or only the planned result. */
  export let editing = true;
  export let onChange: (sides: Sides) => void;
  export let onCommit: () => void = () => {};

  const edges: readonly Edge[] = ['top', 'right', 'bottom', 'left'];
  /** The four corners: each moves its two edges (the keyboard reaches the edges alone). */
  const corners: readonly { id: string; h: Edge; v: Edge }[] = [
    { id: 'top-left', h: 'left', v: 'top' },
    { id: 'top-right', h: 'right', v: 'top' },
    { id: 'bottom-right', h: 'right', v: 'bottom' },
    { id: 'bottom-left', h: 'left', v: 'bottom' },
  ];
  type Grab = Edge | 'photo' | { h: Edge; v: Edge };
  let drag: { edge: Grab; x: number; y: number; start: Sides } | null = null;
  let focused: Edge | null = null;

  $: pct = (value: number, of: number): string => `${(value / of) * 100}%`;
  $: frame = {
    left: pct(-sides.left, media.width),
    top: pct(-sides.top, media.height),
    width: pct(newSize(media, sides).width, media.width),
    height: pct(newSize(media, sides).height, media.height),
  };
  $: bands = (() => {
    const p = (value: number, of: number): string => `${(value / of) * 100}%`;
    const place = (left: number, top: number, width: number, height: number): string =>
      `left:${p(left, media.width)};top:${p(top, media.height)};width:${p(width, media.width)};height:${p(height, media.height)}`;
    const wide = newSize(media, sides).width;
    return [
      { side: 'top', style: place(-sides.left, -sides.top, wide, sides.top) },
      { side: 'right', style: place(media.width, 0, sides.right, media.height) },
      { side: 'bottom', style: place(-sides.left, media.height, wide, sides.bottom) },
      { side: 'left', style: place(-sides.left, 0, sides.left, media.height) },
    ];
  })();
  /** Where an edge's middle sits on the stage, as CSS. */
  $: anchor = (edge: Edge): string => {
    const size = newSize(media, sides);
    const x =
      edge === 'left'
        ? -sides.left
        : edge === 'right'
          ? media.width + sides.right
          : size.width / 2 - sides.left;
    const y =
      edge === 'top'
        ? -sides.top
        : edge === 'bottom'
          ? media.height + sides.bottom
          : size.height / 2 - sides.top;
    return `left:${(x / media.width) * 100}%;top:${(y / media.height) * 100}%`;
  };
  $: cornerAnchor = (h: Edge, v: Edge): string => {
    const x = h === 'left' ? -sides.left : media.width + sides.right;
    const y = v === 'top' ? -sides.top : media.height + sides.bottom;
    return `left:${(x / media.width) * 100}%;top:${(y / media.height) * 100}%`;
  };
  $: label = (edge: Edge): string =>
    edge === 'left'
      ? $t('expand.handle.left')
      : edge === 'right'
        ? $t('expand.handle.right')
        : edge === 'top'
          ? $t('expand.handle.top')
          : $t('expand.handle.bottom');

  function begin(event: PointerEvent, edge: Grab): void {
    if (event.button !== 0) return;
    if (edge === 'photo' && !(canSlide(media, sides, 'x') || canSlide(media, sides, 'y'))) return;
    event.stopPropagation();
    (event.currentTarget as HTMLElement).setPointerCapture(event.pointerId);
    drag = { edge, x: event.clientX, y: event.clientY, start: sides };
  }

  function move(event: PointerEvent): void {
    if (!drag) return;
    const dx = (event.clientX - drag.x) / scale;
    const dy = (event.clientY - drag.y) / scale;
    const { edge, start } = drag;
    if (edge === 'photo') {
      onChange(placePhoto(media, start, dx, dy, scale));
      return;
    }
    if (typeof edge === 'object') {
      const outH = edge.h === 'left' ? -dx : dx;
      const outV = edge.v === 'top' ? -dy : dy;
      if (shape === 'free') {
        const horizontal = moveEdge(media, start, edge.h, start[edge.h] + outH, shape);
        onChange(moveEdge(media, horizontal, edge.v, start[edge.v] + outV, shape));
      } else {
        // A locked shape scales as one: the axis that moved more (as a share) leads.
        const lead =
          Math.abs(outH) / media.width >= Math.abs(outV) / media.height
            ? ([edge.h, outH] as const)
            : ([edge.v, outV] as const);
        onChange(moveEdge(media, start, lead[0], start[lead[0]] + lead[1], shape));
      }
      return;
    }
    const outward = { left: -dx, right: dx, top: -dy, bottom: dy }[edge];
    onChange(moveEdge(media, start, edge, start[edge] + outward, shape));
  }

  function end(): void {
    if (!drag) return;
    drag = null;
    onCommit();
  }

  function key(event: KeyboardEvent, edge: Edge): void {
    const keys = ['ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown', 'Home', 'End'] as const;
    const pressed = keys.find((name) => name === event.key);
    if (!pressed) return;
    event.preventDefault();
    onChange(nudgeEdge(media, sides, edge, pressed, event.shiftKey, shape));
    onCommit();
  }

  function photoKey(event: KeyboardEvent): void {
    const delta = Math.round(media.width * (event.shiftKey ? 0.05 : 0.01));
    const moves: Record<string, [number, number]> = {
      ArrowLeft: [-delta, 0],
      ArrowRight: [delta, 0],
      ArrowUp: [0, -delta],
      ArrowDown: [0, delta],
    };
    const by = moves[event.key];
    if (!by) return;
    event.preventDefault();
    onChange(placePhoto(media, sides, by[0], by[1]));
    onCommit();
  }

  $: shown = drag && typeof drag.edge === 'string' && drag.edge !== 'photo' ? drag.edge : focused;
  $: info = shown ? readout(media, sides, shown) : null;
  $: movable = canSlide(media, sides, 'x') || canSlide(media, sides, 'y');

  // The readout lives beside the stage, not in it: it is placed in the viewer's pixels (inner side
  // of the handle, clamped into the viewer) and keeps its size at any zoom.
  let stageEl: HTMLDivElement | null = null;
  let readoutEl: HTMLDivElement | null = null;
  const handleEls: Partial<Record<Edge, HTMLDivElement>> = {};
  let readoutAt: { left: number; top: number } | null = null;
  let placedFor: Edge | null = null;
  $: if (shown !== placedFor) {
    // Another edge (or none): hide the readout until it is measured in its new place.
    placedFor = shown;
    readoutAt = null;
  }
  $: if (shown) void placeLater(shown, sides, stageStyle);

  async function placeLater(edge: Edge, ..._changed: unknown[]): Promise<void> {
    await tick();
    const host = stageEl?.offsetParent as HTMLElement | null;
    const handle = handleEls[edge];
    if (!host || !handle || !readoutEl || shown !== edge) return;
    const view = host.getBoundingClientRect();
    const at = handle.getBoundingClientRect();
    readoutAt = placeReadout(
      edge,
      { x: at.left + at.width / 2 - view.left, y: at.top + at.height / 2 - view.top },
      { width: readoutEl.offsetWidth, height: readoutEl.offsetHeight },
      { width: view.width, height: view.height },
    );
  }
</script>

<div
  class="expand-stage"
  bind:this={stageEl}
  style={stageStyle}
  aria-hidden={editing ? undefined : 'true'}
>
  <!-- The new area: four bands round the photo, so nothing is ever drawn over the picture. -->
  {#each bands as band (band.side)}
    <div class="expand-new" data-side={band.side} style={band.style}></div>
  {/each}
  <div
    class="expand-frame"
    class:planned={!editing}
    style={`left:${frame.left};top:${frame.top};width:${frame.width};height:${frame.height}`}
  ></div>
  {#if editing}
    <div
      class="expand-photo"
      class:movable
      role="button"
      tabindex={movable ? 0 : -1}
      aria-label={$t('expand.photo.aria')}
      on:pointerdown={(event) => begin(event, 'photo')}
      on:pointermove={move}
      on:pointerup={end}
      on:pointercancel={end}
      on:keydown={photoKey}
    ></div>
    {#each edges as edge (edge)}
      <div
        class="expand-handle edge-{edge}"
        class:active={drag?.edge === edge}
        role="slider"
        tabindex="0"
        aria-label={label(edge)}
        aria-valuemin={0}
        aria-valuemax={sideLimit(media, edge)}
        aria-valuenow={sides[edge]}
        aria-valuetext={$t('expand.handle.valueText', { pixels: formatNumber(sides[edge]) })}
        style={anchor(edge)}
        bind:this={handleEls[edge]}
        on:pointerdown={(event) => begin(event, edge)}
        on:pointermove={move}
        on:pointerup={end}
        on:pointercancel={end}
        on:keydown={(event) => key(event, edge)}
        on:focus={() => (focused = edge)}
        on:blur={() => (focused = null)}
      ></div>
    {/each}
    {#each corners as corner (corner.id)}
      <div
        class="expand-handle corner corner-{corner.id}"
        class:active={typeof drag?.edge === 'object' &&
          drag.edge.h === corner.h &&
          drag.edge.v === corner.v}
        aria-hidden="true"
        tabindex="-1"
        style={cornerAnchor(corner.h, corner.v)}
        on:pointerdown={(event) => begin(event, { h: corner.h, v: corner.v })}
        on:pointermove={move}
        on:pointerup={end}
        on:pointercancel={end}
      ></div>
    {/each}
  {/if}
</div>
{#if editing && info && shown}
  <div
    class="expand-readout"
    aria-hidden="true"
    bind:this={readoutEl}
    style={readoutAt
      ? `left:${readoutAt.left}px;top:${readoutAt.top}px;visibility:visible`
      : 'left:0;top:0;visibility:hidden'}
  >
    {$t('expand.handle.readout', {
      pixels: formatNumber(info.pixels),
      percent: `${formatNumber(info.percent)} %`,
    })}
  </div>
{/if}

<style>
  .expand-stage {
    position: absolute;
    pointer-events: none;
    overflow: visible;
  }
  .expand-new {
    position: absolute;
    box-sizing: border-box;
    background: color-mix(in srgb, var(--side-placeholder-bg) 88%, var(--text));
  }
  .expand-frame {
    position: absolute;
    box-sizing: border-box;
    outline: 1px solid var(--accent);
    box-shadow: 0 0 0 2px var(--patch-frame-halo);
  }
  .expand-frame.planned {
    outline: none;
    box-shadow: none;
  }
  .expand-photo {
    position: absolute;
    inset: 0;
    pointer-events: auto;
    cursor: default;
  }
  .expand-photo.movable {
    cursor: grab;
  }
  .expand-handle {
    position: absolute;
    width: 24px;
    height: 24px;
    margin: -12px 0 0 -12px;
    pointer-events: auto;
    display: grid;
    place-items: center;
    touch-action: none;
  }
  .expand-handle::before {
    content: '';
    width: 8px;
    height: 8px;
    background: var(--compare-line-color);
    box-shadow: 0 0 0 1px var(--patch-frame-halo);
  }
  .expand-handle.active::before {
    background: var(--accent);
  }
  .expand-handle:focus-visible {
    outline: 2px solid var(--focus);
    outline-offset: 1px;
  }
  .corner-top-left,
  .corner-bottom-right {
    cursor: nwse-resize;
  }
  .corner-top-right,
  .corner-bottom-left {
    cursor: nesw-resize;
  }
  .edge-left,
  .edge-right {
    cursor: ew-resize;
  }
  .edge-top,
  .edge-bottom {
    cursor: ns-resize;
  }
  .expand-readout {
    position: absolute;
    z-index: 1;
    pointer-events: none;
    padding: 2px 6px;
    font-size: calc(12px * var(--ui-scale));
    font-variant-numeric: tabular-nums;
    background: var(--raised);
    color: var(--text);
    border-radius: 4px;
    white-space: nowrap;
  }
</style>
