<script lang="ts">
  import CornerLabels from './CornerLabels.svelte';
  import SplitHandle from './SplitHandle.svelte';
  import { comparisonFromKey, comparisonFromPointer } from './lib/comparison';
  import {
    exampleUrl,
    sharedCount,
    type ExamplePair,
    type ExamplePartner,
    type ModelExampleEntry,
  } from './lib/examples';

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
  let aboutOpen = false;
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
  $: ownResultLabel = partner ? partner.ownLabel : modelLabel.trim() || 'Result';
  $: activeLabel = activeVariant
    ? activeVariant.label
    : shown === 'partner' && partner
      ? partner.label
      : ownResultLabel;
  $: segments = variants.length
    ? [
        { id: 'before' as Side, label: 'Original' },
        ...variants.map((item, idx) => ({ id: `variant:${idx}` as Side, label: item.label })),
      ]
    : [
        { id: 'before' as Side, label: 'Original' },
        { id: 'after' as Side, label: ownResultLabel },
        ...(partner ? [{ id: 'partner' as Side, label: partner.label }] : []),
      ];
  $: frameWidth = frameEl?.clientWidth || FRAME_WIDTH;
  $: frameHeight = frameEl?.clientHeight || FRAME_HEIGHT;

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
    { id: 'whole' as const, label: 'Whole' },
    { id: 'detail' as const, label: 'Detail' },
  ];
  $: shared = sharedCount(example);
  $: sharpScreen = typeof window === 'undefined' || (window.devicePixelRatio ?? 1) >= 1.5;
  $: shownText =
    view === 'whole'
      ? 'the whole picture, reduced'
      : sharpScreen
        ? 'a detail, one picture pixel per screen pixel'
        : 'the middle of a detail at full size';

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
        compact
        x={(frameWidth * splitPercent) / 100}
        top={0}
        bottom={frameHeight}
        handleY={frameHeight / 2}
        percent={Math.round(splitPercent)}
        ariaLabel={`Compare Original and ${activeLabel}`}
        ariaValuetext={`${Math.round(splitPercent)}% Original, ${Math.round(100 - splitPercent)}% ${activeLabel}`}
        onKeyDown={dividerKey}
      />
      <CornerLabels compact left="Original" right={activeLabel} />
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
      <CornerLabels compact single="Original" />
    {/if}
  </div>
  <div class="example-bar">
    <div class="seg-inline example-switch" role="radiogroup" aria-label="Example picture">
      {#each segments as segment (segment.id)}
        <button
          type="button"
          role="radio"
          aria-checked={shown === segment.id}
          class:active={shown === segment.id}
          tabindex={shown === segment.id ? 0 : -1}
          on:keydown={(event) =>
            arrows(
              event,
              segments.map((item) => item.id),
              side,
              (id) => (side = id as Side),
            )}
          on:click={() => (side = segment.id)}>{segment.label}</button
        >
      {/each}
    </div>
    {#if hasWhole}
      <div class="seg-inline example-switch example-view" role="radiogroup" aria-label="View">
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
            on:click={() => (viewChoice = item.id)}>{item.label}</button
          >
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
      on:click={() => (aboutOpen = !aboutOpen)}>About this picture</button
    >
  </div>
  {#if aboutOpen}
    <div class="example-provenance" id="example-about">
      <dl class="kv example-kv">
        <div>
          <dt>Picture</dt>
          <dd>
            {example.source.title}
            <span class="example-source">
              {example.source.author} · {example.source.licence} ·
              <button
                type="button"
                class="link-button"
                disabled={!openSource}
                on:click={() => void open()}>Source ↗</button
              >
            </span>
          </dd>
        </div>
        <div>
          <dt>Made with</dt>
          <dd>LocalSR {example.made.app} · {activeSettings}</dd>
        </div>
        {#if example.kind === 'edit' && example.made.prompt}
          <div>
            <dt>Prompt</dt>
            <dd>{example.made.prompt}</dd>
          </div>
        {/if}
        {#if example.made.notes.length}
          <div>
            <dt>Prepared</dt>
            <dd>{example.made.notes.join('; ')}</dd>
          </div>
        {/if}
        <div>
          <dt>Shown</dt>
          <dd>{shownText}</dd>
        </div>
        {#if shared > 0}
          <div>
            <dt>Also for</dt>
            <dd>
              {shared === 1 ? '1 other model uses' : `${shared} other models use`} this picture
            </dd>
          </div>
        {/if}
      </dl>
      <p class="example-honest">
        Nothing was retouched, and no result was picked from several tries.
      </p>
      {#if sourceError}
        <p class="example-honest" role="status">The page could not be opened: {sourceError}</p>
      {/if}
    </div>
  {/if}
</div>
