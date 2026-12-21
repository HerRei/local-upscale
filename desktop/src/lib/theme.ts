import type { UiSettings } from './types';

export type Appearance = UiSettings['appearance'];
type Contrast = NonNullable<UiSettings['contrast']>;
type ViewerBackground = NonNullable<UiSettings['viewer_background']>;
type InterfaceFont = NonNullable<UiSettings['interface_font']>;
type InterfaceScale = UiSettings['interface_scale'];
type Query = Pick<MediaQueryList, 'matches' | 'addEventListener' | 'removeEventListener'>;
type ThemeSettings = Pick<
  UiSettings,
  'appearance' | 'colour_blind_palette' | 'contrast' | 'viewer_background' | 'interface_font'
> & {
  interface_scale?: InterfaceScale;
};

const query = (text: string): Query =>
  typeof window.matchMedia === 'function'
    ? window.matchMedia(text)
    : { matches: false, addEventListener() {}, removeEventListener() {} };

/** Apply the saved choice and follow system changes until the window is closed. */
export function createThemeController(
  media: Query = query('(prefers-color-scheme: light)'),
  nativeTheme?: (theme: 'dark' | 'light' | null) => void,
  systemContrast: Query[] = [query('(prefers-contrast: more)'), query('(forced-colors: active)')],
): {
  apply: (settings: ThemeSettings) => void;
  dispose: () => void;
} {
  let appearance: Appearance = 'dark';
  let colourBlind = false;
  let contrast: Contrast = 'system';
  let viewerBackground: ViewerBackground = 'checker';
  let font: InterfaceFont = 'plex';
  let scale: InterfaceScale | undefined;
  let lastNative: Appearance | undefined;
  const render = () => {
    const theme = appearance === 'system' ? (media.matches ? 'light' : 'dark') : appearance;
    document.documentElement.dataset.theme = theme;
    document.documentElement.dataset.polarity = theme === 'light' ? 'light' : 'dark';
    document.documentElement.dataset.palette = colourBlind ? 'colour-blind' : 'default';
    document.documentElement.dataset.contrast =
      contrast === 'system'
        ? systemContrast.some((q) => q.matches)
          ? 'high'
          : 'standard'
        : contrast;
    document.documentElement.dataset.viewerBg = viewerBackground;
    if (font === 'legible' || font === 'lexend') {
      document.documentElement.dataset.font = font;
    } else {
      delete document.documentElement.dataset.font;
    }
    if (scale !== undefined) {
      document.documentElement.style.setProperty('--ui-scale', String(scale / 100));
    }
    document.documentElement.style.colorScheme = theme === 'light' ? 'light' : 'dark';
  };
  media.addEventListener('change', render);
  for (const q of systemContrast) q.addEventListener('change', render);
  return {
    apply(settings) {
      appearance = settings.appearance ?? 'dark';
      colourBlind = settings.colour_blind_palette ?? false;
      contrast = settings.contrast ?? 'system';
      viewerBackground = settings.viewer_background ?? 'checker';
      font = settings.interface_font ?? 'plex';
      scale = settings.interface_scale;
      render();
      if (appearance !== lastNative) {
        lastNative = appearance;
        nativeTheme?.(appearance === 'system' ? null : appearance === 'light' ? 'light' : 'dark');
      }
    },
    dispose: () => {
      media.removeEventListener('change', render);
      for (const q of systemContrast) q.removeEventListener('change', render);
    },
  };
}
