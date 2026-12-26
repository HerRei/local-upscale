<script lang="ts">
  import { t } from './lib/i18n';
  import { backgroundLabel, nextBackground, type ViewerBackground } from './lib/viewerBackground';
  export let value: ViewerBackground = 'checker';
  export let set: (value: ViewerBackground) => void = () => {};
  $: next = nextBackground(value);
</script>

<button
  type="button"
  class="bg-switch"
  aria-label={$t('viewer.background.aria', { label: backgroundLabel(value, $t) })}
  title={$t('viewer.background.title', {
    label: backgroundLabel(value, $t),
    next: backgroundLabel(next, $t),
  })}
  on:click={() => set(next)}
>
  <i class="bg-swatch" data-bg={value} aria-hidden="true"></i>
</button>
