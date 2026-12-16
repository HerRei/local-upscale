<script lang="ts">
  /**
   * Shared top-corner viewer labels: either one top-left chip (`single`) or a top-left /
   * top-right pair (`left` and `right`, with optional slot badges for Compare).
   */
  export let left = '';
  export let right = '';
  export let leftBadge = '';
  export let rightBadge = '';
  export let single = '';
  export let compare = false;
  export let compact = false;
  export let top: number | undefined = undefined;
  export let leftOffset: number | undefined = undefined;
  export let rightOffset: number | undefined = undefined;

  $: pairStyle = [
    top !== undefined ? `top:${top}px` : '',
    leftOffset !== undefined ? `left:${leftOffset}px` : '',
    rightOffset !== undefined ? `right:${rightOffset}px` : '',
  ]
    .filter(Boolean)
    .join(';');
</script>

{#if single}
  <span class="original-chip" class:compact role="status" title={single}>{single}</span>
{:else if left || right}
  <div
    class="divider-labels"
    class:compare-corner-labels={compare}
    class:compact
    style={pairStyle || undefined}
  >
    <span class:original-chip={compare} class:side={compare} title={left}>
      {#if leftBadge}<b class="slot-number">{leftBadge}</b>{/if}{left}
    </span><span
      class:original-chip={compare}
      class:side={compare}
      class:right={compare}
      title={right}
    >
      {#if rightBadge}<b class="slot-number">{rightBadge}</b>{/if}{right}
    </span>
  </div>
{/if}
