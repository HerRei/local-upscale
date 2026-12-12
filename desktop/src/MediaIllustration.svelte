<script lang="ts">
  export let active = false;
  export let still = false;
  export let playBadge = true;
</script>

<div class="media-illustration" class:active class:still aria-hidden="true">
  <div class="halo"></div>
  <svg viewBox="0 0 280 180" focusable="false">
    <g class="back-frame">
      <rect x="69" y="29" width="148" height="102" rx="4" />
      <path d="M85 43h10m12 0h10m12 0h10m12 0h10m12 0h10m12 0h6" />
    </g>
    <g class="picture-frame">
      <rect class="picture" x="50" y="45" width="164" height="110" rx="4" />
      <path class="mountain" d="M63 135l36-40 27 26 21-20 54 40H63z" />
      <path class="ridge" d="M63 135l36-40 27 26 21-20 54 40" />
      <g class="sun-group">
        <circle class="sun-glow" cx="172" cy="77" r="16" />
        <circle class="sun" cx="172" cy="77" r="10" />
      </g>
      <path class="scan" d="M64 59v82" />
      <rect class="sheen" x="50" y="45" width="164" height="110" rx="4" />
    </g>
    {#if playBadge}
      <g class="play">
        <circle class="play-ring" cx="213" cy="134" r="24" />
        <circle cx="213" cy="134" r="24" />
        <path class="play-mark" d="M208 124v20l15-10z" />
      </g>
    {/if}
    <g class="pixels">
      <rect class="pixel-a" x="35" y="74" width="6" height="6" rx="0" />
      <rect class="pixel-b" x="231" y="63" width="9" height="9" rx="0" />
      <rect class="pixel-c" x="91" y="166" width="5" height="5" rx="0" />
    </g>
    <path class="spark" d="M231 25v12m-6-6h12" />
  </svg>
</div>

<style>
  .media-illustration {
    position: relative;
    width: min(280px, 65vw);
    margin: 0 auto 18px;
  }
  svg {
    position: relative;
    display: block;
    width: 100%;
    overflow: visible;
  }
  .halo {
    position: absolute;
    inset: 10% 2%;
    border-radius: 50%;
    background: radial-gradient(ellipse, var(--illustration-halo), transparent 68%);
  }
  .back-frame {
    transform: rotate(8deg);
    transform-origin: 140px 80px;
  }
  .back-frame rect {
    fill: var(--illustration-back-fill);
    stroke: var(--illustration-back-stroke);
  }
  .back-frame path {
    stroke: var(--illustration-back-detail);
    stroke-width: 3;
    stroke-linecap: round;
  }
  .picture {
    fill: var(--illustration-frame-fill);
    stroke: var(--illustration-frame-stroke);
    stroke-width: 1.5;
  }
  .mountain {
    fill: var(--illustration-mountain);
  }
  .ridge {
    fill: none;
    stroke: var(--illustration-ridge);
    stroke-width: 2;
    stroke-linejoin: round;
  }
  .sun {
    fill: var(--illustration-sun);
  }
  .sun-glow {
    fill: var(--illustration-sun);
    opacity: 0.18;
    transform-origin: 172px 77px;
  }
  .sheen {
    fill: var(--illustration-highlight);
    opacity: 0;
    transform-origin: 132px 100px;
  }
  .play {
    transform-origin: 213px 134px;
  }
  .play circle:not(.play-ring) {
    fill: var(--illustration-play-fill);
    stroke: var(--illustration-play-stroke);
    stroke-width: 1.5;
  }
  .play-ring {
    fill: none;
    stroke: var(--illustration-play-ring);
    stroke-width: 1.5;
    opacity: 0;
    transform-origin: 213px 134px;
  }
  .play-mark {
    fill: var(--illustration-highlight);
  }
  .pixels rect {
    fill: var(--illustration-pixel);
  }
  .spark {
    stroke: var(--illustration-spark);
    stroke-width: 2;
    stroke-linecap: round;
    transform-origin: 231px 31px;
  }
  .scan {
    opacity: 0;
    stroke: var(--overlay-text);
    stroke-width: 2;
  }
  /* Nothing moves while the window is idle: the picture is still. Only the working view, which
     says that something is happening, animates. */
  .active .halo {
    animation: halo 7s ease-in-out infinite;
  }
  .active .back-frame {
    animation: back-float 7s ease-in-out infinite;
  }
  .active .picture-frame {
    animation: float 6s ease-in-out infinite;
  }
  .active .sun-glow {
    animation: glow 4s ease-in-out infinite;
  }
  .active .sheen {
    animation: sheen 9s ease-in-out infinite;
  }
  .active .play {
    animation: play-float 5s ease-in-out infinite;
  }
  .active .play-ring {
    animation: ring 5s ease-out infinite;
  }
  .active .pixel-a {
    animation:
      drift 1.6s ease-in-out infinite,
      breathe 1.6s ease-in-out infinite;
  }
  .active .pixel-b {
    animation:
      drift 1.6s ease-in-out -2s infinite,
      breathe 1.6s ease-in-out -1s infinite;
  }
  .active .pixel-c {
    animation:
      drift 1.6s ease-in-out -4s infinite,
      breathe 1.6s ease-in-out -3s infinite;
  }
  .active .spark {
    animation: twinkle 4.5s ease-in-out infinite;
  }
  .active .scan {
    animation: scan 2.4s ease-in-out infinite;
  }
  .still * {
    animation: none !important;
  }
  @keyframes float {
    50% {
      transform: translateY(-4px);
    }
  }
  @keyframes back-float {
    50% {
      transform: rotate(9.5deg) translateY(3px);
    }
  }
  @keyframes play-float {
    50% {
      transform: translateY(3px) scale(1.03);
    }
  }
  @keyframes ring {
    0%,
    55% {
      opacity: 0;
      transform: scale(1);
    }
    65% {
      opacity: 0.7;
    }
    100% {
      opacity: 0;
      transform: scale(1.55);
    }
  }
  @keyframes glow {
    50% {
      opacity: 0.42;
      transform: scale(1.25);
    }
  }
  @keyframes halo {
    50% {
      opacity: 0.55;
      transform: scale(1.06);
    }
  }
  @keyframes breathe {
    50% {
      opacity: 0.35;
    }
  }
  @keyframes drift {
    50% {
      transform: translateY(-5px);
    }
  }
  @keyframes twinkle {
    0%,
    100% {
      opacity: 0.45;
      transform: rotate(0deg) scale(0.85);
    }
    50% {
      opacity: 1;
      transform: rotate(90deg) scale(1.1);
    }
  }
  @keyframes sheen {
    0%,
    70% {
      opacity: 0;
      transform: translateX(-90px) skewX(-18deg);
    }
    80% {
      opacity: 0.08;
    }
    100% {
      opacity: 0;
      transform: translateX(120px) skewX(-18deg);
    }
  }
  @keyframes scan {
    0%,
    62% {
      opacity: 0;
      transform: translateX(0);
    }
    70%,
    88% {
      opacity: 0.8;
    }
    100% {
      opacity: 0;
      transform: translateX(135px);
    }
  }
  @media (prefers-reduced-motion: reduce) {
    * {
      animation: none !important;
    }
    .active .scan {
      opacity: 0.5;
      transform: translateX(65px);
    }
  }
</style>
