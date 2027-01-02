// @vitest-environment jsdom

import { cleanup, render, screen, waitFor } from '@testing-library/svelte';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';

import FFmpegNotice from './FFmpegNotice.svelte';

const api = vi.hoisted(() => ({
  checkExternalFFmpeg: vi.fn(),
  chooseExternalFFmpeg: vi.fn(),
  detectExternalFFmpeg: vi.fn(),
  ffmpegInstallHint: vi.fn(async () => null),
  isTauri: vi.fn(() => true),
  openFfmpegDownloadPage: vi.fn(),
  openTerminalWithInstallCommand: vi.fn(async () => undefined),
}));
vi.mock('./lib/api', () => api);

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

const notice = () => render(FFmpegNotice, { onSelected: vi.fn(), onClose: vi.fn() });

describe('FFmpeg notice', () => {
  it('shows the host message when looking for FFmpeg fails', async () => {
    api.detectExternalFFmpeg.mockRejectedValueOnce('The search was refused.');
    const user = userEvent.setup();
    notice();
    await user.click(screen.getByRole('button', { name: 'I installed it, find FFmpeg' }));
    await waitFor(() => expect(screen.getByRole('status').textContent).toContain('refused'));
    expect(
      (screen.getByRole('button', { name: /find FFmpeg/ }) as HTMLButtonElement).disabled,
    ).toBe(false);
  });

  it('shows the host message when choosing a program fails', async () => {
    api.chooseExternalFFmpeg.mockRejectedValueOnce('The file picker failed.');
    const user = userEvent.setup();
    notice();
    await user.click(screen.getByRole('button', { name: 'Choose FFmpeg…' }));
    await waitFor(() => expect(screen.getByRole('status').textContent).toContain('picker failed'));
  });

  it('refuses a chosen non-FFmpeg file without saving it', async () => {
    const onSelected = vi.fn();
    api.chooseExternalFFmpeg.mockResolvedValueOnce('C:\\Videos\\clip.mp4');
    api.checkExternalFFmpeg.mockResolvedValueOnce({
      ok: false,
      path: 'C:\\Videos\\clip.mp4',
      version: '',
      h264: false,
      hevc: false,
      prores: false,
      error: 'The selected file is not a valid Windows FFmpeg program (C:\\Videos\\clip.mp4).',
    });
    const user = userEvent.setup();
    render(FFmpegNotice, { onSelected, onClose: vi.fn() });
    await user.click(screen.getByRole('button', { name: 'Choose FFmpeg…' }));
    await waitFor(() =>
      expect(screen.getByRole('status').textContent).toContain('not a valid Windows FFmpeg'),
    );
    expect(onSelected).not.toHaveBeenCalled();
  });

  it('accepts a valid chosen FFmpeg file after checking it', async () => {
    const onSelected = vi.fn();
    api.chooseExternalFFmpeg.mockResolvedValueOnce('C:\\ffmpeg\\bin\\ffmpeg.exe');
    api.checkExternalFFmpeg.mockResolvedValueOnce({
      ok: true,
      path: 'C:\\ffmpeg\\bin\\ffmpeg.exe',
      version: '7.1',
      h264: true,
      hevc: true,
      prores: true,
      error: '',
    });
    const user = userEvent.setup();
    render(FFmpegNotice, { onSelected, onClose: vi.fn() });
    await user.click(screen.getByRole('button', { name: 'Choose FFmpeg…' }));
    await waitFor(() => expect(onSelected).toHaveBeenCalledWith('C:\\ffmpeg\\bin\\ffmpeg.exe'));
    expect(api.checkExternalFFmpeg).toHaveBeenCalledWith('C:\\ffmpeg\\bin\\ffmpeg.exe');
  });

  it('formats structured host errors without showing [object Object]', async () => {
    const onSelected = vi.fn();
    api.chooseExternalFFmpeg.mockResolvedValueOnce('C:\\ffmpeg\\bin\\ffmpeg.exe');
    api.checkExternalFFmpeg.mockRejectedValueOnce({
      code: 'errors.host.engineNotStarted',
      detail: 'The inference engine has not started yet. Try again shortly.',
    });
    const user = userEvent.setup();
    render(FFmpegNotice, { onSelected, onClose: vi.fn() });
    await user.click(screen.getByRole('button', { name: 'Choose FFmpeg…' }));
    await waitFor(() => {
      const text = screen.getByRole('status').textContent ?? '';
      expect(text.length).toBeGreaterThan(0);
      expect(text).not.toContain('[object Object]');
    });
    expect(onSelected).not.toHaveBeenCalled();
  });

  it('ignores a check result that resolves after the notice is dismissed', async () => {
    const onSelected = vi.fn();
    const onClose = vi.fn();
    let finishCheck!: (value: unknown) => void;
    api.chooseExternalFFmpeg.mockResolvedValueOnce('C:\\ffmpeg\\bin\\ffmpeg.exe');
    api.checkExternalFFmpeg.mockReturnValueOnce(
      new Promise((resolve) => {
        finishCheck = resolve;
      }),
    );
    const user = userEvent.setup();
    render(FFmpegNotice, { onSelected, onClose });
    await user.click(screen.getByRole('button', { name: 'Choose FFmpeg…' }));
    await waitFor(() => expect(api.checkExternalFFmpeg).toHaveBeenCalledOnce());
    await user.keyboard('{Escape}');
    expect(onClose).toHaveBeenCalledOnce();
    finishCheck({
      ok: true,
      path: 'C:\\ffmpeg\\bin\\ffmpeg.exe',
      version: '7.1',
      h264: true,
      hevc: true,
      prores: true,
      error: '',
    });
    await new Promise((resolve) => setTimeout(resolve, 10));
    expect(onSelected).not.toHaveBeenCalled();
  });

  it('refuses an H.264-only FFmpeg when the export needs HEVC', async () => {
    const onSelected = vi.fn();
    api.chooseExternalFFmpeg.mockResolvedValueOnce('C:\\ffmpeg\\bin\\ffmpeg.exe');
    api.checkExternalFFmpeg.mockResolvedValueOnce({
      ok: true,
      path: 'C:\\ffmpeg\\bin\\ffmpeg.exe',
      version: '7.1',
      h264: true,
      hevc: false,
      prores: false,
      error: '',
    });
    const user = userEvent.setup();
    render(FFmpegNotice, {
      props: { context: 'export', codec: 'hevc', onSelected, onClose: vi.fn() },
    });
    await user.click(screen.getByRole('button', { name: 'Choose FFmpeg…' }));
    await waitFor(() => expect(screen.getByRole('status').textContent).toContain('HEVC encoder'));
    expect(onSelected).not.toHaveBeenCalled();
  });

  it('shows the real executable error instead of a missing-codec message on invalid export pick', async () => {
    const onSelected = vi.fn();
    api.chooseExternalFFmpeg.mockResolvedValueOnce('C:\\Videos\\clip.mp4');
    api.checkExternalFFmpeg.mockResolvedValueOnce({
      ok: false,
      path: 'C:\\Videos\\clip.mp4',
      version: '',
      h264: false,
      hevc: false,
      prores: false,
      error: 'The selected file is not a valid Windows FFmpeg program (C:\\Videos\\clip.mp4).',
    });
    const user = userEvent.setup();
    render(FFmpegNotice, {
      props: { context: 'export', codec: 'hevc', onSelected, onClose: vi.fn() },
    });
    await user.click(screen.getByRole('button', { name: 'Choose FFmpeg…' }));
    await waitFor(() => {
      const text = screen.getByRole('status').textContent ?? '';
      expect(text).toContain('not a valid Windows FFmpeg program');
      expect(text).not.toContain('This FFmpeg ()');
    });
    expect(onSelected).not.toHaveBeenCalled();
  });

  it('checks detected FFmpeg on Windows before saving it for export', async () => {
    const onSelected = vi.fn();
    api.detectExternalFFmpeg.mockResolvedValueOnce(['C:\\ffmpeg\\bin\\ffmpeg.exe']);
    api.checkExternalFFmpeg.mockResolvedValueOnce({
      ok: true,
      path: 'C:\\ffmpeg\\bin\\ffmpeg.exe',
      version: '7.1',
      h264: true,
      hevc: false,
      prores: false,
      error: '',
    });
    const user = userEvent.setup();
    render(FFmpegNotice, {
      props: {
        context: 'export',
        platform: 'windows',
        codec: 'hevc',
        onSelected,
        onClose: vi.fn(),
      },
    });
    await user.click(screen.getByRole('button', { name: 'I installed it, find FFmpeg' }));
    await waitFor(() => expect(screen.getByRole('status').textContent).toContain('HEVC encoder'));
    expect(api.checkExternalFFmpeg).toHaveBeenCalledWith('C:\\ffmpeg\\bin\\ffmpeg.exe');
    expect(onSelected).not.toHaveBeenCalled();
  });

  it('shows the host message when the download page cannot be opened', async () => {
    api.isTauri.mockReturnValue(false);
    api.openFfmpegDownloadPage.mockRejectedValueOnce('No browser.');
    const user = userEvent.setup();
    notice();
    await user.click(screen.getByRole('button', { name: 'Install FFmpeg…' }));
    await waitFor(() => expect(screen.getByRole('status').textContent).toContain('No browser'));
  });

  it('takes the keyboard and closes on Escape', async () => {
    const onClose = vi.fn();
    const user = userEvent.setup();
    render(FFmpegNotice, { onSelected: vi.fn(), onClose });
    expect(screen.getByRole('dialog').contains(document.activeElement)).toBe(true);
    await user.keyboard('{Escape}');
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it('explains H.264 and HEVC export without claiming FFmpeg is needed to open videos', () => {
    render(FFmpegNotice, { props: { context: 'export', onSelected: vi.fn(), onClose: vi.fn() } });
    const exportDialog = screen.getByRole('dialog', { name: 'H.264 and HEVC export needs FFmpeg' });
    const exportText = exportDialog.textContent?.replace(/\s+/g, ' ') ?? '';
    expect(exportText).toContain('To export H.264 or HEVC, install FFmpeg');
    expect(exportText).toContain('AV1, VP9 or FFV1');
    expect(exportText).not.toContain('To open H.264 or HEVC videos');
    expect(exportText).not.toContain('Phone and camera videos need FFmpeg');
    cleanup();

    render(FFmpegNotice, {
      props: {
        context: 'open',
        mediaNames: ['clip.mp4'],
        onSelected: vi.fn(),
        onClose: vi.fn(),
      },
    });
    const openDialog = screen.getByRole('dialog', { name: 'This video needs FFmpeg' });
    expect(openDialog.textContent?.replace(/\s+/g, ' ') ?? '').toContain(
      'To open H.264 or HEVC videos',
    );
  });

  describe('Linux: the FFmpeg installed on this computer', () => {
    const fine = {
      ok: true,
      path: '/usr/bin/ffmpeg',
      version: '7.1',
      h264: true,
      hevc: true,
      prores: true,
      error: '',
    };
    const linux = (props: Record<string, unknown> = {}) => {
      const onSelected = vi.fn();
      render(FFmpegNotice, {
        props: {
          context: 'export',
          platform: 'linux',
          installed: ['/usr/bin/ffmpeg'],
          onSelected,
          onClose: vi.fn(),
          ...props,
        },
      });
      return onSelected;
    };

    it('offers it with one click, names its path and formats, and runs it only on that click', async () => {
      api.checkExternalFFmpeg.mockResolvedValueOnce(fine);
      const user = userEvent.setup();
      const onSelected = linux();
      const text = screen.getByRole('dialog').textContent?.replace(/\s+/g, ' ') ?? '';
      expect(text).toContain('/usr/bin/ffmpeg');
      expect(text).toContain('H.264 and HEVC');
      expect(api.checkExternalFFmpeg).not.toHaveBeenCalled();
      await user.click(screen.getByRole('button', { name: 'Use system FFmpeg' }));
      await waitFor(() => expect(onSelected).toHaveBeenCalledWith('/usr/bin/ffmpeg'));
      expect(api.checkExternalFFmpeg).toHaveBeenCalledWith('/usr/bin/ffmpeg');
    });

    it('keeps an FFmpeg that cannot write H.264 or HEVC out and says why', async () => {
      api.checkExternalFFmpeg.mockResolvedValueOnce({
        ...fine,
        ok: false,
        version: '2.8',
        h264: false,
        hevc: false,
        error: 'This FFmpeg (2.8) has no H.264 or HEVC encoder.',
      });
      const user = userEvent.setup();
      const onSelected = linux();
      await user.click(screen.getByRole('button', { name: 'Use system FFmpeg' }));
      await waitFor(() =>
        expect(screen.getByRole('status').textContent).toContain('no H.264 or HEVC encoder'),
      );
      expect(screen.getByRole('status').textContent).toContain('/usr/bin/ffmpeg');
      expect(onSelected).not.toHaveBeenCalled();
    });

    it('checks an FFmpeg found after installing it before using it', async () => {
      api.detectExternalFFmpeg.mockResolvedValueOnce(['/usr/local/bin/ffmpeg']);
      api.checkExternalFFmpeg.mockResolvedValueOnce({ ...fine, path: '/usr/local/bin/ffmpeg' });
      const user = userEvent.setup();
      const onSelected = linux({ installed: [] });
      expect(screen.queryByRole('button', { name: 'Use system FFmpeg' })).toBeNull();
      await user.click(screen.getByRole('button', { name: 'I installed it, find FFmpeg' }));
      await waitFor(() => expect(onSelected).toHaveBeenCalledWith('/usr/local/bin/ffmpeg'));
      expect(api.checkExternalFFmpeg).toHaveBeenCalledWith('/usr/local/bin/ffmpeg');
    });

    it('is not offered on Windows or macOS', () => {
      linux({ platform: 'windows' });
      expect(screen.queryByRole('button', { name: 'Use system FFmpeg' })).toBeNull();
    });
  });
});
