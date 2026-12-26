import { translate, type MessageKey, type Translator } from './i18n';
import type { UiSettings } from './types';

export type ViewerBackground = NonNullable<UiSettings['viewer_background']>;

const BACKGROUND_KEYS: Record<ViewerBackground, MessageKey> = {
  checker: 'settings.appearance.viewerBackground.checker',
  black: 'settings.appearance.viewerBackground.black',
  grey: 'settings.appearance.viewerBackground.grey',
  white: 'settings.appearance.viewerBackground.white',
};

export const VIEWER_BACKGROUNDS: { id: ViewerBackground; label: string }[] = [
  { id: 'checker', label: 'Checkerboard' },
  { id: 'black', label: 'Black' },
  { id: 'grey', label: 'Grey' },
  { id: 'white', label: 'White' },
];

export function backgroundLabel(id: ViewerBackground, tr: Translator = translate): string {
  return tr(BACKGROUND_KEYS[id] ?? BACKGROUND_KEYS.checker);
}

export function nextBackground(id: ViewerBackground): ViewerBackground {
  const index = VIEWER_BACKGROUNDS.findIndex((item) => item.id === id);
  return VIEWER_BACKGROUNDS[(index + 1) % VIEWER_BACKGROUNDS.length].id;
}
