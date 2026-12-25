import { describe, expect, it } from 'vitest';
import { translate } from './i18n';
import { integrationSummary } from './integrations';

describe('integrationSummary', () => {
  it('names what is installed on each OS', () => {
    expect(integrationSummary({ installed: false, platform: 'macos' })).toBe(
      'Optional file-manager actions are not installed.',
    );
    expect(integrationSummary({ installed: true, platform: 'macos' })).toBe(
      'Finder Quick Action and the optional localsr-next command are installed for this account.',
    );
    expect(integrationSummary({ installed: true, platform: 'windows' })).toContain('File Explorer');
    expect(integrationSummary({ installed: true, platform: 'linux' })).toContain('Nautilus');
    expect(integrationSummary({ installed: true, platform: 'freebsd' })).toBe(
      'System integrations are installed.',
    );
  });

  it('follows the window language instead of the host English', () => {
    const german = (key: Parameters<typeof translate>[0]) => translate(key, undefined, 'de');
    expect(integrationSummary({ installed: true, platform: 'windows' }, german)).toBe(
      'Die Explorer-Aktionen „Schnell“, „Beste“, aktuelle Einstellungen und Rezeptauswahl sind für dieses Benutzerkonto installiert.',
    );
    const chinese = (key: Parameters<typeof translate>[0]) => translate(key, undefined, 'zh-CN');
    expect(integrationSummary({ installed: true, platform: 'windows' }, chinese)).toContain(
      '文件资源管理器',
    );
  });
});
