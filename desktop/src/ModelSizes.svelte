<script lang="ts">
  import { formatBytes } from './lib/format';
  import type { SizeLine } from './lib/families';

  /** The family's members, smallest download first. */
  export let lines: SizeLine[];
  /** The model the details show. */
  export let current: string;
  /** The time of a size, for the right end of its line. */
  export let timeOf: (line: SizeLine) => { text: string; spoken: string } | undefined = () =>
    undefined;
  export let select: (modelId: string) => void;

  const FIT_TEXT: Record<string, string> = {
    heavy: 'Heavy here',
    too_heavy: 'Too heavy',
    unavailable: 'Unavailable',
  };

  // The right end of a line is the fit when it is not `runs`, else the time. Computed here, not
  // in the template, so a time that arrives later redraws the line.
  $: items = lines.map((line) => {
    const fit = FIT_TEXT[line.fit];
    const end = fit ? { text: fit, spoken: fit.toLowerCase() } : timeOf(line);
    const name = [
      line.variant,
      line.tag,
      formatBytes(line.download),
      line.need,
      end?.spoken,
      line.model_id === current ? 'shown' : '',
    ]
      .filter(Boolean)
      .join(', ');
    return { line, end, note: Boolean(fit), name };
  });
</script>

<div class="sizes">
  <div class="list-head sizes-head" id="sizes-heading">Sizes of this model</div>
  <ul aria-labelledby="sizes-heading">
    {#each items as { line, end, note, name } (line.model_id)}
      <li>
        <button
          type="button"
          class="size-line"
          aria-current={line.model_id === current ? 'true' : undefined}
          aria-label={name}
          on:click={() => select(line.model_id)}
        >
          <i aria-hidden="true" class:on={line.model_id === current}></i>
          <span class="size-variant">{line.variant}</span>
          <span class="size-tag">{line.tag}</span>
          <span class="size-download">{formatBytes(line.download)}</span>
          <span class="size-need">{line.need}</span>
          <span class="size-end" class:note>{end?.text ?? ''}</span>
        </button>
      </li>
    {/each}
  </ul>
</div>
