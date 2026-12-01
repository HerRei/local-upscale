<script lang="ts">
  /*
   * The bar of the section preview of a video, docked at the top of the viewer like the bar of the
   * preview on a photo. It holds no state of its own: the range comes in as a prop and the close
   * control goes out as a callback.
   */
  import HelpTip from './HelpTip.svelte';
  import { sectionLabel, type SectionRange } from './lib/videoSection';

  export let range: SectionRange;
  export let onClose: () => void = () => {};

  const TIP =
    'Runs everything the panel is set to on a short part of the video, so you can judge it before the whole job. Move to a frame and press I for the start and O for the end, or drag the ends of the marked part of the timeline. The result plays beside the original and loops. Out of date means it was made with earlier settings. Start always processes the whole video. The preview closes when you start the job, open another file or press Esc.';
</script>

<div
  class="patch-bar section-bar"
  role="group"
  aria-label="Preview section"
  on:pointerdown|stopPropagation
  on:wheel|stopPropagation
>
  <div class="patch-bar-line">
    <span class="section-range">{sectionLabel(range)}</span>
    <span class="patch-bar-end">
      <HelpTip label="Preview section" text={TIP} />
      <button
        type="button"
        class="patch-bar-close"
        aria-label="Close preview"
        title="Close (Esc)"
        on:click={onClose}>✕</button
      >
    </span>
  </div>
</div>
