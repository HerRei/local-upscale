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
    over_gpu: 'Larger than this GPU',
    too_heavy: 'Too heavy',
    unavailable: 'Unavailable',
  };

  function quantBlurb(line: SizeLine): string {
    const rawTag = line.tag.toLowerCase();
    const combined = `${rawTag} ${line.variant}`.toLowerCase();
    if (line.kind === 'photo_bundle') {
      if (/\bq8\b|q8_/.test(rawTag)) {
        return '8-bit quantized weights; fits 16 GB Macs and 10 GB GPUs with near-identical detail.';
      }
      if (/bf16|fp16/.test(rawTag)) {
        return 'Full 16-bit BF16 weights; original precision for 24+ GB Macs and 16+ GB GPUs.';
      }
    }
    if (line.kind === 'edit' || line.kind === 'reflection') {
      if (/q2_k\s*mix/.test(rawTag)) {
        return 'Mixed 2-bit; smallest download & lowest memory, softens fine detail.';
      }
      if (/\bq2\b|q2_/.test(rawTag)) {
        return '2-bit compact; fits 16 GB machines with slightly softer fine detail.';
      }
      if (/\bq3\b|q3_/.test(rawTag)) {
        return '3-bit compact; sharper than Q2 with moderate memory use.';
      }
      if (/\bq4\b|q4_/.test(rawTag)) {
        return '4-bit balanced; best everyday trade-off of size, speed, and edit detail.';
      }
      if (/\bq5\b|q5_/.test(rawTag)) {
        return '5-bit sharper; closer to full fidelity with a larger download.';
      }
      if (/\bq6\b|q6_/.test(rawTag)) {
        return '6-bit high detail; near-lossless edit fidelity on higher-memory machines.';
      }
      if (/\bq8\b|q8_|bf16|fp8/.test(rawTag)) {
        return '8-bit full detail; closest to original weights, largest download.';
      }
      if (/compact|small/.test(combined)) {
        return 'Smaller download & lower memory; slight loss in fine detail.';
      }
      if (/balanced/.test(combined)) {
        return 'Good balance of download size, speed, and edit detail.';
      }
      if (/high detail|full detail/.test(combined)) {
        return 'Highest fidelity, closest to original weights; largest download.';
      }
    }
    if (line.kind === 'video') {
      if (/sharp/.test(combined)) {
        return 'Crisper 4-bit Sharp tuning for stronger fine edge detail.';
      }
      if (/7b.*\bq4\b/.test(combined)) {
        return 'Standard 4-bit 7B weights; smoother grain and natural texture.';
      }
      if (/q4/.test(combined)) {
        return 'Compact 4-bit weights; smallest download and lowest memory.';
      }
      if (/fp8/.test(combined)) {
        return '8-bit FP8 weights; mid-size download for higher-memory GPUs.';
      }
      if (/bf16|fp16|full/.test(combined)) {
        return 'Full 16-bit weights; largest download.';
      }
    }
    return '';
  }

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
