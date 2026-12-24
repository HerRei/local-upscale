// @vitest-environment jsdom

import { afterEach, describe, expect, it, vi } from 'vitest';

const invoke = vi.hoisted(() => vi.fn());
vi.mock('@tauri-apps/api/core', () => ({ invoke, convertFileSrc: vi.fn() }));
const listen = vi.hoisted(() => vi.fn());
vi.mock('@tauri-apps/api/event', () => ({ listen }));
vi.mock('@tauri-apps/api/path', () => ({
  join: vi.fn(async (...parts: string[]) => parts.join('/')),
}));

import {
  addFolder,
  addFolderAs,
  bootstrap,
  cancelEngineInstall,
  cancelFindStamps,
  cancelMlxComponentInstall,
  cancelSequenceProxy,
  chooseCustomModel,
  chooseEditModelFile,
  chooseEditRuntime,
  chooseEngineManifest,
  chooseExternalFFmpeg,
  chooseMediaFiles,
  chooseMediaFolder,
  chooseModelDirectory,
  chooseOutputDirectory,
  dismissGpuDownloadNotice,
  dismissLinuxMenuPrompt,
  exportBenchmark,
  findStamps,
  hideResult,
  importEngine,
  cancelFindMarks,
  cancelTextDetect,
  clearFoundMarks,
  findMarks,
  textDetect,
  getFoundMarks,
  getFoundMask,
  getRepairStrokes,
  getStepStrokes,
  importImageSequence,
  makeSequenceProxy,
  resolveSequenceProxyUrl,
  setRepairStrokes,
  setMediaSettings,
  setPreference,
  setStepStrokes,
  startJobs,
  suggestionCost,
  setImageSequenceFps,
  installEngine,
  installLinuxMenu,
  installMlxComponent,
  listenForEngineStatus,
  listenForModelMove,
  listenForWorker,
  planJob,
  refreshEngineCatalog,
  refreshSnapshot,
  removeQueued,
  reorderQueue,
  removeEngine,
  removeMlxComponent,
  retryJob,
  retryJobWith,
  saveCustomEditModel,
  resetModelDirectory,
  setModelDirectory,
  trashAllResults,
  trashResult,
  uninstallLinuxMenu,
  useEngine,
  useSuggestion,
} from './api';
import { demoSnapshot } from './demo';
import type { FeedUnreachableError, OpenTargetError, StartBatchInput } from './types';

afterEach(() => {
  delete (window as unknown as Record<string, unknown>).__TAURI_INTERNALS__;
  listen.mockReset();
});

it('sends the Start press only as elapsed monotonic time when timings are enabled', async () => {
  const input = { media_ids: ['selected-photo'], task: 'upscale' } as StartBatchInput;
  const clock = vi.spyOn(performance, 'now').mockReturnValue(150);
  try {
    await startJobs(input);
    expect(invoke).toHaveBeenLastCalledWith('start_jobs', { input });

    await startJobs(input, 100);
    expect(invoke).toHaveBeenLastCalledWith('start_jobs', { input, timingPressAgeMs: 50 });
  } finally {
    clock.mockRestore();
  }
});

it('passes waiting job IDs and single-job retry options to the host', async () => {
  invoke.mockReset();
  invoke.mockResolvedValueOnce(['second', 'first']);
  expect(await reorderQueue(['second', 'first'])).toEqual(['second', 'first']);
  await removeQueued('first');
  await retryJob('old');
  await retryJobWith('failed', { safe_memory: true, scale: 2 });
  expect(invoke.mock.calls).toEqual([
    ['reorder_queue', { jobIds: ['second', 'first'] }],
    ['remove_queued', { jobId: 'first' }],
    ['retry_job', { jobId: 'old' }],
    ['retry_job_with', { jobId: 'failed', options: { safe_memory: true, scale: 2 } }],
  ]);
});

describe('the host state', () => {
  it('crosses whole once, then as the changes since the revision the window holds', async () => {
    (window as unknown as Record<string, unknown>).__TAURI_INTERNALS__ = {};
    const { media, jobs, ...sections } = demoSnapshot();
    invoke.mockReset();
    invoke.mockResolvedValueOnce({
      revision: 4,
      since: 0,
      full: true,
      sections,
      media: { order: media.map((item) => item.id), items: media },
      jobs: { order: jobs.map((job) => job.id), items: jobs },
    });
    const first = await bootstrap();
    expect(invoke).toHaveBeenLastCalledWith('get_snapshot_changes', { since: 0 });
    expect(first.media).toEqual(media);

    const runtime = { ...first.runtime, progress: 50 };
    invoke.mockResolvedValueOnce({ revision: 5, since: 4, full: false, sections: { runtime } });
    const second = await refreshSnapshot();
    expect(invoke).toHaveBeenLastCalledWith('get_snapshot_changes', { since: 4 });
    expect(second.runtime.progress).toBe(50);
    expect(second.media).toBe(first.media);
    expect(second.settings).toBe(first.settings);
    // The caller may replace a part of its copy without changing the next answer's base.
    second.settings = { ...second.settings, task: 'denoise' };

    invoke.mockResolvedValueOnce({ revision: 5, since: 5, full: false, sections: {} });
    const third = await refreshSnapshot();
    expect(third.settings).toBe(first.settings);
    expect(third.runtime).toBe(second.runtime);
  });

  it('hands the host awake clock of each answer to the window without new parts', async () => {
    (window as unknown as Record<string, unknown>).__TAURI_INTERNALS__ = {};
    const { media, jobs, ...sections } = demoSnapshot();
    invoke.mockReset();
    invoke.mockResolvedValueOnce({
      revision: 7,
      since: 0,
      full: true,
      sections,
      media: { order: media.map((item) => item.id), items: media },
      jobs: { order: jobs.map((job) => job.id), items: jobs },
      awake_seconds: 1000.5,
    });
    const first = await bootstrap();
    expect(first.host_awake_seconds).toBe(1000.5);

    // Nothing changed on the host: the same revision, a newer awake reading.
    invoke.mockResolvedValueOnce({
      revision: 7,
      since: 7,
      full: false,
      sections: {},
      awake_seconds: 1060.25,
    });
    const second = await refreshSnapshot();
    expect(second.host_awake_seconds).toBe(1060.25);
    expect(second.runtime).toBe(first.runtime);
    expect(second.jobs).toBe(first.jobs);

    // An older host sends none.
    invoke.mockResolvedValueOnce({ revision: 7, since: 7, full: false, sections: {} });
    expect((await refreshSnapshot()).host_awake_seconds).toBeUndefined();
  });

  it('asks for the whole state when an answer does not fit the copy the window holds', async () => {
    (window as unknown as Record<string, unknown>).__TAURI_INTERNALS__ = {};
    const { media, jobs, ...sections } = demoSnapshot();
    const full = (revision: number) => ({
      revision,
      since: 0,
      full: true,
      sections,
      media: { order: media.map((item) => item.id), items: media },
      jobs: { order: jobs.map((job) => job.id), items: jobs },
    });
    invoke.mockReset();
    invoke.mockResolvedValueOnce(full(1));
    await bootstrap();
    invoke
      .mockResolvedValueOnce({
        revision: 3,
        since: 2,
        full: false,
        sections: {},
        media: { order: ['not-held'], items: [] },
      })
      .mockResolvedValueOnce(full(3));
    const state = await refreshSnapshot();
    expect(invoke.mock.calls.slice(-2)).toEqual([
      ['get_snapshot_changes', { since: 1 }],
      ['get_snapshot_changes', { since: 0 }],
    ]);
    expect(state.media).toEqual(media);
  });
});

describe('worker messages from the host', () => {
  it('reach the window with an empty data object when the engine sent none', async () => {
    (window as unknown as Record<string, unknown>).__TAURI_INTERNALS__ = {};
    let deliver: (event: { payload: unknown }) => void = () => {};
    listen.mockImplementation(async (_name: string, handler: typeof deliver) => {
      deliver = handler;
      return () => {};
    });
    const received: unknown[] = [];
    await listenForWorker((message) => received.push(message));
    deliver({ payload: { type: 'progress', data: null } });
    deliver({ payload: { type: 'worker_ready' } });
    deliver({ payload: { type: 'progress', data: { job_id: 'a' } } });
    expect(received).toEqual([
      { type: 'progress', data: {} },
      { type: 'worker_ready', data: {} },
      { type: 'progress', data: { job_id: 'a' } },
    ]);
  });
});

it('asks the host to choose and grant the external FFmpeg path', async () => {
  (window as unknown as Record<string, unknown>).__TAURI_INTERNALS__ = {};
  invoke.mockResolvedValueOnce('/chosen/ffmpeg');
  expect(await chooseExternalFFmpeg('/old/ffmpeg')).toBe('/chosen/ffmpeg');
  expect(invoke).toHaveBeenCalledWith('choose_external_ffmpeg', { current: '/old/ffmpeg' });
});

it('asks the host to choose and grant the editing runtime', async () => {
  (window as unknown as Record<string, unknown>).__TAURI_INTERNALS__ = {};
  invoke.mockResolvedValueOnce('/chosen/sd-cli');
  expect(await chooseEditRuntime()).toBe('/chosen/sd-cli');
  expect(invoke).toHaveBeenCalledWith('choose_edit_runtime');
  invoke.mockResolvedValueOnce(null);
  expect(await chooseEditRuntime()).toBeNull();
});

it('picks custom edit model files and asks the host to verify and save them', async () => {
  (window as unknown as Record<string, unknown>).__TAURI_INTERNALS__ = {};
  invoke.mockResolvedValueOnce({
    path: '/models/q21.gguf',
    size_bytes: 1234,
    detected_family: 'qwen-image-2.1',
  });
  expect(await chooseEditModelFile('diffusion')).toEqual({
    path: '/models/q21.gguf',
    size_bytes: 1234,
    detected_family: 'qwen-image-2.1',
  });
  expect(invoke).toHaveBeenCalledWith('choose_edit_model_file', { role: 'diffusion' });

  invoke.mockResolvedValueOnce(null);
  const custom = {
    family: 'qwen-image-2.1',
    diffusion_path: '/models/q21.gguf',
    text_encoder_path: '/models/te.gguf',
    vision_path: '/models/mmproj.gguf',
    vae_path: '/models/vae.safetensors',
  };
  await saveCustomEditModel(custom, '/engine/sd-cli');
  expect(invoke).toHaveBeenCalledWith('save_custom_edit_model', {
    custom,
    runtimePath: '/engine/sd-cli',
  });
});

it('asks the host to pick and grant media, output folders, checkpoints, and exports', async () => {
  (window as unknown as Record<string, unknown>).__TAURI_INTERNALS__ = {};
  invoke.mockResolvedValueOnce(['/chosen/a.png']);
  expect(await chooseMediaFiles()).toEqual(['/chosen/a.png']);
  expect(invoke).toHaveBeenCalledWith('choose_media_files');

  invoke.mockResolvedValueOnce('/chosen/folder');
  invoke.mockResolvedValueOnce(['/chosen/folder/a.png']);
  expect(await chooseMediaFolder()).toEqual({
    paths: ['/chosen/folder/a.png'],
    outputDirectory: '/chosen/folder/LocalSR Results',
  });
  expect(invoke).toHaveBeenCalledWith('choose_media_folder');
  expect(invoke).toHaveBeenCalledWith('add_folder', {
    folder: '/chosen/folder',
  });

  invoke.mockResolvedValueOnce('/chosen/out');
  expect(await chooseOutputDirectory('/old/out')).toBe('/chosen/out');
  expect(invoke).toHaveBeenCalledWith('choose_output_directory', { current: '/old/out' });

  invoke.mockResolvedValueOnce('/chosen/model.safetensors');
  expect(await chooseCustomModel()).toBe('/chosen/model.safetensors');
  expect(invoke).toHaveBeenCalledWith('choose_custom_model');

  invoke.mockResolvedValueOnce('/chosen/bench.json');
  invoke.mockResolvedValueOnce(null);
  expect(await exportBenchmark()).toBe(true);
  expect(invoke).toHaveBeenCalledWith('choose_benchmark_export');
  expect(invoke).toHaveBeenCalledWith('export_benchmark', { destination: '/chosen/bench.json' });
});

import { prepareCompareVideo } from './api';
it('resolves a combined Compare video descriptor by generation', async () => {
  invoke.mockResolvedValueOnce({
    video_path: '/host/combined.webm',
    video_url: 'http://127.0.0.1/combined',
    playback_note: 'Compatible SDR playback copy',
    width: 1280,
    height: 1444,
    duration: 3,
    slots: [
      {
        x: 0,
        y: 0,
        width: 1280,
        height: 720,
        fps: 30,
        duration: 3,
        frames: 90,
        audio_path: '/host/audio-0.webm',
        audio_url: 'http://127.0.0.1/audio-0',
      },
    ],
  });
  expect(await prepareCompareVideo(7, 'request', true, true)).toEqual({
    video_url: 'http://127.0.0.1/combined',
    playback_note: 'Compatible SDR playback copy',
    width: 1280,
    height: 1444,
    duration: 3,
    slots: [
      {
        x: 0,
        y: 0,
        width: 1280,
        height: 720,
        fps: 30,
        duration: 3,
        frames: 90,
        audio_url: 'http://127.0.0.1/audio-0',
      },
    ],
  });
  expect(invoke).toHaveBeenCalledWith('prepare_compare_video', {
    generation: 7,
    requestId: 'request',
    forceCompatible: true,
    deferConversion: true,
    playhead: 0,
  });
});

it('forwards model folder commands, move progress events, and GPU notice dismissal', async () => {
  (window as unknown as Record<string, unknown>).__TAURI_INTERNALS__ = {};
  invoke.mockResolvedValueOnce('/Volumes/SSD/models');
  expect(await chooseModelDirectory('/old/models')).toBe('/Volumes/SSD/models');
  expect(invoke).toHaveBeenCalledWith('choose_model_directory', { current: '/old/models' });

  invoke.mockResolvedValueOnce(undefined);
  await setModelDirectory('/Volumes/SSD/models');
  expect(invoke).toHaveBeenCalledWith('set_model_directory', { path: '/Volumes/SSD/models' });

  invoke.mockResolvedValueOnce(undefined);
  await resetModelDirectory();
  expect(invoke).toHaveBeenCalledWith('reset_model_directory');

  invoke.mockResolvedValueOnce(undefined);
  await dismissGpuDownloadNotice();
  expect(invoke).toHaveBeenCalledWith('dismiss_gpu_download_notice');

  invoke.mockResolvedValueOnce(undefined);
  await dismissLinuxMenuPrompt();
  expect(invoke).toHaveBeenCalledWith('dismiss_linux_menu_prompt');

  invoke.mockResolvedValueOnce(undefined);
  await installLinuxMenu();
  expect(invoke).toHaveBeenCalledWith('install_linux_menu');

  invoke.mockResolvedValueOnce(undefined);
  await uninstallLinuxMenu();
  expect(invoke).toHaveBeenCalledWith('uninstall_linux_menu');

  let deliver: (event: { payload: unknown }) => void = () => {};
  listen.mockImplementation(async (_name: string, handler: typeof deliver) => {
    deliver = handler;
    return () => {};
  });
  const updates: unknown[] = [];
  await listenForModelMove((progress) => updates.push(progress));
  deliver({
    payload: {
      moved_bytes: 50,
      total_bytes: 100,
      moved_files: 1,
      total_files: 2,
      progress: 50,
      current_file: 'm.pth',
    },
  });
  expect(updates).toHaveLength(1);
});

it('forwards engine manager commands and status events', async () => {
  (window as unknown as Record<string, unknown>).__TAURI_INTERNALS__ = {};
  invoke.mockResolvedValueOnce([]);
  await refreshEngineCatalog('beta');
  expect(invoke).toHaveBeenCalledWith('refresh_engine_catalog', { channel: 'beta' });

  invoke.mockResolvedValueOnce(undefined);
  await installEngine('cuda');
  expect(invoke).toHaveBeenCalledWith('install_engine', { backend: 'cuda' });

  invoke.mockResolvedValueOnce(undefined);
  await cancelEngineInstall();
  expect(invoke).toHaveBeenCalledWith('cancel_engine_install');

  invoke.mockResolvedValueOnce(undefined);
  await useEngine('directml');
  expect(invoke).toHaveBeenCalledWith('use_engine', { backend: 'directml' });

  invoke.mockResolvedValueOnce(undefined);
  await removeEngine('windows-x86_64-directml-1');
  expect(invoke).toHaveBeenCalledWith('remove_engine', { id: 'windows-x86_64-directml-1' });

  invoke.mockResolvedValueOnce('/tmp/win.engine-payload.json');
  expect(await chooseEngineManifest()).toBe('/tmp/win.engine-payload.json');
  expect(invoke).toHaveBeenCalledWith('choose_engine_manifest');

  invoke.mockResolvedValueOnce(undefined);
  await importEngine('/tmp/win.engine-payload.json');
  expect(invoke).toHaveBeenCalledWith('import_engine', { path: '/tmp/win.engine-payload.json' });

  invoke.mockResolvedValueOnce(undefined);
  await installMlxComponent();
  expect(invoke).toHaveBeenCalledWith('install_mlx_component');

  invoke.mockResolvedValueOnce(undefined);
  await cancelMlxComponentInstall();
  expect(invoke).toHaveBeenCalledWith('cancel_mlx_component_install');

  invoke.mockResolvedValueOnce(undefined);
  await removeMlxComponent();
  expect(invoke).toHaveBeenCalledWith('remove_mlx_component');

  let deliver: (event: { payload: unknown }) => void = () => {};
  listen.mockImplementation(async (_name: string, handler: typeof deliver) => {
    deliver = handler;
    return () => {};
  });
  const statuses: unknown[] = [];
  await listenForEngineStatus((status) => statuses.push(status));
  deliver({
    payload: {
      stage: 'downloading',
      backend: 'cuda',
      engine_id: 'windows-x86_64-cuda-1',
      downloaded: 100,
      total: 1000,
      error: null,
    },
  });
  expect(statuses).toHaveLength(1);
});

it('forwards plan_job with settings and options', async () => {
  const settings = {
    ...demoSnapshot().settings,
    task: 'upscale' as const,
    selected_model_id: 'span_photo_x4',
  };
  const expected = [
    {
      kind: 'upscale' as const,
      role: 'primary' as const,
      remembered: false,
      label: 'Upscale ×4',
      model_id: 'span_photo_x4',
      installed: false,
      can_download: true,
      needs_file: false,
      size_bytes: 1234,
    },
  ];
  invoke.mockResolvedValueOnce(expected);
  const options = { has_audio: true };
  expect(await planJob(settings, options)).toEqual(expected);
  expect(invoke).toHaveBeenCalledWith('plan_job', { settings, options });
});

it('opens an image sequence from a folder or from its first frame, in the host’s own dialog', async () => {
  invoke.mockResolvedValue(undefined);
  await importImageSequence(false);
  expect(invoke).toHaveBeenLastCalledWith('import_image_sequence', { firstFrame: false });
  await importImageSequence(true);
  expect(invoke).toHaveBeenLastCalledWith('import_image_sequence', { firstFrame: true });
});

it('sets the rate of an image sequence, or takes the override off with null', async () => {
  invoke.mockResolvedValue(undefined);
  await setImageSequenceFps('media-1', 25);
  expect(invoke).toHaveBeenLastCalledWith('set_image_sequence_fps', {
    mediaId: 'media-1',
    fps: 25,
  });
  await setImageSequenceFps('media-1', null);
  expect(invoke).toHaveBeenLastCalledWith('set_image_sequence_fps', {
    mediaId: 'media-1',
    fps: null,
  });
});

it('reads and writes the strokes of a painted step by its id', async () => {
  const strokes = [{ mode: 'paint' as const, size: 12, points: [10, 10] }];
  invoke.mockResolvedValueOnce(strokes);
  expect(await getStepStrokes('m1', 'remove')).toEqual(strokes);
  expect(invoke).toHaveBeenLastCalledWith('get_step_strokes', { mediaId: 'm1', step: 'remove' });
  invoke.mockResolvedValueOnce(undefined);
  await setStepStrokes('m1', 'noise', strokes);
  expect(invoke).toHaveBeenLastCalledWith('set_step_strokes', {
    mediaId: 'm1',
    step: 'noise',
    strokes,
  });
});

it('gives a file its own settings, or takes them away with null', async () => {
  const own = {
    quality: 'best' as const,
    content: 'photo' as const,
    fixes: [],
    preset_pins: {},
    selected_model_id: 'hat_s_x4',
    selected_video_model_id: '',
    fix_stages: [],
    output_scale: 2,
  };
  invoke.mockResolvedValueOnce(undefined);
  await setMediaSettings('m1', own);
  expect(invoke).toHaveBeenLastCalledWith('set_media_settings', {
    mediaId: 'm1',
    settings: own,
  });
  invoke.mockResolvedValueOnce(undefined);
  await setMediaSettings('m1', null);
  expect(invoke).toHaveBeenLastCalledWith('set_media_settings', {
    mediaId: 'm1',
    settings: null,
  });
});

it('the repair wrappers are the step calls for repair', async () => {
  const strokes = [{ mode: 'erase' as const, size: 4, points: [1, 2, 3, 4] }];
  invoke.mockResolvedValueOnce(strokes);
  await getRepairStrokes('m1');
  expect(invoke).toHaveBeenLastCalledWith('get_step_strokes', { mediaId: 'm1', step: 'repair' });
  invoke.mockResolvedValueOnce(undefined);
  await setRepairStrokes('m1', strokes);
  expect(invoke).toHaveBeenLastCalledWith('set_step_strokes', {
    mediaId: 'm1',
    step: 'repair',
    strokes,
  });
});

it('looks for marks with a sensitivity, stops the search, clears and reads what was found', async () => {
  const answer = { count: 2, marks: [], seconds: 1, rev: 2, marks_per_megapixel: 1, many: false };
  invoke.mockResolvedValueOnce(answer);
  expect(await findMarks('m1', 0.6)).toEqual(answer);
  expect(invoke).toHaveBeenLastCalledWith('find_marks', { mediaId: 'm1', sensitivity: 0.6 });
  invoke.mockResolvedValueOnce(undefined);
  await cancelFindMarks();
  expect(invoke).toHaveBeenLastCalledWith('cancel_find_marks');
  invoke.mockResolvedValueOnce(undefined);
  await clearFoundMarks('m1');
  expect(invoke).toHaveBeenLastCalledWith('clear_found_marks', { mediaId: 'm1' });
  invoke.mockResolvedValueOnce([[1, 2, 3, 4, 0, 9]]);
  expect(await getFoundMarks('m1')).toEqual([[1, 2, 3, 4, 0, 9]]);
  expect(invoke).toHaveBeenLastCalledWith('get_found_marks', { mediaId: 'm1' });
  invoke.mockResolvedValueOnce(null);
  expect(await getFoundMask('m1')).toBeNull();
  expect(invoke).toHaveBeenLastCalledWith('get_found_mask', { mediaId: 'm1' });
});

it('finds lines of text with optional sensitivity and cancels the search', async () => {
  const answer = { lines: [[1, 2, 10, 2, 10, 8, 1, 8]], width: 100, height: 80 };
  invoke.mockResolvedValueOnce(answer);
  expect(await textDetect('m1')).toEqual(answer);
  expect(invoke).toHaveBeenLastCalledWith('text_detect', { mediaId: 'm1' });
  invoke.mockResolvedValueOnce(answer);
  expect(await textDetect('m1', 0.75)).toEqual(answer);
  expect(invoke).toHaveBeenLastCalledWith('text_detect', { mediaId: 'm1', sensitivity: 0.75 });
  invoke.mockResolvedValueOnce(undefined);
  await cancelTextDetect();
  expect(invoke).toHaveBeenLastCalledWith('cancel_text_detect');
});

it('reads detailed folder scans and asks the host for a start picker', async () => {
  (window as unknown as Record<string, unknown>).__TAURI_INTERNALS__ = {};
  invoke.mockReset();
  invoke.mockResolvedValueOnce('/photos');
  invoke.mockResolvedValueOnce({ paths: ['/photos/a.jpg'], results_left_out: 2 });
  expect(await chooseMediaFolder()).toEqual({
    paths: ['/photos/a.jpg'],
    outputDirectory: undefined,
    resultsLeftOut: 2,
  });
  invoke.mockResolvedValueOnce('/frames');
  invoke.mockResolvedValueOnce({
    question: 'sequence',
    count: 240,
    first: 'shot_0001.png',
    last: 'shot_0240.png',
    folder: '/frames',
  });
  expect(await chooseMediaFolder()).toEqual({
    question: {
      question: 'sequence',
      count: 240,
      first: 'shot_0001.png',
      last: 'shot_0240.png',
      folder: '/frames',
    },
  });
  invoke.mockResolvedValueOnce('/chosen');
  expect(await chooseOutputDirectory('/photos', true)).toBe('/chosen');
  expect(invoke).toHaveBeenLastCalledWith('choose_output_directory', {
    current: '/photos',
    forStart: true,
  });
});

it('finds and cancels date stamps and text lines on a photo', async () => {
  invoke.mockReset();
  const stamps = {
    regions: [
      { kind: 'date', corners: [10, 20, 90, 20, 90, 45, 10, 45] },
      { kind: 'text', corners: [120, 140, 320, 140, 320, 175, 120, 175] },
    ],
    width: 1600,
    height: 1067,
  };
  invoke.mockResolvedValueOnce(stamps);
  expect(await findStamps('m1', ['date', 'text'])).toEqual(stamps);
  expect(invoke).toHaveBeenLastCalledWith('find_stamps', {
    mediaId: 'm1',
    kinds: ['date', 'text'],
  });

  invoke.mockResolvedValueOnce(stamps);
  expect(await findStamps('m1', ['text'], 0.7)).toEqual(stamps);
  expect(invoke).toHaveBeenLastCalledWith('find_stamps', {
    mediaId: 'm1',
    kinds: ['text'],
    sensitivity: 0.7,
  });

  invoke.mockResolvedValueOnce(undefined);
  await cancelFindStamps();
  expect(invoke).toHaveBeenLastCalledWith('cancel_find_stamps');
});

it('starts and cancels a sequence playback proxy', async () => {
  invoke.mockReset();
  const proxy = { state: 'making' as const, progress: 0 };
  invoke.mockResolvedValueOnce(proxy);
  expect(await makeSequenceProxy('seq-1')).toEqual(proxy);
  expect(invoke).toHaveBeenLastCalledWith('make_sequence_proxy', { mediaId: 'seq-1' });

  invoke.mockResolvedValueOnce(undefined);
  await cancelSequenceProxy('seq-1');
  expect(invoke).toHaveBeenLastCalledWith('cancel_sequence_proxy', { mediaId: 'seq-1' });
});

it('converts local sequence proxy paths through convertFileSrc and preserves HTTP and asset URLs', async () => {
  const { convertFileSrc } = await import('@tauri-apps/api/core');
  const mockConvert = vi.mocked(convertFileSrc);
  mockConvert
    .mockReset()
    .mockImplementation((path) => `http://asset.localhost/${encodeURIComponent(path)}`);
  (window as unknown as Record<string, unknown>).__TAURI_INTERNALS__ = {};

  const winPath = 'C:\\Users\\alice\\AppData\\Local\\LocalSR\\sequence-proxies\\proxy.mp4';
  expect(resolveSequenceProxyUrl(winPath)).toBe(
    `http://asset.localhost/${encodeURIComponent(winPath)}`,
  );
  expect(mockConvert).toHaveBeenCalledTimes(1);
  expect(mockConvert).toHaveBeenCalledWith(winPath);

  mockConvert.mockClear();
  expect(resolveSequenceProxyUrl('http://127.0.0.1:54321/proxy-id')).toBe(
    'http://127.0.0.1:54321/proxy-id',
  );
  expect(resolveSequenceProxyUrl('https://127.0.0.1:54321/proxy-id')).toBe(
    'https://127.0.0.1:54321/proxy-id',
  );
  expect(resolveSequenceProxyUrl('asset://localhost/proxy.mp4')).toBe(
    'asset://localhost/proxy.mp4',
  );
  expect(resolveSequenceProxyUrl('')).toBe('');
  expect(mockConvert).not.toHaveBeenCalled();

  delete (window as unknown as Record<string, unknown>).__TAURI_INTERNALS__;
  expect(resolveSequenceProxyUrl(winPath)).toBe(winPath);
  expect(mockConvert).not.toHaveBeenCalled();
});

it('adds a folder or answers the sequence question with addFolderAs', async () => {
  invoke.mockReset();
  const question = {
    question: 'sequence' as const,
    count: 12,
    first: 'frame_0001.png',
    last: 'frame_0012.png',
    folder: '/renders/shot',
  };
  invoke.mockResolvedValueOnce(question);
  expect(await addFolder('/renders/shot')).toEqual(question);
  expect(invoke).toHaveBeenLastCalledWith('add_folder', { folder: '/renders/shot' });

  const added = {
    media_ids: ['seq-1'],
    mode: 'sequence' as const,
    results_left_out: 0,
  };
  invoke.mockResolvedValueOnce(added);
  expect(await addFolderAs('/renders/shot', 'sequence', true)).toEqual(added);
  expect(invoke).toHaveBeenLastCalledWith('add_folder_as', {
    folder: '/renders/shot',
    mode: 'sequence',
    remember: true,
  });

  invoke.mockResolvedValueOnce({
    media_ids: ['m-1'],
    mode: 'photos',
    results_left_out: 1,
    output_directory: '/renders/shot/LocalSR Results',
  });
  await addFolderAs('/renders/shot', 'photos', false, true);
  expect(invoke).toHaveBeenLastCalledWith('add_folder_as', {
    folder: '/renders/shot',
    mode: 'photos',
    remember: false,
    replace: true,
  });
});

it('moves single or all outputs to Trash and hides missing results', async () => {
  invoke.mockReset();
  invoke.mockResolvedValueOnce({ code: 'moved' });
  expect(await trashResult('job-1')).toEqual({ code: 'moved' });
  expect(invoke).toHaveBeenLastCalledWith('trash_result', { jobId: 'job-1' });

  invoke.mockResolvedValueOnce({ moved: 2, stayed: 1 });
  expect(await trashAllResults(['job-1', 'job-2'])).toEqual({ moved: 2, stayed: 1 });
  expect(invoke).toHaveBeenLastCalledWith('trash_all_results', { jobIds: ['job-1', 'job-2'] });

  invoke.mockResolvedValueOnce(undefined);
  await hideResult('job-missing');
  expect(invoke).toHaveBeenLastCalledWith('hide_result', { jobId: 'job-missing' });
});

it('forwards optional offers in useSuggestion and suggestionCost, plus new preferences', async () => {
  invoke.mockReset();
  invoke.mockResolvedValueOnce(undefined);
  await useSuggestion('ap-1');
  expect(invoke).toHaveBeenLastCalledWith('use_suggestion', { planId: 'ap-1' });

  invoke.mockResolvedValueOnce(undefined);
  await useSuggestion('ap-1', ['colour', 'repair']);
  expect(invoke).toHaveBeenLastCalledWith('use_suggestion', {
    planId: 'ap-1',
    offers: ['colour', 'repair'],
  });

  const cost = { added_cost: 12.5, download_bytes: 1024, estimate: null };
  invoke.mockResolvedValueOnce(cost);
  expect(await suggestionCost('ap-1', ['colour'])).toEqual(cost);
  expect(invoke).toHaveBeenLastCalledWith('suggestion_cost', {
    planId: 'ap-1',
    offers: ['colour'],
  });

  invoke.mockResolvedValue(undefined);
  await setPreference('interface_font', 'legible');
  expect(invoke).toHaveBeenLastCalledWith('set_preference', {
    name: 'interface_font',
    value: 'legible',
  });
  await setPreference('folder_frames', 'sequence');
  expect(invoke).toHaveBeenLastCalledWith('set_preference', {
    name: 'folder_frames',
    value: 'sequence',
  });
  await setPreference('language', 'zh-CN');
  expect(invoke).toHaveBeenLastCalledWith('set_preference', {
    name: 'language',
    value: 'zh-CN',
  });
});

it('builds optional demo scenarios without changing the default demo snapshot', () => {
  const baseline = demoSnapshot();
  expect(baseline.media).toEqual([]);
  expect(baseline.jobs).toEqual([]);
  expect(baseline.build).toBeUndefined();
  expect(baseline.capabilities.npu_architectures).toBeUndefined();

  const unreachable: FeedUnreachableError = {
    code: 'unreachable',
    hosts: ['updates.localsr.com'],
    portable_url: 'https://localsr.com/download',
  };
  const noHandler: OpenTargetError = { code: 'no_handler', path_or_url: '/tmp/out.png' };
  const populated = demoSnapshot({
    fitsItem: true,
    rawItem: true,
    interlacedClip: true,
    sequenceProxy: { state: 'ready', progress: 100, url: 'http://localhost/proxy.mp4' },
    folderFrames: 'sequence',
    offers: [{ step: 'colour', code: 'monochrome', args: {} }],
    stamps: true,
    trash: true,
    armQnn: true,
    unreachableHosts: unreachable,
    openNoHandler: noHandler,
    queueSummary: { done: 2, failed: 0, cancelled: 0, skipped: 1, seconds: 18 },
    ownSettings: null,
    skipReason: 'Already up to date.',
  });

  expect(populated.media.map((m) => m.id)).toEqual([
    'demo-fits',
    'demo-raw',
    'demo-interlaced',
    'demo-sequence',
  ]);
  expect(populated.media[0].fits).toEqual({ linear: true, mono: true });
  expect(populated.media[0].own_settings).toBeNull();
  expect(populated.media[0].skip_reason).toBe('Already up to date.');
  expect(populated.media[1].raw_cfa).toBe('bayer');
  expect(populated.media[2].scan).toBe('auto');
  expect(populated.media[3].proxy?.state).toBe('ready');
  expect(populated.settings.folder_frames).toBe('sequence');
  expect(populated.runtime.autopilot?.offers).toHaveLength(1);
  expect(populated.runtime.queue_summary?.done).toBe(2);
  expect(populated.engine?.features).toContain('remove_find');
  expect(populated.jobs).toHaveLength(1);
  expect(populated.capabilities.devices.some((d) => d.name.endsWith(' (QNN)'))).toBe(true);
  expect(populated.capabilities.npu_architectures).toEqual(['SPAN', 'PULSE', 'NAFNet']);
  expect(populated.build).toEqual({ arch: 'arm64', labs: true, emulated: false });
  expect(populated.engines?.catalog_error).toContain('updates.localsr.com');
});
