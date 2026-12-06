<script lang="ts">
  /**
   * A "?" next to a setting that explains it on hover, keyboard focus or click; Escape
   * closes it. The text is placed by the nearest positioned container, so under a row of
   * fields it spans the whole row instead of running off the side of the panel.
   */
  import { tick } from 'svelte';

  export let label: string;
  export let text: string;
  export let tone: 'help' | 'warning' = 'help';

  $: paragraphs = text.split('\n\n').filter(Boolean);

  let open = false;
  let above = false;
  let trigger: HTMLSpanElement;
  let tip: HTMLSpanElement;
  const id = `help-${label.toLowerCase().replace(/[^a-z0-9]+/g, '-')}`;

  /** Below the anchor unless the scrolling column would cut it off there and it fits above. */
  async function show(): Promise<void> {
    if (open) return;
    open = true;
    above = false;
    await tick();
    if (!tip) return;
    const box = tip.getBoundingClientRect();
    let clip = { top: 0, bottom: window.innerHeight };
    for (let node = tip.parentElement; node; node = node.parentElement) {
      if (getComputedStyle(node).overflowY !== 'visible') {
        clip = node.getBoundingClientRect();
        break;
      }
    }
    const anchor = (tip.offsetParent ?? tip.parentElement)?.getBoundingClientRect();
    const room = (anchor ? anchor.top : box.top) - clip.top - 8;
    above = box.bottom > clip.bottom && room >= box.height;
  }

  function leave(event: MouseEvent): void {
    const next = event.relatedTarget as Node | null;
    if (
      next &&
      (next === tip || tip?.contains(next) || next === trigger || trigger?.contains(next))
    ) {
      return;
    }
    open = false;
  }
</script>

<!-- Not a <button>: a button inside a disabled fieldset (settings while a job runs) is
     disabled too, and reading help stays allowed then. -->
<span
  bind:this={trigger}
  role="button"
  tabindex="0"
  class="help-tip"
  class:warning={tone === 'warning'}
  aria-label={tone === 'warning' ? `Warning: ${label}` : `About ${label}`}
  aria-describedby={id}
  on:mouseenter={show}
  on:mouseleave={leave}
  on:focus={show}
  on:blur={() => (open = false)}
  on:click={show}
  on:keydown={(event) => {
    // An open tip takes the Escape; a pane that closes on Escape then stays.
    if (event.key === 'Escape' && open) {
      open = false;
      event.preventDefault();
      event.stopPropagation();
    } else if (event.key === 'Enter' || event.key === ' ') {
      event.preventDefault();
      void show();
    }
  }}>{tone === 'warning' ? '!' : '?'}</span
><span
  bind:this={tip}
  class="help-tip-text"
  class:above
  role="tooltip"
  {id}
  hidden={!open}
  on:mouseleave={leave}
  >{#if paragraphs.length > 1}{#each paragraphs as part, index (index)}<span class="help-tip-para"
        >{part}</span
      >{/each}{:else}{text}{/if}</span
>
