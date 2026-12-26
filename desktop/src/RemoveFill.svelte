<script lang="ts">
  /* How a painted place is filled: the Fill list in the paint bar of Remove objects. */
  import { generativeTooLargeTitle, removeMethods, type RemoveMethod } from './lib/fixRows';
  import { t } from './lib/i18n';
  import type { RemoveGenerativeLimit } from './lib/types';

  export let method: RemoveMethod;
  /** Why a method cannot be chosen; '' when it can. */
  export let blocked: (method: RemoveMethod) => string;
  /** Set when the open photo's largest painted object exceeds the Generative limit (C12). */
  export let generativeTooLarge: RemoveGenerativeLimit | null = null;
  export let choose: (method: RemoveMethod) => void;

  $: options = removeMethods($t);
</script>

<select
  class="paint-fill"
  aria-label={$t('paint.removeFill.label')}
  title={$t('paint.removeFill.label')}
  value={method}
  on:change={(event) => choose(event.currentTarget.value as RemoveMethod)}
>
  {#each options as option (option.value)}
    {@const tooLarge = option.value === 'generative' ? generativeTooLarge : null}
    {@const tooLargeReason = tooLarge ? generativeTooLargeTitle(tooLarge, $t) : ''}
    {@const baseReason = blocked(option.value)}
    {@const reason = baseReason || tooLargeReason}
    {@const showTooLarge = Boolean(tooLargeReason) && reason === tooLargeReason}
    <option
      value={option.value}
      disabled={Boolean(reason) && option.value !== method}
      title={reason || option.title}
    >
      {showTooLarge ? $t('paint.removeFill.areaTooLarge', { label: option.label }) : option.label}
    </option>
  {/each}
</select>
