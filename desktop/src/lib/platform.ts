import { translate, type Translator } from './i18n';

export type FfmpegPlatform = 'macos' | 'windows' | 'linux';

export function detectPlatform(userAgent = navigator.userAgent): FfmpegPlatform {
  if (/windows/i.test(userAgent)) return 'windows';
  if (/mac os|macintosh/i.test(userAgent)) return 'macos';
  return 'linux';
}

/** The operating system as the window reports it, from `navigator.platform`. */
export function systemPlatform(platform = navigator.platform): FfmpegPlatform {
  if (/Mac/.test(platform)) return 'macos';
  if (/Win/.test(platform)) return 'windows';
  return 'linux';
}

/** What the system calls the app that shows files and folders. */
export function fileManagerName(platform: FfmpegPlatform, tr: Translator = translate): string {
  return platform === 'macos'
    ? 'Finder'
    : platform === 'windows'
      ? tr('common.fileManager.windows')
      : tr('common.fileManager.linux');
}
