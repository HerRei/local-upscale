<script lang="ts">
  /**
   * Shared split-comparison divider: 28 px interactive hit strip over the full line height,
   * drawing a 2 px centred hairline rule and a round handle.
   */
  export let x: number;
  export let top: number;
  export let bottom: number;
  export let handleY: number;
  export let percent: number;
  export let ariaLabel: string;
  export let ariaValuetext: string;
  export let hidden = false;
  export let compact = false;
  export let onKeyDown: (event: KeyboardEvent) => void;
  /** Optional direct pointer handlers; when omitted, pointer events bubble to the parent stage. */
  export let onPointerDown: ((event: PointerEvent) => void) | undefined = undefined;
  export let onPointerMove: ((event: PointerEvent) => void) | undefined = undefined;
  export let onPointerUp: ((event: PointerEvent) => void) | undefined = undefined;

  function handlePointerDown(event: PointerEvent): void {
    if (!onPointerDown) return;
    event.stopPropagation();
    onPointerDown(event);
  }

  function handlePointerMove(event: PointerEvent): void {
    if (!onPointerMove) return;
    event.stopPropagation();
    onPointerMove(event);
  }

  function handlePointerUp(event: PointerEvent): void {
    if (!onPointerUp) return;
    event.stopPropagation();
    onPointerUp(event);
  }
</script>

<div
  class="compare-line"
  class:held={hidden}
  class:compact
  role="slider"
  tabindex={hidden ? -1 : 0}
  aria-hidden={hidden}
  aria-label={ariaLabel}
  aria-valuemin="0"
  aria-valuemax="100"
  aria-valuenow={percent}
  aria-valuetext={ariaValuetext}
  style={`left:${x}px;top:${top}px;height:${Math.max(0, bottom - top)}px;--handle-top:${handleY - top}px`}
  on:pointerdown={handlePointerDown}
  on:pointermove={handlePointerMove}
  on:pointerup={handlePointerUp}
  on:pointercancel={handlePointerUp}
  on:keydown={onKeyDown}
>
  <i class="compare-line-rule" aria-hidden="true"></i>
  <span class="compare-handle" aria-hidden="true">↔</span>
</div>
