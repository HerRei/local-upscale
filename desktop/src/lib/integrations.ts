import { translate, type Translator } from './i18n';
import type { IntegrationStatus } from './types';

/** The System integrations dialog's line, in the window's language: the host reports what is
 * installed and on which OS (`integrations.rs`), and its own `summary` is English only. */
export function integrationSummary(
  status: Pick<IntegrationStatus, 'installed' | 'platform'>,
  tr: Translator = translate,
): string {
  if (!status.installed) return tr('integrations.summary.notInstalled');
  switch (status.platform) {
    case 'macos':
      return tr('integrations.summary.installedMacos');
    case 'windows':
      return tr('integrations.summary.installedWindows');
    case 'linux':
      return tr('integrations.summary.installedLinux');
    default:
      return tr('integrations.summary.installed');
  }
}
