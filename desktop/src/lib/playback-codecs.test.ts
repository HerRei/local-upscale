// @vitest-environment jsdom
import { expect, it, vi } from 'vitest';
import { playbackCodecs } from './playback-codecs';

it('probes exact webview codec strings once and reports supported containers', () => {
  const probe = vi
    .spyOn(HTMLMediaElement.prototype, 'canPlayType')
    .mockImplementation((type) =>
      type === 'video/mp4; codecs="avc1.640028"' || type === 'video/webm; codecs="av01.0.08M.08"'
        ? 'probably'
        : '',
    );
  const first = playbackCodecs();
  expect(first).toContain('mp4:h264');
  expect(first).toContain('webm:av1');
  expect(first).not.toContain('mp4:av1');
  expect(first).not.toContain('mp4:hevc');
  expect(first).not.toContain('mov:h264');
  expect(probe).toHaveBeenCalledWith('video/webm; codecs="vp09.00.10.08"');
  const calls = probe.mock.calls.length;
  expect(playbackCodecs()).toEqual(first);
  expect(probe).toHaveBeenCalledTimes(calls);
  probe.mockRestore();
});
