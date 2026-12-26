<script lang="ts">
  export type IconName =
    | 'image'
    | 'video'
    | 'play'
    | 'check'
    | 'more'
    | 'close'
    | 'chevron-up'
    | 'chevron-down'
    | 'chevron-right'
    | 'alert'
    | 'grip'
    | 'trash';

  interface Props {
    name: IconName;
    size?: 12 | 16 | 20;
    class?: string;
  }

  let { name, size = 16, class: extra = '' }: Props = $props();

  const strokeWidth = $derived(size === 12 ? 1.25 : 1.5);
</script>

<svg
  class={['ui-icon', extra]}
  xmlns="http://www.w3.org/2000/svg"
  width={size}
  height={size}
  viewBox="0 0 24 24"
  fill="none"
  stroke="currentColor"
  stroke-width={strokeWidth}
  stroke-linecap="round"
  stroke-linejoin="round"
  aria-hidden="true"
  focusable="false"
>
  {#if name === 'image'}
    <rect x="3" y="4" width="18" height="16" rx="2" vector-effect="non-scaling-stroke" />
    <circle cx="9" cy="10" r="1.5" vector-effect="non-scaling-stroke" />
    <path d="m21 16-5-5L5 20" vector-effect="non-scaling-stroke" />
  {:else if name === 'video'}
    <rect x="3" y="5" width="14" height="14" rx="2" vector-effect="non-scaling-stroke" />
    <path d="m17 10 4-2.5v9L17 14" vector-effect="non-scaling-stroke" />
  {:else if name === 'play'}
    <polygon
      points="8 6 19 12 8 18 8 6"
      fill="currentColor"
      stroke="currentColor"
      vector-effect="non-scaling-stroke"
    />
  {:else if name === 'check'}
    <path d="M5 12.5 10 17.5 19 7" vector-effect="non-scaling-stroke" />
  {:else if name === 'more'}
    <circle cx="5" cy="12" r="1.5" fill="currentColor" stroke="none" />
    <circle cx="12" cy="12" r="1.5" fill="currentColor" stroke="none" />
    <circle cx="19" cy="12" r="1.5" fill="currentColor" stroke="none" />
  {:else if name === 'close'}
    <path d="M18 6 6 18M6 6l12 12" vector-effect="non-scaling-stroke" />
  {:else if name === 'chevron-up'}
    <path d="m18 15-6-6-6 6" vector-effect="non-scaling-stroke" />
  {:else if name === 'chevron-down'}
    <path d="m6 9 6 6 6-6" vector-effect="non-scaling-stroke" />
  {:else if name === 'chevron-right'}
    <path d="m9 6 6 6-6 6" vector-effect="non-scaling-stroke" />
  {:else if name === 'alert'}
    <circle cx="12" cy="12" r="9" vector-effect="non-scaling-stroke" />
    <path d="M12 8v5M12 16h.01" vector-effect="non-scaling-stroke" />
  {:else if name === 'grip'}
    <circle cx="9" cy="6" r="1.5" fill="currentColor" stroke="none" />
    <circle cx="15" cy="6" r="1.5" fill="currentColor" stroke="none" />
    <circle cx="9" cy="12" r="1.5" fill="currentColor" stroke="none" />
    <circle cx="15" cy="12" r="1.5" fill="currentColor" stroke="none" />
    <circle cx="9" cy="18" r="1.5" fill="currentColor" stroke="none" />
    <circle cx="15" cy="18" r="1.5" fill="currentColor" stroke="none" />
  {:else if name === 'trash'}
    <path d="M3 6h18" vector-effect="non-scaling-stroke" />
    <path d="M8 6V4a1 1 0 0 1 1-1h6a1 1 0 0 1 1 1v2" vector-effect="non-scaling-stroke" />
    <path d="M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6" vector-effect="non-scaling-stroke" />
    <path d="M10 11v6M14 11v6" vector-effect="non-scaling-stroke" />
  {/if}
</svg>

<style>
  .ui-icon {
    display: block;
    flex: none;
  }
</style>
