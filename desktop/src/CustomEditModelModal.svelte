<script lang="ts">
  import HelpTip from './HelpTip.svelte';
  import { chooseEditModelFile, saveCustomEditModel } from './lib/api';
  import {
    CUSTOM_EDIT_FAMILIES,
    EDIT_GIB,
    customEditFamilySpec,
    customEditPreviewModel,
    editCapacity,
    editFamilyLabel,
    editFitFor,
    editFitLabel,
    editHardwareLabel,
    editModelOverMinimum,
    editNeededMemory,
    editRecommendedSize,
    editRunsOnCpu,
    editSystemMemoryState,
    type EditExpertState,
    type EditSystemMemoryState,
  } from './lib/editing';
  import type { Fit } from './lib/plan';
  import { formatBytes } from './lib/format';
  import { activeLocale, formatNumber, t } from './lib/i18n';
  import Dialog from './Dialog.svelte';
  import InlineMessage from './InlineMessage.svelte';
  import { formatActionErrorLine, type ActionError } from './lib/actionError';
  import type { CapabilityInfo, CustomEditModel, DeviceInfo, EditModel } from './lib/types';

  export let initial: CustomEditModel | undefined = undefined;
  export let customModel: EditModel | undefined = undefined;
  export let capabilities: CapabilityInfo | undefined = undefined;
  export let device: DeviceInfo | undefined = undefined;
  export let expert: EditExpertState | undefined = undefined;
  export let liveAvailableRam = 0;
  export let editRuntime = '';
  export let chooseRuntime: () => Promise<void>;
  export let saved: () => Promise<void>;
  export let close: () => void;
  export let actionError: ActionError | null = null;
  export let onShowErrorDetails: ((error: ActionError) => void) | undefined = undefined;

  function initialSizes(): Record<string, number> {
    if (!initial || !customModel || initial.family !== customModel.family) return {};
    const paths: Record<string, string> = {
      diffusion: initial.diffusion_path,
      text_encoder: initial.text_encoder_path,
      vision: initial.vision_path,
      vae: initial.vae_path,
    };
    const out: Record<string, number> = {};
    for (const file of customModel.files) {
      if (file.size_bytes > 0 && paths[file.role]) {
        out[file.role] = file.size_bytes;
      }
    }
    return out;
  }

  let family = initial?.family || CUSTOM_EDIT_FAMILIES[0].id;
  let diffusionPath = initial?.diffusion_path || '';
  let textEncoderPath = initial?.text_encoder_path || '';
  let visionPath = initial?.vision_path || '';
  let vaePath = initial?.vae_path || '';
  let sizes: Record<string, number> = initialSizes();
  let detectedFamilyId = '';
  let errorMessage = '';
  let checking = false;

  $: fmtInt = (n: number) => formatNumber(n, { useGrouping: false }, $activeLocale);
  $: fmtNum = (n: number) =>
    formatNumber(n, { useGrouping: false, maximumFractionDigits: 2 }, $activeLocale);
  $: fmtBytes = (bytes: number) => formatBytes(bytes, undefined, $activeLocale);
  $: detectedNote = detectedFamilyId
    ? $t('customEditModel.detectedFamily', { family: editFamilyLabel(detectedFamilyId) })
    : '';

  $: spec = customEditFamilySpec(family);
  $: allPicked = Boolean(
    diffusionPath && textEncoderPath && vaePath && (!spec.needsVision || visionPath),
  );
  $: previewReady =
    allPicked &&
    (sizes.diffusion ?? 0) > 0 &&
    (sizes.text_encoder ?? 0) > 0 &&
    (sizes.vae ?? 0) > 0 &&
    (!spec.needsVision || (sizes.vision ?? 0) > 0);
  $: previewModel = previewReady ? customEditPreviewModel(spec.id, sizes) : undefined;
  $: previewExpert = expert ?? {
    textEncoder: 'auto' as const,
    vae: 'auto' as const,
    vramLimitMb: 0,
    allowAnySize: false,
    allowOverMinimum: false,
  };
  $: previewFit =
    previewModel && capabilities
      ? editFitFor(previewModel, capabilities, device, false, previewExpert)
      : 'unknown';
  $: previewOverMinimum =
    previewModel && capabilities
      ? editModelOverMinimum(previewModel, capabilities, device, previewExpert)
      : false;
  $: previewRecommended =
    previewModel && capabilities
      ? editRecommendedSize(previewModel, capabilities, device, previewExpert, undefined)
      : 512;
  $: previewSys =
    previewModel && capabilities
      ? editSystemMemoryState(
          previewModel,
          capabilities,
          device,
          previewRecommended,
          previewExpert,
          undefined,
          liveAvailableRam,
        )
      : undefined;
  $: previewNeeds = previewModel
    ? editNeededMemory(previewModel, device, capabilities, previewExpert)
    : undefined;
  $: previewFitLine =
    previewModel && capabilities
      ? buildFitLine(
          previewModel,
          capabilities,
          device,
          previewFit,
          previewOverMinimum,
          previewRecommended,
          previewSys,
          previewNeeds,
          $t,
        )
      : null;

  function buildFitLine(
    model: EditModel,
    caps: CapabilityInfo,
    dev: DeviceInfo | undefined,
    fit: Fit | 'unknown',
    overMinimum: boolean,
    recommended: number,
    sys: EditSystemMemoryState | undefined,
    needs: { gb: number; where: 'unified' | 'system' | 'gpu' } | undefined,
    tr: typeof $t,
  ): { warn: boolean; text: string } {
    const isMac = dev?.id === 'mps';
    const sysTooHeavy = Boolean(sys?.minimumExceedsTotal);
    const cardGb = Math.round(editCapacity(caps, dev, model) / EDIT_GIB);

    if (sysTooHeavy && sys) {
      return {
        warn: true,
        text: isMac
          ? tr('customEditModel.fit.sysTooHeavyMac', {
              needGb: fmtInt(sys.neededGb),
              totalGb: fmtInt(sys.totalGb),
            })
          : tr('customEditModel.fit.sysTooHeavyOther', {
              needGb: fmtInt(sys.neededGb),
              totalGb: fmtInt(sys.totalGb),
            }),
      };
    }
    if (fit === 'too_heavy' && !overMinimum) {
      if (!dev) {
        return {
          warn: true,
          text: tr('customEditModel.fit.tooHeavyNoDevice', {
            hardware: editHardwareLabel(caps, dev, model, undefined, tr),
          }),
        };
      }
      const needGb = needs?.gb ?? 0;
      return {
        warn: true,
        text: isMac
          ? tr('customEditModel.fit.tooHeavyMac', {
              needGb: fmtInt(needGb),
              cardGb: fmtInt(cardGb),
            })
          : tr('customEditModel.fit.tooHeavyGpu', {
              needGb: fmtInt(needGb),
              cardGb: fmtInt(cardGb),
            }),
      };
    }

    const free = sys?.exceedsAvailable
      ? tr('customEditModel.fit.freeSuffix', { gb: sys.availableGbText })
      : '';
    const px = fmtInt(recommended);

    if (overMinimum) {
      const needGb = needs?.gb ?? 0;
      return {
        warn: true,
        text: isMac
          ? tr('customEditModel.fit.overMinimumMac', {
              needGb: fmtInt(needGb),
              cardGb: fmtInt(cardGb),
              px,
              free,
            })
          : tr('customEditModel.fit.overMinimumGpu', {
              needGb: fmtInt(needGb),
              cardGb: fmtInt(cardGb),
              px,
              free,
            }),
      };
    }
    if (fit === 'heavy') {
      const systemTight =
        !isMac &&
        sys &&
        (editRunsOnCpu(model) || sys.neededBytes > caps.system_ram_total * (2 / 3));
      const fitText = editFitLabel('heavy', tr);
      if (systemTight) {
        return {
          warn: true,
          text: tr('customEditModel.fit.heavySystem', {
            fit: fitText,
            needGb: fmtInt(sys.neededGb),
            totalGb: fmtInt(sys.totalGb),
            px,
            free,
          }),
        };
      }
      const needGb = needs?.gb ?? 0;
      return {
        warn: true,
        text: isMac
          ? tr('customEditModel.fit.heavyMac', {
              fit: fitText,
              needGb: fmtInt(needGb),
              cardGb: fmtInt(cardGb),
              px,
              free,
            })
          : tr('customEditModel.fit.heavyGpu', {
              fit: fitText,
              needGb: fmtInt(needGb),
              cardGb: fmtInt(cardGb),
              px,
              free,
            }),
      };
    }
    if (fit === 'runs') {
      const fitText = editFitLabel('runs', tr);
      if (!isMac && needs?.where === 'system') {
        return {
          warn: Boolean(sys?.exceedsAvailable),
          text: tr('customEditModel.fit.runsSystem', {
            fit: fitText,
            needGb: fmtInt(sys?.neededGb ?? needs.gb),
            px,
            free,
          }),
        };
      }
      const needGb = needs?.gb ?? 0;
      return {
        warn: Boolean(sys?.exceedsAvailable),
        text: isMac
          ? tr('customEditModel.fit.runsMac', {
              fit: fitText,
              needGb: fmtInt(needGb),
              px,
              free,
            })
          : tr('customEditModel.fit.runsGpu', {
              fit: fitText,
              needGb: fmtInt(needGb),
              px,
              free,
            }),
      };
    }
    return {
      warn: true,
      text: editHardwareLabel(caps, dev, model, undefined, tr),
    };
  }

  function fileName(path: string): string {
    return path.split(/[/\\]/).pop() || path;
  }

  async function pickFile(role: 'diffusion' | 'text_encoder' | 'vision' | 'vae'): Promise<void> {
    errorMessage = '';
    try {
      const pick = await chooseEditModelFile(role);
      if (!pick) return;
      if (role === 'diffusion') {
        diffusionPath = pick.path;
        if (pick.detected_family) {
          family = pick.detected_family;
          detectedFamilyId = pick.detected_family;
        } else {
          detectedFamilyId = '';
        }
      } else if (role === 'text_encoder') {
        textEncoderPath = pick.path;
      } else if (role === 'vision') {
        visionPath = pick.path;
      } else {
        vaePath = pick.path;
      }
      if (pick.size_bytes > 0) {
        sizes = { ...sizes, [role]: pick.size_bytes };
      }
    } catch (error) {
      errorMessage = String(error);
    }
  }

  async function checkAndSave(): Promise<void> {
    if (!allPicked || !editRuntime || checking) return;
    checking = true;
    errorMessage = '';
    try {
      const custom: CustomEditModel = {
        family: spec.id,
        diffusion_path: diffusionPath,
        text_encoder_path: textEncoderPath,
        vision_path: spec.needsVision ? visionPath : '',
        vae_path: vaePath,
      };
      await saveCustomEditModel(custom, editRuntime);
      await saved();
    } catch (error) {
      errorMessage = String(error);
    } finally {
      checking = false;
    }
  }
</script>

<Dialog
  dialogClass="custom-edit-modal"
  titleId="custom-edit-title"
  canClose={!checking}
  onClose={close}
>
  <h2 id="custom-edit-title">{$t('customEditModel.title')}</h2>
  <p>
    {$t('customEditModel.intro')}
  </p>

  <div class="custom-edit-form">
    <div class="field-row">
      <span class="label-with-tip"
        ><label for="custom-edit-family">{$t('customEditModel.familyLabel')}</label><HelpTip
          label={$t('customEditModel.familyLabel')}
          text={$t('customEditModel.familyTip', {
            steps: fmtInt(spec.defaultSteps),
            cfg: fmtNum(spec.cfgScale),
          })}
        /></span
      >
      <select
        id="custom-edit-family"
        bind:value={family}
        disabled={checking}
        on:change={() => {
          errorMessage = '';
          detectedFamilyId = '';
        }}
      >
        {#each CUSTOM_EDIT_FAMILIES as item (item.id)}
          <option value={item.id}>{item.label}</option>
        {/each}
      </select>
    </div>
    {#if detectedNote}<p class="custom-edit-meta">{detectedNote}</p>{/if}

    <div class="custom-edit-files">
      <div class="custom-edit-file">
        <div class="custom-edit-file-info">
          <span class="custom-edit-role">{$t('customEditModel.role.diffusion')}</span>
          <span class="custom-edit-path" title={diffusionPath || undefined}>
            {diffusionPath
              ? fileName(diffusionPath)
              : $t('customEditModel.noFileChosen')}{#if sizes.diffusion}
              {' · '}{fmtBytes(sizes.diffusion)}
            {/if}
          </span>
        </div>
        <button
          class="button"
          type="button"
          disabled={checking}
          on:click={() => void pickFile('diffusion')}
          >{diffusionPath
            ? $t('settings.performance.engine.change')
            : $t('common.chooseEllipsis')}</button
        >
      </div>

      <div class="custom-edit-file">
        <div class="custom-edit-file-info">
          <span class="custom-edit-role">{$t('customEditModel.role.textEncoder')}</span>
          <span class="custom-edit-path" title={textEncoderPath || undefined}>
            {textEncoderPath
              ? fileName(textEncoderPath)
              : $t('customEditModel.noFileChosen')}{#if sizes.text_encoder}
              {' · '}{fmtBytes(sizes.text_encoder)}
            {/if}
          </span>
        </div>
        <button
          class="button"
          type="button"
          disabled={checking}
          on:click={() => void pickFile('text_encoder')}
          >{textEncoderPath
            ? $t('settings.performance.engine.change')
            : $t('common.chooseEllipsis')}</button
        >
      </div>

      {#if spec.needsVision}
        <div class="custom-edit-file">
          <div class="custom-edit-file-info">
            <span class="custom-edit-role">{$t('customEditModel.role.vision')}</span>
            <span class="custom-edit-path" title={visionPath || undefined}>
              {visionPath
                ? fileName(visionPath)
                : $t('customEditModel.noFileChosen')}{#if sizes.vision}
                {' · '}{fmtBytes(sizes.vision)}
              {/if}
            </span>
          </div>
          <button
            class="button"
            type="button"
            disabled={checking}
            on:click={() => void pickFile('vision')}
            >{visionPath
              ? $t('settings.performance.engine.change')
              : $t('common.chooseEllipsis')}</button
          >
        </div>
      {/if}

      <div class="custom-edit-file">
        <div class="custom-edit-file-info">
          <span class="custom-edit-role">VAE</span>
          <span class="custom-edit-path" title={vaePath || undefined}>
            {vaePath ? fileName(vaePath) : $t('customEditModel.noFileChosen')}{#if sizes.vae}
              {' · '}{fmtBytes(sizes.vae)}
            {/if}
          </span>
        </div>
        <button
          class="button"
          type="button"
          disabled={checking}
          on:click={() => void pickFile('vae')}
          >{vaePath
            ? $t('settings.performance.engine.change')
            : $t('common.chooseEllipsis')}</button
        >
      </div>
    </div>
  </div>

  {#if previewModel}
    {#if previewFitLine}
      <div class="fit" role="status">
        <i class:warn={previewFitLine.warn}></i>{previewFitLine.text}
      </div>
    {:else if previewNeeds}
      <p class="custom-edit-meta">
        {previewNeeds.where === 'unified'
          ? $t('customEditModel.estimatedMemoryUnified', {
              size: fmtBytes(previewModel.total_size_bytes),
              gb: fmtInt(previewNeeds.gb),
            })
          : previewNeeds.where === 'system'
            ? $t('customEditModel.estimatedMemorySystem', {
                size: fmtBytes(previewModel.total_size_bytes),
                gb: fmtInt(previewNeeds.gb),
              })
            : $t('customEditModel.estimatedMemoryGpu', {
                size: fmtBytes(previewModel.total_size_bytes),
                gb: fmtInt(previewNeeds.gb),
              })}
      </p>
    {/if}
  {/if}

  {#if !editRuntime}
    <p class="inline-warning" role="status">
      {$t('customEditModel.runtimeWarning')}
      <button class="link-button" type="button" on:click={() => void chooseRuntime()}
        >{$t('customEditModel.chooseRuntime')}</button
      >
    </p>
  {/if}

  {#if errorMessage}
    <InlineMessage raw={errorMessage} />
  {:else if actionError}
    {@const activeError = actionError}
    <InlineMessage
      raw={activeError.details || activeError.message}
      message={formatActionErrorLine(activeError)}
      context={activeError.context ?? ''}
      onDetails={onShowErrorDetails && (activeError.details || activeError.context)
        ? () => onShowErrorDetails?.(activeError)
        : undefined}
    />
  {/if}

  <div class="modal-actions">
    <button class="button" type="button" disabled={checking} on:click={close}
      >{$t('statusBar.action.cancel')}</button
    >
    <button
      class="button primary"
      type="button"
      disabled={checking || !allPicked || !editRuntime}
      on:click={() => void checkAndSave()}
      >{checking ? $t('customEditModel.checking') : $t('customEditModel.checkAndSave')}</button
    >
  </div>
</Dialog>
