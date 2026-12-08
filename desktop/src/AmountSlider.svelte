<script lang="ts">
  /**
   * A labelled slider for a popover: the number follows the pointer (`drag`), nothing is saved
   * until it is let go (`commit`), and a drag let go at its start value still ends (`end`), as
   * the Low light popover does.
   */
  export let id: string;
  export let label: string;
  export let value: number;
  export let min: number;
  export let max: number;
  export let step: number;
  /** What the head shows beside the label: `25%`, `2.5 px`. */
  export let text: string;
  /** The slider's `aria-valuetext`; the head's text when empty. */
  export let valueText = '';
  export let drag: (value: number) => void;
  export let commit: (value: number) => void;
  export let end: () => void = () => {};

  /**
   * A drag on the slider may end outside the popover; the browser then reports the click on
   * a common ancestor, which the popover reads as a click away from it and closes. The first
   * click after the pointer is let go is kept from reaching it. A drag let go at the value it
   * started from fires no `change`, so the end is reported here too.
   */
  function keepPopoverThroughDrag(): void {
    const swallow = (event: MouseEvent): void => event.stopPropagation();
    const release = (): void => {
      window.removeEventListener('pointerup', release);
      window.removeEventListener('pointercancel', release);
      setTimeout(() => {
        window.removeEventListener('click', swallow, true);
        end();
      }, 0);
    };
    window.addEventListener('click', swallow, { capture: true, once: true });
    window.addEventListener('pointerup', release);
    window.addEventListener('pointercancel', release);
  }
</script>

<div class="range-row">
  <div class="range-head">
    <label for={id}>{label}</label><b>{text}</b>
  </div>
  <input
    {id}
    type="range"
    {min}
    {max}
    {step}
    {value}
    aria-valuetext={valueText || text}
    on:pointerdown={keepPopoverThroughDrag}
    on:input={(event) => drag(Number(event.currentTarget.value))}
    on:change={(event) => commit(Number(event.currentTarget.value))}
  />
</div>
