<script lang="ts">
  /* How a painted place is filled: the Fill list in the paint bar of Remove objects. */
  import { REMOVE_METHODS, type RemoveMethod } from './lib/fixRows';

  export let method: RemoveMethod;
  /** Why a method cannot be chosen; '' when it can. */
  export let blocked: (method: RemoveMethod) => string;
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
    {@const reason = blocked(option.value)}
    <option
      value={option.value}
      disabled={Boolean(reason) && option.value !== method}
      title={reason || option.title}>{option.label}</option
    >
  {/each}
</select>
