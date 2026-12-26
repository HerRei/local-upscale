/**
 * The FFmpeg notice. LocalSR ships only royalty-free video formats (AV1, VP9,
 * FFV1 and more). On macOS the system's own codecs open and write H.264/HEVC;
 * elsewhere, and for formats macOS cannot read, an FFmpeg the user installed
 * does it. LocalSR never downloads or bundles that program.
 */
import type { CapabilityInfo, UiSettings } from './types';

/** `reason` value the worker sends with a probe failure a user's FFmpeg would fix. */
export const EXTERNAL_FFMPEG_REQUIRED = 'external_ffmpeg_required';

import type { FfmpegPlatform } from './platform';

/** One example install command per platform; the host refines it per distribution. */
export const INSTALL_COMMANDS: Record<FfmpegPlatform, string> = {
  macos: 'brew install ffmpeg',
  windows: 'winget install Gyan.FFmpeg',
  linux: 'sudo apt install ffmpeg',
};

/** The system codecs the worker reported, if this platform has any. */
export function systemCodecs(capabilities?: CapabilityInfo | null) {
  return capabilities?.media?.system_codecs ?? null;
}

/**
 * The system codec the "Automatic" video format exports with, as automatic_video_codec in
 * the worker picks it: the system's HEVC encoder, or `null` for LocalSR's own AV1. Windows
 * only takes a codec it can also decode (HEVC needs the HEVC Video Extensions for that),
 * then H.264, so LocalSR can still preview and reopen its export.
 */
export function automaticSystemCodec(
  system: { label: string; decode?: string[]; encode?: string[] } | null | undefined,
): 'hevc' | 'h264' | null {
  if (!system) return null;
  const windows = system.label.toLowerCase() === 'windows';
  for (const codec of windows ? (['hevc', 'h264'] as const) : (['hevc'] as const)) {
    if (!system.encode?.includes(codec)) continue;
    if (windows && !system.decode?.includes(codec)) continue;
    return codec;
  }
  return null;
}

/** FFmpeg programs the worker found on this computer and uses automatically. */
export function detectedFfmpeg(capabilities?: CapabilityInfo | null): string[] {
  return capabilities?.media?.external_ffmpeg?.detected ?? [];
}

/** Whether something other than a user-selected FFmpeg writes H.264/HEVC into `container`. */
export function externalCodecsAvailable(
  capabilities?: CapabilityInfo | null,
  container = 'mp4',
): boolean {
  const system = systemCodecs(capabilities);
  if (system && (system.containers ?? ['mp4']).includes(container)) return true;
  return detectedFfmpeg(capabilities).length > 0;
}

/** A failed media probe that a user-installed FFmpeg would turn into a preview. */
export function probeNeedsExternalFFmpeg(data: Record<string, unknown>): boolean {
  if (String(data.reason ?? '') === EXTERNAL_FFMPEG_REQUIRED) return true;
  // The message text can also identify the failure.
  return /patent-licensed format/i.test(String(data.error_message ?? ''));
}

/** An H.264/HEVC export was requested and nothing on this computer can write it. */
export function exportNeedsExternalFFmpeg(
  settings: UiSettings,
  capabilities?: CapabilityInfo | null,
): boolean {
  const codec = settings.video_codec ?? 'auto';
  return (
    settings.task === 'video' &&
    (codec === 'h264' || codec === 'hevc') &&
    !(settings.external_ffmpeg_path ?? '').trim() &&
    !externalCodecsAvailable(capabilities, settings.video_container ?? 'mp4')
  );
}
