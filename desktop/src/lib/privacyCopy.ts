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
  const match = /^[^.!?]+[.!?]/.exec(text);
  return match ? match[0] : text;
}

/** Single source of truth for the three privacy texts shared by Setup and Settings (W-28). */
export function privacyCopy(menu: 'LocalSR' | 'Help'): PrivacyCopySet {
  const updateCheck = `Reads LocalSR's update feed once at launch. Nothing about you or your files is sent, and the server sees only your IP address, like any website. With this off, Check for Updates… in the ${menu} menu still works.`;
  const anonymousCount =
    'Sends app version, platform and release channel with an update check, at most once a day. No ID, cookies, files or settings are sent, and your IP address is not stored.';
  const crashReports =
    'After a crash, LocalSR asks at the next start whether you want to report it. Reports stay on this computer, with file names and paths taken out, until you choose to open a GitHub issue.';

  return {
    updateCheck: { summary: firstSentence(updateCheck), full: updateCheck },
    anonymousCount: { summary: firstSentence(anonymousCount), full: anonymousCount },
    crashReports: { summary: firstSentence(crashReports), full: crashReports },
  };
}
