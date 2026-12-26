// Probe exact codec identifiers once per webview. canPlayType is the relevant
// API for file URLs (MSE support alone does not establish file playback).
const MIME_TYPES: Record<string, string[]> = {
  'mp4:h264': ['video/mp4; codecs="avc1.640028"'],
  'mov:h264': ['video/quicktime; codecs="avc1.640028"'],
  'mp4:hevc': ['video/mp4; codecs="hvc1.1.6.L120.B0"', 'video/mp4; codecs="hev1.1.6.L120.B0"'],
  'mov:hevc': [
    'video/quicktime; codecs="hvc1.1.6.L120.B0"',
    'video/quicktime; codecs="hev1.1.6.L120.B0"',
  ],
  'mov:prores': ['video/quicktime; codecs="apch"', 'video/quicktime; codecs="apcn"'],
  'mp4:av1': ['video/mp4; codecs="av01.0.08M.08"'],
  'webm:av1': ['video/webm; codecs="av01.0.08M.08"'],
  'webm:vp9': ['video/webm; codecs="vp09.00.10.08"'],
};

let cached: string[] | undefined;

export function playbackCodecs(): string[] {
  if (!cached) {
    const video = document.createElement('video');
    cached = Object.entries(MIME_TYPES)
      .filter(([, types]) => types.some((type) => Boolean(video.canPlayType(type))))
      .map(([codec]) => codec);
  }
  return cached;
}
