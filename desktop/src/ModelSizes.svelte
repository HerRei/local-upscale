<script lang="ts">
  import { formatBytes } from './lib/format';
  import { quantBlurb, type SizeLine } from './lib/families';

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
    over_gpu: 'Larger than this GPU',
    too_heavy: 'Too heavy',
    unavailable: 'Unavailable',
  };

  $: isQuant =
    lines[0]?.kind === 'edit' ||
    lines[0]?.kind === 'video' ||
    lines[0]?.kind === 'reflection' ||
    lines[0]?.kind === 'photo_bundle';
  $: compactBoxes = lines.length > 4;

  // The right end of a box is the fit when it is not `runs`, else the time. Computed here, not
  // in the template, so a time that arrives later redraws the box.
  $: items = lines.map((line) => {
    const fit = FIT_TEXT[line.fit];
    const end = fit ? { text: fit, spoken: fit.toLowerCase() } : timeOf(line);
    const blurb = quantBlurb(line);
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
    return { line, end, note: Boolean(fit), blurb, name };
  });
</script>

<div class="sizes" class:quant-callout={isQuant} class:compact-boxes={compactBoxes}>
  <div class="sizes-bar">
    <div class="list-head sizes-head" id="sizes-heading">
      {isQuant ? 'Quantisations' : 'Sizes of this model'}
    </div>
    <span class="sizes-hint" aria-hidden="true">
      {isQuant ? `Choose 1 of ${lines.length}` : `${lines.length} sizes`}
    </span>
  </div>
  <ul class="size-boxes" role="list" aria-labelledby="sizes-heading">
    {#each items as { line, end, note, blurb, name } (line.model_id)}
      {@const active = line.model_id === current}
      <li>
        <button
          type="button"
          class="size-box"
          class:active
          class:heavy={line.fit === 'too_heavy' || line.fit === 'unavailable'}
          aria-current={active ? 'true' : undefined}
          aria-label={name}
          on:click={() => select(line.model_id)}
        >
          <span class="size-box-top">
            <span class="size-box-title">
              <i aria-hidden="true" class:on={active}></i>
              <span class="size-variant">{line.variant}</span>
              <span class="size-tag">{line.tag}</span>
            </span>
            <span class="size-box-right">
              <span class="size-download">{formatBytes(line.download)}</span>
            </span>
          </span>
          {#if blurb && active}
            <span class="size-box-blurb">{blurb}</span>
          {/if}
          {#if line.need || end?.text}
            <span class="size-box-meta">
              <span class="size-need">{line.need}</span>
              {#if end?.text}<span class="size-end" class:note>{end.text}</span>{/if}
            </span>
          {/if}
        </button>
      </li>
    {/each}
  </ul>
</div>
