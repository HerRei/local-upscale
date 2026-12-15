<script lang="ts">
  /**
   * Shared model choice for steps that run without a model by default (`Standard`)
   * and can use a catalog model when available (docs/design/080-ui.md, W-02).
   * Shares `ModelPicker`'s menu, roving keyboard navigation, and disabled ` · soon` rendering.
   */
  import ModelPicker from './ModelPicker.svelte';
  import { isComingSoon } from './lib/comingSoon';
  import { formatBytes } from './lib/format';
  import type { PickerOption } from './lib/modelPicker';
  import { displayName, fitFor } from './lib/plan';
  import { stepModels, stepModelSelection, stepModelValue } from './lib/stepRows';
  import type { CatalogModel, DeviceInfo, UiSettings } from './lib/types';

  const STANDARD_OPTION_ID = '__standard__';

  export let step: string;
  export let models: readonly CatalogModel[];
  export let settings: Pick<UiSettings, 'step_stages'>;
  export let updateSettings: (patch: Partial<UiSettings>) => void;
  export let label: string;
  export let tip: string;
  export let showHead = true;
  export let disabled = false;
  export let device: DeviceInfo | undefined = undefined;
  /** Optional unavailability reason tag (e.g. from `lib/videoEngines.ts`), empty when runnable. */
  export let unavailableReason: ((model: CatalogModel) => string) | undefined = undefined;

  $: candidates = stepModels(step, models);
  $: selected = stepModelValue(settings, step, models);

  function buildOptions(
    list: readonly CatalogModel[],
    activeId: string,
    activeDevice: DeviceInfo | undefined,
    reasonFor: ((model: CatalogModel) => string) | undefined,
  ): PickerOption[] {
    const items: PickerOption[] = [
      {
        modelId: STANDARD_OPTION_ID,
        name: 'Standard',
        presets: [],
        role: '',
        notes: [],
        chosen: activeId === '',
        disabled: false,
        disabledReason: '',
        own: false,
      },
    ];
    for (const model of list) {
      const soon = isComingSoon(model);
      if (soon) {
        items.push({
          modelId: model.model_id,
          name: displayName(model),
          suffix: ' · soon',
          presets: [],
          role: '',
          notes: [],
          chosen: false,
          disabled: true,
          disabledReason: '',
          own: false,
          soon: true,
          title: 'Coming in an update.',
        });
        continue;
      }
      const customReason = reasonFor?.(model) ?? '';
      const tooHeavy = !customReason && fitFor(model, activeDevice) === 'too_heavy';
      const reasonTag = customReason || (tooHeavy ? 'needs more memory' : '');
      const suffix = reasonTag
        ? ` · ${reasonTag}`
        : !model.installed && model.size_bytes > 0
          ? ` · ${formatBytes(model.size_bytes)}`
          : '';
      items.push({
        modelId: model.model_id,
        name: displayName(model),
        suffix,
        presets: [],
        role: '',
        notes: [],
        chosen: activeId === model.model_id,
        disabled: Boolean(reasonTag),
        disabledReason: '',
        own: false,
        title: reasonTag
          ? tooHeavy
            ? 'Needs more memory than this device has.'
            : reasonTag
          : undefined,
      });
    }
    return items;
  }

  $: options = buildOptions(candidates, selected, device, unavailableReason);

  function choose(modelId: string): void {
    if (disabled) return;
    if (modelId === STANDARD_OPTION_ID) {
      updateSettings({ step_stages: stepModelSelection(settings, step, '', models) });
      return;
    }
    const target = candidates.find((candidate) => candidate.model_id === modelId);
    if (!target || isComingSoon(target)) return;
    const customReason = unavailableReason?.(target) ?? '';
    if (customReason || fitFor(target, device) === 'too_heavy') return;
    updateSettings({ step_stages: stepModelSelection(settings, step, modelId, models) });
  }
</script>

{#if candidates.length > 0}
  <div class="step-model-select" class:no-head={!showHead}>
    <ModelPicker compact {showHead} {label} {tip} menuName={label} {options} {disabled} {choose} />
  </div>
{/if}

<style>
  .step-model-select {
    margin-top: var(--space-2);
  }
  .step-model-select.no-head {
    margin-top: 0;
  }
</style>
