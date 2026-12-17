<script lang="ts">
  import HelpTip from './HelpTip.svelte';
  import { t } from './lib/i18n';
  import type { UiSettings } from './lib/types';

  export let outputDirectory: string;
  export let chooseOutput: () => Promise<void>;
  export let disabled = false;
  export let settings: UiSettings;
  export let updateSettings: (patch: Partial<UiSettings>) => void;
</script>

<div class="save-to-field">
  <div class="field-row">
    <span class="label-with-tip">
      <label for="save-to">{$t('output.saveTo.label')}</label><HelpTip
        label={$t('output.saveTo.label')}
        text={$t('output.saveTo.tip')}
      />
    </span>
    <select
      id="save-to"
      {disabled}
      value={settings.output_location ?? 'folder'}
      on:change={(event) =>
        updateSettings({
          output_location: event.currentTarget.value as UiSettings['output_location'],
        })}
    >
      <option value="beside">{$t('output.saveTo.beside')}</option>
      <option value="folder">{$t('output.saveTo.folder')}</option>
      <option value="ask">{$t('output.saveTo.ask')}</option>
    </select>
  </div>
  {#if (settings.output_location ?? 'folder') === 'folder'}
    <div class="directory-field">
      <button
        type="button"
        class="directory-hit"
        {disabled}
        aria-label={$t('output.saveTo.folderAria', {
          folder: outputDirectory || $t('output.saveTo.chooseFolder'),
        })}
        on:click={chooseOutput}
      ></button>
      <div class="directory-text">
        <span class="directory-path">
          {outputDirectory || $t('output.saveTo.chooseFolder')}
        </span>
      </div>
      <b>{$t('common.chooseEllipsis')}</b>
    </div>
  {/if}
</div>
