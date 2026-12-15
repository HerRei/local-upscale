<script lang="ts">
  import { tick } from 'svelte';
  import { formatBytes } from './lib/format';
  import { quantBlurb, type SizeLine } from './lib/families';

  /** The family's members, smallest download first. */
  export let lines: SizeLine[];
  /** The model the details show. */
  export let current: string;
  /** The single recommended size for this computer, or undefined when none fits. */
  export let recommendedId: string | undefined = undefined;
  /** Admitted alternative named when no size in this family fits right now. */
  export let alternative = '';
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

  let expanded = false;
  let containerEl: HTMLDivElement | undefined;
  let listEl: HTMLUListElement | undefined;
  let lastFamilyKey = '';

  $: familyKey = lines.map((line) => line.model_id).join('|');
  $: if (familyKey !== lastFamilyKey) {
    lastFamilyKey = familyKey;
    expanded = false;
  }

  $: isQuant =
    lines[0]?.kind === 'edit' ||
    lines[0]?.kind === 'video' ||
    lines[0]?.kind === 'reflection' ||
    lines[0]?.kind === 'photo_bundle';
  $: compactBoxes = lines.length > 4;

  const isBlocked = (line: SizeLine): boolean =>
    line.fit === 'too_heavy' || line.fit === 'unavailable';

  $: allBlocked = lines.length > 0 && lines.every(isBlocked);
  $: validRecommendedId =
    recommendedId && lines.some((line) => line.model_id === recommendedId && !isBlocked(line))
      ? recommendedId
      : undefined;
  $: currentLine =
    lines.find((line) => line.model_id === current) ??
    (validRecommendedId ? lines.find((line) => line.model_id === validRecommendedId) : undefined) ??
    lines[0];
  $: showingUserChoice = Boolean(
    validRecommendedId &&
    currentLine &&
    currentLine.model_id !== validRecommendedId &&
    !isBlocked(currentLine),
  );

  function transferText(line: SizeLine): string {
    if (line.installed) return 'Installed';
    if (line.missingBytes !== undefined && line.missingBytes > 0) {
      return `Download ${formatBytes(line.missingBytes)}`;
    }
    return formatBytes(line.download);
  }

  // The right end of a box is the blocked/fit reason when not `runs`, else the time. Computed here,
  // not in the template, so a time that arrives later redraws the box.
  $: items = lines.map((line) => {
    const blocked = isBlocked(line);
    const fit = blocked ? line.blockedReason || FIT_TEXT[line.fit] : FIT_TEXT[line.fit];
    const end = fit ? { text: fit, spoken: fit.toLowerCase() } : timeOf(line);
    const blurb = quantBlurb(line);
    const recommended = Boolean(validRecommendedId && line.model_id === validRecommendedId);
    const userChoice = Boolean(showingUserChoice && line.model_id === current);
    const transfer = transferText(line);
    const name = [
      line.variant,
      line.tag,
      transfer,
      line.need,
      recommended ? 'Recommended for this computer' : userChoice ? 'Your choice' : '',
      end?.spoken,
      line.model_id === current ? 'shown' : '',
    ]
      .filter(Boolean)
      .join(', ');
    return {
      line,
      end,
      note: Boolean(fit),
      blocked,
      recommended,
      userChoice,
      transfer,
      blurb,
      name,
    };
  });

  $: visibleItems =
    expanded || lines.length <= 1
      ? items
      : items.filter((item) => item.line.model_id === currentLine?.model_id);

  async function pickSize(modelId: string): Promise<void> {
    const keepFocus = Boolean(
      containerEl && document.activeElement && containerEl.contains(document.activeElement),
    );
    select(modelId);
    await tick();
    if (keepFocus) {
      const target =
        listEl?.querySelector<HTMLButtonElement>('button.size-box[aria-current="true"]') ??
        listEl?.querySelector<HTMLButtonElement>('button.size-box');
      target?.focus();
    }
  }
</script>

<div
  bind:this={containerEl}
  class="sizes"
  class:quant-callout={isQuant}
  class:compact-boxes={compactBoxes}
>
  <div class="sizes-bar">
    <div class="list-head sizes-head" id="sizes-heading">Sizes of this model</div>
    <span class="sizes-actions">
      {#if showingUserChoice && validRecommendedId}
        <button
          type="button"
          class="link-button sizes-reset"
          on:click={() => void pickSize(validRecommendedId)}>Use recommended</button
        >
      {/if}
      {#if lines.length > 1}
        <button
          type="button"
          class="link-button sizes-toggle"
          aria-expanded={expanded}
          on:click={() => (expanded = !expanded)}>{expanded ? 'Fewer sizes' : 'More sizes'}</button
        >
      {/if}
    </span>
  </div>
  <ul bind:this={listEl} class="size-boxes" role="list" aria-labelledby="sizes-heading">
    {#each visibleItems as { line, end, note, blocked, recommended, userChoice, transfer, blurb, name } (line.model_id)}
      {@const active = line.model_id === current}
      <li>
        <button
          type="button"
          class="size-box"
          class:active
          class:heavy={blocked}
          aria-current={active ? 'true' : undefined}
          aria-label={name}
          on:click={() => void pickSize(line.model_id)}
        >
          <span class="size-box-top">
            <span class="size-box-title">
              <i aria-hidden="true" class:on={active}></i>
              <span class="size-variant">{line.variant}</span>
              <span class="size-tag">{line.tag}</span>
            </span>
            <span class="size-box-right">
              <span class="size-download">{transfer}</span>
            </span>
          </span>
          {#if recommended}
            <span class="size-box-badge recommended">Recommended for this computer</span>
          {:else if userChoice}
            <span class="size-box-badge choice">Your choice</span>
          {/if}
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
  {#if allBlocked}
    <p class="sizes-empty-note">
      {alternative ? `No size fits right now. Use ${alternative}.` : 'No size fits right now.'}
    </p>
  {/if}
</div>
