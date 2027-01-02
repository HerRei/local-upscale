<script lang="ts">
  import { detectPlatform, type FfmpegPlatform } from './lib/platform';

  import { onDestroy, onMount } from 'svelte';

  import {
    checkExternalFFmpeg,
    chooseExternalFFmpeg,
    detectExternalFFmpeg,
    ffmpegInstallHint,
    isTauri,
    openFfmpegDownloadPage,
    openTerminalWithInstallCommand,
    type FfmpegCheck,
  } from './lib/api';
  import { INSTALL_COMMANDS } from './lib/ffmpeg';
  import { t } from './lib/i18n';
  import { plainError } from './lib/plainError';
  import Dialog from './Dialog.svelte';

  /** Why the notice opened: a video LocalSR cannot decode, or an H.264/HEVC export. */
  export let context: 'open' | 'export' = 'open';
  export let mediaNames: string[] = [];
  export let platform: FfmpegPlatform = detectPlatform();
  /** FFmpeg programs the engine found on this computer, not yet run. */
  export let installed: string[] = [];
  /** The label of this platform's own codecs ("macOS"), or empty when it has none. */
  export let systemCodecs = '';
  /** The container of the export that needs FFmpeg. */
  export let container = 'mp4';
  /** The requested video codec when context is 'export' (e.g. 'h264', 'hevc', 'prores'). */
  export let codec = '';
  /** The user picked or LocalSR found an installed FFmpeg. */
  export let onSelected: (path: string) => Promise<void> | void;
  export let onClose: () => void;

  let note = '';
  let busy = false;
  let copied = false;
  let active = true;
  let generation = 0;
  let command = INSTALL_COMMANDS[platform];
  let hintNote = '';

  onDestroy(() => {
    active = false;
    generation += 1;
  });

  function close(): void {
    active = false;
    generation += 1;
    onClose();
  }

  function exportMissingCodecError(check: FfmpegCheck): string {
    if (!check.ok) return '';
    if (codec === 'h264' && !check.h264) {
      return `This FFmpeg (${check.version}) has no H.264 encoder.`;
    }
    if (codec === 'hevc' && !check.hevc) {
      return `This FFmpeg (${check.version}) has no HEVC encoder.`;
    }
    if (codec === 'prores' && !check.prores) {
      return `This FFmpeg (${check.version}) has no ProRes encoder.`;
    }
    return '';
  }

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

  // Linux has no system H.264/HEVC codecs: offer the FFmpeg installed there with one click.
  // LocalSR runs it only after that click, to check it, and then remembers it in Settings.
  $: systemOffer = platform === 'linux' ? (installed[0] ?? '') : '';

  async function validateAndSelect(
    path: string,
    current: number,
    formatUnusable: boolean,
  ): Promise<void> {
    const check = await checkExternalFFmpeg(path);
    if (!active || current !== generation) return;
    const missingCodec = context === 'export' ? exportMissingCodecError(check) : '';
    const refused =
      context === 'export' || formatUnusable
        ? !check.ok || Boolean(missingCodec)
        : !check.ok && !check.version;
    if (refused) {
      const reason = check.error || missingCodec;
      note = formatUnusable ? $t('ffmpeg.system.unusable', { path, error: reason }) : reason;
      return;
    }
    note = '';
    await onSelected(path);
  }

  async function useSystem(path: string): Promise<void> {
    const current = ++generation;
    busy = true;
    try {
      await validateAndSelect(path, current, true);
    } catch (error) {
      if (!active || current !== generation) return;
      note = plainError(error).message;
    } finally {
      if (current === generation) busy = false;
    }
  }

  async function find(): Promise<void> {
    const current = ++generation;
    busy = true;
    try {
      const found = await detectExternalFFmpeg();
      if (!active || current !== generation) return;
      if (found.length) {
        await validateAndSelect(found[0], current, platform === 'linux');
      } else {
        note = $t('ffmpeg.note.noneFound');
      }
    } catch (error) {
      if (!active || current !== generation) return;
      note = plainError(error).message;
    } finally {
      if (current === generation) busy = false;
    }
  }

  async function choose(): Promise<void> {
    const current = ++generation;
    busy = true;
    try {
      const path = await chooseExternalFFmpeg('');
      if (!path || !active || current !== generation) return;
      await validateAndSelect(path, current, false);
    } catch (error) {
      if (!active || current !== generation) return;
      note = plainError(error).message;
    } finally {
      if (current === generation) busy = false;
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
      note = $t('ffmpeg.note.terminalFailed', { error: plainError(error).message });
    }
  }
</script>

<Dialog dialogClass="ffmpeg-notice" titleId="ffmpeg-notice-title" closeOnScrim onClose={close}>
  <h2 id="ffmpeg-notice-title">{title}</h2>
  {#if mediaNames.length}<p class="ffmpeg-files">{mediaNames.join(', ')}</p>{/if}
  <p>
    {#each bodyParts as part, index}{part}{#if index < bodyParts.length - 1}<code>
          {command}
        </code>{/if}{/each}
  </p>
  <div class="ffmpeg-command">
    <code>{command}</code>
    <button class="button compact" on:click={copyCommand}>
      {copied ? $t('common.copied') : $t('ffmpeg.copyCommand')}
    </button>
  </div>
  {#if systemOffer}
    <p>{$t('ffmpeg.system.offer')}</p>
    <div class="ffmpeg-command ffmpeg-system">
      <code>{systemOffer}</code>
      <button
        class="button primary compact"
        disabled={busy}
        on:click={() => void useSystem(systemOffer)}
      >
        {$t('ffmpeg.action.useSystem')}
      </button>
    </div>
  {/if}
  {#if hintNote}<p class="ffmpeg-fineprint">{hintNote}</p>{/if}
  <p class="ffmpeg-fineprint">{$t('ffmpeg.fineprint')}</p>
  {#if note}<p class="ffmpeg-note" role="status">{note}</p>{/if}
  <div class="modal-actions">
    <button class="button" on:click={close}>{$t('common.notNow')}</button>
    <button class="button" disabled={busy} on:click={choose}>{$t('ffmpeg.action.choose')}</button>
    <button class="button" disabled={busy} on:click={find}>{$t('ffmpeg.action.find')}</button>
    {#if isTauri()}
      <button class="button" class:primary={!systemOffer} on:click={runInTerminal}>
        {$t('ffmpeg.action.installInTerminal')}
      </button>
    {:else}
      <button
        class="button primary"
        on:click={() =>
          openFfmpegDownloadPage().catch((error) => (note = plainError(error).message))}
      >
        {$t('ffmpeg.action.install')}
      </button>
    {/if}
  </div>
</Dialog>
