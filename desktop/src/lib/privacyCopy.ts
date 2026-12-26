import { translate, type Translator } from './i18n';

export interface PrivacyCopyItem {
  /** First sentence, shown as the row description in Settings. */
  summary: string;
  /** Full explanation, shown in `?` in both Setup and Settings. */
  full: string;
}

export interface PrivacyCopySet {
  updateCheck: PrivacyCopyItem;
  anonymousCount: PrivacyCopyItem;
  crashReports: PrivacyCopyItem;
}

function firstSentence(text: string): string {
  const match = /^[^.!?。！？]+[.!?。！？]/.exec(text);
  return match ? match[0] : text;
}

/** Single source of truth for the three privacy texts shared by Setup and Settings (W-28). */
export function privacyCopy(menu: 'LocalSR' | 'Help', tr: Translator = translate): PrivacyCopySet {
  const updateCheck = tr('settings.privacy.checkUpdates.full', { menu });
  const anonymousCount = tr('settings.privacy.anonymousCount.full');
  const crashReports = tr('settings.privacy.crashReports.full');

  return {
    updateCheck: { summary: firstSentence(updateCheck), full: updateCheck },
    anonymousCount: { summary: firstSentence(anonymousCount), full: anonymousCount },
    crashReports: { summary: firstSentence(crashReports), full: crashReports },
  };
}
