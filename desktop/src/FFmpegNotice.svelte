<script lang="ts">
  import { detectPlatform } from './lib/platform';

  import { onMount } from 'svelte';

  import {
    chooseExternalFFmpeg,
    detectExternalFFmpeg,
    ffmpegInstallHint,
    isTauri,
    openFfmpegDownloadPage,
    openTerminalWithInstallCommand,
  } from './lib/api';
  import { INSTALL_COMMANDS } from './lib/ffmpeg';
  import { t } from './lib/i18n';
  import { modal } from './lib/modal';

  /** Why the notice opened: a video LocalSR cannot decode, or an H.264/HEVC export. */
  export let context: 'open' | 'export' = 'open';
  export let mediaNames: string[] = [];
  const platform = detectPlatform();
  /** The label of this platform's own codecs ("macOS"), or empty when it has none. */
  export let systemCodecs = '';
  /** The container of the export that needs FFmpeg. */
  export let container = 'mp4';
  /** The user picked or LocalSR found an installed FFmpeg. */
  export let onSelected: (path: string) => Promise<void> | void;
  export let onClose: () => void;

  let note = '';
  let busy = false;
  let copied = false;
  let command = INSTALL_COMMANDS[platform];
  let hintNote = '';

  onMount(async () => {
    try {
      const hint = await ffmpegInstallHint();
      if (hint) {
        command = hint.command;
        hintNote = hint.note;
      }
    } catch {
      // Without a hint the notice keeps the generic command for this platform.
    }
  });

  const CMD_TOKEN = '\u0000CMD\u0000';

  $: title =
    context === 'export'
      ? systemCodecs && container !== 'mp4'
        ? $t('ffmpeg.title.exportMkv')
        : $t('ffmpeg.title.export')
      : $t('ffmpeg.title.open', { count: Math.max(1, mediaNames.length) });

  $: bodyText =
    context === 'export' && systemCodecs
      ? $t('ffmpeg.body.exportSystem', { system: systemCodecs, command: CMD_TOKEN })
      : systemCodecs
        ? $t('ffmpeg.body.openSystem', { system: systemCodecs, command: CMD_TOKEN })
        : context === 'export'
          ? $t('ffmpeg.body.exportOther', { command: CMD_TOKEN })
          : $t('ffmpeg.body.openOther', { command: CMD_TOKEN });
  $: bodyParts = bodyText.split(CMD_TOKEN);

  async function find(): Promise<void> {
    busy = true;
    try {
      const found = await detectExternalFFmpeg();
      if (found.length) {
        note = '';
        await onSelected(found[0]);
      } else {
        note = $t('ffmpeg.note.noneFound');
      }
    } catch (error) {
      note = String(error);
    } finally {
      busy = false;
    }
  }

  async function choose(): Promise<void> {
    try {
      const path = await chooseExternalFFmpeg('');
      if (path) {
        note = '';
        await onSelected(path);
      }
    } catch (error) {
      note = String(error);
    }
  }

  async function copyCommand(): Promise<void> {
    try {
      await navigator.clipboard.writeText(command);
      copied = true;
      setTimeout(() => (copied = false), 1600);
    } catch {
      note = $t('ffmpeg.note.copyUnavailable', { command });
    }
  }

  async function runInTerminal(): Promise<void> {
    try {
      await openTerminalWithInstallCommand(command);
      note = $t('ffmpeg.note.terminalRunning');
    } catch (error) {
      note = $t('ffmpeg.note.terminalFailed', { error: String(error) });
    }
  }

  function closeFromBackdrop(event: MouseEvent): void {
    if (event.target === event.currentTarget) onClose();
  }
</script>

<!-- svelte-ignore a11y_no_static_element_interactions a11y_click_events_have_key_events -->
<div class="modal-backdrop" role="presentation" on:click={closeFromBackdrop}>
  <div
    class="modal ffmpeg-notice"
    role="dialog"
    aria-modal="true"
    aria-labelledby="ffmpeg-notice-title"
    tabindex="-1"
    use:modal={onClose}
  >
    <h2 id="ffmpeg-notice-title">{title}</h2>
    {#if mediaNames.length}<p class="ffmpeg-files">{mediaNames.join(', ')}</p>{/if}
    <p>
      {#each bodyParts as part, index}{part}{#if index < bodyParts.length - 1}<code>{command}</code
          >{/if}{/each}
    </p>
    <div class="ffmpeg-command">
      <code>{command}</code>
      <button class="button compact" on:click={copyCommand}
        >{copied ? $t('common.copied') : $t('ffmpeg.copyCommand')}</button
      >
    </div>
    {#if hintNote}<p class="ffmpeg-fineprint">{hintNote}</p>{/if}
    <p class="ffmpeg-fineprint">{$t('ffmpeg.fineprint')}</p>
    {#if note}<p class="ffmpeg-note" role="status">{note}</p>{/if}
    <div class="modal-actions">
      <button class="button" on:click={onClose}>{$t('common.notNow')}</button>
      <button class="button" on:click={choose}>{$t('ffmpeg.action.choose')}</button>
      <button class="button" disabled={busy} on:click={find}>{$t('ffmpeg.action.find')}</button>
      {#if isTauri()}
        <button class="button primary" on:click={runInTerminal}
          >{$t('ffmpeg.action.installInTerminal')}</button
        >
      {:else}
        <button
          class="button primary"
          on:click={() => openFfmpegDownloadPage().catch((error) => (note = String(error)))}
          >{$t('ffmpeg.action.install')}</button
        >
      {/if}
    </div>
  </div>
</div>
