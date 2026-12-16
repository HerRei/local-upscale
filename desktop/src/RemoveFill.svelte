<script lang="ts">
  /* How a painted place is filled: the Fill list in the paint bar of Remove objects. */
  import { generativeTooLargeTitle, REMOVE_METHODS, type RemoveMethod } from './lib/fixRows';
  import type { RemoveGenerativeLimit } from './lib/types';

  export let method: RemoveMethod;
  /** Why a method cannot be chosen; '' when it can. */
  export let blocked: (method: RemoveMethod) => string;
  /** Set when the open photo's largest painted object exceeds the Generative limit (C12). */
  export let generativeTooLarge: RemoveGenerativeLimit | null = null;
  export let choose: (method: RemoveMethod) => void;
</script>

<select
  class="paint-fill"
  aria-label="How the place is filled"
  title="How the place is filled"
  value={method}
  on:change={(event) => choose(event.currentTarget.value as RemoveMethod)}
>
  {#each REMOVE_METHODS as option (option.value)}
    {@const tooLarge = option.value === 'generative' ? generativeTooLarge : null}
    {@const tooLargeReason = tooLarge ? generativeTooLargeTitle(tooLarge) : ''}
    {@const baseReason = blocked(option.value)}
    {@const reason = baseReason || tooLargeReason}
    {@const showTooLarge = Boolean(tooLargeReason) && reason === tooLargeReason}
    <option
      value={option.value}
      disabled={Boolean(reason) && option.value !== method}
      title={reason || option.title}
    >
      {showTooLarge ? `${option.label} · area too large` : option.label}
    </option>
  {/each}
</select>
