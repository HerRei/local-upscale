<script lang="ts">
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
  /** The other picture of the family (or the model an add-on was made with): a third segment. */
  export let partner: ExamplePartner | undefined = undefined;
  /** Opens the page of the picture's source; rejects with the reason when it cannot. */
  export let openSource: ((sourceId: string) => Promise<void>) | undefined = undefined;

  type Side = 'before' | 'after' | 'partner' | `variant:${number}`;
  type View = 'whole' | 'detail';

  // Both stay while another model is selected, so a click on a neighbouring row flips the
  // picture in place. A model without a partner or a whole view falls back on its own.
  let side: Side = 'after';
  let viewChoice: View | undefined;
  let held = false;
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
  $: file =
    shown === 'before'
      ? pair.before
      : activeVariant && view !== 'whole'
        ? activeVariant.after
        : pair.after;
  $: activeSettings = activeVariant?.settings ?? entry.made.settings;
  // A cut-out lies on the viewer's checkered background; its before picture is opaque.
  $: transparent =
    entry.kind === 'step' && entry.step === 'remove_background' && shown !== 'before';
  $: segments = variants.length
    ? [
        { id: 'before' as Side, label: 'Before' },
        ...variants.map((item, idx) => ({ id: `variant:${idx}` as Side, label: item.label })),
      ]
    : [
        { id: 'before' as Side, label: 'Before' },
        { id: 'after' as Side, label: partner ? partner.ownLabel : 'After' },
        ...(partner ? [{ id: 'partner' as Side, label: partner.label }] : []),
      ];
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
    class="example-frame"
    class:checker={transparent}
    on:pointerdown={() => (held = true)}
    on:pointerup={() => (held = false)}
    on:pointerleave={() => (held = false)}
    on:pointercancel={() => (held = false)}
  >
    <img
      class:whole={view === 'whole'}
      src={exampleUrl(file)}
      alt={entry.alt}
      width="312"
      height="195"
      draggable="false"
    />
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
