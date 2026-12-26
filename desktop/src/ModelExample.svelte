<script lang="ts">
  import { onMount } from 'svelte';
  import CornerLabels from './CornerLabels.svelte';
  import SplitHandle from './SplitHandle.svelte';
  import { comparisonFromKey, comparisonFromPointer } from './lib/comparison';
  import {
    exampleUrl,
    exampleVariantLabel,
    sharedCount,
    type ExamplePair,
    type ExamplePartner,
    type ModelExampleEntry,
  } from './lib/examples';
  import { activeLocale, formatNumber, t } from './lib/i18n';

  export let example: ModelExampleEntry;
  /** The caption's text, made by the caller from the model and the fix. */
  export let caption: string;
  /** Name of the shown model for the result segment and corner label; falls back to "Result". */
  export let modelLabel = '';
  /** The other picture of the family (or the model an add-on was made with): a third segment. */
  export let partner: ExamplePartner | undefined = undefined;
  /** Opens the page of the picture's source; rejects with the reason when it cannot. */
  export let openSource: ((sourceId: string) => Promise<void>) | undefined = undefined;

  type Side = 'before' | 'after' | 'partner' | `variant:${number}`;
  type View = 'whole' | 'detail';

  const FRAME_WIDTH = 312;
  const FRAME_HEIGHT = 195;

  // Both stay while another model is selected, so a click on a neighbouring row flips the
  // picture in place. A model without a partner or a whole view falls back on its own.
  let side: Side = 'after';
  let viewChoice: View | undefined;
  let held = false;
  let splitPercent = 50;
  let draggingDivider = false;
  let frameEl: HTMLDivElement | undefined;
  let measuredWidth = 0;
  let measuredHeight = 0;
  let aboutOpen = false;

  onMount(() => {
    if (!frameEl || typeof ResizeObserver === 'undefined') return;
    const sync = () => {
      if (!frameEl) return;
      measuredWidth = frameEl.clientWidth;
      measuredHeight = frameEl.clientHeight;
    };
    sync();
    const observer = new ResizeObserver(sync);
    observer.observe(frameEl);
    return () => observer.disconnect();
  });
  let sourceError = '';
  let lastExampleId = '';

  $: variants = example.variants ?? [];
  $: defaultVariantIndex = variants.length
    ? Math.max(
        0,
        variants.findIndex((item) => item.after === example.after),
      )
    : -1;
  $: if (example.id !== lastExampleId) {
    lastExampleId = example.id;
    if (variants.length) {
      if (!side.startsWith('variant:')) side = `variant:${defaultVariantIndex}`;
    } else if (side.startsWith('variant:')) {
      side = 'after';
    }
  }
  $: if (side === 'partner' && !partner) side = 'after';
  $: if (side.startsWith('variant:')) {
    const idx = Number(side.slice('variant:'.length));
    if (!variants[idx]) side = variants.length ? `variant:${defaultVariantIndex}` : 'after';
  }
  $: shown = held ? 'before' : side;
  $: hasWhole = Boolean(example.whole);
  $: view = (hasWhole ? (viewChoice ?? 'whole') : example.view) satisfies View;
  $: activeVariant = shown.startsWith('variant:')
    ? variants[Number(shown.slice('variant:'.length))]
    : undefined;
  $: entry = shown === 'partner' && partner ? partner.example : example;
  $: pair = (view === 'whole' && entry.whole ? entry.whole : entry) as ExamplePair;
  $: resultFile = activeVariant && view !== 'whole' ? activeVariant.after : pair.after;
  $: splitShown = shown !== 'before';
  $: activeSettings = activeVariant?.settings ?? entry.made.settings;
  // A cut-out lies on the viewer's checkered background; its before picture is opaque.
  $: transparent =
    entry.kind === 'step' && entry.step === 'remove_background' && shown !== 'before';
  $: fmtInt = (n: number) => formatNumber(n, { useGrouping: false }, $activeLocale);
  $: originalLabel = $t('modelExample.original');
  $: ownResultLabel = partner
    ? partner.ownLabel
    : modelLabel.trim() || $t('modelExample.resultFallback');
  $: activeLabel = activeVariant
    ? exampleVariantLabel(activeVariant.label, $t)
    : shown === 'partner' && partner
      ? partner.label
      : ownResultLabel;
  $: segments = variants.length
    ? [
        { id: 'before' as Side, label: originalLabel },
        ...variants.map((item, idx) => ({
          id: `variant:${idx}` as Side,
          label: exampleVariantLabel(item.label, $t),
        })),
      ]
    : [
        { id: 'before' as Side, label: originalLabel },
        { id: 'after' as Side, label: ownResultLabel },
        ...(partner ? [{ id: 'partner' as Side, label: partner.label }] : []),
      ];
  $: frameWidth = measuredWidth || frameEl?.clientWidth || FRAME_WIDTH;
  $: frameHeight = measuredHeight || frameEl?.clientHeight || FRAME_HEIGHT;

  function updateSplit(clientX: number): void {
    const rect = frameEl?.getBoundingClientRect();
    if (!rect || rect.width <= 0) return;
    splitPercent = comparisonFromPointer(clientX, rect.left, rect.width);
  }

  function framePointerDown(event: PointerEvent): void {
    if (event.button !== 0) return;
    const target = event.target instanceof Element ? event.target : null;
    if (splitShown && target?.closest('.compare-line')) {
      draggingDivider = true;
      updateSplit(event.clientX);
      frameEl?.setPointerCapture?.(event.pointerId);
      event.preventDefault();
      return;
    }
    held = true;
  }

  function framePointerMove(event: PointerEvent): void {
    if (!draggingDivider) return;
    updateSplit(event.clientX);
    event.preventDefault();
  }

  function framePointerUp(event: PointerEvent): void {
    draggingDivider = false;
    held = false;
    if (frameEl?.hasPointerCapture?.(event.pointerId)) {
      frameEl.releasePointerCapture(event.pointerId);
    }
  }

  function dividerKey(event: KeyboardEvent): void {
    const next = comparisonFromKey(splitPercent, event.key, event.shiftKey);
    if (next === null) return;
    splitPercent = next;
    event.preventDefault();
  }
  $: views = [
    { id: 'whole' as const, label: $t('modelExample.view.whole') },
    { id: 'detail' as const, label: $t('modelExample.view.detail') },
  ];
  $: shared = sharedCount(example);
  $: sharpScreen = typeof window === 'undefined' || (window.devicePixelRatio ?? 1) >= 1.5;
  $: shownText =
    view === 'whole'
      ? $t('modelExample.shown.whole')
      : sharpScreen
        ? $t('modelExample.shown.detailSharp')
        : $t('modelExample.shown.detailFull');

  function arrows(
    event: KeyboardEvent,
    ids: string[],
    current: string,
    pick: (id: string) => void,
  ) {
    if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return;
    event.preventDefault();
    const at = ids.indexOf(current);
    const next = Math.min(ids.length - 1, Math.max(0, at + (event.key === 'ArrowLeft' ? -1 : 1)));
    pick(ids[next]);
    const group = event.currentTarget as HTMLElement;
    group.parentElement?.querySelectorAll<HTMLButtonElement>('button')[next]?.focus();
  }

  async function open() {
    sourceError = '';
    try {
      await openSource?.(example.source.id);
    } catch (error) {
      sourceError = error instanceof Error ? error.message : String(error);
    }
  }
</script>

<div class="example">
  <!-- svelte-ignore a11y-no-static-element-interactions -->
  <div
    bind:this={frameEl}
    class="example-frame"
    class:checker={transparent}
    on:pointerdown={framePointerDown}
    on:pointermove={framePointerMove}
    on:pointerup={framePointerUp}
    on:pointerleave={() => {
      if (!draggingDivider) held = false;
    }}
    on:pointercancel={framePointerUp}
  >
    {#if splitShown}
      <img
        class="example-before-img"
        class:whole={view === 'whole'}
        style={`clip-path: inset(0 ${100 - splitPercent}% 0 0)`}
        src={exampleUrl(pair.before)}
        alt=""
        aria-hidden="true"
        width="312"
        height="195"
        draggable="false"
      />
      <img
        class="example-after-img"
        class:whole={view === 'whole'}
        style={`clip-path: inset(0 0 0 ${splitPercent}%)`}
        src={exampleUrl(resultFile)}
        alt={entry.alt}
        width="312"
        height="195"
        draggable="false"
      />
      <SplitHandle
        x={(frameWidth * splitPercent) / 100}
        top={0}
        bottom={frameHeight}
        handleY={frameHeight / 2}
        percent={Math.round(splitPercent)}
        ariaLabel={$t('modelExample.compareAria', { before: originalLabel, after: activeLabel })}
        ariaValuetext={$t('modelExample.compareValueText', {
          beforePercent: fmtInt(Math.round(splitPercent)),
          before: originalLabel,
          afterPercent: fmtInt(Math.round(100 - splitPercent)),
          after: activeLabel,
        })}
        onKeyDown={dividerKey}
      />
      <CornerLabels left={originalLabel} right={activeLabel} />
    {:else}
      <img
        class="example-after-img"
        class:whole={view === 'whole'}
        src={exampleUrl(pair.before)}
        alt={entry.alt}
        width="312"
        height="195"
        draggable="false"
      />
      <CornerLabels single={originalLabel} />
    {/if}
  </div>
  <div class="example-bar">
    <div
      class="seg-inline example-switch"
      role="radiogroup"
      aria-label={$t('modelExample.switchAria')}
    >
      {#each segments as segment (segment.id)}
        <button
          type="button"
          role="radio"
          aria-checked={shown === segment.id}
          class:active={shown === segment.id}
          tabindex={shown === segment.id ? 0 : -1}
          title={segment.label}
          on:keydown={(event) =>
            arrows(
              event,
              segments.map((item) => item.id),
              side,
              (id) => (side = id as Side),
            )}
          on:click={() => (side = segment.id)}
        >
          {segment.label}
        </button>
      {/each}
    </div>
    {#if hasWhole}
      <div
        class="seg-inline example-switch example-view"
        role="radiogroup"
        aria-label={$t('modelExample.viewAria')}
      >
        {#each views as item (item.id)}
          <button
            type="button"
            role="radio"
            aria-checked={view === item.id}
            class:active={view === item.id}
            tabindex={view === item.id ? 0 : -1}
            on:keydown={(event) =>
              arrows(
                event,
                views.map((candidate) => candidate.id),
                view,
                (id) => (viewChoice = id as View),
              )}
            on:click={() => (viewChoice = item.id)}
          >
            {item.label}
          </button>
        {/each}
      </div>
    {/if}
  </div>
  <div class="example-bar">
    <span class="example-caption">{caption}</span>
    <button
      type="button"
      class="link-button example-about"
      aria-expanded={aboutOpen}
      aria-controls="example-about"
      on:click={() => (aboutOpen = !aboutOpen)}
    >
      {$t('modelExample.aboutButton')}
    </button>
  </div>
  {#if aboutOpen}
    <div class="example-provenance" id="example-about">
      <dl class="kv example-kv">
        <div>
          <dt>{$t('modelExample.meta.picture')}</dt>
          <dd>
            {example.source.title}
            <span class="example-source">
              {example.source.author} · {example.source.licence} ·
              <button
                type="button"
                class="link-button"
                disabled={!openSource}
                on:click={() => void open()}
              >
                {$t('modelCredit.sourceLink')}
              </button>
            </span>
          </dd>
        </div>
        <div>
          <dt>{$t('modelExample.meta.madeWith')}</dt>
          <dd>LocalSR {example.made.app} · {activeSettings}</dd>
        </div>
        {#if example.kind === 'edit' && example.made.prompt}
          <div>
            <dt>{$t('modelExample.meta.prompt')}</dt>
            <dd>{example.made.prompt}</dd>
          </div>
        {/if}
        {#if example.made.notes.length}
          <div>
            <dt>{$t('modelExample.meta.prepared')}</dt>
            <dd>{example.made.notes.join('; ')}</dd>
          </div>
        {/if}
        <div>
          <dt>{$t('modelExample.meta.shown')}</dt>
          <dd>{shownText}</dd>
        </div>
        {#if shared > 0}
          <div>
            <dt>{$t('modelExample.meta.alsoFor')}</dt>
            <dd>
              {$t('modelExample.meta.sharedModels', { count: shared, formatted: fmtInt(shared) })}
            </dd>
          </div>
        {/if}
      </dl>
      <p class="example-honest">
        {$t('modelExample.honestyNote')}
      </p>
      {#if sourceError}
        <p class="example-honest" role="status">
          {$t('modelExample.sourceError', { error: sourceError })}
        </p>
      {/if}
    </div>
  {/if}
</div>
