<script lang="ts">
  import BrandMark from './BrandMark.svelte';
  import OpenerFeedback from './OpenerFeedback.svelte';
  import { isIntelMacEdition, isWindowsArmLabsEdition } from './lib/buildEdition';
  import { t, translate, type MessageKey, type Translator } from './lib/i18n';
  import Dialog from './Dialog.svelte';
  import type { AppSnapshot, PortableInfo } from './lib/types';

  export let about: AppSnapshot['about'] = undefined;
  export let version = '';
  export let portable: PortableInfo | null = null;
  export let build: AppSnapshot['build'] = undefined;
  export let onOpenLicences: () => Promise<void> | void;
  export let onOpenSource: () => Promise<void> | void;
  export let onClose: () => void;

  let linkError: unknown = null;

  $: displayVersion = about?.version || version;
  // The host sends its lines in English: one that matches the catalog's English text is shown
  // in the UI language, and only a line of its own is shown as sent (GUI round 2, D2-11).
  const hostLine = (line: string | undefined, key: MessageKey, tr: Translator): string =>
    line && line === translate(key, undefined, 'en') ? tr(key) : (line ?? '');
  $: licenceLine =
    hostLine(about?.licence_line, 'about.defaultLicenceLine', $t) || $t('about.defaultLicenceLine');
  $: portableLine =
    hostLine(about?.portable_line, 'native.about.portableLine', $t) ||
    (portable?.data_directory
      ? $t('about.portableDataDir', { path: portable.data_directory })
      : '');
  $: armLabs = isWindowsArmLabsEdition(build);
  $: intelMac = isIntelMacEdition(build);
  $: editionSuffix = intelMac
    ? $t('settings.privacy.version.intelMac')
    : armLabs
      ? $t('settings.privacy.version.windowsArm')
      : '';
  $: showLabsPill = Boolean(build?.labs && (intelMac || armLabs));
  $: labsTitle = intelMac ? $t('common.intelMacLabsTitle') : $t('common.labsBuildTitle');

  async function openLink(run: () => Promise<void> | void): Promise<void> {
    linkError = null;
    try {
      await run();
    } catch (error) {
      linkError = error;
    }
  }
</script>

<Dialog dialogClass="about-modal" titleId="about-title" closeOnScrim {onClose}>
  <h2 id="about-title">{$t('about.title')}</h2>

  <div class="about-identity">
    <div class="about-mark" aria-hidden="true">
      <BrandMark size={24} />
    </div>
    <div class="about-copy">
      <div class="about-version-line">
        <strong>
          LocalSR{displayVersion ? ` ${displayVersion}` : ''}{#if editionSuffix}{' '}· {editionSuffix}{/if}
        </strong>
        {#if showLabsPill}
          <span class="pill labs" title={labsTitle}>{$t('common.labs')}</span>
        {/if}
      </div>
      <p class="about-tagline">{$t('about.tagline')}</p>
    </div>
  </div>

  <div class="about-credits">
    <p>{licenceLine}</p>
    {#if portableLine}
      <p>{portableLine}</p>
    {/if}
  </div>

  <div class="about-links">
    <button type="button" class="link-button" on:click={() => void openLink(onOpenLicences)}>
      {$t('about.licencesLink')}
    </button>
    <button type="button" class="link-button" on:click={() => void openLink(onOpenSource)}>
      {$t('about.sourceCodeLink')}
    </button>
  </div>

  {#if linkError}
    <div class="about-link-error">
      <OpenerFeedback error={linkError} kind="link" />
    </div>
  {/if}

  <div class="modal-actions">
    <button type="button" class="button" data-autofocus on:click={onClose}>
      {$t('common.close')}
    </button>
  </div>
</Dialog>

<style>
  .about-identity {
    display: flex;
    align-items: flex-start;
    gap: var(--space-5);
    margin-bottom: var(--space-5);
  }
  .about-mark {
    display: grid;
    place-items: center;
    flex: none;
    padding-top: var(--space-1);
    color: var(--text);
  }
  .about-copy {
    display: grid;
    gap: var(--space-2);
    min-width: 0;
  }
  .about-version-line {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: var(--space-3);
  }
  .about-version-line strong {
    color: var(--text);
    font-size: var(--text-lg);
    font-weight: var(--weight-semibold);
  }
  .about-tagline {
    margin: 0;
    min-width: 0;
    color: var(--secondary);
    font-size: var(--text-md);
    overflow-wrap: anywhere;
  }
  .about-credits {
    display: grid;
    grid-template-columns: minmax(0, 1fr);
    min-width: 0;
    gap: var(--space-4);
    margin: var(--space-5) 0;
    padding-left: calc(var(--space-7) + var(--space-5));
  }
  .about-credits p {
    margin: 0;
    min-width: 0;
    color: var(--secondary);
    font-size: var(--text-md);
    line-height: var(--leading-text);
    overflow-wrap: anywhere;
  }
  .about-links {
    display: flex;
    flex-wrap: wrap;
    gap: var(--space-6);
    padding-left: calc(var(--space-7) + var(--space-5));
  }
  .about-link-error {
    margin-top: var(--space-3);
    padding-left: calc(var(--space-7) + var(--space-5));
  }
</style>
