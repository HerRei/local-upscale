<script lang="ts">
  import Icon from './Icon.svelte';
  import type { AutopilotPlan } from './lib/types';
  import { explainPlan, keepUnits } from './lib/explainPlan';
  import { t } from './lib/i18n';

  export let plan: AutopilotPlan;
  export let modelName: (id: string) => string;
  const key = 'localsr.suggest.why.v1';
  let open = false;
  try {
    open = localStorage.getItem(key) === 'true';
  } catch {
    /* Storage may be unavailable. */
  }
  $: rows = explainPlan(plan, modelName, $t);
  function toggle() {
    open = !open;
    try {
      localStorage.setItem(key, String(open));
    } catch {
      /* Keep this session usable. */
    }
  }
</script>

{#if rows.length}
  <div class="why">
    <button
      type="button"
      class="link-button disclosure-link"
      aria-expanded={open}
      aria-controls="suggest-why"
      on:click={toggle}
    >
      <Icon name={open ? 'chevron-down' : 'chevron-right'} size={12} />
      {$t('suggestions.explain.whyThisPlan')}
    </button>
    {#if open}<dl id="suggest-why">
        {#each rows as row}
          <dt>{row.label}</dt>
          <dd>
            {keepUnits(row.text)}{#each row.rejected as rejected}<div class="rejected">
                {keepUnits(rejected)}
              </div>{/each}
          </dd>
        {/each}
      </dl>{:else}<div id="suggest-why" hidden></div>{/if}
  </div>
{/if}

<style>
  .why {
    font-size: var(--text-md);
  }
  dl {
    display: grid;
    grid-template-columns: minmax(72px, auto) 1fr;
    gap: var(--space-2) var(--space-4);
    margin: var(--space-2) 0 0;
  }
  dt {
    font-weight: 500;
    color: var(--text);
  }
  dd {
    margin: 0;
    overflow-wrap: anywhere;
  }
  .rejected {
    color: var(--secondary);
  }
</style>
