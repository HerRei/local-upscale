<script lang="ts">
  /**
   * The one progress line: 2 px, square ends. `value` is a fraction from 0 to 1; leave it out
   * (or pass null) for a segment that travels along the track. Never the native progress
   * element: the three web views draw it three ways.
   */
  interface Props {
    value?: number | null;
    label: string;
    /** Spoken instead of the bare percentage, e.g. "50%, 1 MB of 2 MB". */
    valueText?: string;
    /** `top` or `bottom` pins the line to that edge of its positioned parent. */
    edge?: 'top' | 'bottom';
    /** One moving sheen over the filled part. Only the status bar's queue line has it. */
    sheen?: boolean;
    /** Space above the line, any CSS length. */
    gap?: string;
    class?: string;
  }
  let {
    value = null,
    label,
    valueText,
    edge,
    sheen = false,
    gap,
    class: extra = '',
  }: Props = $props();

  const fraction = $derived(
    value === null || value === undefined
      ? null
      : Number.isFinite(value)
        ? Math.min(1, Math.max(0, value))
        : 0,
  );
  const percent = $derived(fraction === null ? null : fraction * 100);
</script>

<div
  class={['progress-line', edge && `edge-${edge}`, fraction === null && 'indeterminate', extra]}
  role="progressbar"
  aria-label={label}
  aria-valuemin="0"
  aria-valuemax="100"
  aria-valuenow={percent === null ? undefined : Math.round(percent)}
  aria-valuetext={valueText}
  style:margin-top={gap}
>
  <i style={fraction === null ? undefined : `transform: scaleX(${fraction})`}></i>
  {#if sheen && fraction !== null}
    <b class="sheen" aria-hidden="true" style:clip-path={`inset(0 ${100 - percent!}% 0 0)`}></b>
  {/if}
</div>

<style>
  .progress-line {
    position: relative;
    display: block;
    width: 100%;
    height: 2px;
    overflow: hidden;
    background: var(--border);
  }
  .edge-top {
    position: absolute;
    left: 0;
    right: 0;
    top: -2px;
    width: auto;
  }
  .edge-bottom {
    position: absolute;
    left: 0;
    right: 0;
    bottom: 0;
    width: auto;
  }
  :global([data-contrast='high']) .progress-line {
    background: var(--divider);
  }
  /* Only transform and opacity move. The fill scales from the left. */
  i {
    display: block;
    width: 100%;
    height: 100%;
    background: var(--accent-hi);
    transform-origin: left;
    transition: transform var(--dur-2) linear;
  }
  /* One sheen over the filled part, as wide as the whole line, moved by transform. */
  .sheen {
    position: absolute;
    inset: 0;
    background: linear-gradient(
      100deg,
      transparent 40%,
      var(--row-progress-sheen) 50%,
      transparent 60%
    );
    animation: progress-shine 1.6s linear infinite;
  }
  .indeterminate i {
    width: 30%;
    transform: none;
    transition: none;
    animation: progress-travel 1.6s linear infinite;
  }
  .indeterminate:dir(rtl) i {
    animation-direction: reverse;
  }
  @keyframes -global-progress-shine {
    from {
      transform: translateX(-100%);
    }
    to {
      transform: translateX(100%);
    }
  }
  @keyframes progress-travel {
    from {
      transform: translateX(-100%);
    }
    to {
      transform: translateX(333.34%);
    }
  }
  @keyframes progress-fade {
    0%,
    100% {
      opacity: 0.45;
    }
    50% {
      opacity: 1;
    }
  }
  @media (prefers-reduced-motion: reduce) {
    i {
      transition: none;
    }
    .sheen {
      display: none;
    }
    .indeterminate i {
      width: 100%;
      animation: progress-fade 1.6s linear infinite;
    }
  }
  @media (forced-colors: active) {
    i {
      forced-color-adjust: none;
      background: Highlight;
    }
  }
</style>
