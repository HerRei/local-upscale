<script lang="ts">
  import HelpTip from './HelpTip.svelte';
  import type { UiSettings } from './lib/types';

  export let outputDirectory: string;
  export let chooseOutput: () => Promise<void>;
  export let disabled = false;
  export let settings: UiSettings;
  export let updateSettings: (patch: Partial<UiSettings>) => void;
</script>

<div class="save-to-field">
  <div class="field-row">
    <span class="label-with-tip"
      ><label for="save-to">Save to</label><HelpTip
        label="Save to"
        text="Next to each original puts every result in the folder of its photo or video. One folder collects all results in the folder below. Ask when I start opens a folder picker each time you start. Results get new names, existing files are never replaced, and originals stay untouched."
      /></span
    >
    <select
      id="save-to"
      {disabled}
      value={settings.output_location ?? 'folder'}
      on:change={(event) =>
        updateSettings({
          output_location: event.currentTarget.value as UiSettings['output_location'],
        })}
    >
      <option value="beside">Next to each original</option>
      <option value="folder">One folder</option>
      <option value="ask">Ask when I start</option>
    </select>
  </div>
  {#if (settings.output_location ?? 'folder') === 'folder'}
    <div class="directory-field">
      <button
        type="button"
        class="directory-hit"
        {disabled}
        aria-label={`Save to ${outputDirectory || 'Choose an output folder'}`}
        on:click={chooseOutput}
      ></button>
      <div class="directory-text">
        <span class="directory-path">{outputDirectory || 'Choose an output folder'}</span>
      </div>
      <b>Choose…</b>
    </div>
  {/if}
</div>
