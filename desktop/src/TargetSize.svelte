<script lang="ts">
  import { onDestroy, onMount, tick } from 'svelte';
  import { t, type Translator } from './lib/i18n';
  import {
    formatMaxEdge,
    parseTargetField,
    planTarget,
    recalledPixels,
    registerTargetSizeFlush,
    rememberPixels,
    sizeNumber,
    targetBox,
    targetProblem,
    targetSizeDraftProblem,
  } from './lib/targetSize';
  import type { TargetSizeSetting } from './lib/types';

  /** The saved size. */
  export let setting: TargetSizeSetting;
  /** The output format: it limits the pixels a side can have. */
  export let format: string;
  /** The pixels of the photos the job is for; the status line speaks of one. */
  export let photos: readonly (readonly [number, number])[] = [];
  export let commit: (next: TargetSizeSetting) => void;

  $: kinds = [
    { value: 'long_edge', label: $t('targetSize.kind.longEdge') },
    { value: 'width', label: $t('targetSize.kind.width') },
    { value: 'height', label: $t('targetSize.kind.height') },
    { value: 'print', label: $t('targetSize.kind.print') },
  ] as const;
  const DEFAULT_PRINT: TargetSizeSetting = {
    kind: 'print',
    width: 20,
    height: 30,
    unit: 'cm',
    ppi: 300,
  };

  let pixelsText = '';
  let widthText = '';
  let heightText = '';
  let ppiText = '';
  let invalid: { field: 'pixels' | 'width' | 'height' | 'ppi'; message: string } | null = null;
  let first: HTMLInputElement | undefined;
  const DEBOUNCE_MS = 400;
  let debounceTimer: ReturnType<typeof setTimeout> | null = null;

  function clearDebounce(): void {
    if (debounceTimer !== null) {
      clearTimeout(debounceTimer);
      debounceTimer = null;
    }
  }

  function scheduleTake(field: 'pixels' | 'width' | 'height' | 'ppi'): void {
    clearDebounce();
    debounceTimer = setTimeout(() => {
      debounceTimer = null;
      take(field, true);
    }, DEBOUNCE_MS);
  }

  function load(from: TargetSizeSetting): void {
    pixelsText = from.pixels != null ? String(from.pixels) : '';
    widthText = from.width != null ? sizeNumber(from.width) : '';
    heightText = from.height != null ? sizeNumber(from.height) : '';
    ppiText = from.ppi != null ? String(from.ppi) : '';
    invalid = null;
  }
  load(setting);

  function draftCandidate(
    current: TargetSizeSetting,
    pText: string,
    wText: string,
    hText: string,
    ppiRaw: string,
    print: boolean,
  ): TargetSizeSetting {
    const ppiParsed = parseTargetField(ppiRaw);
    const ppiPatch =
      ppiRaw.trim() === '' && !print
        ? { ppi: undefined }
        : { ppi: ppiParsed != null && Number.isInteger(ppiParsed) ? ppiParsed : 0 };
    if (print) {
      const next: TargetSizeSetting = {
        ...current,
        width: parseTargetField(wText) ?? 0,
        height: parseTargetField(hText) ?? 0,
        ...ppiPatch,
      };
      if (next.ppi == null) delete next.ppi;
      return next;
    }
    const next: TargetSizeSetting = {
      ...current,
      pixels: parseTargetField(pText) ?? 0,
      ...ppiPatch,
    };
    if (next.ppi == null) delete next.ppi;
    return next;
  }

  function flush(): boolean {
    clearDebounce();
    const next = draftCandidate(setting, pixelsText, widthText, heightText, ppiText, isPrint);
    const check = targetProblem(next, format, one, $t);
    if (check) {
      const ppiBad =
        setting.ppi !== next.ppi &&
        typeof targetBox({ ...setting, ...(next.ppi == null ? {} : { ppi: next.ppi }) }, $t) ===
          'string';
      const badField: 'pixels' | 'width' | 'height' | 'ppi' = ppiBad
        ? 'ppi'
        : isPrint
          ? parseTargetField(widthText) == null
            ? 'width'
            : 'height'
          : 'pixels';
      invalid = { field: badField, message: check };
      return false;
    }
    const unchanged =
      next.kind === setting.kind &&
      next.pixels === setting.pixels &&
      next.width === setting.width &&
      next.height === setting.height &&
      next.unit === setting.unit &&
      (next.ppi ?? null) === (setting.ppi ?? null);
    if (!unchanged) {
      commit(next);
      if (next.pixels != null && next.kind !== 'print') rememberPixels(next.pixels);
      load(next);
    }
    return true;
  }

  // The popover binds its surface after this mounts: focus only once it has, or it reads the
  // focus as leaving the surface and closes.
  onMount(() => {
    registerTargetSizeFlush(flush);
    void tick().then(() => {
      first?.focus();
      first?.select();
    });
  });

  onDestroy(() => {
    clearDebounce();
    registerTargetSizeFlush(null);
    targetSizeDraftProblem.set('');
  });

  $: isPrint = setting.kind === 'print';
  $: one = photos.length === 1 ? photos[0] : undefined;

  /** The size with one field changed; text that is not a number becomes 0, which the box refuses. */
  function candidate(change: Partial<TargetSizeSetting>): TargetSizeSetting {
    const next: TargetSizeSetting = { ...setting, ...change };
    if (next.ppi == null) delete next.ppi;
    return next;
  }

  function take(field: 'pixels' | 'width' | 'height' | 'ppi', fromDebounce = false): void {
    clearDebounce();
    const text = { pixels: pixelsText, width: widthText, height: heightText, ppi: ppiText }[field];
    const saved = {
      pixels: setting.pixels != null ? String(setting.pixels) : '',
      width: setting.width != null ? sizeNumber(setting.width) : '',
      height: setting.height != null ? sizeNumber(setting.height) : '',
      ppi: setting.ppi != null ? String(setting.ppi) : '',
    }[field];
    if (text.trim() === saved && invalid?.field !== field) return;
    const parsed = parseTargetField(text);
    let next: TargetSizeSetting;
    if (field === 'ppi') {
      // Empty means none for a size in pixels.
      next =
        text.trim() === '' && !isPrint
          ? candidate({ ppi: null })
          : candidate({ ppi: parsed != null && Number.isInteger(parsed) ? parsed : 0 });
    } else {
      next = candidate({ [field]: parsed ?? 0 });
    }
    const problem = targetProblem(next, format, one, $t);
    if (problem) {
      invalid = { field, message: problem };
      return;
    }
    invalid = null;
    commit(next);
    if (next.pixels != null && next.kind !== 'print') rememberPixels(next.pixels);
    if (!fromDebounce) load(next);
  }

  function restore(field: 'pixels' | 'width' | 'height' | 'ppi', event: KeyboardEvent): void {
    clearDebounce();
    const saved = {
      pixels: setting.pixels != null ? String(setting.pixels) : '',
      width: setting.width != null ? sizeNumber(setting.width) : '',
      height: setting.height != null ? sizeNumber(setting.height) : '',
      ppi: setting.ppi != null ? String(setting.ppi) : '',
    }[field];
    const current = { pixels: pixelsText, width: widthText, height: heightText, ppi: ppiText }[
      field
    ];
    if (current === saved && invalid?.field !== field) return;
    // The first Escape puts the saved value back; the popover keeps its place.
    event.preventDefault();
    event.stopPropagation();
    load(setting);
  }

  function keydown(field: 'pixels' | 'width' | 'height' | 'ppi', event: KeyboardEvent): void {
    if (event.key === 'Enter') {
      event.preventDefault();
      take(field);
    } else if (event.key === 'Escape') {
      restore(field, event);
    }
  }

  function changeKind(kind: TargetSizeSetting['kind']): void {
    clearDebounce();
    if (kind === setting.kind) return;
    let next: TargetSizeSetting;
    if (kind === 'print') {
      next = { ...DEFAULT_PRINT };
    } else if (setting.kind === 'print') {
      // The last size in pixels of this session, kept within what the format stores.
      next = {
        kind,
        pixels: Math.min(recalledPixels(), formatMaxEdge(format)),
        ...(setting.ppi != null ? { ppi: setting.ppi } : {}),
      };
    } else {
      next = { ...setting, kind };
    }
    const problem = targetProblem(next, format, one, $t);
    commit(next);
    load(next);
    // A number kept from another kind can make no box for this photo: the status line says why.
    if (problem) invalid = { field: 'pixels', message: problem };
    if (next.kind !== 'print' && next.pixels != null) rememberPixels(next.pixels);
  }

  function changeUnit(unit: 'cm' | 'in'): void {
    clearDebounce();
    if (unit === setting.unit) return;
    const next = candidate({ unit });
    const problem = targetProblem(next, format, one, $t);
    if (problem) {
      invalid = { field: 'width', message: problem };
      return;
    }
    commit(next);
    load(next);
  }

  function statusFor(current: TargetSizeSetting, photo: typeof one, tr: Translator): string {
    const box = targetBox(current, tr);
    if (typeof box === 'string') return box;
    if (photo) {
      const plan = planTarget(box, photo[0], photo[1], tr);
      if (typeof plan === 'string') return plan;
      return plan.resampleOnly
        ? tr('targetSize.status.resizeOnly', { width: plan.width, height: plan.height })
        : tr('targetSize.status.scale', {
            width: plan.width,
            height: plan.height,
            factor: sizeNumber(plan.factor),
          });
    }
    if (current.kind === 'print' && box.max_width != null && box.max_height != null) {
      return tr('targetSize.status.sheet', { width: box.max_width, height: box.max_height });
    }
    return '';
  }

  $: draft = draftCandidate(setting, pixelsText, widthText, heightText, ppiText, isPrint);
  $: draftProblem = targetProblem(draft, format, one, $t);
  $: if (invalid && !draftProblem) invalid = null;
  $: problem = targetProblem(setting, format, one, $t);
  $: shownStatus = invalid?.message ?? problem ?? statusFor(setting, one, $t);
  $: targetSizeDraftProblem.set(invalid?.message ?? draftProblem ?? problem ?? '');
</script>

<div class="fix-pop-head">{$t('modelLibrary.kv.size')}</div>
<div class="size-fields" class:print={isPrint}>
  <select
    class="size-kind"
    aria-label={$t('targetSize.kindAria')}
    value={setting.kind}
    on:change={(event) => changeKind(event.currentTarget.value as TargetSizeSetting['kind'])}
  >
    {#each kinds as kind (kind.value)}
      <option value={kind.value}>{kind.label}</option>
    {/each}
  </select>
  {#if isPrint}
    <input
      class="size-number"
      type="text"
      inputmode="decimal"
      aria-label={$t('targetSize.kind.width')}
      aria-invalid={invalid?.field === 'width' ? 'true' : undefined}
      aria-describedby={invalid?.field === 'width' ? 'size-status' : undefined}
      bind:value={widthText}
      bind:this={first}
      data-autofocus
      on:input={() => scheduleTake('width')}
      on:keydown={(event) => keydown('width', event)}
      on:blur={() => take('width')}
    />
    <span class="size-sep" aria-hidden="true">×</span>
    <input
      class="size-number"
      type="text"
      inputmode="decimal"
      aria-label={$t('targetSize.kind.height')}
      aria-invalid={invalid?.field === 'height' ? 'true' : undefined}
      aria-describedby={invalid?.field === 'height' ? 'size-status' : undefined}
      bind:value={heightText}
      on:input={() => scheduleTake('height')}
      on:keydown={(event) => keydown('height', event)}
      on:blur={() => take('height')}
    />
    <select
      class="size-unit"
      aria-label={$t('targetSize.unitAria')}
      value={setting.unit ?? 'cm'}
      on:change={(event) => changeUnit(event.currentTarget.value as 'cm' | 'in')}
    >
      <option value="cm">cm</option>
      <option value="in">in</option>
    </select>
  {:else}
    <input
      class="size-number"
      type="text"
      inputmode="numeric"
      aria-label={kinds.find((kind) => kind.value === setting.kind)?.label ??
        $t('targetSize.pixelsAria')}
      aria-invalid={invalid?.field === 'pixels' ? 'true' : undefined}
      aria-describedby={invalid?.field === 'pixels' ? 'size-status' : undefined}
      bind:value={pixelsText}
      bind:this={first}
      data-autofocus
      on:input={() => scheduleTake('pixels')}
      on:keydown={(event) => keydown('pixels', event)}
      on:blur={() => take('pixels')}
    />
    <span class="size-px">px</span>
  {/if}
</div>
<div class="size-ppi">
  <label for="size-ppi">PPI</label>
  <input
    id="size-ppi"
    class="size-number"
    type="text"
    inputmode="numeric"
    aria-label={$t('targetSize.ppiAria')}
    aria-invalid={invalid?.field === 'ppi' ? 'true' : undefined}
    aria-describedby={invalid?.field === 'ppi' ? 'size-status' : undefined}
    bind:value={ppiText}
    on:input={() => scheduleTake('ppi')}
    on:keydown={(event) => keydown('ppi', event)}
    on:blur={() => take('ppi')}
  />
</div>
<p
  id="size-status"
  class="size-status"
  class:inline-warning={Boolean(invalid ?? problem)}
  role="status"
>
  {shownStatus}
</p>
