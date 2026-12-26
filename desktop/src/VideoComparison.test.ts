// @vitest-environment jsdom

import { cleanup, fireEvent, render, screen } from '@testing-library/svelte';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import VideoComparison from './VideoComparison.svelte';

beforeEach(() => {
  vi.spyOn(HTMLMediaElement.prototype, 'pause').mockImplementation(() => undefined);
  vi.spyOn(HTMLMediaElement.prototype, 'load').mockImplementation(() => undefined);
  vi.spyOn(HTMLMediaElement.prototype, 'play').mockResolvedValue(undefined);
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe('video comparison player', () => {
  it('loads both frames and retries a failed player without calling the file corrupt', async () => {
    const { container } = render(VideoComparison, {
      originalSrc: 'asset://localhost/original.mp4',
      enhancedSrc: 'asset://localhost/enhanced.mp4',
    });
    const videos = container.querySelectorAll('video');
    expect(screen.getByRole('status').textContent).toContain('Loading video comparison');
    await fireEvent.loadedData(videos[0]);
    expect(screen.getByRole('status')).toBeTruthy();
    Object.defineProperty(videos[1], 'error', { configurable: true, value: { code: 4 } });
    await fireEvent.error(videos[1]);
    expect(screen.getByRole('alert').textContent).toContain('could not be loaded in this player');
    expect(screen.getByRole('alert').textContent).not.toContain('codec');
    await fireEvent.click(screen.getByRole('button', { name: 'Try again' }));
    expect(HTMLMediaElement.prototype.load).toHaveBeenCalledTimes(2);
    expect(screen.queryByRole('alert')).toBeNull();
    await fireEvent.loadedData(videos[0]);
    await fireEvent.loadedData(videos[1]);
    expect(screen.queryByRole('status')).toBeNull();
    await fireEvent.click(screen.getByRole('button', { name: 'Play comparison' }));
    expect(HTMLMediaElement.prototype.play).toHaveBeenCalledTimes(2);
  });

  it('asks for a compatible copy when a source plays with no picture', async () => {
    // PA-07: WebView2 without the HEVC Video Extensions loads a HEVC MP4 with its sound but
    // decodes no picture (videoWidth 0) and fires no error event: a black player.
    const compatibilityneeded = vi.fn();
    const { container } = render(VideoComparison, {
      props: { originalSrc: 'asset://localhost/hevc.mp4', enhancedSrc: '' },
      events: { compatibilityneeded },
    });
    const video = container.querySelector('video')!;
    Object.defineProperties(video, {
      videoWidth: { value: 0, configurable: true },
      videoHeight: { value: 0, configurable: true },
      readyState: { value: 4, configurable: true },
    });
    await fireEvent.loadedMetadata(video);
    await fireEvent.loadedData(video);
    expect(compatibilityneeded).toHaveBeenCalledTimes(1);
    expect(screen.getByRole('alert').textContent).toContain('could not be loaded in this player');
  });

  it('keeps playing a source whose picture decodes', async () => {
    const compatibilityneeded = vi.fn();
    const { container } = render(VideoComparison, {
      props: { originalSrc: 'asset://localhost/h264.mp4', enhancedSrc: '' },
      events: { compatibilityneeded },
    });
    const video = container.querySelector('video')!;
    Object.defineProperties(video, {
      videoWidth: { value: 1920, configurable: true },
      videoHeight: { value: 1080, configurable: true },
      readyState: { value: 4, configurable: true },
    });
    await fireEvent.loadedMetadata(video);
    await fireEvent.loadedData(video);
    expect(compatibilityneeded).not.toHaveBeenCalled();
    expect(screen.queryByRole('alert')).toBeNull();
  });

  it('asks for a compatible copy when one side of a pair has no picture', async () => {
    const compatibilityneeded = vi.fn();
    const { container } = render(VideoComparison, {
      props: {
        originalSrc: 'asset://localhost/hevc.mp4',
        enhancedSrc: 'asset://localhost/result.mp4',
      },
      events: { compatibilityneeded },
    });
    const [original, result] = Array.from(container.querySelectorAll('video'));
    for (const [video, width] of [
      [original, 0],
      [result, 1920],
    ] as const) {
      Object.defineProperties(video, {
        videoWidth: { value: width, configurable: true },
        videoHeight: { value: width ? 1080 : 0, configurable: true },
        readyState: { value: 4, configurable: true },
      });
      await fireEvent.loadedMetadata(video);
      await fireEvent.loadedData(video);
    }
    expect(compatibilityneeded).toHaveBeenCalledTimes(1);
    expect(screen.getByRole('alert').textContent).toContain('Original');
  });

  it('exposes one accessible comparison slider and one shared scrubber', async () => {
    render(VideoComparison, {
      originalSrc: 'asset://localhost/original.mp4',
      enhancedSrc: 'asset://localhost/enhanced.mp4',
    });

    const divider = screen.getByRole('slider', { name: 'Video before and after comparison' });
    expect(divider.getAttribute('aria-valuenow')).toBe('50');
    await fireEvent.keyDown(divider, { key: 'ArrowRight' });
    expect(divider.getAttribute('aria-valuenow')).toBe('51');
    await fireEvent.keyDown(divider, { key: 'Home' });
    expect(divider.getAttribute('aria-valuenow')).toBe('0');
    await fireEvent.keyDown(divider, { key: 'End' });
    expect(divider.getAttribute('aria-valuenow')).toBe('100');

    expect(screen.getByRole('slider', { name: 'Video position' })).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Playback speed' }).textContent).toBe('1×');
    // Split view renders top corner labels using Original and Result (never Enhanced).
    expect(screen.getByText('Original')).toBeTruthy();
    expect(screen.getByText('Result')).toBeTruthy();
    expect(screen.queryByText('Enhanced')).toBeNull();
  });

  it('follows the chosen comparison view', async () => {
    const { container, rerender } = render(VideoComparison, {
      originalSrc: 'asset://localhost/original.mp4',
      enhancedSrc: 'asset://localhost/enhanced.mp4',
    });
    const clip = () => container.querySelector('.enhanced-clip')?.getAttribute('style');
    const divider = () => container.querySelector('.compare-line') as HTMLElement;
    expect(clip()).toContain('inset(0 0 0 50%)');
    await rerender({ view: 'original' });
    expect(clip()).toContain('inset(0 0 0 100%)');
    expect(screen.getByText('Original')).toBeTruthy();
    expect(divider().getAttribute('tabindex')).toBe('-1');
    await rerender({ view: 'enhanced' });
    expect(clip()).toContain('inset(0 0 0 0%)');
    expect(screen.queryByText('Original')).toBeNull();
    await rerender({ view: 'split' });
    expect(clip()).toContain('inset(0 0 0 50%)');
    expect(divider().getAttribute('tabindex')).toBe('0');
  });

  it('keeps audio enabled only on the enhanced stream', () => {
    const { container } = render(VideoComparison, {
      originalSrc: 'asset://localhost/original.mp4',
      enhancedSrc: 'asset://localhost/enhanced.mp4',
    });
    const videos = container.querySelectorAll('video');
    expect(videos).toHaveLength(2);
    expect(videos[0].muted).toBe(true);
    expect(videos[1].muted).toBe(false);
  });

  it('integrates shared playback, deterministic seeking, drift correction, and cleanup', async () => {
    const rendered = render(VideoComparison, {
      originalSrc: 'asset://localhost/generated-original.mp4',
      enhancedSrc: 'asset://localhost/generated-enhanced.mp4',
    });
    const videos = rendered.container.querySelectorAll('video');
    Object.defineProperty(videos[0], 'duration', { configurable: true, value: 4.02 });
    Object.defineProperty(videos[1], 'duration', { configurable: true, value: 4.0 });
    Object.defineProperty(videos[0], 'paused', { configurable: true, writable: true, value: true });
    Object.defineProperty(videos[1], 'paused', { configurable: true, writable: true, value: true });
    await fireEvent.loadedMetadata(videos[0]);
    await fireEvent.loadedMetadata(videos[1]);

    const scrubber = screen.getByRole('slider', { name: 'Video position' }) as HTMLInputElement;
    expect(scrubber.max).toBe('4');
    await fireEvent.input(scrubber, { target: { value: '2.5' } });
    expect(videos[0].currentTime).toBe(2.5);
    expect(videos[1].currentTime).toBe(2.5);

    await fireEvent.click(screen.getByRole('button', { name: 'Play comparison' }));
    expect(HTMLMediaElement.prototype.play).toHaveBeenCalledTimes(2);
    Object.defineProperty(videos[1], 'paused', { configurable: true, value: false });
    videos[1].currentTime = 3;
    videos[0].currentTime = 2.7;
    await fireEvent.timeUpdate(videos[1]);
    expect(videos[0].currentTime).toBe(3);

    const speed = screen.getByRole('button', { name: 'Playback speed' });
    await fireEvent.click(speed);
    expect(speed.textContent).toBe('1.5×');
    expect(videos[0].playbackRate).toBe(1.5);
    expect(videos[1].playbackRate).toBe(1.5);

    rendered.unmount();
    expect(videos[0].getAttribute('src')).toBeNull();
    expect(videos[1].getAttribute('src')).toBeNull();
  });

  it('counts a clip of under a second in frames and steps both sides one frame at a time', async () => {
    // A stopped job kept two frames (0.074 s) of a two-second source.
    const rendered = render(VideoComparison, {
      originalSrc: 'asset://localhost/original.mov',
      enhancedSrc: 'asset://localhost/kept_partial.mp4',
      fps: 30,
      keptFrames: 2,
    });
    const videos = rendered.container.querySelectorAll('video');
    Object.defineProperty(videos[0], 'duration', { configurable: true, value: 2 });
    Object.defineProperty(videos[1], 'duration', { configurable: true, value: 0.074 });
    await fireEvent.loadedMetadata(videos[0]);
    await fireEvent.loadedMetadata(videos[1]);

    const transport = screen.getByRole('group', { name: 'Video playback controls' });
    expect(transport.textContent).toContain('Frame 1');
    expect(transport.textContent).toContain('2 frames');
    expect(transport.textContent).not.toContain(' s');
    const scrubber = screen.getByRole('slider', { name: 'Video frame' }) as HTMLInputElement;
    expect([scrubber.min, scrubber.max, scrubber.value]).toEqual(['1', '2', '1']);

    const back = screen.getByRole('button', { name: 'Previous frame' }) as HTMLButtonElement;
    const on = screen.getByRole('button', { name: 'Next frame' }) as HTMLButtonElement;
    expect(back.getAttribute('aria-disabled')).toBe('true');
    await fireEvent.click(on);
    // The middle of the second kept frame on both sides, from keptFrames / fps.
    expect(videos[0].currentTime).toBeCloseTo(0.05);
    expect(videos[1].currentTime).toBeCloseTo(0.05);
    expect(transport.textContent).toContain('Frame 2');
    expect(on.getAttribute('aria-disabled')).toBe('true');
    await fireEvent.input(scrubber, { target: { value: '1' } });
    expect(videos[0].currentTime).toBeCloseTo(0.5 / 30);
    expect(videos[1].currentTime).toBeCloseTo(0.5 / 30);
  });

  it('counts a one-frame source as one frame when the player reports two (GUI test R2 B2-10)', async () => {
    // A 0.04 s webm whose container says 0.083 s: the probe counted one frame.
    const rendered = render(VideoComparison, {
      originalSrc: 'asset://localhost/oneframe.webm',
      enhancedSrc: '',
      fps: 24,
      sourceFrames: 1,
    });
    const videos = rendered.container.querySelectorAll('video');
    for (const video of videos)
      Object.defineProperty(video, 'duration', { configurable: true, value: 0.083 });
    for (const video of videos) await fireEvent.loadedMetadata(video);
    const transport = screen.getByRole('group', { name: 'Video playback controls' });
    expect(transport.textContent).toContain('1 frame');
    expect(transport.textContent).not.toContain('2 frames');
  });

  it('reads the end time at the end of playback (GUI test R2 B2-20)', async () => {
    const rendered = render(VideoComparison, {
      originalSrc: 'asset://localhost/original.mp4',
      enhancedSrc: 'asset://localhost/enhanced.mp4',
      fps: 30,
    });
    const videos = rendered.container.querySelectorAll('video');
    for (const video of videos) {
      Object.defineProperty(video, 'duration', { configurable: true, value: 1.999 });
      await fireEvent.loadedMetadata(video);
    }
    videos[1].currentTime = 1.99;
    await fireEvent.timeUpdate(videos[1]);
    const times = [
      ...screen
        .getByRole('group', { name: 'Video playback controls' })
        .querySelectorAll('.transport-time'),
    ].map((node) => node.textContent?.trim());
    expect(times).toEqual(['0:02', '0:02']);
  });

  it('steps by the kept file’s own rate when the player reports a longer clip', async () => {
    // Two frames of a 30 fps video (0.0667 s in the file); the player says 0.10 s.
    const rendered = render(VideoComparison, {
      originalSrc: 'asset://localhost/original.mov',
      enhancedSrc: 'asset://localhost/kept_partial.mp4',
      fps: 30,
      keptFrames: 2,
      keptSeconds: 2 / 30,
    });
    const videos = rendered.container.querySelectorAll('video');
    Object.defineProperty(videos[0], 'duration', { configurable: true, value: 2 });
    Object.defineProperty(videos[1], 'duration', { configurable: true, value: 0.1 });
    await fireEvent.loadedMetadata(videos[0]);
    await fireEvent.loadedMetadata(videos[1]);
    expect(screen.getByRole('group', { name: 'Video playback controls' }).textContent).toContain(
      '2 frames',
    );
    await fireEvent.click(screen.getByRole('button', { name: 'Next frame' }));
    // Frame 1 of the 30 fps original; 0.075 s would be its frame 2.
    expect(videos[0].currentTime).toBeCloseTo(0.05);
    expect(videos[1].currentTime).toBeCloseTo(0.05);
  });

  it('steps back from the end of a longer video and dims a step button at an end', async () => {
    const rendered = render(VideoComparison, {
      originalSrc: 'asset://localhost/original.mp4',
      enhancedSrc: 'asset://localhost/enhanced.mp4',
      fps: 30,
    });
    const videos = rendered.container.querySelectorAll('video');
    for (const video of videos)
      Object.defineProperty(video, 'duration', { configurable: true, value: 2 });
    await fireEvent.loadedMetadata(videos[0]);
    await fireEvent.loadedMetadata(videos[1]);
    const back = screen.getByRole('button', { name: 'Previous frame' });
    const on = screen.getByRole('button', { name: 'Next frame' });
    expect(back.getAttribute('aria-disabled')).toBe('true');
    expect(on.getAttribute('aria-disabled')).toBe('false');
    // Played to the end: the last frame, 59, shows.
    videos[1].currentTime = 2;
    await fireEvent.timeUpdate(videos[1]);
    expect(on.getAttribute('aria-disabled')).toBe('true');
    expect(back.getAttribute('aria-disabled')).toBe('false');
    await fireEvent.click(back);
    // One press goes to frame 58, not to the middle of the frame already shown.
    expect(videos[0].currentTime).toBeCloseTo(58.5 / 30);
    expect(videos[1].currentTime).toBeCloseTo(58.5 / 30);
    // The arrow keys on the timeline go by frames too.
    const timeline = screen.getByRole('slider', { name: 'Video position' });
    await fireEvent.keyDown(timeline, { key: 'ArrowLeft' });
    expect(videos[1].currentTime).toBeCloseTo(57.5 / 30);
  });

  it('keeps the clock for a longer video and offers frame steps only with a frame rate', async () => {
    const rendered = render(VideoComparison, {
      originalSrc: 'asset://localhost/original.mp4',
      enhancedSrc: 'asset://localhost/enhanced.mp4',
      fps: 24,
    });
    const videos = rendered.container.querySelectorAll('video');
    for (const video of videos)
      Object.defineProperty(video, 'duration', { configurable: true, value: 4 });
    await fireEvent.loadedMetadata(videos[0]);
    await fireEvent.loadedMetadata(videos[1]);
    expect(screen.getByRole('slider', { name: 'Video position' })).toBeTruthy();
    await fireEvent.click(screen.getByRole('button', { name: 'Next frame' }));
    expect(videos[0].currentTime).toBeCloseTo(1.5 / 24);
    expect(videos[1].currentTime).toBeCloseTo(1.5 / 24);
    await rendered.rerender({ fps: 0 });
    expect(screen.queryByRole('button', { name: 'Next frame' })).toBeNull();
  });

  it('keeps the original in step when the enhanced video pauses or stalls on its own', async () => {
    const rendered = render(VideoComparison, {
      originalSrc: 'asset://localhost/generated-original.mp4',
      enhancedSrc: 'asset://localhost/generated-enhanced.mp4',
    });
    const [original, enhanced] = rendered.container.querySelectorAll('video');
    const pause = vi.spyOn(original, 'pause');
    const play = vi.spyOn(original, 'play').mockResolvedValue(undefined);
    await fireEvent(enhanced, new Event('pause'));
    expect(pause).toHaveBeenCalledTimes(1);
    Object.defineProperty(original, 'paused', { configurable: true, value: true });
    await fireEvent(enhanced, new Event('playing'));
    expect(play).toHaveBeenCalledTimes(1);
  });

  it('starts playback although the enhanced video buffers before both have started', async () => {
    const rendered = render(VideoComparison, {
      originalSrc: 'asset://localhost/generated-original.mp4',
      enhancedSrc: 'asset://localhost/generated-enhanced.mp4',
    });
    const [original, enhanced] = rendered.container.querySelectorAll('video');
    Object.defineProperty(enhanced, 'paused', { configurable: true, writable: true, value: true });
    // A pending play() is aborted by pause(), as in WebKit.
    let started = false;
    const pending = (video: HTMLVideoElement) =>
      new Promise<void>((resolve, reject) => {
        video.addEventListener('test-start', () => resolve());
        vi.spyOn(video, 'pause').mockImplementation(() => {
          if (!started) reject(new DOMException('interrupted', 'AbortError'));
        });
      });
    vi.spyOn(original, 'play').mockImplementation(() => pending(original));
    vi.spyOn(enhanced, 'play').mockImplementation(() => pending(enhanced));
    await fireEvent.click(screen.getByRole('button', { name: 'Play comparison' }));
    await fireEvent(enhanced, new Event('waiting'));
    started = true;
    original.dispatchEvent(new Event('test-start'));
    enhanced.dispatchEvent(new Event('test-start'));
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(screen.queryByText(/Playback could not start/)).toBeNull();
  });

  it('zooms like a photo: wheel, zoom HUD, Fit and 1:1, and pans when zoomed', async () => {
    canvasRect(800, 450);
    const { container } = render(VideoComparison, {
      originalSrc: 'asset://localhost/original.mp4',
      enhancedSrc: 'asset://localhost/enhanced.mp4',
      sourceWidth: 1600,
      sourceHeight: 900,
    });
    const viewport = container.querySelector('.video-viewport') as HTMLDivElement;
    const stage = () => (container.querySelector('.video-stage') as HTMLElement).style.transform;
    const readZoom = () => screen.getByRole('group', { name: 'Video zoom' }).textContent;
    expect(readZoom()).toContain('100%');
    await fireEvent.click(screen.getByRole('button', { name: 'Zoom in' }));
    expect(readZoom()).toContain('125%');
    expect(stage()).toContain('scale(1.25)');
    await fireEvent.wheel(viewport, { deltaY: -100, clientX: 400, clientY: 225 });
    expect(readZoom()).toContain('140%');
    // Away from the divider a drag pans both streams as one layer.
    await fireEvent.pointerDown(viewport, { button: 0, clientX: 200, clientY: 225, pointerId: 1 });
    await fireEvent.pointerMove(viewport, { clientX: 260, clientY: 235, pointerId: 1 });
    await fireEvent.pointerUp(viewport, { pointerId: 1 });
    expect(stage()).toContain('translate(calc(-50% + 60px), calc(-50% + 10px))');
    await fireEvent.click(screen.getByRole('button', { name: 'Fit' }));
    expect(readZoom()).toContain('100%');
    expect(stage()).toContain('translate(calc(-50% + 0px), calc(-50% + 0px)) scale(1)');
    expect((screen.getByRole('button', { name: 'Zoom out' }) as HTMLButtonElement).disabled).toBe(
      true,
    );
    // 1600 source pixels fitted into 744 px of canvas: 1:1 is 228%.
    await fireEvent.click(screen.getByRole('button', { name: '1:1' }));
    expect(readZoom()).toContain('228%');
  });

  it('drags the divider only from its notch and does not flip on canvas pointer press', async () => {
    canvasRect(800, 450);
    const { container } = render(VideoComparison, {
      originalSrc: 'asset://localhost/original.mp4',
      enhancedSrc: 'asset://localhost/enhanced.mp4',
      sourceWidth: 1600,
      sourceHeight: 900,
    });
    const viewport = container.querySelector('.video-viewport') as HTMLDivElement;
    const divider = screen.getByRole('slider', { name: 'Video before and after comparison' });
    const notch = divider.querySelector('span') as HTMLSpanElement;
    const clip = () => container.querySelector('.enhanced-clip')?.getAttribute('style');
    // The fitted frame is 700.4 × 394 px, centred: the line spans its height only.
    expect(divider.style.top).toBe('28px');
    expect(divider.style.height).toBe('394px');
    // Pressing off the notch does not toggle to Original or disturb the divider.
    await fireEvent.pointerDown(viewport, { button: 0, clientX: 410, clientY: 100, pointerId: 1 });
    expect(clip()).toContain('inset(0 0 0 50%)');
    expect(container.querySelector('.original-chip')).toBeNull();
    await fireEvent.pointerMove(viewport, { clientX: 225, clientY: 100, pointerId: 1 });
    await fireEvent.pointerUp(viewport, { pointerId: 1 });
    expect(divider.getAttribute('aria-valuenow')).toBe('50');
    expect(clip()).toContain('inset(0 0 0 50%)');
    // Dragging from the notch moves the divider.
    await fireEvent.pointerDown(notch, { button: 0, clientX: 400, clientY: 225, pointerId: 2 });
    await fireEvent.pointerMove(viewport, { clientX: 225, clientY: 225, pointerId: 2 });
    await fireEvent.pointerUp(viewport, { pointerId: 2 });
    expect(divider.getAttribute('aria-valuenow')).toBe('25');
    // Past the frame's edge the divider stops on it.
    await fireEvent.pointerDown(notch, { button: 0, clientX: 225, clientY: 225, pointerId: 3 });
    await fireEvent.pointerMove(viewport, { clientX: 5, clientY: 225, pointerId: 3 });
    await fireEvent.pointerUp(viewport, { pointerId: 3 });
    expect(divider.getAttribute('aria-valuenow')).toBe('0');
    expect(parseFloat(divider.style.left)).toBeCloseTo(49.78, 2);
  });

  it('names the peeked side in the top-left chip when peeking is true', async () => {
    const { container, rerender } = render(VideoComparison, {
      originalSrc: 'asset://localhost/original.mp4',
      enhancedSrc: 'asset://localhost/enhanced.mp4',
      view: 'original',
      peeking: false,
    });
    expect(container.querySelector('.original-chip')?.textContent).toBe('Original');
    await rerender({ view: 'enhanced', peeking: true });
    expect(container.querySelector('.original-chip')?.textContent).toBe('Result');
    await rerender({ view: 'original', peeking: true });
    expect(container.querySelector('.original-chip')?.textContent).toBe('Original');
    await rerender({ view: 'enhanced', peeking: false });
    expect(container.querySelector('.original-chip')).toBeNull();
  });

  it('sets crossorigin="anonymous" on combined video and falls back to a fresh 2D canvas on WebGL failure', async () => {
    canvasRect(800, 450);
    const drawImage = vi.fn();
    const origGetContext = HTMLCanvasElement.prototype.getContext;
    const claimed = new WeakSet<HTMLCanvasElement>();
    vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockImplementation(function (
      this: HTMLCanvasElement,
      type: string,
    ) {
      if (type === 'webgl2' || type === 'webgl') {
        claimed.add(this);
        return null;
      }
      if (type === '2d') {
        // Real browsers return null if getContext('2d') is called on a WebGL-claimed canvas.
        return claimed.has(this) ? null : ({ drawImage } as unknown as CanvasRenderingContext2D);
      }
      return origGetContext.call(this, type as never);
    } as typeof HTMLCanvasElement.prototype.getContext);

    const { container } = render(VideoComparison, {
      originalSrc: 'http://127.0.0.1:9999/orig',
      enhancedSrc: 'http://127.0.0.1:9999/enh',
      combined: {
        playback_note: '',
        video_url: 'http://127.0.0.1:9999/combined',
        width: 1284,
        height: 720,
        duration: 2,
        slots: [
          {
            x: 0,
            y: 0,
            width: 640,
            height: 720,
            fps: 30,
            duration: 2,
            frames: 60,
            audio_url: 'http://127.0.0.1:9999/a0',
          },
          {
            x: 644,
            y: 0,
            width: 640,
            height: 720,
            fps: 30,
            duration: 2,
            frames: 60,
            audio_url: '',
          },
        ],
      },
      sourceWidth: 640,
      sourceHeight: 720,
    });
    const video = container.querySelector('video.compare-video-source') as HTMLVideoElement;
    expect(video.getAttribute('crossorigin')).toBe('anonymous');
    const audio = container.querySelector('audio.compare-audio-source') as HTMLAudioElement;
    // Silent enhanced slot must NOT leak slot 0 original audio.
    expect(audio.getAttribute('src')).toBeNull();
    Object.defineProperty(video, 'readyState', { configurable: true, value: 4 });
    Object.defineProperty(video, 'videoWidth', { configurable: true, value: 1284 });
    Object.defineProperty(video, 'videoHeight', { configurable: true, value: 720 });
    Object.defineProperty(video, 'duration', { configurable: true, value: 2 });
    await fireEvent.loadedMetadata(video);
    await fireEvent.loadedData(video);
    expect(drawImage).toHaveBeenCalled();
  });

  it('plays and pauses with Space unless a control has focus', async () => {
    const { container } = render(VideoComparison, {
      originalSrc: 'asset://localhost/original.mp4',
      enhancedSrc: 'asset://localhost/enhanced.mp4',
    });
    const videos = container.querySelectorAll('video');
    Object.defineProperty(videos[1], 'paused', { configurable: true, value: true });
    await fireEvent.keyDown(document.body, { key: ' ' });
    expect(HTMLMediaElement.prototype.play).toHaveBeenCalledTimes(2);
    expect(screen.getByRole('button', { name: 'Pause comparison' })).toBeTruthy();
    const input = document.createElement('input');
    document.body.append(input);
    await fireEvent.keyDown(input, { key: ' ' });
    expect(HTMLMediaElement.prototype.play).toHaveBeenCalledTimes(2);
    input.remove();
  });
});

function canvasRect(width: number, height: number): void {
  vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockReturnValue({
    left: 0,
    top: 0,
    width,
    height,
    right: width,
    bottom: height,
    x: 0,
    y: 0,
    toJSON: () => ({}),
  });
}

describe('video comparison slider', () => {
  it('announces a value text that moves with aria-valuenow', async () => {
    const { container } = render(VideoComparison, {
      originalSrc: 'asset://o.mp4',
      enhancedSrc: 'asset://e.mp4',
      sourceWidth: 1280,
      sourceHeight: 720,
    });
    const viewport = container.querySelector('.video-viewport') as HTMLDivElement;
    const divider = screen.getByRole('slider', { name: 'Video before and after comparison' });
    await fireEvent.keyDown(divider, { key: 'Home' });
    const low = [
      Number(divider.getAttribute('aria-valuenow')),
      Number(/(\d+)%/.exec(divider.getAttribute('aria-valuetext') ?? '')?.[1]),
    ];
    await fireEvent.keyDown(divider, { key: 'End' });
    const high = [
      Number(divider.getAttribute('aria-valuenow')),
      Number(/(\d+)%/.exec(divider.getAttribute('aria-valuetext') ?? '')?.[1]),
    ];
    expect(viewport).toBeTruthy();
    expect(Math.sign(high[0] - low[0])).toBe(Math.sign(high[1] - low[1]));
  });

  it('shows the viewer background swatch in Video zoom and steps on click', async () => {
    const setViewerBackground = vi.fn();
    render(VideoComparison, {
      originalSrc: 'asset://o.mp4',
      enhancedSrc: 'asset://e.mp4',
      viewerBackground: 'black',
      setViewerBackground,
    });
    const zoomGroup = screen.getByRole('group', { name: 'Video zoom' });
    const button = zoomGroup.querySelector('button[aria-label="Viewer background: Black"]');
    expect(button).toBeTruthy();
    await fireEvent.click(button as HTMLElement);
    expect(setViewerBackground).toHaveBeenCalledWith('grey');
  });

  describe('with a section', () => {
    async function sectioned(extra: Record<string, unknown> = {}) {
      const rendered = render(VideoComparison, {
        originalSrc: 'asset://localhost/clip.mp4',
        enhancedSrc: '',
        sourceWidth: 1920,
        sourceHeight: 1080,
        section: { start: 2, end: 4 },
        sectionFps: 25,
        ...extra,
      });
      const video = rendered.container.querySelector('video') as HTMLVideoElement;
      let time = 0;
      let paused = true;
      Object.defineProperty(video, 'duration', { configurable: true, value: 10 });
      Object.defineProperty(video, 'paused', { configurable: true, get: () => paused });
      Object.defineProperty(video, 'currentTime', {
        configurable: true,
        get: () => time,
        set: (value: number) => (time = value),
      });
      await fireEvent.loadedMetadata(video);
      await fireEvent.loadedData(video);
      return {
        rendered,
        video,
        at: (seconds: number) => (time = seconds),
        time: () => time,
        play: () => (paused = false),
      };
    }

    it('draws the range on the timeline with a slider at each end and the two buttons', async () => {
      const { rendered } = await sectioned();
      expect(rendered.container.querySelector('.section-band')).not.toBeNull();
      expect(
        screen.getByRole('slider', { name: 'Section start' }).getAttribute('aria-valuetext'),
      ).toBe('0:02.0');
      expect(
        screen.getByRole('slider', { name: 'Section end' }).getAttribute('aria-valuetext'),
      ).toBe('0:04.0');
      expect(screen.getByRole('button', { name: 'Set section start' })).toBeTruthy();
      rendered.unmount();
      render(VideoComparison, { originalSrc: 'asset://localhost/clip.mp4', enhancedSrc: '' });
      expect(screen.queryByRole('slider', { name: 'Section start' })).toBeNull();
      expect(screen.queryByRole('button', { name: 'Set section start' })).toBeNull();
    });

    it('playing from outside the section starts at its start', async () => {
      const { time, at } = await sectioned();
      at(7);
      await fireEvent.click(screen.getByRole('button', { name: 'Play video' }));
      expect(time()).toBe(2);
    });

    it('loops: at its end the player goes back to its start and plays on', async () => {
      const { time, at, play } = await sectioned();
      at(2.5);
      await fireEvent.click(screen.getByRole('button', { name: 'Play video' }));
      play();
      at(4.02);
      await vi.waitFor(() => expect(time()).toBe(2));
      expect(HTMLMediaElement.prototype.pause).not.toHaveBeenCalled();
    });

    it('marking the ends uses the frame the player shows and tells the pane', async () => {
      const onSectionChange = vi.fn();
      const { at, rendered } = await sectioned({ onSectionChange });
      const player = rendered.component as unknown as {
        markSection: (handle: 'start' | 'end') => void;
      };
      at(3.01);
      player.markSection('start');
      expect(onSectionChange).toHaveBeenLastCalledWith({ start: 3, end: 4 });
      at(8.2);
      player.markSection('end');
      expect(onSectionChange).toHaveBeenLastCalledWith({ start: 2, end: 8.2 });
    });
  });

  describe('with the clip of a section', () => {
    async function clip(extra: Record<string, unknown> = {}) {
      const rendered = render(VideoComparison, {
        originalSrc: 'asset://localhost/clip.mp4',
        enhancedSrc: 'asset://localhost/section.mp4',
        ...extra,
      });
      const [original, enhanced] = Array.from(
        rendered.container.querySelectorAll('video'),
      ) as HTMLVideoElement[];
      const times = new Map<HTMLVideoElement, number>([
        [original, 0],
        [enhanced, 0],
      ]);
      let paused = true;
      for (const [video, length] of [
        [original, 20],
        [enhanced, 5],
      ] as const) {
        Object.defineProperty(video, 'duration', { configurable: true, value: length });
        Object.defineProperty(video, 'currentTime', {
          configurable: true,
          get: () => times.get(video) ?? 0,
          set: (value: number) => times.set(video, value),
        });
        Object.defineProperty(video, 'paused', { configurable: true, get: () => paused });
      }
      await fireEvent.loadedMetadata(original);
      await fireEvent.loadedMetadata(enhanced);
      await fireEvent.loadedData(original);
      await fireEvent.loadedData(enhanced);
      return { rendered, original, enhanced, times, play: () => (paused = false) };
    }

    it('the original is the whole video: it starts at the offset and follows the clip', async () => {
      const { original, enhanced, times } = await clip({ originalOffset: 12.4 });
      expect(times.get(original)).toBe(12.4);
      // The length is the clip's, not what is left of the video.
      expect(screen.getByRole('slider', { name: 'Video position' }).getAttribute('max')).toBe('5');
      const scrubber = screen.getByRole('slider', { name: 'Video position' });
      await fireEvent.input(scrubber, { target: { value: '2' } });
      expect(times.get(enhanced)).toBe(2);
      expect(times.get(original)).toBeCloseTo(14.4, 6);
    });

    it('a clip that ends plays again from its start', async () => {
      const { enhanced, times } = await clip({ loops: true });
      times.set(enhanced, 5);
      await fireEvent.ended(enhanced);
      await vi.waitFor(() => expect(HTMLMediaElement.prototype.play).toHaveBeenCalled());
      expect(times.get(enhanced)).toBe(0);
    });

    it('starts by itself, and a browser that refuses leaves it paused without an error', async () => {
      vi.mocked(HTMLMediaElement.prototype.play).mockRejectedValue(new Error('blocked'));
      await clip({ loops: true });
      await vi.waitFor(() => expect(HTMLMediaElement.prototype.play).toHaveBeenCalled());
      expect(screen.queryByRole('alert')).toBeNull();
      expect(screen.getByRole('button', { name: 'Play comparison' })).toBeTruthy();
    });

    it('a player that comes back starts at its time and rate once it knows its length', async () => {
      const { enhanced, times } = await clip({ startTime: 3.5, startRate: 1.5 });
      expect(times.get(enhanced)).toBe(3.5);
      expect(screen.getByRole('button', { name: 'Playback speed' }).textContent).toBe('1.5×');
    });

    it('seeks both original and enhanced to startTime regardless of metadata load order', async () => {
      const rendered = render(VideoComparison, {
        originalSrc: 'asset://localhost/clip.mp4',
        enhancedSrc: 'asset://localhost/result.mp4',
        startTime: 3.5,
        startRate: 1.5,
      });
      const [original, enhanced] = Array.from(
        rendered.container.querySelectorAll('video'),
      ) as HTMLVideoElement[];
      const times = new Map<HTMLVideoElement, number>([
        [original, 0],
        [enhanced, 0],
      ]);
      for (const [video, length] of [
        [original, 20],
        [enhanced, 10],
      ] as const) {
        Object.defineProperty(video, 'duration', { configurable: true, value: length });
        Object.defineProperty(video, 'currentTime', {
          configurable: true,
          get: () => times.get(video) ?? 0,
          set: (value: number) => times.set(video, value),
        });
      }
      // Enhanced loads metadata first while original still has duration NaN -> 0.
      Object.defineProperty(original, 'duration', { configurable: true, value: Number.NaN });
      await fireEvent.loadedMetadata(enhanced);
      Object.defineProperty(original, 'duration', { configurable: true, value: 20 });
      await fireEvent.loadedMetadata(original);
      expect(times.get(enhanced)).toBe(3.5);
      expect(times.get(original)).toBe(3.5);
      expect(original.playbackRate).toBe(1.5);
      expect(enhanced.playbackRate).toBe(1.5);
    });

    it('applies playbackRate to enhanced when startLoop runs', async () => {
      const { enhanced } = await clip({ loops: true, startRate: 2 });
      expect(enhanced.playbackRate).toBe(2);
    });
  });

  it('does not start playback when ended fires while paused with a section', async () => {
    const rendered = render(VideoComparison, {
      originalSrc: 'asset://localhost/clip.mp4',
      enhancedSrc: '',
      section: { start: 8, end: 10 },
      sectionFps: 30,
    });
    const video = rendered.container.querySelector('video') as HTMLVideoElement;
    Object.defineProperty(video, 'duration', { configurable: true, value: 10 });
    Object.defineProperty(video, 'paused', { configurable: true, value: true });
    await fireEvent.loadedMetadata(video);
    await fireEvent.loadedData(video);
    vi.mocked(HTMLMediaElement.prototype.play).mockClear();

    video.currentTime = 10;
    await fireEvent.ended(video);
    expect(HTMLMediaElement.prototype.play).not.toHaveBeenCalled();
    expect(screen.getByRole('button', { name: 'Play video' })).toBeTruthy();
  });

  it('does not re-seek on every animation frame while a section loop seek is still in flight', async () => {
    const callbacks: FrameRequestCallback[] = [];
    const raf = vi
      .spyOn(window, 'requestAnimationFrame')
      .mockImplementation((cb) => callbacks.push(cb));
    const caf = vi.spyOn(window, 'cancelAnimationFrame').mockImplementation(() => {});
    try {
      const rendered = render(VideoComparison, {
        originalSrc: 'asset://localhost/clip.mp4',
        enhancedSrc: '',
        section: { start: 2, end: 4 },
        sectionFps: 25,
      });
      const video = rendered.container.querySelector('video') as HTMLVideoElement;
      let time = 2.5;
      let paused = true;
      let seeking = false;
      let seekCount = 0;
      Object.defineProperty(video, 'duration', { configurable: true, value: 10 });
      Object.defineProperty(video, 'paused', { configurable: true, get: () => paused });
      Object.defineProperty(video, 'seeking', { configurable: true, get: () => seeking });
      Object.defineProperty(video, 'currentTime', {
        configurable: true,
        get: () => time,
        set: (value: number) => {
          seekCount += 1;
          time = value;
        },
      });
      await fireEvent.loadedMetadata(video);
      await fireEvent.loadedData(video);

      await fireEvent.click(screen.getByRole('button', { name: 'Play video' }));
      paused = false;
      seekCount = 0;
      // Simulate reaching section.end while seek is asynchronous (time lags until seeked).
      time = 4.02;
      Object.defineProperty(video, 'currentTime', {
        configurable: true,
        get: () => 4.02,
        set: () => {
          seekCount += 1;
          seeking = true;
        },
      });
      callbacks.shift()?.(16);
      expect(seekCount).toBe(1);
      callbacks.shift()?.(32);
      expect(seekCount).toBe(1);
    } finally {
      raf.mockRestore();
      caf.mockRestore();
    }
  });

  it('stops both streams at shared duration when enhanced is longer than original', async () => {
    const rendered = render(VideoComparison, {
      originalSrc: 'asset://localhost/short.mp4',
      enhancedSrc: 'asset://localhost/long.mp4',
      fps: 30,
    });
    const [original, enhanced] = Array.from(
      rendered.container.querySelectorAll('video'),
    ) as HTMLVideoElement[];
    let origTime = 0;
    let enhTime = 0;
    let paused = true;
    Object.defineProperty(original, 'duration', { configurable: true, value: 10 });
    Object.defineProperty(enhanced, 'duration', { configurable: true, value: 12 });
    Object.defineProperty(original, 'paused', { configurable: true, get: () => paused });
    Object.defineProperty(enhanced, 'paused', { configurable: true, get: () => paused });
    Object.defineProperty(original, 'currentTime', {
      configurable: true,
      get: () => origTime,
      set: (v: number) => (origTime = v),
    });
    Object.defineProperty(enhanced, 'currentTime', {
      configurable: true,
      get: () => enhTime,
      set: (v: number) => (enhTime = v),
    });
    await fireEvent.loadedMetadata(original);
    await fireEvent.loadedMetadata(enhanced);
    await fireEvent.click(screen.getByRole('button', { name: 'Play comparison' }));
    paused = false;

    enhTime = 10.05;
    origTime = 10;
    await fireEvent.timeUpdate(enhanced);
    expect(HTMLMediaElement.prototype.pause).toHaveBeenCalled();
    expect(screen.getByRole('button', { name: 'Play comparison' })).toBeTruthy();
    expect(enhTime).toBe(10);
  });

  it('does not interrupt an in-flight original seek during timeupdate', async () => {
    const rendered = render(VideoComparison, {
      originalSrc: 'asset://localhost/o.mp4',
      enhancedSrc: 'asset://localhost/e.mp4',
    });
    const [original, enhanced] = Array.from(
      rendered.container.querySelectorAll('video'),
    ) as HTMLVideoElement[];
    let origSets = 0;
    Object.defineProperty(original, 'duration', { configurable: true, value: 10 });
    Object.defineProperty(enhanced, 'duration', { configurable: true, value: 10 });
    Object.defineProperty(enhanced, 'paused', { configurable: true, value: false });
    Object.defineProperty(original, 'seeking', { configurable: true, value: true });
    Object.defineProperty(original, 'currentTime', {
      configurable: true,
      get: () => 1,
      set: () => {
        origSets += 1;
      },
    });
    enhanced.currentTime = 5;
    await fireEvent.loadedMetadata(original);
    await fireEvent.loadedMetadata(enhanced);
    origSets = 0;
    await fireEvent.timeUpdate(enhanced);
    expect(origSets).toBe(0);
  });

  it('does not engage split divider drag on a single video', async () => {
    canvasRect(800, 450);
    const { container } = render(VideoComparison, {
      originalSrc: 'asset://localhost/clip.mp4',
      enhancedSrc: '',
      sourceWidth: 1600,
      sourceHeight: 900,
    });
    const viewport = container.querySelector('.video-viewport') as HTMLDivElement;
    await fireEvent.pointerDown(viewport, { button: 0, clientX: 400, clientY: 225, pointerId: 1 });
    expect(viewport.classList.contains('comparing')).toBe(false);
  });

  it('ignores Space when hidden inside a compact-hidden pane', async () => {
    const wrapper = document.createElement('section');
    wrapper.className = 'preview-pane compact-hidden';
    wrapper.style.display = 'none';
    document.body.append(wrapper);
    try {
      render(VideoComparison, {
        target: wrapper,
        props: {
          originalSrc: 'asset://localhost/clip.mp4',
          enhancedSrc: '',
        },
      });
      await fireEvent.keyDown(document.body, { key: ' ' });
      expect(HTMLMediaElement.prototype.play).not.toHaveBeenCalled();
    } finally {
      wrapper.remove();
    }
  });

  it('ignores timeupdate while enhanced is seeking so stale time does not overwrite target', async () => {
    const rendered = render(VideoComparison, {
      originalSrc: 'asset://localhost/clip.mp4',
      enhancedSrc: '',
      section: { start: 8, end: 10 },
      sectionFps: 30,
    });
    const video = rendered.container.querySelector('video') as HTMLVideoElement;
    let time = 10;
    let seeking = false;
    Object.defineProperty(video, 'duration', { configurable: true, value: 10 });
    Object.defineProperty(video, 'seeking', { configurable: true, get: () => seeking });
    Object.defineProperty(video, 'currentTime', {
      configurable: true,
      get: () => time,
      set: (value: number) => {
        time = value;
      },
    });
    await fireEvent.loadedMetadata(video);
    const scrubber = screen.getByRole('slider', { name: 'Video position' }) as HTMLInputElement;
    await fireEvent.input(scrubber, { target: { value: '8' } });
    // Simulate async seek in WebKit where currentTime still reports old 10 while seeking=true.
    seeking = true;
    time = 10;
    await fireEvent.timeUpdate(video);
    expect(Number(scrubber.value)).toBeCloseTo(8, 2);
  });

  it('waits for an in-flight seek to finish before calling play()', async () => {
    const rendered = render(VideoComparison, {
      originalSrc: 'asset://localhost/o.mp4',
      enhancedSrc: 'asset://localhost/e.mp4',
      section: { start: 8, end: 10 },
      sectionFps: 30,
    });
    const [original, enhanced] = Array.from(
      rendered.container.querySelectorAll('video'),
    ) as HTMLVideoElement[];
    let seeking = false;
    const times = new Map<HTMLVideoElement, number>([
      [original, 0],
      [enhanced, 0],
    ]);
    for (const video of [original, enhanced]) {
      Object.defineProperty(video, 'duration', { configurable: true, value: 10 });
      Object.defineProperty(video, 'seeking', { configurable: true, get: () => seeking });
      Object.defineProperty(video, 'currentTime', {
        configurable: true,
        get: () => times.get(video) ?? 0,
        set: (value: number) => {
          seeking = true;
          times.set(video, value);
        },
      });
    }
    await fireEvent.loadedMetadata(original);
    await fireEvent.loadedMetadata(enhanced);
    const scrubber = screen.getByRole('slider', { name: 'Video position' });
    await fireEvent.input(scrubber, { target: { value: '10' } });
    vi.mocked(HTMLMediaElement.prototype.play).mockClear();

    await fireEvent.click(screen.getByRole('button', { name: 'Play comparison' }));
    // Should wait for seek to finish instead of calling play() at the old t=10 position.
    expect(HTMLMediaElement.prototype.play).not.toHaveBeenCalled();

    seeking = false;
    await fireEvent(enhanced, new Event('seeked'));
    await vi.waitFor(() => expect(HTMLMediaElement.prototype.play).toHaveBeenCalledTimes(2));
  });

  it('does not snap an external video seek back to an earlier settled goTo target', async () => {
    const rendered = render(VideoComparison, {
      originalSrc: 'asset://localhost/source.mp4',
      enhancedSrc: '',
      fps: 30,
    });
    const video = rendered.container.querySelector('video') as HTMLVideoElement;
    let time = 0;
    Object.defineProperty(video, 'duration', { configurable: true, value: 4 });
    Object.defineProperty(video, 'seeking', { configurable: true, value: false });
    Object.defineProperty(video, 'currentTime', {
      configurable: true,
      get: () => time,
      set: (value: number) => {
        time = value;
      },
    });
    await fireEvent.loadedMetadata(video);
    await fireEvent.loadedData(video);

    rendered.component.goTo(0);
    time = 1.5;
    await fireEvent(video, new Event('seeked'));

    expect(time).toBe(1.5);
  });

  it('continues section loop when pause fires before ended at the end of the video', async () => {
    const rendered = render(VideoComparison, {
      originalSrc: 'asset://localhost/clip.mp4',
      enhancedSrc: '',
      section: { start: 8, end: 10 },
      sectionFps: 30,
    });
    const video = rendered.container.querySelector('video') as HTMLVideoElement;
    let time = 8.5;
    let paused = true;
    let ended = false;
    let seeking = false;
    Object.defineProperty(video, 'duration', { configurable: true, value: 10 });
    Object.defineProperty(video, 'paused', { configurable: true, get: () => paused });
    Object.defineProperty(video, 'ended', { configurable: true, get: () => ended });
    Object.defineProperty(video, 'seeking', { configurable: true, get: () => seeking });
    Object.defineProperty(video, 'currentTime', {
      configurable: true,
      get: () => time,
      set: (value: number) => {
        time = value;
        if (value < 10) ended = false;
      },
    });
    await fireEvent.loadedMetadata(video);
    await fireEvent.loadedData(video);

    await fireEvent.click(screen.getByRole('button', { name: 'Play video' }));
    paused = false;
    vi.mocked(HTMLMediaElement.prototype.play).mockClear();

    // Reach end of video: browser sets ended=true, paused=true, and fires pause before ended.
    time = 10;
    ended = true;
    paused = true;
    await fireEvent.pause(video);
    await fireEvent.ended(video);

    expect(time).toBe(8);
    expect(HTMLMediaElement.prototype.play).toHaveBeenCalledTimes(1);
  });

  it('does not let watchSection clear ended before pause and ended loop the section', async () => {
    const callbacks: FrameRequestCallback[] = [];
    const raf = vi
      .spyOn(window, 'requestAnimationFrame')
      .mockImplementation((cb) => callbacks.push(cb));
    const caf = vi.spyOn(window, 'cancelAnimationFrame').mockImplementation(() => {});
    try {
      const rendered = render(VideoComparison, {
        originalSrc: 'asset://localhost/clip.mp4',
        enhancedSrc: '',
        section: { start: 8, end: 10 },
        sectionFps: 30,
      });
      const video = rendered.container.querySelector('video') as HTMLVideoElement;
      let time = 8.5;
      let paused = true;
      let ended = false;
      let seeking = false;
      Object.defineProperty(video, 'duration', { configurable: true, value: 10 });
      Object.defineProperty(video, 'paused', { configurable: true, get: () => paused });
      Object.defineProperty(video, 'ended', { configurable: true, get: () => ended });
      Object.defineProperty(video, 'seeking', { configurable: true, get: () => seeking });
      Object.defineProperty(video, 'currentTime', {
        configurable: true,
        get: () => time,
        set: (value: number) => {
          time = value;
          if (value < 10) ended = false;
        },
      });
      await fireEvent.loadedMetadata(video);
      await fireEvent.loadedData(video);

      await fireEvent.click(screen.getByRole('button', { name: 'Play video' }));
      paused = false;
      vi.mocked(HTMLMediaElement.prototype.play).mockClear();

      // End-of-stream reached between frames before DOM pause/ended events are dispatched.
      time = 10;
      ended = true;
      paused = true;
      callbacks.shift()?.(16);

      await fireEvent.pause(video);
      await fireEvent.ended(video);

      expect(time).toBe(8);
      expect(HTMLMediaElement.prototype.play).toHaveBeenCalledTimes(1);
    } finally {
      raf.mockRestore();
      caf.mockRestore();
    }
  });

  it('does not let timeupdate clear ended before pause and ended loop the section', async () => {
    const rendered = render(VideoComparison, {
      originalSrc: 'asset://localhost/clip.mp4',
      enhancedSrc: '',
      section: { start: 8, end: 10 },
      sectionFps: 30,
    });
    const video = rendered.container.querySelector('video') as HTMLVideoElement;
    let time = 8.5;
    let paused = true;
    let ended = false;
    Object.defineProperty(video, 'duration', { configurable: true, value: 10 });
    Object.defineProperty(video, 'paused', { configurable: true, get: () => paused });
    Object.defineProperty(video, 'ended', { configurable: true, get: () => ended });
    Object.defineProperty(video, 'currentTime', {
      configurable: true,
      get: () => time,
      set: (value: number) => {
        time = value;
        if (value < 10) ended = false;
      },
    });
    await fireEvent.loadedMetadata(video);
    await fireEvent.loadedData(video);

    await fireEvent.click(screen.getByRole('button', { name: 'Play video' }));
    paused = false;
    vi.mocked(HTMLMediaElement.prototype.play).mockClear();

    // Chromium-like ended state: ended=true while paused=false, timeupdate fires before ended.
    time = 10;
    ended = true;
    await fireEvent.timeUpdate(video);
    expect(ended).toBe(true);
    await fireEvent.ended(video);

    expect(time).toBe(8);
    expect(HTMLMediaElement.prototype.play).toHaveBeenCalledTimes(1);
  });

  it('seeks directly to section start without seeking to 0 first when starting at video end', async () => {
    const rendered = render(VideoComparison, {
      originalSrc: 'asset://localhost/clip.mp4',
      enhancedSrc: '',
      section: { start: 8, end: 10 },
      sectionFps: 30,
    });
    const video = rendered.container.querySelector('video') as HTMLVideoElement;
    let time = 0;
    const seeks: number[] = [];
    Object.defineProperty(video, 'duration', { configurable: true, value: 10 });
    Object.defineProperty(video, 'paused', { configurable: true, value: true });
    Object.defineProperty(video, 'currentTime', {
      configurable: true,
      get: () => time,
      set: (value: number) => {
        time = value;
        seeks.push(value);
      },
    });
    await fireEvent.loadedMetadata(video);
    await fireEvent.loadedData(video);

    const scrubber = screen.getByRole('slider', { name: 'Video position' });
    await fireEvent.input(scrubber, { target: { value: '10' } });
    seeks.length = 0;

    await fireEvent.click(screen.getByRole('button', { name: 'Play video' }));
    expect(seeks).toEqual([8]);
  });

  it('shows the grab cursor only when zoomed past the viewport bounds, never at Fit or 104% in-frame', async () => {
    canvasRect(800, 1000);
    const { container } = render(VideoComparison, {
      originalSrc: 'asset://localhost/original.mp4',
      enhancedSrc: 'asset://localhost/enhanced.mp4',
      sourceWidth: 720,
      sourceHeight: 960,
    });
    const viewport = container.querySelector('.video-viewport') as HTMLDivElement;
    const stage = container.querySelector('.video-stage') as HTMLDivElement;
    const readZoom = () => screen.getByRole('group', { name: 'Video zoom' }).textContent;

    expect(readZoom()).toContain('100%');
    expect(viewport.classList.contains('pannable')).toBe(false);
    expect(stage.classList.contains('pannable')).toBe(false);

    // At 1:1 (960 / 944 ≈ 102%) the 960 px frame still fits inside the 1000 px viewport: no hand cursor.
    await fireEvent.click(screen.getByRole('button', { name: '1:1' }));
    expect(stage.classList.contains('pannable')).toBe(false);
    expect(viewport.classList.contains('pannable')).toBe(false);

    // Horizontal wheel deltaY === 0 does not accidentally change zoom.
    await fireEvent.wheel(viewport, { deltaY: 0, deltaX: 30, clientX: 400, clientY: 500 });
    expect(stage.classList.contains('pannable')).toBe(false);

    // Zooming past the viewport bounds enables pannable on the video stage, and panning only after drag movement.
    await fireEvent.click(screen.getByRole('button', { name: 'Zoom in' }));
    expect(stage.classList.contains('pannable')).toBe(true);
    expect(viewport.classList.contains('pannable')).toBe(false);
    await fireEvent.pointerDown(viewport, { button: 0, clientX: 400, clientY: 500, pointerId: 1 });
    expect(viewport.classList.contains('panning')).toBe(false);
    await fireEvent.pointerMove(viewport, { clientX: 420, clientY: 520, pointerId: 1 });
    expect(viewport.classList.contains('panning')).toBe(true);
    await fireEvent.pointerUp(viewport, { pointerId: 1 });
    expect(viewport.classList.contains('panning')).toBe(false);
  });
});

describe('finished video playback windows', () => {
  it('keeps a long shared timeline while seeking locally and requests another window outside it', async () => {
    const onWindowSeek = vi.fn();
    const rendered = render(VideoComparison, {
      originalSrc: 'asset://localhost/original.mp4',
      enhancedSrc: 'asset://localhost/enhanced.mp4',
      combined: {
        video_url: 'asset://localhost/window.webm',
        width: 128,
        height: 64,
        duration: 10,
        slots: [
          { x: 0, y: 0, width: 64, height: 64, fps: 30, frames: 300, duration: 10, audio_url: '' },
          { x: 64, y: 0, width: 64, height: 64, fps: 30, frames: 300, duration: 10, audio_url: '' },
        ],
      },
      windowStart: 1200,
      fullDuration: 1860,
      startTime: 1205,
      onWindowSeek,
      useWebgl: false,
    });
    const video = rendered.container.querySelector('video')!;
    Object.defineProperty(video, 'duration', { value: 10, configurable: true });
    await fireEvent.loadedMetadata(video);
    const scrubber = screen.getByRole('slider', { name: 'Video position' }) as HTMLInputElement;
    expect(scrubber.max).toBe('1860');
    expect(video.currentTime).toBe(5);
    await fireEvent.input(scrubber, { target: { value: '1207' } });
    expect(video.currentTime).toBe(7);
    expect(onWindowSeek).not.toHaveBeenCalled();
    await fireEvent.input(scrubber, { target: { value: '1500' } });
    expect(onWindowSeek).toHaveBeenCalledWith(1500, 1);
  });

  const windowCopy = (url: string, length = 10) => ({
    video_url: url,
    width: 128,
    height: 64,
    duration: length,
    slots: [
      { x: 0, y: 0, width: 64, height: 64, fps: 30, frames: 300, duration: length, audio_url: '' },
      { x: 64, y: 0, width: 64, height: 64, fps: 30, frames: 300, duration: length, audio_url: '' },
    ],
  });

  it('asks for the window that holds a return time outside the loaded one', async () => {
    // The pane comes back from a section preview at 0:45, but the first copy is window 0-10 s.
    const onWindowSeek = vi.fn();
    const rendered = render(VideoComparison, {
      originalSrc: 'asset://localhost/original.mp4',
      enhancedSrc: 'asset://localhost/enhanced.mp4',
      combined: windowCopy('asset://localhost/window.webm'),
      windowStart: 0,
      fullDuration: 120,
      startTime: 45,
      onWindowSeek,
      useWebgl: false,
    });
    const video = rendered.container.querySelector('video')!;
    Object.defineProperty(video, 'duration', { value: 10, configurable: true });
    await fireEvent.loadedMetadata(video);
    const scrubber = screen.getByRole('slider', { name: 'Video position' }) as HTMLInputElement;
    expect(onWindowSeek).toHaveBeenCalledWith(45, 1);
    expect(scrubber.value).toBe('45');
    expect(video.currentTime).not.toBeCloseTo(9.999);
  });

  it('keeps a start time just past a short window in that window instead of asking again', async () => {
    // A 29.97 fps window can end a few ms before 10 s; the host would serve the same window.
    const onWindowSeek = vi.fn();
    const rendered = render(VideoComparison, {
      originalSrc: 'asset://localhost/original.mp4',
      enhancedSrc: 'asset://localhost/enhanced.mp4',
      combined: windowCopy('asset://localhost/window.webm', 9.977),
      windowStart: 0,
      fullDuration: 120,
      startTime: 9.99,
      onWindowSeek,
      useWebgl: false,
    });
    const video = rendered.container.querySelector('video')!;
    Object.defineProperty(video, 'duration', { value: 9.977, configurable: true });
    await fireEvent.loadedMetadata(video);
    expect(onWindowSeek).not.toHaveBeenCalled();
  });

  it('plays through into the next window instead of looping the first ten seconds', async () => {
    const onWindowSeek = vi.fn();
    const onWindowContinue = vi.fn();
    const onWindowPrefetch = vi.fn();
    const props = {
      originalSrc: 'asset://localhost/original.mp4',
      enhancedSrc: 'asset://localhost/enhanced.mp4',
      combined: windowCopy('asset://localhost/window-1200.webm'),
      windowStart: 1200,
      fullDuration: 1860,
      startTime: 1205,
      onWindowSeek,
      onWindowContinue,
      onWindowPrefetch,
      useWebgl: false,
    };
    const rendered = render(VideoComparison, props);
    let video = rendered.container.querySelector('video')!;
    Object.defineProperty(video, 'duration', { value: 10, configurable: true });
    await fireEvent.loadedMetadata(video);
    expect(video.currentTime).toBe(5);
    await fireEvent.play(video);
    Object.defineProperty(video, 'paused', { value: false, configurable: true });
    // Halfway through the window the next one is converted ahead of time, once.
    video.currentTime = 6;
    await fireEvent.timeUpdate(video);
    video.currentTime = 7;
    await fireEvent.timeUpdate(video);
    expect(onWindowPrefetch).toHaveBeenCalledTimes(1);
    expect(onWindowPrefetch).toHaveBeenCalledWith(1210);
    // The end of the temporary file is not the end of the video: ask for the next window.
    Object.defineProperty(video, 'paused', { value: true, configurable: true });
    video.currentTime = 10;
    await fireEvent.ended(video);
    expect(onWindowContinue).toHaveBeenCalledWith(1210, 1);
    expect(onWindowSeek).not.toHaveBeenCalled();
    expect(video.currentTime).toBe(10);
    expect(screen.getByRole('status').textContent).toContain('Loading the next 10 seconds');
    // The pane swaps in the next window without remounting the player; it plays on from 1210.
    vi.mocked(HTMLMediaElement.prototype.play).mockClear();
    await rendered.rerender({
      ...props,
      combined: windowCopy('asset://localhost/window-1210.webm'),
      windowStart: 1210,
      startTime: 1210,
    });
    video = rendered.container.querySelector('video')!;
    Object.defineProperty(video, 'duration', { value: 10, configurable: true });
    Object.defineProperty(video, 'paused', { value: true, configurable: true });
    await fireEvent.loadedMetadata(video);
    await fireEvent.canPlay(video);
    expect(video.currentTime).toBe(0);
    expect(HTMLMediaElement.prototype.play).toHaveBeenCalled();
    const scrubber = screen.getByRole('slider', { name: 'Video position' }) as HTMLInputElement;
    expect(scrubber.value).toBe('1210');
    expect(screen.queryByText(/Loading the next 10 seconds/)).toBeNull();
  });

  it('plays the source alone from a one-slot window, without a divider', async () => {
    // Before a result exists, a source the webview cannot open plays from a 10 s window copy
    // (lane 437, after issue #269), not from a copy of the whole clip.
    const onWindowSeek = vi.fn();
    const onWindowContinue = vi.fn();
    const rendered = render(VideoComparison, {
      originalSrc: 'asset://localhost/original.mkv',
      enhancedSrc: '',
      combined: {
        video_url: 'asset://localhost/source-window-1200.webm',
        width: 64,
        height: 36,
        duration: 10,
        slots: [
          {
            x: 0,
            y: 0,
            width: 64,
            height: 36,
            fps: 24,
            frames: 240,
            duration: 10,
            audio_url: 'asset://localhost/source-window-1200-audio.webm',
          },
        ],
      },
      windowStart: 1200,
      fullDuration: 1500,
      startTime: 1205,
      onWindowSeek,
      onWindowContinue,
      useWebgl: false,
    });
    const videos = rendered.container.querySelectorAll('video');
    expect(videos).toHaveLength(1);
    const video = videos[0];
    expect(video.getAttribute('src')).toBe('asset://localhost/source-window-1200.webm');
    expect(rendered.container.querySelector('audio')?.getAttribute('src')).toBe(
      'asset://localhost/source-window-1200-audio.webm',
    );
    expect(rendered.container.querySelector('canvas')).not.toBeNull();
    expect(screen.queryByRole('slider', { name: /comparison/i })).toBeNull();
    Object.defineProperty(video, 'duration', { value: 10, configurable: true });
    await fireEvent.loadedMetadata(video);
    const scrubber = screen.getByRole('slider', { name: 'Video position' }) as HTMLInputElement;
    expect(scrubber.max).toBe('1500');
    expect(scrubber.value).toBe('1205');
    expect(video.currentTime).toBe(5);
    await fireEvent.input(scrubber, { target: { value: '1208' } });
    expect(video.currentTime).toBe(8);
    expect(onWindowSeek).not.toHaveBeenCalled();
    await fireEvent.input(scrubber, { target: { value: '30' } });
    expect(onWindowSeek).toHaveBeenCalledWith(30, 1);
    // Played to the end of the window, the source goes on in the next one.
    await fireEvent.input(scrubber, { target: { value: '1209' } });
    await fireEvent.play(video);
    video.currentTime = 10;
    await fireEvent.ended(video);
    expect(onWindowContinue).toHaveBeenCalledWith(1210, 1);
  });

  it('stops at the end of the last window', async () => {
    const onWindowContinue = vi.fn();
    const rendered = render(VideoComparison, {
      originalSrc: 'asset://localhost/original.mp4',
      enhancedSrc: 'asset://localhost/enhanced.mp4',
      combined: windowCopy('asset://localhost/window-1850.webm'),
      windowStart: 1850,
      fullDuration: 1860,
      startTime: 1855,
      onWindowContinue,
      useWebgl: false,
    });
    const video = rendered.container.querySelector('video')!;
    Object.defineProperty(video, 'duration', { value: 10, configurable: true });
    await fireEvent.loadedMetadata(video);
    await fireEvent.play(video);
    video.currentTime = 10;
    await fireEvent.ended(video);
    expect(onWindowContinue).not.toHaveBeenCalled();
    expect(video.currentTime).toBe(10);
  });

  it('presents only matching frame indices from the two real files', async () => {
    const callbacks = new Map<HTMLVideoElement, VideoFrameRequestCallback>();
    const callback = vi.fn(function (this: HTMLVideoElement, cb: VideoFrameRequestCallback) {
      callbacks.set(this, cb);
      return 1;
    });
    Object.defineProperty(HTMLVideoElement.prototype, 'requestVideoFrameCallback', {
      value: callback,
      configurable: true,
    });
    Object.defineProperty(HTMLVideoElement.prototype, 'cancelVideoFrameCallback', {
      value: vi.fn(),
      configurable: true,
    });
    const drawImage = vi.fn();
    const canvas = vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue({
      drawImage,
    } as unknown as CanvasRenderingContext2D);
    try {
      const rendered = render(VideoComparison, {
        originalSrc: 'asset://localhost/original.mp4',
        enhancedSrc: 'asset://localhost/enhanced.mp4',
        fps: 30,
        frameMatched: true,
      });
      const videos = Array.from(rendered.container.querySelectorAll('video'));
      const visibleCanvases = Array.from(rendered.container.querySelectorAll('canvas'));
      expect(visibleCanvases).toHaveLength(2);
      for (const video of videos) {
        Object.defineProperties(video, {
          duration: { value: 1860, configurable: true },
          videoWidth: { value: 1920, configurable: true },
          videoHeight: { value: 1080, configurable: true },
          readyState: { value: 2, configurable: true },
        });
        await fireEvent.loadedMetadata(video);
      }
      const frame = (side: number, index: number) => {
        const video = videos[side];
        callbacks.get(video)!(0, { mediaTime: index / 30 } as VideoFrameCallbackMetadata);
      };
      frame(0, 0);
      frame(1, 1);
      // Only the two scratch buffers were painted. The visible pair waits.
      expect(drawImage).toHaveBeenCalledTimes(2);
      frame(0, 1);
      // A matched pair is committed to both visible canvases together.
      expect(drawImage).toHaveBeenCalledTimes(5);
      expect(drawImage.mock.calls[3][0]).toBeInstanceOf(HTMLCanvasElement);
      expect(drawImage.mock.calls[4][0]).toBeInstanceOf(HTMLCanvasElement);
      rendered.unmount();
    } finally {
      canvas.mockRestore();
      Reflect.deleteProperty(HTMLVideoElement.prototype, 'requestVideoFrameCallback');
      Reflect.deleteProperty(HTMLVideoElement.prototype, 'cancelVideoFrameCallback');
    }
  });

  it('rides out one decoder stall and switches to the paired copy only when stalls repeat', async () => {
    const callbacks = new Map<HTMLVideoElement, VideoFrameRequestCallback>();
    Object.defineProperty(HTMLVideoElement.prototype, 'requestVideoFrameCallback', {
      value: vi.fn(function (this: HTMLVideoElement, cb: VideoFrameRequestCallback) {
        callbacks.set(this, cb);
        return 1;
      }),
      configurable: true,
    });
    Object.defineProperty(HTMLVideoElement.prototype, 'cancelVideoFrameCallback', {
      value: vi.fn(),
      configurable: true,
    });
    const canvas = vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue({
      drawImage: vi.fn(),
    } as unknown as CanvasRenderingContext2D);
    let now = 10_000;
    vi.spyOn(performance, 'now').mockImplementation(() => now);
    const compatibilityneeded = vi.fn();
    try {
      const rendered = render(VideoComparison, {
        props: {
          originalSrc: 'asset://localhost/original.mp4',
          enhancedSrc: 'asset://localhost/enhanced.mp4',
          fps: 30,
          frameMatched: true,
        },
        events: { compatibilityneeded },
      });
      const videos = Array.from(rendered.container.querySelectorAll('video'));
      for (const video of videos) {
        Object.defineProperties(video, {
          duration: { value: 1860, configurable: true },
          videoWidth: { value: 1920, configurable: true },
          videoHeight: { value: 1080, configurable: true },
          readyState: { value: 4, configurable: true },
        });
        await fireEvent.loadedMetadata(video);
      }
      await fireEvent.play(videos[1]);
      const frame = (side: number, index: number) =>
        callbacks.get(videos[side])!(0, { mediaTime: index / 30 } as VideoFrameCallbackMetadata);
      // A frame on one side that the other never presents within a second is one stall.
      const stall = (index: number) => {
        frame(0, index);
        now += 1500;
        frame(1, index + 500);
        now += 100;
      };
      stall(0);
      expect(compatibilityneeded).not.toHaveBeenCalled();
      // The decoders agree again: direct playback goes on.
      now += 5_000;
      frame(0, 40);
      frame(1, 40);
      expect(compatibilityneeded).not.toHaveBeenCalled();
      stall(60);
      stall(120);
      expect(compatibilityneeded).toHaveBeenCalledTimes(1);
      rendered.unmount();
    } finally {
      canvas.mockRestore();
      Reflect.deleteProperty(HTMLVideoElement.prototype, 'requestVideoFrameCallback');
      Reflect.deleteProperty(HTMLVideoElement.prototype, 'cancelVideoFrameCallback');
    }
  });

  it('clears the loading state when canplay or seeked arrives at readyState >= 2 without loadeddata (T30)', async () => {
    const { container } = render(VideoComparison, {
      originalSrc: 'asset://localhost/original.mp4',
      enhancedSrc: 'asset://localhost/enhanced.mp4',
      originalOffset: 1,
      loops: true,
    });
    const [original, enhanced] = Array.from(container.querySelectorAll('video'));
    Object.defineProperties(original, {
      duration: { value: 4, configurable: true },
      videoWidth: { value: 64, configurable: true },
      videoHeight: { value: 36, configurable: true },
      readyState: { value: 3, configurable: true },
    });
    Object.defineProperties(enhanced, {
      duration: { value: 2, configurable: true },
      videoWidth: { value: 64, configurable: true },
      videoHeight: { value: 36, configurable: true },
      readyState: { value: 3, configurable: true },
    });
    // WebKit seeks original during loadedmetadata (originalOffset > 0); loadeddata can be skipped
    // or fire before listener setup while canplay/seeked still fire with readyState >= 2.
    await fireEvent.loadedMetadata(original);
    await fireEvent.seeked(original);
    await fireEvent.canPlay(original);
    await fireEvent.loadedMetadata(enhanced);
    await fireEvent.loadedData(enhanced);
    expect(container.querySelector('.video-loading')).toBeNull();
  });

  it('recovers a stalled WebKit seek to its intended target and ignores stale timeupdate (T30)', async () => {
    vi.useFakeTimers();
    try {
      const { container } = render(VideoComparison, {
        originalSrc: 'asset://localhost/source.mp4',
        enhancedSrc: '',
        section: { start: 0, end: 4 },
        sectionFps: 24,
        onSectionChange: () => {},
      });
      const video = container.querySelector('video')!;
      let current = 0;
      let isSeeking = false;
      const seekWrites: number[] = [];
      Object.defineProperties(video, {
        duration: { value: 4, configurable: true },
        videoWidth: { value: 64, configurable: true },
        videoHeight: { value: 36, configurable: true },
        readyState: { value: 4, configurable: true },
        seeking: { get: () => isSeeking, configurable: true },
        currentTime: {
          get: () => current,
          set: (val: number) => {
            seekWrites.push(val);
            isSeeking = true;
            // First seek lands at 1.02; second seek (3.02) stalls on WebKit while reporting 1.02.
            if (val < 2) current = val;
          },
          configurable: true,
        },
      });
      await fireEvent.loadedMetadata(video);
      await fireEvent.loadedData(video);

      const startSlider = screen.getByRole('slider', { name: 'Section start' });
      const endSlider = screen.getByRole('slider', { name: 'Section end' });
      await fireEvent.keyDown(startSlider, { key: 'ArrowRight', shiftKey: true });
      await fireEvent.keyDown(endSlider, { key: 'ArrowLeft', shiftKey: true });

      const intended = seekWrites[seekWrites.length - 1];
      expect(intended).toBeCloseTo(3 + 0.5 / 24, 3);

      // Stale timeupdate from the first seek must not clobber currentTime back to 0:01 while paused.
      isSeeking = false;
      await fireEvent.timeUpdate(video);
      expect(
        Number((screen.getByRole('slider', { name: 'Video position' }) as HTMLInputElement).value),
      ).toBeCloseTo(intended, 2);

      // Re-stall seeking and verify VideoComparison's own watchdog retries the intended target (3.02),
      // never seeking back to the stale reported currentTime (1.02).
      isSeeking = true;
      const writesBeforeWatchdog = seekWrites.length;
      await vi.advanceTimersByTimeAsync(1200);
      expect(seekWrites.length).toBeGreaterThan(writesBeforeWatchdog);
      expect(seekWrites[seekWrites.length - 1]).toBeCloseTo(intended, 3);
    } finally {
      vi.useRealTimers();
    }
  });

  it('keeps the stalled-seek watchdog active when Play is pressed during an in-range paused seek', async () => {
    vi.useFakeTimers();
    try {
      const { container } = render(VideoComparison, {
        originalSrc: 'asset://localhost/source.mp4',
        enhancedSrc: '',
        section: { start: 0, end: 4 },
        sectionFps: 24,
        onSectionChange: () => {},
      });
      const video = container.querySelector('video')!;
      let current = 0;
      let isSeeking = false;
      const seekWrites: number[] = [];
      let stallWrites = 0;
      Object.defineProperties(video, {
        duration: { value: 4, configurable: true },
        videoWidth: { value: 64, configurable: true },
        videoHeight: { value: 36, configurable: true },
        readyState: { value: 4, configurable: true },
        paused: { get: () => true, configurable: true },
        seeking: { get: () => isSeeking, configurable: true },
        currentTime: {
          get: () => current,
          set: (val: number) => {
            seekWrites.push(val);
            stallWrites += 1;
            if (stallWrites === 1) {
              // First seek stalls on WebKit before landing.
              isSeeking = true;
              return;
            }
            // Watchdog nudge unsticks the decoder and completes the seek.
            current = val;
            isSeeking = false;
            video.dispatchEvent(new Event('seeked'));
          },
          configurable: true,
        },
      });
      await fireEvent.loadedMetadata(video);
      await fireEvent.loadedData(video);

      const scrubber = screen.getByRole('slider', { name: 'Video position' });
      await fireEvent.input(scrubber, { target: { value: '2' } });
      expect(isSeeking).toBe(true);

      // Press Play while currentTime (2 s) is in range and the paused seek is still stalled.
      await fireEvent.click(screen.getByRole('button', { name: 'Play video' }));
      expect(HTMLMediaElement.prototype.play).not.toHaveBeenCalled();

      // The 600 ms watchdog must still be alive to nudge the stalled seek and start playback.
      await vi.advanceTimersByTimeAsync(650);
      expect(seekWrites.length).toBeGreaterThanOrEqual(2);
      expect(seekWrites[seekWrites.length - 1]).toBeCloseTo(2, 3);
      expect(HTMLMediaElement.prototype.play).toHaveBeenCalledTimes(1);
    } finally {
      vi.useRealTimers();
    }
  });

  it('clears pending seek state after watchdog nudges are exhausted so timeupdate resumes', async () => {
    vi.useFakeTimers();
    try {
      const { container } = render(VideoComparison, {
        originalSrc: 'asset://localhost/source.mp4',
        enhancedSrc: '',
      });
      const video = container.querySelector('video')!;
      let current = 1;
      let isSeeking = false;
      Object.defineProperties(video, {
        duration: { value: 10, configurable: true },
        videoWidth: { value: 64, configurable: true },
        videoHeight: { value: 36, configurable: true },
        readyState: { value: 4, configurable: true },
        paused: { get: () => true, configurable: true },
        seeking: { get: () => isSeeking, configurable: true },
        currentTime: {
          get: () => current,
          set: () => {
            isSeeking = true;
          },
          configurable: true,
        },
      });
      await fireEvent.loadedMetadata(video);
      await fireEvent.loadedData(video);

      const scrubber = screen.getByRole('slider', { name: 'Video position' }) as HTMLInputElement;
      await fireEvent.input(scrubber, { target: { value: '5' } });
      expect(video.dataset.seekTarget).toBe('5');

      // Exhaust all 3 nudges (600 ms each) plus the final watchdog expiration tick.
      await vi.advanceTimersByTimeAsync(2500);
      expect(video.dataset.seekTarget).toBeUndefined();

      // Subsequent timeupdate while paused must no longer be suppressed by the stale target.
      isSeeking = false;
      current = 1;
      await fireEvent.timeUpdate(video);
      expect(Number(scrubber.value)).toBeCloseTo(1, 2);
    } finally {
      vi.useRealTimers();
    }
  });

  it('clears pending seek state when the combined video URL changes in place', async () => {
    vi.useFakeTimers();
    try {
      const makeCombined = (url: string) => ({
        playback_note: '',
        video_url: url,
        width: 1284,
        height: 720,
        duration: 10,
        slots: [
          {
            x: 0,
            y: 0,
            width: 640,
            height: 720,
            fps: 30,
            duration: 10,
            frames: 300,
            audio_url: '',
          },
          {
            x: 644,
            y: 0,
            width: 640,
            height: 720,
            fps: 30,
            duration: 10,
            frames: 300,
            audio_url: '',
          },
        ],
      });
      const { container, rerender } = render(VideoComparison, {
        originalSrc: 'http://127.0.0.1:9999/orig',
        enhancedSrc: 'http://127.0.0.1:9999/enh',
        combined: makeCombined('http://127.0.0.1:9999/combined-1'),
        sourceWidth: 640,
        sourceHeight: 720,
      });
      const video = container.querySelector('video.compare-video-source') as HTMLVideoElement;
      let current = 0.5;
      let isSeeking = false;
      const seekWrites: number[] = [];
      Object.defineProperties(video, {
        duration: { value: 10, configurable: true },
        videoWidth: { value: 1284, configurable: true },
        videoHeight: { value: 720, configurable: true },
        readyState: { value: 4, configurable: true },
        paused: { get: () => true, configurable: true },
        seeking: { get: () => isSeeking, configurable: true },
        currentTime: {
          get: () => current,
          set: (val: number) => {
            seekWrites.push(val);
            isSeeking = true;
          },
          configurable: true,
        },
      });
      await fireEvent.loadedMetadata(video);
      await fireEvent.loadedData(video);

      const scrubber = screen.getByRole('slider', { name: 'Video position' }) as HTMLInputElement;
      await fireEvent.input(scrubber, { target: { value: '5' } });
      expect(video.dataset.seekTarget).toBe('5');
      const writesBeforeSwap = seekWrites.length;

      // In-place combined URL swap must clear the pending seek and cancel its watchdog.
      await rerender({ combined: makeCombined('http://127.0.0.1:9999/combined-2') });
      expect(video.dataset.seekTarget).toBeUndefined();

      isSeeking = false;
      current = 0.5;
      await fireEvent.timeUpdate(video);
      expect(Number(scrubber.value)).toBeCloseTo(0.5, 2);

      await vi.advanceTimersByTimeAsync(1200);
      expect(seekWrites.length).toBe(writesBeforeSwap);
    } finally {
      vi.useRealTimers();
    }
  });

  it('continues across 10s combined windows when playing a >10s section or a >10s looped clip, and loops back across windows', async () => {
    const onWindowContinue = vi.fn();
    const onWindowSeek = vi.fn();
    const makeCombined = (url: string) => ({
      video_url: url,
      width: 1284,
      height: 720,
      duration: 10,
      slots: [
        { x: 0, y: 0, width: 640, height: 720, fps: 30, duration: 10, frames: 300, audio_url: '' },
        {
          x: 644,
          y: 0,
          width: 640,
          height: 720,
          fps: 30,
          duration: 10,
          frames: 300,
          audio_url: '',
        },
      ],
    });
    const { container, rerender } = render(VideoComparison, {
      originalSrc: 'http://127.0.0.1:9999/orig',
      enhancedSrc: 'http://127.0.0.1:9999/enh',
      combined: makeCombined('http://127.0.0.1:9999/win-0'),
      windowStart: 0,
      fullDuration: 20,
      section: { start: 8, end: 13 },
      onWindowContinue,
      onWindowSeek,
      useWebgl: false,
    });
    const video = container.querySelector('video.compare-video-source') as HTMLVideoElement;
    let current = 8;
    let ended = false;
    let paused = false;
    Object.defineProperties(video, {
      duration: { value: 10, configurable: true },
      videoWidth: { value: 1284, configurable: true },
      videoHeight: { value: 720, configurable: true },
      readyState: { value: 4, configurable: true },
      ended: { get: () => ended, configurable: true },
      paused: { get: () => paused, configurable: true },
      seeking: { get: () => false, configurable: true },
      currentTime: {
        get: () => current,
        set: (val: number) => {
          current = val;
        },
        configurable: true,
      },
    });
    await fireEvent.loadedMetadata(video);
    await fireEvent.loadedData(video);
    await fireEvent.play(video);

    // Reaching the end of window [0, 10) during section [8, 13] must advance to window [10, 20)
    // via onWindowContinue(10, 1), not loop back to 8s prematurely.
    current = 10;
    ended = true;
    paused = true;
    await fireEvent.ended(video);
    expect(onWindowContinue).toHaveBeenCalledWith(10, 1);

    // Now simulate looped section clip playback in window [10, 20) reaching the final end at 20s:
    // looping back to 0s (< localStart 10s) must transition back to window 0 via onWindowContinue(0, 1).
    onWindowContinue.mockClear();
    ended = false;
    paused = false;
    current = 0;
    await rerender({
      combined: makeCombined('http://127.0.0.1:9999/win-10'),
      windowStart: 10,
      startTime: 10,
      fullDuration: 20,
      section: null,
      loops: true,
      useWebgl: false,
    });
    await fireEvent.loadedMetadata(video);
    await fireEvent.loadedData(video);
    await fireEvent.play(video);

    current = 10;
    ended = true;
    paused = true;
    await fireEvent.ended(video);
    expect(onWindowContinue).toHaveBeenCalledWith(0, 1);
  });

  it('keeps image-sequence overridden Source rate on Play and compares section bounds in display seconds', async () => {
    const onSectionChange = vi.fn();
    const { container, component } = render(VideoComparison, {
      originalSrc: 'asset://localhost/seq-proxy.mp4',
      enhancedSrc: '',
      sequence: true,
      sequenceFrames: 120,
      fps: 60,
      sectionFps: 60,
      section: { start: 0.5, end: 1.5 },
      onSectionChange,
    });
    const video = container.querySelector('video')!;
    let current = 0;
    let paused = true;
    Object.defineProperties(video, {
      // Proxy container was encoded at 24 fps -> 5.0 s container duration, while 120 frames @ 60 fps = 2.0 s display duration (2.5x scale).
      duration: { value: 5, configurable: true },
      videoWidth: { value: 1280, configurable: true },
      videoHeight: { value: 720, configurable: true },
      readyState: { value: 4, configurable: true },
      paused: { get: () => paused, configurable: true },
      seeking: { get: () => false, configurable: true },
      currentTime: {
        get: () => current,
        set: (val: number) => {
          current = val;
        },
        configurable: true,
      },
    });
    vi.spyOn(video, 'play').mockImplementation(async () => {
      paused = false;
    });
    await fireEvent.loadedMetadata(video);
    await fireEvent.loadedData(video);

    // Pressing Play must start inside section.start (0.5 s display = 1.25 s container) and keep effectivePlaybackRate (2.5), not reset to 1!
    await fireEvent.click(screen.getByRole('button', { name: 'Play video' }));
    expect(current).toBeCloseTo(1.25, 2);
    expect(video.playbackRate).toBeCloseTo(2.5, 3);

    // Stepping the section out-point by +1 second clamps to displayDuration (2.0 s), not container duration (5.0 s).
    (component as unknown as { markSection: (h: 'start' | 'end') => void }).markSection('end');
    onSectionChange.mockClear();
    current = 4.5; // 4.5 / 2.5 = 1.8 s display time
    (component as unknown as { markSection: (h: 'start' | 'end') => void }).markSection('end');
    expect(onSectionChange).toHaveBeenCalledWith({ start: 0.5, end: 1.8 });
  });

  it('does not clamp seek targets to 0 before loadedmetadata, blocks Space on playbackError, and clears stalled seek state', async () => {
    vi.useFakeTimers();
    try {
      const { container, component } = render(VideoComparison, {
        originalSrc: 'asset://localhost/orig.mp4',
        enhancedSrc: 'asset://localhost/enh.mp4',
        originalOffset: 4,
      });
      const [original, enhanced] = Array.from(container.querySelectorAll('video'));
      let origTime = 0;
      let enhTime = 1.5;
      let enhSeeking = false;
      Object.defineProperties(original, {
        // NaN duration before loadedmetadata!
        duration: { value: Number.NaN, configurable: true },
        videoWidth: { value: 1280, configurable: true },
        videoHeight: { value: 720, configurable: true },
        readyState: { value: 1, configurable: true },
        seeking: { get: () => false, configurable: true },
        currentTime: {
          get: () => origTime,
          set: (val: number) => {
            origTime = val;
          },
          configurable: true,
        },
      });
      Object.defineProperties(enhanced, {
        duration: { value: 10, configurable: true },
        videoWidth: { value: 1280, configurable: true },
        videoHeight: { value: 720, configurable: true },
        readyState: { value: 4, configurable: true },
        paused: { get: () => true, configurable: true },
        seeking: { get: () => enhSeeking, configurable: true },
        currentTime: {
          get: () => enhTime,
          set: (val: number) => {
            enhTime = val;
            enhSeeking = true;
          },
          configurable: true,
        },
      });

      // Seeking before original's loadedmetadata must seek original to 1.5 + 4 = 5.5, not clamp to 0!
      (component as unknown as { goTo: (s: number) => void }).goTo(1.5);
      expect(origTime).toBeCloseTo(5.5, 2);

      // While enhanced is still seeking (at stale pre-seek time 1.5 -> seeking to 3.0), pausePlayer() must NOT align original back to stale enhanced time, and must clear dataset.seekTarget.
      origTime = 7.0;
      enhTime = 1.5;
      enhSeeking = true;
      enhanced.dataset.seekTarget = '3';
      (component as unknown as { pausePlayer: () => void }).pausePlayer();
      expect(origTime).toBeCloseTo(7.0, 2);
      expect(enhanced.dataset.seekTarget).toBeUndefined();

      // Media error clears pending seek state and prevents Space from clearing the error and attempting playback.
      enhanced.dataset.seekTarget = '2';
      Object.defineProperty(enhanced, 'error', { configurable: true, value: { code: 4 } });
      await fireEvent.error(enhanced);
      expect(enhanced.dataset.seekTarget).toBeUndefined();
      expect(screen.getByRole('alert')).toBeTruthy();

      await fireEvent.keyDown(window, { key: ' ' });
      expect(screen.getByRole('alert')).toBeTruthy();
      expect(HTMLMediaElement.prototype.play).not.toHaveBeenCalled();
    } finally {
      vi.useRealTimers();
    }
  });
});
