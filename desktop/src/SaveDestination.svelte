<script lang="ts">
  import NameField from './NameField.svelte';
  import SaveToField from './SaveToField.svelte';
  import type { UiSettings } from './lib/types';

  export let outputDirectory: string;
  export let chooseOutput: () => Promise<void>;
  export let disabled = false;
  export let settings: UiSettings;
  export let updateSettings: (patch: Partial<UiSettings>) => void;
  export let mediaId: string | null = null;
</script>

<div class="destination">
  <SaveToField {outputDirectory} {chooseOutput} {disabled} {settings} {updateSettings} />
  <NameField {settings} {updateSettings} {mediaId} {disabled} />
</div>
