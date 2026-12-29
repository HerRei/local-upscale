<script lang="ts">
  import { tick } from 'svelte';
  import HelpTip from './HelpTip.svelte';
  import { formatBytes } from './lib/format';
  import { quantBlurb, type SizeLine } from './lib/families';
  import { activeLocale, t } from './lib/i18n';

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

  $: fitText = {
    heavy: $t('modelSizes.fit.heavy'),
    over_gpu: $t('modelSizes.fit.overGpu'),
    too_heavy: $t('modelSizes.fit.tooHeavy'),
    unavailable: $t('performance.v3.unavailable'),
  } as Record<string, string>;
  $: fmtBytes = (bytes: number) => formatBytes(bytes, undefined, $activeLocale);

  let containerEl: HTMLDivElement | undefined;
  let listEl: HTMLUListElement | undefined;

  $: isQuant =
    lines[0]?.kind === 'edit' ||
    lines[0]?.kind === 'video' ||
    lines[0]?.kind === 'reflection' ||
    (lines[0]?.kind === 'photo_bundle' && lines.some((line) => Boolean(quantBlurb(line, $t))));
  $: compactBoxes = lines.length > 4;

  const isBlocked = (line: SizeLine): boolean =>
    line.fit === 'too_heavy' || line.fit === 'unavailable';

  /** True when a blocked tag repeats a GB minimum already stated in `line.need` (and isn't about free memory). */
  function repeatsNeedMemory(need: string, reason: string): boolean {
    if (!need || !reason) return false;
    if (/\b(?:free|frei|available|verfügbar)\b/i.test(reason)) return false;
    const needNums = new Set([...need.matchAll(/(\d+)\s*GB/gi)].map((m) => m[1]));
    if (needNums.size === 0) return false;
    return [...reason.matchAll(/(\d+)\s*GB/gi)].some((m) => needNums.has(m[1]));
  }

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

  $: transferText = (line: SizeLine): string => {
    if (line.installed) return $t('engine.meta.installed');
    if (line.missingBytes !== undefined && line.missingBytes > 0) {
      return $t('modelLibrary.action.downloadSize', { size: fmtBytes(line.missingBytes) });
    }
    return fmtBytes(line.download);
  };

  // When a size cannot run on this computer and is not installed, show the status on the top right
  // instead of the download size (avoiding duplicate memory numbers when `line.need` states the same).
  // Otherwise, the right end of the meta row holds the fit note or the time estimate.
  $: items = lines.map((line) => {
    const blocked = isBlocked(line);
    const rawFit = blocked ? line.blockedReason || fitText[line.fit] : fitText[line.fit];
    const fit =
      blocked && rawFit && repeatsNeedMemory(line.need, rawFit)
        ? $t('modelSizes.fit.notEnoughMemory')
        : rawFit;
    const statusOnRight = Boolean(blocked && !line.installed && fit);
    const transfer = statusOnRight ? fit! : transferText(line);
    const end = statusOnRight
      ? undefined
      : fit
        ? { text: fit, spoken: fit.toLowerCase() }
        : timeOf(line);
    const blurb = quantBlurb(line, $t);
    const recommended = Boolean(validRecommendedId && line.model_id === validRecommendedId);
    const userChoice = Boolean(showingUserChoice && line.model_id === current);
    const active = line.model_id === current;
    const name = [
      line.variant,
      line.tag,
      transfer,
      line.need,
      recommended
        ? $t('modelSizes.badge.recommended')
        : userChoice
          ? $t('modelSizes.badge.yourChoice')
          : '',
      active ? line.localNote : '',
      end?.spoken,
      active ? $t('modelSizes.aria.shown') : '',
    ]
      .filter(Boolean)
      .join(', ');
    return {
      line,
      end,
      note: Boolean(fit),
      statusOnRight,
      blocked,
      recommended,
      userChoice,
      transfer,
      blurb,
      name,
    };
  });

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
    <!-- Every size is listed (GUI check 18 Dec, item 7b); the ? says what a size is. -->
    <div class="sizes-title">
      <div class="list-head sizes-head" id="sizes-heading">{$t('modelSizes.heading')}</div>
      {#if isQuant}<HelpTip label={$t('modelSizes.heading')} text={$t('modelSizes.tip')} />{/if}
    </div>
    <span class="sizes-actions">
      {#if showingUserChoice && validRecommendedId}
        <button
          type="button"
          class="link-button sizes-reset"
          on:click={() => void pickSize(validRecommendedId)}
        >
          {$t('modelSizes.action.useRecommended')}
        </button>
      {/if}
    </span>
  </div>
  <ul bind:this={listEl} class="size-boxes" role="list" aria-labelledby="sizes-heading">
    {#each items as { line, end, note, statusOnRight, blocked, recommended, userChoice, transfer, blurb, name } (line.model_id)}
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
              <span class="size-tag" title={line.tag}>{line.tag}</span>
            </span>
            <span class="size-box-right">
              <span
                class={statusOnRight ? 'size-status note' : 'size-download'}
                title={statusOnRight ? transfer : undefined}
              >
                {transfer}
              </span>
            </span>
          </span>
          {#if recommended}
            <span class="size-box-badge recommended">{$t('modelSizes.badge.recommended')}</span>
          {:else if userChoice}
            <span class="size-box-badge choice">{$t('modelSizes.badge.yourChoice')}</span>
          {/if}
          {#if blurb && active}
            <span class="size-box-blurb">{blurb}</span>
          {/if}
          {#if line.localNote && active}
            <span class="size-box-local-note">{line.localNote}</span>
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
      {alternative
        ? $t('modelSizes.emptyWithAlternative', { alternative })
        : $t('modelSizes.empty')}
    </p>
  {/if}
</div>
