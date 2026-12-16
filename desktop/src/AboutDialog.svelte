<script lang="ts">
  import BrandMark from './BrandMark.svelte';
  import OpenerFeedback from './OpenerFeedback.svelte';
  import { modal } from './lib/modal';
  import type { AppSnapshot, PortableInfo } from './lib/types';

  const DEFAULT_LICENCE_LINE =
    'This software uses libraries from the FFmpeg project under the LGPLv2.1. LocalSR does not own FFmpeg. LocalSR is free software under the GNU AGPL v3 with the additional terms in LICENSE-EXCEPTIONS, and comes with no warranty. Corresponding source and third-party notices are published with each download.';
  const LABS_BUILD_TITLE = 'A trial build. Tested on few devices so far.';

  export let about: AppSnapshot['about'] = undefined;
  export let version = '';
  export let portable: PortableInfo | null = null;
  export let build: AppSnapshot['build'] = undefined;
  export let onOpenLicences: () => Promise<void> | void;
  export let onOpenSource: () => Promise<void> | void;
  export let onClose: () => void;

  let linkError: unknown = null;

  $: displayVersion = about?.version || version;
  $: licenceLine = about?.licence_line || DEFAULT_LICENCE_LINE;
  $: portableLine =
    about?.portable_line ||
    (portable?.data_directory ? `This copy keeps its data in ${portable.data_directory}.` : '');
  $: armLabs = Boolean(build?.labs && build?.arch === 'arm64');

  async function openLink(run: () => Promise<void> | void): Promise<void> {
    linkError = null;
    try {
      await run();
    } catch (error) {
      linkError = error;
    }
  }

  function handleBackdrop(event: MouseEvent): void {
    if (event.target === event.currentTarget) onClose();
  }
</script>

<div class="modal-backdrop" role="presentation" on:click={handleBackdrop}>
  <div
    class="modal about-modal"
    role="dialog"
    aria-modal="true"
    aria-labelledby="about-title"
    tabindex="-1"
    use:modal={onClose}
  >
    <h2 id="about-title">About LocalSR</h2>

    <div class="about-identity">
      <div class="about-mark" aria-hidden="true">
        <BrandMark size={24} />
      </div>
      <div class="about-copy">
        <div class="about-version-line">
          <strong
            >LocalSR{displayVersion ? ` ${displayVersion}` : ''}{#if armLabs}{' '}· Windows on ARM{/if}</strong
          >
          {#if armLabs}
            <span class="pill labs" title={LABS_BUILD_TITLE}>Labs</span>
          {/if}
        </div>
        <p class="about-tagline">Free, offline upscaling and restoring.</p>
      </div>
    </div>

    <div class="about-credits">
      <p>{licenceLine}</p>
      {#if portableLine}
        <p>{portableLine}</p>
      {/if}
    </div>

    <div class="about-links">
      <button type="button" class="link-button" on:click={() => void openLink(onOpenLicences)}
        >Licences of models and libraries</button
      >
      <button type="button" class="link-button" on:click={() => void openLink(onOpenSource)}
        >Source code</button
      >
    </div>

    {#if linkError}
      <div class="about-link-error">
        <OpenerFeedback error={linkError} kind="link" />
      </div>
    {/if}

    <div class="modal-actions">
      <button type="button" class="button" data-autofocus on:click={onClose}>Close</button>
    </div>
  </div>
</div>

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
    color: var(--secondary);
    font-size: var(--text-md);
  }
  .about-credits {
    display: grid;
    gap: var(--space-4);
    margin: var(--space-5) 0;
    padding-left: calc(var(--space-7) + var(--space-5));
  }
  .about-credits p {
    margin: 0;
    color: var(--secondary);
    font-size: var(--text-md);
    line-height: var(--leading-text);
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
