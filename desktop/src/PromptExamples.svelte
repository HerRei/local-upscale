<script lang="ts">
  import { t } from './lib/i18n';
  import { detectPlatform } from './lib/platform';
  import {
    insertPrompt,
    isExampleText,
    keepForUndo,
    promptCategories,
    type PromptCategory,
    type PromptExample,
  } from './lib/promptExamples';

  export let examples: PromptExample[];
  export let textarea: HTMLTextAreaElement | undefined;
  export let value: string;
  export let referenceFirst = false;
  export let onClose: () => void;

  const undoKey = detectPlatform() === 'macos' ? '⌘Z' : 'Ctrl+Z';
  let activeCategory: 'all' | PromptCategory = 'all';

  $: categories = promptCategories($t);
  $: orderedCategories = referenceFirst
    ? [
        ...categories.filter((cat) => cat.id === 'reference'),
        ...categories.filter((cat) => cat.id !== 'reference'),
      ]
    : categories;
  $: availableCategories = orderedCategories.filter((cat) =>
    examples.some((ex) => ex.category === cat.id),
  );
  $: if (
    activeCategory !== 'all' &&
    !availableCategories.some((cat) => cat.id === activeCategory)
  ) {
    activeCategory = 'all';
  }
  $: orderedExamples = referenceFirst
    ? [
        ...examples.filter((ex) => ex.category === 'reference'),
        ...examples.filter((ex) => ex.category !== 'reference'),
      ]
    : examples;
  $: filtered =
    activeCategory === 'all'
      ? orderedExamples
      : orderedExamples.filter((ex) => ex.category === activeCategory);
  $: replacesText = value.trim() !== '' && !isExampleText(value, $t);

  function promptParts(raw: string): { text: string; slot: boolean }[] {
    const parts: { text: string; slot: boolean }[] = [];
    let cursor = 0;
    const re = /\[([^\]]+)\]/g;
    let match: RegExpExecArray | null;
    while ((match = re.exec(raw)) !== null) {
      if (match.index > cursor) parts.push({ text: raw.slice(cursor, match.index), slot: false });
      parts.push({ text: match[1], slot: true });
      cursor = match.index + match[0].length;
    }
    if (cursor < raw.length) parts.push({ text: raw.slice(cursor), slot: false });
    return parts;
  }

  function choose(example: PromptExample): void {
    if (!textarea) return;
    const old = textarea.value;
    const result = insertPrompt(textarea, example.prompt);
    if (!result.undoable && old !== '') keepForUndo(textarea, old);
    onClose();
    textarea.focus();
    if (result.slot) textarea.setSelectionRange(result.slot[0], result.slot[1]);
  }
</script>

<div class="prompt-examples">
  {#if availableCategories.length > 1}
    <div class="prompt-cat-bar" role="tablist" aria-label={$t('edit.prompts.categoriesAria')}>
      <button
        type="button"
        role="tab"
        aria-selected={activeCategory === 'all'}
        class="prompt-cat-pill"
        class:active={activeCategory === 'all'}
        on:click={() => (activeCategory = 'all')}
      >
        {$t('benchmark.leaderboard.osAll')}
      </button>
      {#each availableCategories as cat (cat.id)}
        <button
          type="button"
          role="tab"
          aria-selected={activeCategory === cat.id}
          class="prompt-cat-pill"
          class:active={activeCategory === cat.id}
          on:click={() => (activeCategory = cat.id)}
        >
          {cat.label}
        </button>
      {/each}
    </div>
  {/if}
  <div class="prompt-examples-list">
    {#each filtered as example (example.title)}
      <button
        type="button"
        class="prompt-example"
        title={example.prompt.replace(/[[\]]/g, '')}
        on:click={() => choose(example)}
      >
        <b>{example.title}</b>
        <span class="prompt-example-text">
          {#each promptParts(example.prompt) as part}{#if part.slot}<mark class="prompt-slot">
                {part.text}
              </mark>{:else}{part.text}{/if}{/each}
        </span>
        {#if example.note}<span class="prompt-example-note">{example.note}</span>{/if}
      </button>
    {/each}
  </div>
  <div class="prompt-examples-foot">
    <p class="prompt-examples-warning">
      {$t('edit.prompts.warning')}
    </p>
    {#if replacesText}
      <p class="prompt-examples-warning">{$t('edit.prompts.replacesText', { undoKey })}</p>
    {/if}
  </div>
</div>
