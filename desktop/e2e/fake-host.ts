import { closeSync, openSync, readFileSync, readSync, readdirSync, statSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import type { Page } from '@playwright/test';
import type { EditMemoryPreview } from '../src/lib/editing';
import type {
  AppSnapshot,
  AutopilotAlternative,
  AutopilotExplainItem,
  AutopilotOffer,
  AutopilotReason,
  CapabilityInfo,
  EditKindRule,
  EnhanceSettings,
  Estimate,
  ModelTimeAnswer,
  BenchmarkPlanAnswer,
  BenchmarkSpeedRow,
  LeaderboardArchSpeed,
  QueueSummary,
  ScanChoice,
  StampRegion,
  TrashCode,
} from '../src/lib/types';

/**
 * Declarative description of what the fake host reports. Everything not named here
 * keeps the value of the app's own demo snapshot (src/lib/demo.ts, real model catalog).
 */
export interface Scenario {
  outputPick?: string | null;
  folderPick?: { path: string; paths: string[]; resultsLeftOut?: number };
  photoPaths?: string[];
  oldBesideHost?: boolean;
  activeAskFolder?: string;
  devices?: 'mac' | 'windows' | 'cuda' | 'cpu' | 'arm_qnn';
  /** C24: Override NPU architectures list and automatic device choice. */
  npuArchitectures?: string[];
  deviceChoice?: CapabilityInfo['device_choice'];
  /** C21 / C25: Override snapshot `about` and `build` metadata. */
  about?: AppSnapshot['about'];
  build?: AppSnapshot['build'];
  /** C4: Append a FITS photo item (`source_format: 'fits'`). */
  fits?: boolean | { name?: string; bits?: number; linear?: boolean; mono?: boolean };
  /** Extra catalog image/step models appended to `catalog.models` for this scenario. */
  extraModels?: Record<string, unknown>[];
  /** Extra catalog video models appended to `catalog.video_models` for this scenario. */
  extraVideoModels?: Record<string, unknown>[];
  /** C4: Append a camera RAW photo item (`source_format: 'raw'`). */
  raw?: boolean | { name?: string; bits?: number; cfa?: string };
  /** C15: Video clip's Scan choice (`scan`). */
  videoScan?: ScanChoice;
  /** C16: Sequence playback proxy fixture and `make_sequence_proxy` outcome. */
  sequenceProxy?: {
    state?: 'none' | 'making' | 'ready' | 'failed';
    progress?: number;
    url?: string;
    message?: string;
    delayMs?: number;
    fail?: string;
  };
  /** C17: Answer `add_folder` with a numbered-frame sequence question when `folder_frames === 'ask'`. */
  folderQuestion?: {
    folder?: string;
    count: number;
    first: string;
    last: string;
    paths?: string[];
    resultsLeftOut?: number;
  };
  /** C13: Stamp and text regions returned by `find_stamps`. */
  stamps?: { regions?: StampRegion[]; delayMs?: number; fail?: string };
  /** C26: Trash behavior for `trash_result` and `trash_all_results`. */
  trash?: {
    code?: TrashCode;
    fail?: string;
    blockedIds?: string[];
    missingIds?: string[];
    all?: { moved?: number; stayed?: number };
  };
  /** C23: Make update/engine catalog fetches reject with coded `{ code: 'unreachable', hosts, portable_url }`. */
  unreachableHosts?: string[] | { hosts: string[]; portableUrl?: string };
  /** C21: Make `open_result`, `reveal_result`, and link openers reject with `{ code: 'no_handler', path_or_url }`. */
  openNoHandler?: boolean;
  /** Override whether the build has a configured update feed (defaults to true for `update` or `privacyPending`). */
  updateConfigured?: boolean;
  /** C18: Per-photo `own_settings` overrides (1-based photo index). */
  mediaOwnSettings?: Record<number, EnhanceSettings | null>;
  /** C19: Per-photo `skip_reason` overrides (1-based photo index) and finished queue summary. */
  skipReasons?: Record<number, string>;
  queueSummary?: QueueSummary;
  /** C20: Coded probe failure on photo 1 when `unreadable` is set. */
  probeErrorCode?: string;
  /** C12: Oversized Remove objects painted area warning per photo (1-based). */
  removeGenerative?: Record<number, { share: number; limit: number } | null>;
  /** C12: Include an installed generative Remove objects step model in `edit.step_models`. */
  removeGenerativeInstalled?: boolean;
  /** C9: Override `edit.edit_kinds`. */
  editKinds?: EditKindRule[];
  platform?: string;
  editRuntime?: string;
  editMemoryPreviews?: EditMemoryPreview[];
  /** The memory of the computer: unified memory on the Mac, the card's memory on 'cuda'. */
  memoryGb?: number;
  /** Override total system RAM in GB (independent of discrete GPU `memoryGb`). */
  systemRamGb?: number;
  /**
   * What `estimate_edit` answers once two `start_edit` calls of the same model, quality,
   * steps, size and device were made (the host's rule of two measured runs); else none.
   */
  estimateEditSeconds?: number;
  /**
   * With `estimateEditSeconds`: this computer measured two edits of every size before, so the
   * estimate is known before the first `start_edit`. Either way a batch is the sum of its photos.
   */
  editMeasured?: boolean;
  task?: string;
  /** Number of photos in the queue; the first one is selected. */
  photos?: number;
  video?: boolean;
  /** Whether the fake video reports an audio track (defaults to true). */
  videoHasAudio?: boolean;
  /** What the fake video's probe says about interlacing; also makes it 768 × 576 at 25 fps. */
  videoFieldOrder?: 'progressive' | 'tff' | 'bff' | 'unknown';
  /** HDR transfer format reported by the fake video probe (e.g. 'HLG'). */
  videoHdrFormat?: 'HLG' | 'PQ';
  /** The fake video's frame rate when it is not the usual one (29.97 for an NTSC tape). */
  videoFps?: number;
  /** With `dust_find`: what a search of the photo finds (312 marks by default). */
  dust?: { count?: number; many?: boolean; delayMs?: number; fail?: string };
  /** With `text_detect`: lines returned for `text_detect` (`[x0, y0, ...]`) and optional delay/failure. */
  textDetect?: {
    lines?: number[][];
    bySensitivity?: Record<number, number[][]>;
    delayMs?: number;
    fail?: string;
  };
  /** Omit the host's `text_mask` feature from `engine.features` (for testing an older host). */
  noTextMask?: boolean;
  /**
   * The Benchmark panel: `finished` has the result of a 36 GB Apple M3 Pro Mac (pass
   * `memoryGb: 36`); `idle` has none until `finishBenchmark` ends the run `startBenchmark`
   * began (or the app's own `start_benchmark` call).
   */
  benchmark?: 'finished' | 'idle';
  benchmarkWindow?: {
    plan: BenchmarkPlanAnswer;
    rows: BenchmarkSpeedRow[];
    shared: LeaderboardArchSpeed[];
  };
  /**
   * The public leaderboard the host reaches: the entries as the server lists them. Without it
   * the build has no leaderboard (`not_configured`). A share adds the result as a new row.
   */
  leaderboard?: { entries: Record<string, unknown>[]; totalRuns?: number };
  /** The fake video is a numbered image sequence (a folder of PNG frames) at 24 fps. */
  imageSequence?: boolean;
  /** Completed 15/60 fps outputs with tiny real playback sources. */
  videoCompare?: boolean;
  /** The unprocessed clip plays alone from a tiny real 16:9 source. */
  videoSource?: boolean;
  /** With `videoCompare`: a third result, stopped after two frames and kept. */
  videoPartial?: boolean;
  /** With `videoCompare`: the length of the 15/60 fps results (defaults to the original's 4 s). */
  videoResultSeconds?: number;
  /** Real PyAV clips (30/24/60 fps, 1s unfinished, audio overhang) with frame counters. */
  videoSyncCompare?: boolean;
  /** Custom video dimensions/duration/frames/selection/results for generated test-time clips. */
  videoSize?: { width: number; height: number };
  videoDuration?: number;
  videoFrameCount?: number;
  videoSelected?: boolean;
  playbackNote?: string;
  videoResults?: {
    id: string;
    label: string;
    fps: number;
    duration: number;
    scale?: number;
    keptFrames?: number;
    keptSeconds?: number;
    sequence?: boolean;
    /** Optional playback copy state for a sequence result (C16). */
    proxy?: {
      state?: 'none' | 'making' | 'ready' | 'failed';
      progress?: number;
      url?: string;
      message?: string;
    };
  }[];
  /** Extra `/__e2e_fixture__/<name>` -> disk file path mappings served with HTTP byte-range support. */
  routeFiles?: Record<string, string>;
  /** With `running`: the host can keep the finished part of the photo that runs. */
  keepPartial?: boolean;
  /** With `running`: what the running job is, as a host that names it sends (`kind`, `label`, `model_name`). */
  jobKind?: 'upscale' | 'restore' | 'edit' | 'video';
  jobLabel?: string;
  jobModelName?: string;
  /** `runtime.models_in_queue`: the catalog models a running or waiting job names (C32). */
  modelsInQueue?: string[];
  /** With `running`: multi-step job entries for `runtime.job_steps`. */
  jobSteps?: {
    kind: string;
    fix?: string;
    model_id?: string;
    state?: 'waiting' | 'running' | 'done' | 'skipped';
    note?: string;
    preview_url?: string;
    kept?: boolean;
  }[];
  /** Multi-step results of the last lone photo job for `runtime.last_steps`. */
  lastSteps?: {
    job_id: string;
    media_id?: string;
    steps: {
      kind: string;
      fix?: string;
      model_id?: string;
      state?: 'waiting' | 'running' | 'done' | 'skipped';
      note?: string;
      preview_url?: string;
      kept?: boolean;
    }[];
  };
  /** Populated by installFakeHost only for video Compare. */
  playbackFixtures?: string[];
  /** Populated by installFakeHost for `videoSyncCompare`. */
  playbackFixtureMap?: Record<string, string>;
  /** Populated by installFakeHost for combined Compare playback fixtures. */
  compareFixtures?: Record<
    string,
    {
      video_url: string;
      width: number;
      height: number;
      duration: number;
      keys: string[];
      slots: {
        x: number;
        y: number;
        width: number;
        height: number;
        fps: number;
        duration: number;
        frames: number;
      }[];
    }
  >;
  /** Catalog model ids marked as installed. */
  installed?: string[];
  /** Catalog model ids that are not installed and that LocalSR may not download itself. */
  needsFile?: string[];
  termsRequired?: string[];
  /** Optional `expected_size_bytes` overrides by model id for coming-soon stand-ins. */
  expectedSizeBytes?: Record<string, number>;
  settings?: Record<string, unknown>;
  /** Saved recipes the host lists. */
  recipes?: Record<string, unknown>[];
  worker?: 'ready' | 'unavailable';
  /** The host gave up restarting the engine and offers Try again. */
  engineGivenUp?: boolean;
  /** Windows CUDA after an update from 0.6: this version's engine waits for its file list. */
  engineAwaitingFileList?: boolean;
  features?: string[];
  /** With `features`: the video engines the worker lists (none unless named). */
  videoEngines?: string[];
  /** Finished outputs per photo number (1-based); each entry is one model result. */
  outputs?: Record<
    number,
    {
      id: string;
      label: string;
      quality?: string;
      seconds?: number;
      /** An Edit result, saved at its own pixel size (the engine rounds it down to 32s). */
      edit?: { width: number; height: number; masked?: boolean };
      /** The models that ran, in order, and the fixes chosen for the job. */
      stages?: string[];
      fixes?: string[];
      /** Stopped and kept: the finished tiles in pixels of the saved 6400 × 4268 file. */
      partial?: { tiles: [number, number, number, number][]; total: number };
      /** Fixes skipped during the run (W-12, L169). */
      skipped?: { step: string; reason: string }[];
    }[]
  >;
  /** The host reports pair slots, as the real one does: results are compared by job id. */
  pairs?: boolean;
  /** The host takes this long to prepare the preview of a saved result for a pair. */
  pairDelayMs?: number;
  /** Hold non-original `request_image_comparison` answers until `releasePair` is called. */
  holdPair?: boolean;
  welcome?: boolean;
  privacyPending?: boolean;
  /** An update the feed offers; without it the feed is not configured. */
  update?: string;
  /** The installed build the update status names (`target`); none by default. */
  target?: string;
  /**
   * A portable copy: its data folder beside the app, the folder's name and the free space on
   * its drive. The snapshot's `portable` and the update status's `portable: true`.
   */
  portable?: { dataDirectory: string; folderName: string; freeBytes: number | null };
  diagnosticSummary?: string;
  crashReports?: { id: string; report: { message: string; os: string; [key: string]: unknown } }[];
  /** The outputs also appear as finished jobs, so Reveal and Open are offered for the selected photo. */
  finished?: boolean;
  /** A queue is running: the first photo is processing and the rest wait. */
  running?: boolean;
  /** A video is running while photos and their saved outputs remain browsable. */
  runningVideo?: boolean;
  /**
   * With `running`: the state of each photo (1-based) instead of "first runs, rest wait".
   * Without it: the state of each photo of the first `start_edit`, in the order it names
   * them; a later `start_edit` runs its first photo and queues the rest.
   */
  rows?: Record<number, { status: string; progress?: number; elapsed_seconds?: number }>;
  /** With `running`: only the first n photos have jobs; the others are new input. */
  jobPhotos?: number;
  /** With `running`: the photo (1-based) that is selected; the first by default. */
  selected?: number;
  /** The photos' size in pixels; 1600 × 1067 by default. The picture drawn is the same. */
  photoSize?: { width: number; height: number };
  /** Per-photo dimensions keyed by 1-based photo index. */
  sizes?: Record<number, { width: number; height: number }>;
  /** The first photo could not be read: its name and the reason the host gives. */
  unreadable?: { name: string; error: string };
  /** Simulate up to 3 concurrent model downloads with queue, progress, cancel, and errors. */
  concurrentDownloads?: boolean;
  /** What `estimate_start` answers: the seconds measured runs of this work would give, or none. */
  estimateSeconds?: number | null;
  startEstimate?: Estimate | null;
  editEstimate?: Estimate | null;
  modelTimes?: ModelTimeAnswer[];
  modelTimesDefault?: Estimate;
  trialEstimate?: Estimate;
  speedProbe?: {
    models: string[];
    measured: Estimate;
    missing?: string[];
    fail?: 'route' | 'memory' | 'engine';
  };
  /** Override plan_job behaviour for loading and error tests. */
  plan?: 'error' | { delayMs: number };
  /**
   * With the `patch_preview` feature: how the host answers `request_patch_preview`. Each step
   * takes `delayMs` (default 0); `fail` ends the run in `failed` with that message; `missing`
   * is the index of the step whose model is not downloaded.
   */
  patch?: {
    delayMs?: number;
    fail?: string;
    /** The host refuses `request_patch_preview` with this message (a file that moved, say). */
    reject?: string;
    missing?: number;
    /** The seconds the button says for Reflections under Automatic; none until measured. */
    reflectionSeconds?: number;
    /** Seconds per 1024 px tile of a photo bundle once it has been timed (9 by default). */
    bundleTileSeconds?: number;
    /** Measured seconds for Remove objects under Automatic (0 for untimed, > 5 to wait). */
    removeSeconds?: number;
    /** Completion note on Remove objects (e.g. `No paint in this square.`). */
    removeNote?: string;
    /** Window count > 1 reported while Remove objects runs. */
    removeWindows?: number;
  };
  /** Start answers by running a job on the first photo, which marks both patch slots busy. */
  startRuns?: boolean;
  /**
   * A `start_jobs` with a `video_range` runs a section job on the video: its frames count up, then
   * it ends with a clip (a result row with `section: true`), fails with `fail`, or never ends
   * (`hold`, for Stop). The clip plays from a tiny real source.
   */
  sectionRun?: { fail?: string; hold?: boolean };
  /** Override system_accent response on macOS. */
  systemAccent?: { light: string; dark: string };
  /** Internal per-installFakeHost id so set_preference survives page.reload without leaking across openApp calls. */
  hostSessionId?: string;
  /** Pre-set edit.runtime_path so Edit plans can start without picking the runtime interactively. */
  editRuntime?: string;
  /** Reference images and dialog pick list for Edit references. */
  editReferences?: {
    picked?: string[];
    references?: {
      id: string;
      name: string;
      path?: string;
      width?: number;
      height?: number;
      preview_data_url?: string;
      status?: 'pending' | 'ready' | 'failed';
      error?: string;
    }[];
  };
  /**
   * What `model_speeds` answers: the speeds the engine measured (`model_id`, `unit`, `seconds`,
   * `backend`, `updated`) and the typical time of finished video, interpolation and edit jobs.
   * Without it the engine has measured nothing.
   */
  modelSpeeds?: { speeds?: Json[]; runs?: Json[] };
  /**
   * The catalog's `relative_time` by model id, as fixture values: every model not named has
   * none, whatever the shipped catalog measured, so one row shows the "no estimate" state.
   */
  relativeTime?: Record<string, number>;
  /**
   * With the `diagnosis` feature: how Suggestions behave. `finding` is what the check of the
   * selected photo sees; `quickNothing` makes Quick find no plan worth its time (Best has one);
   * `download` is the size of the plan's model when it is not installed; `reject` is what
   * `request_diagnosis` is refused with; `fail` ends every check in `failed`; `modelMissing`
   * is the size of the check's own model, which is not installed.
   */
  suggestions?: {
    finding?: 'noise' | 'jpeg' | 'both' | 'none';
    quickNothing?: boolean;
    download?: number;
    reject?: string;
    fail?: boolean;
    modelMissing?: number;
    /** `use_suggestion` is refused as if the photo or the settings had changed. */
    refuseUse?: boolean;
    delayMs?: number;
    /** The seconds the plan's change adds. */
    seconds?: number;
    estimate?: Estimate | null;
    explain?: AutopilotExplainItem[];
    alternatives?: AutopilotAlternative[];
    lookAvailable?: boolean;
    faithfulAvailable?: boolean;
    strictTiming?: { strict: Estimate; natural?: Estimate };
    moreDetail?: AutopilotAlternative;
    moreDetailTooSlow?: Estimate;
    notes?: AutopilotReason[];
    lookDelayMs?: number;
    /** Checked regions to return instead of the default (0, 0) grid. */
    regions?: { x: number; y: number; size: number; noise: number; jpeg: number }[];
    /** C8: Optional offers surfaced alongside the suggestion card. */
    offers?: AutopilotOffer[];
  };
  /** Dust & scratches painted on photo n: the strokes the host keeps, kept per media in the page. */
  marks?: Record<number, { mode: 'paint' | 'erase'; size: number; points: number[] }[]>;
  /** Remove objects painted on photo n: the strokes the host keeps, kept per media in the page. */
  removeMarks?: Record<number, { mode: 'paint' | 'erase'; size: number; points: number[] }[]>;
  /** How `save_result_as` answers: `{ name }` (default `Cliffs at dusk.png`), `null` (cancelled), or `{ fail }`. */
  saveAs?: null | { name?: string; fail?: string; delayMs?: number };
  /**
   * With `running`: the save of the running photo, in the order the engine and the native
   * host report it. `playSave` sends, `stepMs` apart (20 by default): the
   * last tile's `progress`; the `engine_status` that the write began, marked `saving`;
   * `result_picture_ready`; the picture by job id (`preview_ready` with `preview_url`, or
   * `preview_failed` when `withdrawn`); then `job_completed`, or `job_failed` with `fail`.
   * `hold` stops before the end until `finishSave` or `failSave`.
   */
  saving?: {
    stepMs?: number;
    width?: number;
    height?: number;
    format?: string;
    withdrawn?: boolean;
    fail?: string;
    hold?: boolean;
  };
  /** Make `start_jobs` reject with this message (for testing app-level error banners). */
  failStart?: string;
  /** Mark the configured model folder as missing (`snapshot.model_directory_missing`). */
  modelDirectoryMissing?: boolean;
  /** Pre-seed a user-supplied custom Edit model (`snapshot.edit.custom_model`). */
  customEditModel?: {
    family?: string;
    name?: string;
    installed?: boolean;
    total_size_bytes?: number;
  };
  /** Pre-seeded failed jobs for testing G-2 row badges, R2-7 row retry, and G-8 fix buttons. */
  failedJobs?: {
    media: number;
    id?: string;
    kind?: 'upscale' | 'restore' | 'edit' | 'video';
    error: string;
    error_code?:
      | 'memory_at_start'
      | 'source_changed'
      | 'path_not_allowed'
      | 'model_missing'
      | 'folder_not_writable'
      | 'cannot_run';
    scale?: number;
    label?: string;
  }[];
}

/** One event the fake host delivered to the window; a worker message's data without pixels. */
export interface HostEvent {
  event: string;
  type?: string;
  data?: Record<string, unknown>;
  /** How many of the window's listeners it reached. */
  listeners: number;
}

export interface HostCall {
  command: string;
  args: unknown;
}

/** Runs in the page before the app starts. Self-contained: it is serialised by Playwright. */
function hostScript(scenario: Scenario): void {
  const GIB = 1024 ** 3;
  const win = window as unknown as Record<string, unknown>;
  try {
    if (scenario.welcome) localStorage.removeItem('localsr.welcome.seen');
    else localStorage.setItem('localsr.welcome.seen', '1');
  } catch {
    /* storage unavailable: the welcome note may show */
  }
  if (scenario.platform) {
    Object.defineProperty(navigator, 'platform', { get: () => scenario.platform });
  }
  // Fake-host downloads do not use the network; isolated CI containers without a non-loopback
  // interface report navigator.onLine === false, which would disable download-then-preview actions.
  Object.defineProperty(navigator, 'onLine', { configurable: true, get: () => true });

  // A fixed picture per hue; shapes only, so every browser draws the same thing.
  // Another pixel size shows the same picture filling its frame, as an edit of the
  // whole photo does, so it lines up with the original wherever the divider is.
  const picture = (hue: number, width = 1600, height = 1067) =>
    'data:image/svg+xml;utf8,' +
    encodeURIComponent(
      `<svg xmlns="http://www.w3.org/2000/svg" width="${width}" height="${height}" viewBox="0 0 1600 1067"${width === 1600 ? '' : ' preserveAspectRatio="none"'}>` +
        `<defs><linearGradient id="s" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="hsl(${hue},55%,62%)"/>` +
        `<stop offset="1" stop-color="hsl(${hue + 30},60%,86%)"/></linearGradient></defs>` +
        `<rect width="1600" height="1067" fill="url(#s)"/>` +
        `<path d="M0 760 L330 380 L560 620 L860 250 L1240 700 L1600 520 L1600 1067 L0 1067Z" fill="hsl(${hue + 200},25%,30%)"/>` +
        `<ellipse cx="800" cy="900" rx="900" ry="160" fill="hsl(${hue + 180},45%,38%)"/>` +
        `<circle cx="1220" cy="190" r="70" fill="hsl(45,90%,85%)"/></svg>`,
    );

  const FOUND_MASK = `data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAABkAAAAQrCAAAAADxyz/LAAAHYUlEQVR42u3VQQEAAAgCMbV/Z01AArcIPLgqAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAgAfaBJCtCRwW0ZgAAAEBQEAAEBAABAQABAQAAQFAQAAQEAAEBAAEBAABAUBAABAQAAQEAAQEAAEBQEAAEBAABAQABAQAAQFAQAAQEAAEBAAEBAABAUBAABAQAAQEAAQEAAEBQEAAEBAABAQABAQAAQFAQAAQEAAQEAAEBAABAUBAABAQABAQAAQEAAEBQEAAEBAAEBAABAQAAQFAQAAQEAAQEAAEBAABAUBAABAQABAQAAQEAAEBQEAAEBAAEBAABAQAAQFAQAAQEAAQEAAEBAABAUBAABAQABAQAAQEAAEBQEAAQEAAEBAABAQAAQFAQABAQAAQEAAEBAABAUBAAEBAABAQAAQEAAEBQEAAQEAAEBAABAQAAQFAQABAQAAQEAAEBAABAUBAAEBAABAQAAQEAAEBQEAAQEAAEBAABAQAAQEAAQFAQAAQEAAEBAABAQABAUBAABAQAAQEAAEBAAEBQEAAEBAABAQAAQEAAQFAQAAQEAAEBAABAQABAUBAABAQAAQEAAEBAAEBQEAAEBAABAQAAQEAAQFAQAAQEAAEBAABAQABAUBAABAQAAQEAAQEAAEBQEAAEBAABAQABAQAAQFAQAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAEgOFrUCQHHCJ7QAAAAASUVORK5CYII=`;
  type Json = Record<string, any>; // eslint-disable-line @typescript-eslint/no-explicit-any

  // The strokes of each painted step per `step|media id`; the snapshot carries only their count.
  const stepStrokes: Record<string, Json[]> = {
    ...Object.fromEntries(
      Object.entries(scenario.marks ?? {}).map(([n, strokes]) => [`repair|photo-${n}`, strokes]),
    ),
    ...Object.fromEntries(
      Object.entries(scenario.removeMarks ?? {}).map(([n, strokes]) => [
        `remove|photo-${n}`,
        strokes,
      ]),
    ),
  };
  const paintMarks = (strokes: Json[]): number =>
    strokes.filter((stroke) => stroke.mode === 'paint').length;
  const parentFolder = (path: string): string => {
    const trimmed = path.replace(/[\\/]+$/, '');
    const index = Math.max(trimmed.lastIndexOf('/'), trimmed.lastIndexOf('\\'));
    if (index < 0) return '';
    return index === 0 || (index === 2 && trimmed[1] === ':')
      ? trimmed.slice(0, index + 1)
      : trimmed.slice(0, index);
  };
  const photo = (n: number): Json => ({
    id: `photo-${n}`,
    path: scenario.photoPaths?.[n - 1] ?? `/fixture/alpine-lake-${n}.jpg`,
    ...(scenario.oldBesideHost
      ? {}
      : {
          beside_folder: parentFolder(
            scenario.photoPaths?.[n - 1] ?? `/fixture/alpine-lake-${n}.jpg`,
          ),
        }),
    name: `Alpine lake ${n}.jpg`,
    kind: 'image',
    width: scenario.sizes?.[n]?.width ?? scenario.photoSize?.width ?? 1600,
    height: scenario.sizes?.[n]?.height ?? scenario.photoSize?.height ?? 1067,
    frame_count: 1,
    fps: 0,
    duration_seconds: 0,
    preview_data_url: picture(190 + n * 25),
    probe_status: 'ready',
    error: '',
    selected: n === 1,
    repair_marks: paintMarks(scenario.marks?.[n] ?? []),
    repair_rev: scenario.marks?.[n] ? 1 : 0,
    remove_marks: paintMarks(scenario.removeMarks?.[n] ?? []),
    remove_rev: scenario.removeMarks?.[n] ? 1 : 0,
    ...(n === 1 && scenario.unreadable
      ? {
          ...scenario.unreadable,
          preview_data_url: '',
          probe_status: 'failed',
          ...(scenario.probeErrorCode ? { probe_error_code: scenario.probeErrorCode } : {}),
        }
      : {}),
    ...(scenario.mediaOwnSettings && n in scenario.mediaOwnSettings
      ? { own_settings: scenario.mediaOwnSettings[n] }
      : {}),
    ...(scenario.skipReasons?.[n] ? { skip_reason: scenario.skipReasons[n] } : {}),
    ...(scenario.removeGenerative && n in scenario.removeGenerative
      ? { remove_generative: scenario.removeGenerative[n] }
      : {}),
  });
  let snapshot: Json | null = null;
  let compareGeneration = 0;
  let pairRequestSeq = 0;
  let pairReleaseWaiters: (() => void)[] = [];
  let editRuns = 0;
  /** What the host puts in a job's `label`: the instruction's first 40 characters. */
  const editLabel = (prompt: unknown): string => {
    const text = String(prompt ?? '')
      .replace(/\s+/g, ' ')
      .trim();
    return text.length > 40 ? `${text.slice(0, 40)}…` : text;
  };
  let appended = 0;
  const idlePatch = (): Json => ({
    state: 'idle',
    media_id: '',
    region: null,
    estimate_seconds: 0,
    error: '',
    steps: [],
  });
  // A newer request for a slot replaces the older run, as the host does.
  const patchRuns: Record<string, number> = { a: 0, b: 0 };
  const patchTimers: Record<string, ReturnType<typeof setTimeout>[]> = { a: [], b: [] };
  const stopPatch = (slot: string) => {
    patchRuns[slot]++;
    for (const timer of patchTimers[slot]) clearTimeout(timer);
    patchTimers[slot] = [];
  };
  const isBundle = (modelId: unknown): boolean =>
    Boolean(snapshot?.catalog?.photo_models?.some((model: Json) => model.model_id === modelId));
  const bundleInstalled = (modelId: unknown): boolean =>
    Boolean(
      snapshot?.catalog?.photo_models?.some(
        (model: Json) => model.model_id === modelId && model.installed,
      ),
    );
  // A photo bundle is timed once a forced run of it has finished: from then on its time is
  // known (`bundleTileSeconds` per 1024 px tile, 9 s by default), as the host keeps it per mode.
  const timedBundles = new Set<string>();
  const bundleTiles = (scale: number) => (scale >= 4 ? 4 : 1);
  const AFTER_PRIMARY = ['text', 'dehalo', 'sharpen', 'grain'];
  const patchSteps = (
    input: Json,
    replace: Json | null,
    slot: string,
    limit: number | null,
    media?: Json,
  ) => {
    const steps: Json[] = [];
    const hasPatchRemove = Boolean(snapshot?.engine?.features?.includes('patch_remove'));
    for (const stage of input.step_stages ?? []) {
      if (stage.step !== 'remove') continue;
      if ((media?.remove_marks ?? 0) <= 0) continue;
      const method = stage.params?.remove_method ?? 'auto';
      const model_id =
        hasPatchRemove &&
        method !== 'classic' &&
        method !== 'generative' &&
        snapshot?.engine?.features?.includes('image_remove_objects_model')
          ? 'migan'
          : '';
      steps.push({ kind: stage.step, fix: '', model_id, method });
    }
    // Dust & scratches runs next, then Low light, then the cut-out, all before the fixes, as
    // the plan orders them.
    for (const stage of input.step_stages ?? []) {
      if (stage.step === 'repair')
        steps.push({
          kind: stage.step,
          fix: '',
          // The host names the model on the stage when the engine lists it.
          model_id: snapshot?.engine?.features?.includes('image_repair_model') ? 'migan' : '',
        });
    }
    // Reflections runs after Dust & scratches and before Low light (the registry's order).
    for (const stage of input.step_stages ?? []) {
      if (stage.step === 'dereflect')
        steps.push({ kind: stage.step, fix: '', model_id: stage.model_id ?? '' });
    }
    for (const stage of input.step_stages ?? []) {
      // Low light's picture follows its strength: a new strength is a new picture.
      if (stage.step === 'lowlight')
        steps.push({
          kind: stage.step,
          fix: '',
          model_id: stage.model_id ?? '',
          hue: 20 + Math.round(100 * (stage.params?.lowlight_strength ?? 0.5)),
        });
    }
    for (const stage of input.step_stages ?? []) {
      if (stage.step === 'remove_background')
        steps.push({ kind: stage.step, fix: '', model_id: stage.model_id ?? '' });
    }
    for (const stage of input.fix_stages ?? []) {
      const swapped = replace && slot === replace.slot && replace.fix === stage.fix;
      steps.push({
        kind: 'restore',
        fix: stage.fix,
        model_id: swapped ? replace.model_id : stage.model_id,
      });
    }
    for (const stage of input.step_stages ?? []) {
      if (['remove', 'remove_background', 'repair', 'dereflect', 'lowlight'].includes(stage.step))
        continue;
      // The finishing steps run after the main model.
      if (AFTER_PRIMARY.includes(stage.step)) continue;
      steps.push({ kind: stage.step, fix: '', model_id: stage.model_id ?? '' });
    }
    // A photo bundle (Kandinsky ImageSR) also runs at the same size: its own x1 mode.
    const bundleAtSameSize = isBundle(input.model_id);
    if (input.output_scale > 1 || bundleAtSameSize) {
      const swapped = replace && slot === replace.slot && replace.fix === 'upscale';
      steps.push({
        kind: 'upscale',
        fix: '',
        model_id: swapped ? replace.model_id : input.model_id,
      });
    }
    // Text, Dehalo, Natural sharpen and Film grain follow the main model, in the registry's order.
    for (const step of AFTER_PRIMARY) {
      for (const stage of input.step_stages ?? []) {
        if (stage.step === step) steps.push({ kind: step, fix: '', model_id: '' });
      }
    }
    return limit === null || limit === undefined ? steps : steps.slice(0, limit);
  };
  const calls: { command: string; args: unknown }[] = [];
  let sectionJobs = 0;
  const hiddenResultIds = new Set<string>();
  const proxyTimers = new Map<string, ReturnType<typeof setTimeout>>();
  // Tests make the host refuse a command (failures), answer one with a fixed value
  // (answers), or deliver an event the way Tauri does (emit).
  const failures: Record<string, unknown> = {};
  const failOnce: Record<string, unknown> = {};
  const answers: Record<string, unknown> = {};
  const listeners: Record<string, number[]> = {};
  const events: HostEvent[] = [];
  // The host's list of photos being written (`runtime.saving`), kept by job id as the
  // native host keeps it (`track_saving` and `end_saving` in worker.rs).
  const trackSaving = (type: string, data: Json, jobId: string, shown: boolean) => {
    if (!jobId || !snapshot) return;
    const saving: Json[] = (snapshot.runtime.saving ??= []);
    const entry = () => {
      let found = saving.find((item) => item.job_id === jobId);
      if (!found) {
        found = {
          job_id: jobId,
          width: 0,
          height: 0,
          preview_url: '',
          preview_width: 0,
          preview_height: 0,
        };
        saving.push(found);
      }
      return found;
    };
    if (type === 'engine_status' && data.saving === true) entry();
    else if (type === 'result_picture_ready')
      Object.assign(entry(), { width: Number(data.width ?? 0), height: Number(data.height ?? 0) });
    else if (type === 'preview_ready' && data.preview_url) {
      const found = saving.find((item) => item.job_id === jobId);
      if (found)
        Object.assign(found, {
          preview_url: String(data.preview_url),
          preview_width: Number(data.preview_width ?? 0),
          preview_height: Number(data.preview_height ?? 0),
        });
    } else if (['job_completed', 'job_failed', 'job_cancelled'].includes(type)) {
      const ended = saving.find((item) => item.job_id === jobId);
      snapshot.runtime.saving = saving.filter((item) => item !== ended);
      // The shown photo's picture stays until its saved file's preview replaces it.
      if (ended?.preview_url && type === 'job_completed' && shown && !data.partial)
        snapshot.runtime.result_preview_data_url = ended.preview_url;
    }
  };
  const emit = (event: string, payload: unknown) => {
    let delivered = payload;
    if (event === 'worker-message' && snapshot && payload && typeof payload === 'object') {
      const envelope = payload as { type?: string; data?: Json };
      const data = envelope.data ?? {};
      const jobId = String(data.job_id ?? '');
      const sameJob =
        !snapshot.runtime.active_job_id || !jobId || jobId === snapshot.runtime.active_job_id;
      trackSaving(String(envelope.type ?? ''), data, jobId, sameJob);
      if (envelope.type === 'job_started') {
        if (Array.isArray(data.job_steps)) {
          snapshot.runtime.job_steps = structuredClone(data.job_steps);
        }
        snapshot.runtime.last_steps = null;
      } else if (sameJob && envelope.type === 'stage_started') {
        const index = Number(data.stage_index ?? 0);
        if (
          Array.isArray(snapshot.runtime.job_steps) &&
          index >= 0 &&
          index < snapshot.runtime.job_steps.length
        ) {
          snapshot.runtime.job_steps = snapshot.runtime.job_steps.map((step: Json, i: number) =>
            i < index && (step.state === 'waiting' || step.state === 'running')
              ? { ...step, state: 'done' }
              : i === index
                ? { ...step, state: 'running' }
                : step,
          );
        }
      } else if (sameJob && envelope.type === 'stage_completed') {
        const index = Number(data.stage_index ?? 0);
        if (
          Array.isArray(snapshot.runtime.job_steps) &&
          index >= 0 &&
          index < snapshot.runtime.job_steps.length
        ) {
          snapshot.runtime.job_steps = snapshot.runtime.job_steps.map((step: Json, i: number) =>
            i === index && (step.state === 'waiting' || step.state === 'running')
              ? { ...step, state: 'done' }
              : step,
          );
        }
      } else if (sameJob && envelope.type === 'stage_result') {
        const index = Number(data.stage_index ?? -1);
        const skipped = Boolean(data.skipped);
        const previewUrl = skipped
          ? ''
          : typeof data.preview_url === 'string' && data.preview_url
            ? data.preview_url
            : typeof data.jpeg_base64 === 'string' && data.jpeg_base64
              ? `data:image/jpeg;base64,${data.jpeg_base64}`
              : '';
        if (
          Array.isArray(snapshot.runtime.job_steps) &&
          index >= 0 &&
          index < snapshot.runtime.job_steps.length
        ) {
          const step = snapshot.runtime.job_steps[index];
          snapshot.runtime.job_steps[index] = {
            ...step,
            state: skipped ? 'skipped' : 'done',
            note: typeof data.note === 'string' && data.note ? data.note : step.note,
            preview_url: previewUrl || step.preview_url,
            kept:
              typeof data.kept === 'boolean' ? data.kept : Boolean(data.image_path) || step.kept,
          };
        }
        if ('jpeg_base64' in data) {
          const rest = { ...data };
          delete rest.jpeg_base64;
          if (previewUrl && !rest.preview_url) rest.preview_url = previewUrl;
          delivered = { ...envelope, data: rest };
        }
      } else if (
        sameJob &&
        ['job_completed', 'video_job_completed', 'job_cancelled', 'job_failed'].includes(
          envelope.type ?? '',
        )
      ) {
        const terminalJobId = jobId || snapshot.runtime.active_job_id;
        const job = snapshot.jobs.find((entry: Json) => entry.id === terminalJobId);
        if (envelope.type === 'job_completed') {
          const completedPath = String(
            data.output_path || `/fixture/results/${terminalJobId || 'result'}.png`,
          );
          if (job) {
            job.status = 'completed';
            job.progress = 100;
            job.output_path = completedPath;
          }
          snapshot.runtime.active_job_id = '';
          snapshot.runtime.last_output_path = completedPath;
          const otherInflight = snapshot.jobs.some(
            (entry: Json) =>
              entry.id !== terminalJobId &&
              ['queued', 'starting', 'running', 'cancelling'].includes(entry.status),
          );
          const batchCount = snapshot.runtime.active_batch_job_ids?.length ?? 0;
          const isPhoto = (job?.media_kind ?? 'image') === 'image';
          if (
            isPhoto &&
            !data.partial &&
            !otherInflight &&
            batchCount <= 1 &&
            Array.isArray(snapshot.runtime.job_steps) &&
            snapshot.runtime.job_steps.length >= 2
          ) {
            const mediaId =
              job?.media_id ??
              snapshot.media.find((m: Json) => m.selected)?.id ??
              snapshot.media[0]?.id ??
              '';
            snapshot.runtime.last_steps = {
              job_id: terminalJobId,
              media_id: mediaId,
              steps: structuredClone(snapshot.runtime.job_steps),
            };
          } else {
            snapshot.runtime.last_steps = null;
          }
        } else {
          if (job) {
            job.status = envelope.type === 'job_cancelled' ? 'cancelled' : 'failed';
          }
          snapshot.runtime.active_job_id = '';
          snapshot.runtime.last_steps = null;
        }
        snapshot.runtime.job_steps = [];
      }
    }
    const reached = listeners[event] ?? [];
    for (const id of reached) {
      (callbacks.get(id) as (message: unknown) => void)({ event, id: 0, payload: delivered });
    }
    const message = delivered as { type?: string; data?: Json } | null;
    if (event === 'worker-message' && message && typeof message === 'object') {
      const data = { ...(message.data ?? {}) };
      delete data.jpeg_base64;
      events.push({ event, type: message.type, data, listeners: reached.length });
    } else events.push({ event, listeners: reached.length });
    // The latest ones are enough for a test; a long run must not grow the page's memory.
    if (events.length > 2000) events.splice(0, events.length - 2000);
  };
  type DownloadEntry = {
    modelId: string;
    status: 'queued' | 'downloading';
    progress: number;
    totalBytes: number;
    phase: 'downloading' | 'verifying';
    receivedBytes: number;
    resolve: () => void;
    reject: (error: string) => void;
  };
  const activeDownloads: DownloadEntry[] = [];
  const refPaths = new Map<string, string>();
  let nextRefId = 1;
  const makeRef = (
    path: string,
    overrides: {
      id?: string;
      name?: string;
      width?: number;
      height?: number;
      preview_data_url?: string;
      status?: 'pending' | 'ready' | 'failed';
      error?: string;
    } = {},
  ) => {
    const id = overrides.id ?? `ref-${nextRefId++}`;
    refPaths.set(id, path);
    return {
      id,
      name: overrides.name ?? path.split('/').pop() ?? 'Reference.jpg',
      width: overrides.width ?? 1500,
      height: overrides.height ?? 1000,
      preview_data_url: overrides.preview_data_url ?? '',
      status: overrides.status ?? 'ready',
      error: overrides.error ?? '',
    };
  };
  const syncDownloads = () => {
    if (!snapshot) return;
    snapshot.runtime.downloads = activeDownloads.map((item) => ({
      model_id: item.modelId,
      status: item.status,
      progress: item.progress,
      downloaded_bytes: Math.round((item.progress / 100) * item.totalBytes),
      total_bytes: item.totalBytes,
      phase: item.phase,
      received_bytes: item.receivedBytes,
    }));
    const primary =
      activeDownloads.find((item) => item.status === 'downloading') ?? activeDownloads[0];
    snapshot.runtime.download_model_id = primary?.modelId ?? '';
    snapshot.runtime.download_progress = primary?.progress ?? 0;
  };
  const promoteDownloads = () => {
    let running = activeDownloads.filter((item) => item.status === 'downloading').length;
    for (const item of activeDownloads) {
      if (running >= 3) break;
      if (item.status === 'queued') {
        item.status = 'downloading';
        running += 1;
        emit('worker-message', {
          type: 'download-started',
          data: { model_id: item.modelId, total_bytes: item.totalBytes },
        });
      }
    }
  };
  const finishDownload = (modelId: string) => {
    const idx = activeDownloads.findIndex((item) => item.modelId === modelId);
    if (idx < 0) return;
    const [entry] = activeDownloads.splice(idx, 1);
    if (snapshot) {
      for (const m of [
        ...snapshot.catalog.models,
        ...snapshot.catalog.video_models,
        ...(snapshot.catalog.photo_models ?? []),
        ...(snapshot.catalog.interpolation_models ?? []),
        ...(snapshot.catalog.audio_models ?? []),
        ...snapshot.edit.models,
        ...(snapshot.edit.addons ?? []),
        ...(snapshot.edit.step_models ?? []),
      ]) {
        if (m.model_id === modelId) m.installed = true;
      }
    }
    promoteDownloads();
    syncDownloads();
    if (snapshot && activeDownloads.length === 0 && !snapshot.runtime.active_job_id) {
      snapshot.runtime.status_title = 'Model ready';
      snapshot.runtime.status_detail = 'Downloaded and checked.';
    }
    emit('worker-message', { type: 'download-completed', data: { model_id: modelId } });
    emit('state-changed', null);
    entry.resolve();
  };
  const failDownload = (
    modelId: string,
    errorMessage: string,
    extra?: { reason?: 'offline' | 'server' | 'damaged' | 'disk_full' | 'folder' | 'other' },
  ) => {
    const idx = activeDownloads.findIndex((item) => item.modelId === modelId);
    if (idx < 0) return;
    const [entry] = activeDownloads.splice(idx, 1);
    const keptBytes =
      extra?.reason === 'damaged' ? 0 : Math.round((entry.progress / 100) * entry.totalBytes);
    promoteDownloads();
    syncDownloads();
    emit('worker-message', {
      type: 'download-failed',
      data: {
        model_id: modelId,
        error_message: errorMessage,
        reason: extra?.reason ?? 'other',
        downloaded_bytes: keptBytes,
        total_bytes: entry.totalBytes,
      },
    });
    emit('state-changed', null);
    entry.reject(errorMessage);
  };
  const progressDownload = (
    modelId: string,
    progress: number,
    extra?: { phase?: 'downloading' | 'verifying'; receivedBytes?: number },
  ) => {
    const entry = activeDownloads.find((item) => item.modelId === modelId);
    if (!entry) return;
    const downloadedBytes = Math.round((progress / 100) * entry.totalBytes);
    entry.progress = progress;
    entry.phase = extra?.phase ?? 'downloading';
    entry.receivedBytes = extra?.receivedBytes ?? downloadedBytes;
    syncDownloads();
    emit('worker-message', {
      type: 'download-progress',
      data: {
        model_id: modelId,
        downloaded_bytes: downloadedBytes,
        total_bytes: entry.totalBytes,
        progress,
        phase: entry.phase,
        received_bytes: entry.receivedBytes,
      },
    });
    emit('state-changed', null);
  };
  // The running photo's save (Scenario.saving): write begun, picture ready, picture, end.
  let releaseSave: ((ending: { fail?: string }) => void) | null = null;
  let saveEnded: Promise<void> = Promise.resolve();
  const runSave = async (reached: () => void) => {
    const plan = scenario.saving;
    if (!snapshot || !plan) return;
    const jobId = String(snapshot.runtime.active_job_id ?? '');
    const job = snapshot.jobs.find((entry: Json) => entry.id === jobId);
    const media = snapshot.media.find((entry: Json) => entry.id === job?.media_id);
    const width = plan.width ?? 6400;
    const height = plan.height ?? 4268;
    const format = plan.format ?? 'png';
    const pause = () => new Promise((resolve) => setTimeout(resolve, plan.stepMs ?? 20));
    // As the native host does, every message but a progress tick also says the state changed.
    const send = (type: string, data: Json) => {
      emit('worker-message', { type, data: { job_id: jobId, ...data } });
      if (type !== 'progress') emit('state-changed', null);
    };
    // The last tile.
    snapshot.runtime.progress = 100;
    if (job) job.progress = 100;
    send('progress', {
      percentage: 100,
      completed_tiles: 12,
      total_tiles: 12,
      elapsed_seconds: 8,
      estimated_remaining_seconds: 2,
    });
    await pause();
    // The engine's status as the write begins (`emit_save_status`), which the host marks.
    const megapixels = (width * height) / 1e6;
    const writing =
      `Writing a ${width.toLocaleString('en-US')} × ${height.toLocaleString('en-US')} ` +
      `${format.toUpperCase()} (${megapixels < 10 ? megapixels.toFixed(1) : Math.round(megapixels)} MP).`;
    snapshot.runtime.status_detail = writing;
    snapshot.runtime.hardware_note = writing;
    send('engine_status', { message: writing, saving: true });
    await pause();
    // The finished picture is in the engine's memory; the host asks for it by job id.
    send('result_picture_ready', { width, height });
    await pause();
    const fit = Math.min(1, 2048 / Math.max(width, height));
    if (plan.withdrawn)
      send('preview_failed', {
        image_path: '',
        error_message: "That result's picture is no longer available.",
      });
    else
      send('preview_ready', {
        image_path: '',
        width,
        height,
        preview_width: Math.round(width * fit),
        preview_height: Math.round(height * fit),
        preview_url: media?.preview_data_url ?? picture(200),
      });
    let ending: { fail?: string } = { fail: plan.fail };
    if (plan.hold) {
      ending = await new Promise((resolve) => {
        releaseSave = resolve;
        reached();
      });
    } else await pause();
    // The rename landed (or the write failed): the job ends.
    if (ending.fail) {
      Object.assign(snapshot.runtime, { status_title: 'Could not finish', hardware_note: '' });
      snapshot.runtime.status_detail = ending.fail;
      if (job) job.error = ending.fail;
      send('job_failed', { error_message: ending.fail });
    } else {
      Object.assign(snapshot.runtime, {
        status_title: 'Complete',
        status_detail: 'Saved.',
        hardware_note: '',
      });
      send('job_completed', {
        output_path: `/fixture/results/${jobId}.${format}`,
        elapsed_seconds: 10,
        inference_seconds: 8,
        notes: '',
        output_sha256: '',
      });
    }
  };
  const playSave = () =>
    new Promise<void>((reached) => {
      saveEnded = runSave(reached).then(reached);
    });
  const endSave = async (ending: { fail?: string }) => {
    const release = releaseSave;
    releaseSave = null;
    release?.(ending);
    await saveEnded;
  };
  function stopSpeedProbe(): void {
    const probe = snapshot?.runtime.speed_probe;
    if (!probe || probe.state !== 'running') return;
    probe.state = 'stopped';
    if (probe.items[probe.done]) probe.items[probe.done].state = 'stopped';
    snapshot.runtime.active_job_id = '';
    if (probe.done > 0 && scenario.speedProbe?.measured) {
      scenario.startEstimate = scenario.speedProbe.measured;
      if (scenario.suggestions && scenario.suggestions.estimate !== undefined)
        scenario.suggestions.estimate = scenario.speedProbe.measured;
    }
    refreshAutopilot();
    snapshot.runtime.speed_revision = (snapshot.runtime.speed_revision ?? 0) + 1;
    emit('state-changed', null);
  }
  function advanceSpeedProbe(): void {
    const probe = snapshot?.runtime.speed_probe;
    if (!probe || probe.state !== 'running') return;
    const item = probe.items[probe.done];
    if (scenario.speedProbe?.fail) {
      item.state = 'failed';
      item.code = scenario.speedProbe.fail;
      probe.state = 'failed';
    } else {
      item.state = 'measured';
      probe.done += 1;
      probe.fraction = probe.done / probe.total;
      if (probe.done === probe.total) {
        probe.state = 'done';
        scenario.startEstimate = scenario.speedProbe?.measured;
        if (
          scenario.suggestions &&
          scenario.suggestions.estimate !== undefined &&
          scenario.speedProbe?.measured
        )
          scenario.suggestions.estimate = scenario.speedProbe.measured;
        if (scenario.modelTimes)
          scenario.modelTimes = scenario.modelTimes.map((row) =>
            probe.items.some((entry: Json) => entry.model_id === row.model_id)
              ? { ...row, estimate: scenario.speedProbe?.measured ?? row.estimate }
              : row,
          );
      } else {
        probe.items[probe.done].state = 'running';
        probe.current_model_id = probe.items[probe.done].model_id;
      }
    }
    if (probe.state !== 'running') {
      snapshot.runtime.active_job_id = '';
      refreshAutopilot();
      snapshot.runtime.speed_revision = (snapshot.runtime.speed_revision ?? 0) + 1;
    }
    emit('state-changed', null);
  }
  let benchmarkStep = 0;
  let benchmarkEnabled = true;
  let benchmarkRows: BenchmarkSpeedRow[] = structuredClone(scenario.benchmarkWindow?.rows ?? []);
  function advanceBenchmark(): void {
    benchmarkStep += 1;
    snapshot.runtime.benchmark = {
      phase: 'model_speeds',
      phases: [
        { id: 'quick', state: 'done' },
        { id: 'best', state: 'done' },
        { id: 'cleanup', state: 'done' },
        { id: 'model_speeds', state: 'running' },
      ],
      model_index: benchmarkStep,
      model_total: benchmarkRows.length,
    };
    if (benchmarkStep === 1 && benchmarkRows.length) benchmarkRows[0].state = 'running';
    else if (benchmarkStep === 2 && benchmarkRows.length) {
      const row = benchmarkRows[0];
      row.state = 'measured';
      row.estimate = {
        seconds: 4,
        low: 4,
        high: 4,
        source: 'benchmark',
        measured_at: Math.floor(Date.now() / 1000),
        parts: [],
      };
      emit('worker-message', {
        type: 'benchmark_model_speed',
        data: {
          job_id: 'benchmark-1',
          measurement: { model_id: row.model_id, device: row.device_id, neural_engine: false },
        },
      });
    }
    emit('state-changed', null);
  }
  win.__fakeHost = {
    calls,
    events,
    failures,
    failOnce,
    answers,
    emit,
    advanceSpeedProbe,
    advanceBenchmark,
    finishDownload,
    failDownload,
    progressDownload,
    playSave,
    finishSave: () => endSave({}),
    failSave: (message: string) => endSave({ fail: message }),
    releasePair: () => {
      for (const resolve of pairReleaseWaiters.splice(0)) resolve();
    },
    setPlan: (plan: Scenario['plan']) => (scenario.plan = plan),
    startBenchmark: () => {
      benchmarkEnabled = true;
      snapshot.runtime.active_job_id = 'benchmark-1';
      if (scenario.benchmarkWindow)
        snapshot.runtime.benchmark = {
          phase: 'quick',
          phases: [
            { id: 'quick', state: 'running' },
            { id: 'best', state: 'waiting' },
            { id: 'cleanup', state: 'waiting' },
            { id: 'model_speeds', state: 'waiting' },
          ],
        };
      emit('state-changed', null);
    },
    // `modelTypes: false`: the model-type phase ended without a row (cancelled after the score).
    finishBenchmark: (modelTypes = true) => {
      if (!modelTypes) benchmarkEnabled = false;
      snapshot.latest_benchmark = benchmarkResult();
      if (!benchmarkEnabled) {
        snapshot.latest_benchmark.model_speeds = [];
        snapshot.latest_benchmark.sweep_revision = 0;
      } else if (scenario.benchmarkWindow) {
        // The sweep's rows as the engine reports them; only model types are ever shared.
        snapshot.latest_benchmark.sweep_revision = 1;
        snapshot.latest_benchmark.model_speeds = [
          ...scenario.benchmarkWindow.shared.map((speed) => ({
            ...speed,
            model_id: `arch-${speed.profile_id}`,
          })),
          {
            model_id: 'private_custom_model',
            device_type: 'mps',
            precision: 'float16',
            unit: 'run',
            seconds: 2,
            cv_percent: 1,
          },
        ];
      }
      snapshot.runtime.active_job_id = '';
      snapshot.runtime.benchmark = undefined;
      emit('state-changed', null);
    },
  };

  // A Mac with an M3 Pro: CPU, GPU and Neural Engine rows of benchmark v4 (the parts score
  // as the v3 fixture did, so the board's numbers stay the same).
  function benchmarkResult(): Json {
    const workload: Record<string, [string, string]> = {
      quick: ['bench_v4_pulse_64x8', 'PULSE 64×8'],
      best: ['bench_v4_realplksr_64x28', 'RealPLKSR 64×28'],
      cleanup: ['bench_v4_cleanup', 'sharpen + de-halo'],
    };
    const row = (
      device: string,
      type: string,
      name: string,
      preset: string,
      seconds: number,
      partScore: number,
      psnr: number | null,
    ) => ({
      device,
      device_type: type,
      device_name: name,
      device_slot: 0,
      preset,
      model_id: workload[preset][0],
      model_name: workload[preset][1],
      thermal_state: 'nominal',
      warmup_iterations: 2,
      stable: true,
      cv_percent: 1.2,
      score: 1,
      seconds_per_input_mp: seconds,
      part_score: partScore,
      matched_cpu: true,
      psnr_db: psnr,
      status: 'ok',
      status_note: null,
      recommended: false,
      scenes: [],
    });
    return {
      workload_version: 'localsr-benchmark-v4',
      workload_check: 'ok',
      spec_digest: '2b39c967d1904314b1d7cdf8112e58a5d679b47e029e3643df807c2bae4aee13',
      completed_at_unix: 1796430000,
      stable: true,
      cv_percent: 1.2,
      thermal_state: 'nominal',
      total_elapsed_seconds: 192,
      cpu_threads: {
        physical_cores: 12,
        logical_cores: 12,
        recommended_threads: 12,
        tested: false,
      },
      device_results: [
        row('cpu', 'cpu', 'Apple M3 Pro', 'quick', 0.3964, 906, null),
        row('mps', 'mps', 'Apple M3 Pro', 'quick', 0.202, 1778, 55.1),
        row('neural-engine', 'coreml', 'Apple Neural Engine', 'quick', 0.2244, 1600, 52.3),
        row('cpu', 'cpu', 'Apple M3 Pro', 'best', 8.468, 910, null),
        row('mps', 'mps', 'Apple M3 Pro', 'best', 4.373, 1762, 56.4),
        row('cpu', 'cpu', 'Apple M3 Pro', 'cleanup', 0.05184, 921, null),
      ],
      // Every v4 run times model types after the score: one row of it, never part of a score.
      sweep_revision: 1,
      model_speeds: [
        {
          model_id: 'arch-pulse_cacbe07b',
          device: 'mps',
          backend: 'mps',
          precision: 'float16',
          unit: 'out_mp',
          seconds: 0.31,
          cv_percent: 1.4,
          status: 'ok',
          neural_engine: false,
        },
      ],
    };
  }

  // The fake server of the public leaderboard.
  const board: Json[] = structuredClone(scenario.leaderboard?.entries ?? []);
  const boardAnswer = (): Json => ({
    status: 'ok',
    message: board.length ? '' : 'No results yet. Run the benchmark in LocalSR and share yours.',
    entries: structuredClone(board),
    total_runs:
      scenario.leaderboard?.totalRuns ??
      board.reduce((sum: number, entry: Json) => sum + (entry.runs ?? 1), 0),
    updated_at: new Date(Math.floor(Date.now() / 3_600_000) * 3_600_000).toISOString(),
    leaderboard_url: 'https://leaderboard.localsr.com/',
  });

  // Live ×2 (Labs): the host lists its catalog entry only while its switch is on (catalog_for_window).
  let liveVideoModel: Json | undefined;
  async function build(): Promise<Json> {
    const demo = (await import(
      /* @vite-ignore */ new URL('/src/lib/demo.ts', location.href).href
    )) as {
      demoSnapshot: () => Json;
      demoLiveVideoModel: () => Json | undefined;
    };
    const s = demo.demoSnapshot();
    liveVideoModel = demo.demoLiveVideoModel();
    // The demo snapshot shares its catalog between builds: add the entry once.
    if (
      scenario.settings?.live_video &&
      liveVideoModel &&
      !s.catalog.video_models.some((model: Json) => model.model_id === liveVideoModel?.model_id)
    ) {
      s.catalog.video_models.push(structuredClone(liveVideoModel));
    }
    const cpu = { ...s.capabilities.devices[0], name: 'CPU' };
    const gpu = (id: string, type: string, name: string, extra: Json = {}) => ({
      ...cpu,
      id,
      type,
      name,
      is_integrated: true,
      ...extra,
    });
    const kind = scenario.devices ?? 'mac';
    if (kind === 'mac') {
      s.capabilities.devices = [
        gpu('mps', 'mps', 'Apple GPU', {
          neural_engine: true,
          total_memory: 16 * GIB,
          free_memory: 12 * GIB,
          supports_fp16: true,
        }),
        cpu,
      ];
      s.settings.device_id = 'mps';
    } else if (kind === 'windows') {
      s.capabilities.devices = [
        { ...cpu, name: 'Intel Core i7-8550U' },
        gpu('directml:0', 'directml', 'Intel(R) UHD Graphics 620 (DirectML)'),
        gpu('openvino:GPU', 'openvino', 'Intel(R) UHD Graphics 620 (OpenVINO)'),
        gpu('directml:1', 'directml', 'NVIDIA GeForce RTX 3060 (DirectML)', {
          is_integrated: false,
          total_memory: 12 * GIB,
        }),
      ];
      s.settings.device_id = 'directml:0';
    } else if (kind === 'cuda') {
      s.capabilities.devices = [
        { ...cpu, name: 'Intel Core i7-12700' },
        gpu('cuda:0', 'cuda', 'NVIDIA GeForce RTX 3060 (CUDA)', {
          is_integrated: false,
          total_memory: 12 * GIB,
          free_memory: Math.round(10.66 * GIB),
        }),
      ];
      s.settings.device_id = 'cuda:0';
    } else if (kind === 'arm_qnn') {
      s.capabilities.devices = [
        { ...cpu, name: 'Snapdragon X Elite (CPU)' },
        gpu('qnn:0', 'npu', 'Hexagon NPU (QNN)', {
          total_memory: 16 * GIB,
          free_memory: 12 * GIB,
          supports_fp16: true,
        }),
      ];
      s.capabilities.npu_architectures = scenario.npuArchitectures ?? ['SPAN', 'PULSE', 'NAFNet'];
      s.capabilities.device_choice = scenario.deviceChoice ?? {
        device_id: 'qnn:0',
        code: 'picked',
      };
      s.settings.device_id = 'qnn:0';
      s.build = scenario.build ?? { arch: 'arm64', labs: true, emulated: false };
    }
    if (scenario.npuArchitectures) s.capabilities.npu_architectures = scenario.npuArchitectures;
    if (scenario.deviceChoice) s.capabilities.device_choice = scenario.deviceChoice;
    if (scenario.build) s.build = scenario.build;
    if (scenario.about) s.about = scenario.about;
    if (scenario.benchmark && kind === 'mac') {
      for (const device of s.capabilities.devices) device.name = 'Apple M3 Pro';
      if (scenario.benchmark === 'finished') s.latest_benchmark = benchmarkResult();
    }
    if (scenario.editRuntime) s.edit.runtime_path = scenario.editRuntime;
    if (scenario.removeGenerativeInstalled) {
      s.edit.step_models = [
        ...(s.edit.step_models ?? []),
        {
          model_id: 'remove_gen_fill',
          kind: 'step_model',
          task: 'remove',
          name: 'Generative Fill',
          family: 'remove-gen-fill',
          quantization: 'Q4_K_M',
          files: [],
          total_size_bytes: 0,
          default_steps: 4,
          cfg_scale: 1,
          min_vram_gb: 8,
          min_unified_memory_gb: 16,
          author: 'LocalSR',
          license_name: 'Apache-2.0',
          license_url: 'https://www.apache.org/licenses/LICENSE-2.0',
          source_url: 'https://example.invalid',
          commercial_use_allowed: true,
          attribution_required: false,
          terms_acceptance_required: false,
          automated_download_allowed: true,
          installed: true,
        },
      ];
    }
    if (scenario.editKinds) s.edit.edit_kinds = structuredClone(scenario.editKinds);
    if (scenario.queueSummary) s.runtime.queue_summary = structuredClone(scenario.queueSummary);
    s.capabilities.system_ram_total =
      (scenario.systemRamGb ?? (kind === 'mac' ? (scenario.memoryGb ?? 16) : 16)) * GIB;
    if (kind === 'mac' && scenario.memoryGb) {
      s.capabilities.devices[0].total_memory = scenario.memoryGb * GIB;
      s.capabilities.devices[0].free_memory = (scenario.memoryGb - 4) * GIB;
    }
    if (kind === 'cuda' && scenario.memoryGb) {
      s.capabilities.devices[1].total_memory = scenario.memoryGb * GIB;
      s.capabilities.devices[1].free_memory = Math.round((scenario.memoryGb - 1.34) * GIB);
    }
    if (scenario.extraModels?.length) {
      for (const extra of scenario.extraModels) {
        const entry = {
          ...structuredClone(s.catalog.models[0]),
          ...structuredClone(extra),
        };
        const idx = s.catalog.models.findIndex((m: Json) => m.model_id === entry.model_id);
        if (idx >= 0) s.catalog.models[idx] = entry;
        else s.catalog.models.push(entry);
      }
    }
    if (scenario.extraVideoModels?.length) {
      for (const extra of scenario.extraVideoModels) {
        const entry = {
          ...structuredClone(s.catalog.video_models[0]),
          ...structuredClone(extra),
        };
        const idx = s.catalog.video_models.findIndex((m: Json) => m.model_id === entry.model_id);
        if (idx >= 0) s.catalog.video_models[idx] = entry;
        else s.catalog.video_models.push(entry);
      }
    }
    for (const id of scenario.installed ?? []) {
      const model = [
        ...s.catalog.models,
        ...s.catalog.video_models,
        ...(s.catalog.photo_models ?? []),
        ...s.catalog.interpolation_models,
        ...(s.catalog.audio_models ?? []),
        ...s.edit.models,
        ...(s.edit.addons ?? []),
        ...(s.edit.step_models ?? []),
      ].find((m: Json) => m.model_id === id);
      if (!model) throw new Error(`Fixture model ${id} is not in the catalog`);
      model.installed = true;
    }
    for (const id of scenario.needsFile ?? []) {
      const model = s.catalog.models.find((m: Json) => m.model_id === id);
      if (!model) throw new Error(`Fixture model ${id} is not in the catalog`);
      model.installed = false;
      model.automated_download_allowed = false;
    }
    for (const id of scenario.termsRequired ?? []) {
      const model = s.catalog.models.find((m: Json) => m.model_id === id);
      if (!model) throw new Error(`Fixture model ${id} is not in the catalog`);
      model.terms_acceptance_required = true;
    }
    if (scenario.expectedSizeBytes) {
      const allModels = [
        ...s.catalog.models,
        ...s.catalog.video_models,
        ...(s.catalog.photo_models ?? []),
        ...s.catalog.interpolation_models,
        ...(s.catalog.audio_models ?? []),
        ...s.edit.models,
        ...(s.edit.addons ?? []),
        ...(s.edit.step_models ?? []),
      ];
      for (const [id, bytes] of Object.entries(scenario.expectedSizeBytes)) {
        const model = allModels.find((m: Json) => m.model_id === id);
        if (!model) throw new Error(`Fixture model ${id} is not in the catalog`);
        model.expected_size_bytes = bytes;
      }
    }
    if (scenario.relativeTime) {
      // A scenario that sets weights sets all of them: the others have none, so the library
      // also shows a row with no estimate.
      for (const model of s.catalog.models) model.relative_time = 0;
      for (const [id, weight] of Object.entries(scenario.relativeTime)) {
        const model = s.catalog.models.find((m: Json) => m.model_id === id);
        if (!model) throw new Error(`Fixture model ${id} is not in the catalog`);
        model.relative_time = weight;
      }
    }
    if (scenario.modelDirectoryMissing) {
      s.model_directory_missing = true;
    }
    if (scenario.customEditModel) {
      const custom = scenario.customEditModel;
      s.edit.custom_model = {
        model_id: '__custom__',
        family: custom.family ?? 'qwen-image-edit-2511',
        name: custom.name ?? 'Custom edit checkpoint',
        variant_name: 'Custom',
        quantization: 'Q4_K_M',
        installed: custom.installed ?? true,
        total_size_bytes: custom.total_size_bytes ?? 4_200_000_000,
        min_vram_gb: 8,
        min_unified_memory_gb: 16,
        default_steps: 20,
        license_name: 'Custom',
        source_url: '',
        files: [
          {
            role: 'diffusion',
            filename: 'custom-edit-q4.gguf',
            size_bytes: 4_200_000_000,
            sha256: '',
          },
        ],
      };
    }
    s.media = Array.from({ length: scenario.photos ?? 0 }, (_, i) => photo(i + 1));
    if (scenario.running && scenario.selected)
      for (const [i, m] of s.media.entries()) m.selected = i + 1 === scenario.selected;
    if (scenario.video) {
      s.media.push({
        ...photo(1),
        id: 'video-1',
        path: '/fixture/alpine-lake.mp4',
        beside_folder: '/fixture',
        name: 'Alpine lake.mp4',
        kind: 'video',
        width:
          scenario.videoSize?.width ??
          (scenario.videoSyncCompare ? 128 : scenario.videoFieldOrder ? 768 : 1920),
        height:
          scenario.videoSize?.height ??
          (scenario.videoSyncCompare ? 72 : scenario.videoFieldOrder ? 576 : 1080),
        fps:
          scenario.videoFps ??
          (scenario.videoSyncCompare ? 30 : scenario.videoFieldOrder ? 25 : 24),
        ...(scenario.videoFieldOrder ? { field_order: scenario.videoFieldOrder } : {}),
        ...(scenario.videoScan ? { scan: scenario.videoScan } : {}),
        ...(scenario.videoHdrFormat ? { hdr_format: scenario.videoHdrFormat } : {}),
        ...(scenario.imageSequence
          ? {
              path: '/fixture/Alpine frames',
              name: 'Alpine frames',
              image_sequence: true,
              sequence_fps: null,
              ...(scenario.sequenceProxy
                ? {
                    proxy: {
                      state: scenario.sequenceProxy.state ?? 'none',
                      progress: scenario.sequenceProxy.progress ?? 0,
                      ...(scenario.sequenceProxy.url ? { url: scenario.sequenceProxy.url } : {}),
                      ...(scenario.sequenceProxy.message
                        ? { message: scenario.sequenceProxy.message }
                        : {}),
                    },
                  }
                : {}),
            }
          : {}),
        frame_count: scenario.videoFrameCount ?? (scenario.videoSyncCompare ? 90 : 288),
        has_audio: scenario.videoHasAudio ?? true,
        duration_seconds:
          scenario.videoDuration ??
          (scenario.videoSyncCompare ? 3 : scenario.videoCompare ? 4 : 12),
        ...(scenario.videoCompare ? { selected: false, width: 32, height: 18, fps: 15 } : {}),
        ...(scenario.videoResults
          ? [
              {
                media_id: 'video-1',
                results: scenario.videoResults.map((entry, idx) => ({
                  job_id: entry.id,
                  completed_at: 10 + idx,
                  status: 'completed',
                  kind: 'video',
                  output_path: `/fixture/${entry.id}.${entry.sequence ? 'frames' : 'mp4'}`,
                  output_name: `${entry.id}.${entry.sequence ? 'frames' : 'mp4'}`,
                  available: true,
                  model_id: entry.id,
                  model_label: entry.label,
                  scale: entry.scale ?? 1,
                  prompt: '',
                  max_dimension: 0,
                  stages: [],
                  notes: '',
                  elapsed_seconds: 1,
                  output_fps: entry.fps,
                  output_duration_seconds: entry.duration,
                  ...(entry.keptFrames
                    ? {
                        partial: true,
                        kept_frames: entry.keptFrames,
                        kept_seconds: entry.keptSeconds ?? entry.duration,
                      }
                    : {}),
                  ui: null,
                })),
                total_count: scenario.videoResults.length,
                completed_count: scenario.videoResults.length,
                available_count: scenario.videoResults.length,
                default_result_id: scenario.videoResults[0]?.id ?? null,
                next_before: null,
              },
            ]
          : []),
        ...(scenario.videoSyncCompare ? { selected: false } : {}),
        ...(scenario.videoSelected !== undefined ? { selected: scenario.videoSelected } : {}),
      });
    }
    if (scenario.fits) {
      const opts = typeof scenario.fits === 'object' ? scenario.fits : {};
      s.media.push({
        ...photo(s.media.length + 1),
        id: 'fits-1',
        path: '/fixture/m31.fits',
        name: opts.name ?? 'M31.fits',
        width: 4144,
        height: 2822,
        source_format: 'fits',
        bits: opts.bits ?? 32,
        fits: { linear: opts.linear ?? true, mono: opts.mono ?? true },
        selected: !s.media.some((item: Json) => item.selected),
      });
    }
    if (scenario.raw) {
      const opts = typeof scenario.raw === 'object' ? scenario.raw : {};
      s.media.push({
        ...photo(s.media.length + 1),
        id: 'raw-1',
        path: '/fixture/DSC0001.ARW',
        name: opts.name ?? 'DSC0001.ARW',
        width: 6000,
        height: 4000,
        source_format: 'raw',
        bits: opts.bits ?? 16,
        raw_cfa: opts.cfa ?? 'bayer',
        selected: !s.media.some((item: Json) => item.selected),
      });
    }
    // Synthetic SVG/canvas fixture previews look like flat vector art to pixel heuristics;
    // scenarios that exercise auto-detection opt in via `settings: { auto_detect_content: true }`.
    Object.assign(
      s.settings,
      { task: scenario.task ?? '', auto_detect_content: false },
      scenario.settings ?? {},
    );
    // A fresh install starts from the host's defaults: count and crash reports on.
    if (scenario.privacyPending)
      Object.assign(s.settings, {
        privacy_choice_made: false,
        anonymous_update_count: true,
        crash_reports: true,
      });
    try {
      const savedSetup = sessionStorage.getItem('localsr.fakeHost.setupSettings');
      if (savedSetup) Object.assign(s.settings, JSON.parse(savedSetup));
      const savedPrefs = sessionStorage.getItem('localsr.fakeHost.preferences');
      if (savedPrefs) {
        const parsed = JSON.parse(savedPrefs) as { id?: string; values?: Record<string, unknown> };
        if (parsed.id && parsed.id === scenario.hostSessionId && parsed.values) {
          Object.assign(s.settings, parsed.values);
        }
      }
    } catch {
      /* sessionStorage unavailable */
    }
    s.recipes = structuredClone(scenario.recipes ?? []);
    if (scenario.portable) {
      const { dataDirectory, folderName, freeBytes } = scenario.portable;
      s.portable = {
        data_directory: dataDirectory,
        folder_name: folderName,
        free_bytes: freeBytes,
      };
      // The default model folder is inside the data folder.
      s.default_model_directory = `${dataDirectory}${dataDirectory.includes('\\') ? '\\' : '/'}models`;
    }
    if (scenario.editRuntime) s.edit.runtime_path = scenario.editRuntime;
    if (scenario.removeGenerativeInstalled) {
      s.edit.step_models = [
        ...(s.edit.step_models ?? []),
        {
          model_id: 'remove_gen_fill',
          kind: 'step_model',
          task: 'remove',
          name: 'Generative Fill',
          family: 'remove-gen-fill',
          quantization: 'Q4_K_M',
          files: [],
          total_size_bytes: 0,
          default_steps: 4,
          cfg_scale: 1,
          min_vram_gb: 8,
          min_unified_memory_gb: 16,
          author: 'LocalSR',
          license_name: 'Apache-2.0',
          license_url: 'https://www.apache.org/licenses/LICENSE-2.0',
          source_url: 'https://example.invalid',
          commercial_use_allowed: true,
          attribution_required: false,
          terms_acceptance_required: false,
          automated_download_allowed: true,
          installed: true,
        },
      ];
    }
    if (scenario.editKinds) s.edit.edit_kinds = structuredClone(scenario.editKinds);
    if (scenario.queueSummary) s.runtime.queue_summary = structuredClone(scenario.queueSummary);
    s.edit.references = (scenario.editReferences?.references ?? []).map((entry) =>
      makeRef(entry.path ?? `/fixture/refs/${entry.name}`, {
        preview_data_url: photo(1).preview_data_url,
        ...entry,
      }),
    );
    s.runtime.worker = scenario.worker ?? 'unavailable';
    if (scenario.activeAskFolder) s.runtime.active_ask_output_directory = scenario.activeAskFolder;
    if (scenario.modelsInQueue) s.runtime.models_in_queue = scenario.modelsInQueue;
    if (scenario.running) {
      const rows = scenario.rows ?? {};
      const running = Object.entries(rows).find(
        ([, row]) => row.status === 'running' || row.status === 'cancelling',
      );
      s.runtime.active_job_id = `job-photo-${running ? running[0] : 1}`;
      s.runtime.status_title = 'Processing';
      s.runtime.progress = running ? (rows[Number(running[0])].progress ?? 40) : 40;
      if (scenario.keepPartial) s.runtime.can_keep_partial = true;
      s.runtime.job_steps = scenario.jobSteps?.length
        ? scenario.jobSteps.map((step) => ({
            kind: step.kind,
            fix: step.fix ?? '',
            model_id: step.model_id ?? '',
            state: step.state ?? 'waiting',
            note: step.note ?? '',
            preview_url: step.preview_url ?? '',
            kept: step.kept ?? false,
          }))
        : [];
      s.jobs = Array.from({ length: scenario.jobPhotos ?? scenario.photos ?? 1 }, (_, index) => ({
        id: `job-photo-${index + 1}`,
        media_id: `photo-${index + 1}`,
        media_name: `Alpine lake ${index + 1}.jpg`,
        media_kind: 'image',
        status: rows[index + 1]?.status ?? (index === 0 ? 'running' : 'queued'),
        progress: rows[index + 1]?.progress ?? (index === 0 ? 40 : 0),
        elapsed_seconds: rows[index + 1]?.elapsed_seconds ?? 0,
        output_path: '',
        error: '',
        created_at: 1794160000, // one enqueue: a batch's jobs are created together
        queue_position: index + 1,
        ...(scenario.jobKind && index === 0
          ? {
              kind: scenario.jobKind,
              label: scenario.jobLabel ?? '',
              ...(scenario.jobModelName ? { model_name: scenario.jobModelName } : {}),
            }
          : {}),
      }));
    }
    if (scenario.finished) {
      s.jobs = Object.entries(scenario.outputs ?? {}).flatMap(([n, list]) =>
        list.map((entry, index) => ({
          id: entry.id,
          media_id: `photo-${n}`,
          media_name: `Alpine lake ${n}.jpg`,
          media_kind: 'image',
          status: 'completed',
          progress: 100,
          output_path: `/fixture/results/alpine-lake-${n}-${entry.id}.png`,
          error: '',
          created_at: 1794160000 + index,
        })),
      );
    }
    if (scenario.failedJobs?.length) {
      for (const [index, entry] of scenario.failedJobs.entries()) {
        const mediaId = `photo-${entry.media}`;
        const mediaName = `Alpine lake ${entry.media}.jpg`;
        s.jobs.push({
          id: entry.id ?? `job-failed-${entry.media}`,
          media_id: mediaId,
          media_name: mediaName,
          media_kind: 'image',
          kind: entry.kind ?? 'upscale',
          label: entry.label ?? (entry.scale ? `Upscale ${entry.scale}×` : ''),
          status: 'failed',
          progress: 0,
          output_path: '',
          error: entry.error,
          ...(entry.error_code ? { error_code: entry.error_code } : {}),
          created_at: 1794160000 + index,
        });
      }
      const firstFailed = scenario.failedJobs[0];
      if (!scenario.running && firstFailed) {
        s.runtime.status_title = 'Could not finish';
        s.runtime.status_detail = firstFailed.error;
      }
    }
    if (scenario.lastSteps) {
      s.runtime.last_steps = {
        job_id: scenario.lastSteps.job_id,
        media_id: scenario.lastSteps.media_id ?? 'photo-1',
        steps: scenario.lastSteps.steps.map((step) => ({
          kind: step.kind,
          fix: step.fix ?? '',
          model_id: step.model_id ?? '',
          state: step.state ?? 'done',
          note: step.note ?? '',
          preview_url: step.preview_url ?? '',
          kept: step.kept ?? false,
        })),
      };
    }
    if (scenario.runningVideo) {
      for (const media of s.media) media.selected = media.id === 'video-1';
      s.runtime.active_job_id = 'job-video-1';
      s.runtime.status_title = 'Enhancing video';
      s.runtime.progress = 40;
      s.runtime.frames_processed = 115;
      s.runtime.total_frames = 288;
      s.runtime.can_keep_partial = true;
      s.runtime.job_steps = scenario.jobSteps?.length
        ? scenario.jobSteps.map((step) => ({
            kind: step.kind,
            fix: step.fix ?? '',
            model_id: step.model_id ?? '',
            state: step.state ?? 'waiting',
            note: step.note ?? '',
            preview_url: step.preview_url ?? '',
            kept: step.kept ?? false,
          }))
        : [];
      s.jobs.push({
        id: 'job-video-1',
        media_id: 'video-1',
        media_name: 'Alpine lake.mp4',
        media_kind: 'video',
        status: 'running',
        progress: 40,
        output_path: '',
        error: '',
        created_at: 1794160100,
      });
    }
    if (scenario.pairs) {
      const empty = { target_id: '', preview_data_url: '' };
      s.runtime.comparison_pair = { media_id: '', generation: 0, showing: empty, against: empty };
    }
    if (scenario.engineGivenUp) {
      Object.assign(s.runtime, {
        worker: 'failed',
        status_title: 'Engine unavailable',
        status_detail: 'The inference engine repeatedly stopped. Try again, or restart LocalSR.',
        engine_retry: true,
      });
    }
    if (scenario.engineAwaitingFileList) {
      Object.assign(s.runtime, {
        worker: 'unavailable',
        status_title: "Waiting for the engine's file list",
        status_detail:
          "LocalSR checks the engine this update installed against its signed file list before it starts it. Choose Check for Updates… while online. Offline, import this version's engine package with its .engine-files.json under Settings › Performance › Engine.",
      });
      Object.assign(s.engines, {
        active_backend: 'cuda',
        bundled_backend: 'cuda',
        installed: [
          {
            id: 'windows-x86_64-cuda-070',
            backend: 'cuda',
            bundled: false,
            active: false,
            path: '',
            needs_reinstall: false,
            awaiting_file_list: true,
          },
        ],
      });
    }
    if (scenario.features) {
      s.engine = {
        protocol_version: 1,
        minimum_protocol_version: 1,
        engine_id: 'fixture',
        engine_version: '0',
        features:
          scenario.noTextMask || scenario.features.includes('text_mask')
            ? scenario.features
            : [...scenario.features, 'text_mask'],
        model_formats: [],
        video_engines: scenario.videoEngines ?? [],
      };
      if (scenario.features.includes('patch_preview')) {
        s.runtime.patches = { a: idlePatch(), b: idlePatch() };
      }
    }
    return s;
  }

  const histories = (): Json[] => {
    const byMedia = new Map<string, Json[]>();
    for (const [n, list] of Object.entries(scenario.outputs ?? {})) {
      byMedia.set(
        `photo-${n}`,
        list.map((entry, index) => ({
          job_id: entry.id,
          completed_at: 1794160000 + index,
          status: 'completed',
          kind: entry.edit ? 'edit' : 'upscale',
          output_path: `/fixture/results/alpine-lake-${n}-${entry.id}.png`,
          output_name: `alpine-lake-${n}-${entry.id}${entry.partial ? '_partial' : ''}.png`,
          available: true,
          model_id: entry.id,
          model_label: entry.label,
          scale: entry.edit ? 0 : 4,
          prompt: entry.edit ? 'Make it dusk' : '',
          max_dimension: entry.edit ? Math.max(entry.edit.width, entry.edit.height) : 0,
          masked: Boolean(entry.edit?.masked),
          stages: (entry.stages ?? []).map((label) => ({
            kind: 'upscale',
            model_id: label,
            model_label: label,
          })),
          notes: '',
          ...(entry.skipped ? { skipped: entry.skipped } : {}),
          elapsed_seconds: entry.seconds ?? 12,
          ...(entry.stages ? { device: 'mps', neural_engine: true } : {}),
          ...(entry.partial
            ? {
                partial: true,
                finished_tiles: entry.partial.tiles,
                total_tiles: entry.partial.total,
              }
            : {}),
          ui: entry.edit
            ? null
            : {
                quality: entry.quality ?? 'Quick',
                content: 'photo',
                recipe_name: '',
                ...(entry.fixes ? { fixes: entry.fixes } : {}),
              },
        })),
      );
    }
    for (const job of snapshot?.jobs ?? []) {
      if (job.section_clip && job.status === 'completed') {
        const list = byMedia.get(job.media_id) ?? [];
        list.unshift({
          job_id: job.id,
          completed_at: job.created_at,
          status: 'completed',
          kind: 'video',
          section: true,
          output_path: job.output_path,
          output_name: job.output_path.split('/').pop(),
          available: true,
          model_id: 'span_photo_x4',
          model_label: 'SPAN ×4',
          scale: 4,
          prompt: '',
          max_dimension: 0,
          stages: [],
          notes: '',
          elapsed_seconds: 3,
          ui: { quality: 'Quick', content: 'video', recipe_name: '' },
        });
        byMedia.set(job.media_id, list);
        continue;
      }
      if (job.media_kind !== 'image' || job.status !== 'completed' || !job.output_path) continue;
      const list = byMedia.get(job.media_id) ?? [];
      if (list.some((item) => item.job_id === job.id)) continue;
      const isEdit =
        String(job.id).startsWith('job-edit-') ||
        Boolean(snapshot?.edit?.models?.some((model: Json) => model.model_id === job.model_id));
      list.unshift({
        job_id: job.id,
        completed_at: job.created_at ?? 1794160000,
        status: 'completed',
        kind: isEdit ? 'edit' : 'upscale',
        output_path: job.output_path,
        output_name: job.output_path.split('/').pop() ?? `${job.id}.png`,
        available: true,
        model_id: job.model_id ?? 'span_photo_x4',
        model_label: job.model_label ?? 'SPAN ×4',
        scale: isEdit ? 0 : 4,
        prompt: '',
        max_dimension: 0,
        masked: isEdit && (stepStrokes[`edit|${job.media_id}`]?.length ?? 0) > 0,
        stages: [],
        notes: '',
        elapsed_seconds: job.elapsed_seconds ?? 1,
        ui: isEdit ? null : { quality: 'Quick', content: 'photo', recipe_name: '' },
      });
      byMedia.set(job.media_id, list);
    }
    return [
      ...[...byMedia.entries()].map(([mediaId, rawResults]) => {
        const results = rawResults.filter((item) => !hiddenResultIds.has(String(item.job_id)));
        return {
          media_id: mediaId,
          results,
          total_count: results.length,
          completed_count: results.length,
          available_count: results.length,
          default_result_id: results[0]?.job_id ?? null,
          next_before: null,
        };
      }),
      ...(scenario.videoCompare
        ? [
            {
              media_id: 'video-1',
              results: [
                ...[15, 60].map((fps) => ({
                  job_id: `video-${fps}`,
                  completed_at: 1,
                  status: 'completed',
                  kind: 'video',
                  output_path: `/fixture/result-${fps}.mp4`,
                  output_name: `result-${fps}.mp4`,
                  available: true,
                  model_id: `video-${fps}`,
                  model_label: `${fps} fps result`,
                  scale: 1,
                  prompt: '',
                  max_dimension: 0,
                  stages: [],
                  notes: '',
                  elapsed_seconds: 1,
                  output_fps: fps,
                  output_duration_seconds: scenario.videoResultSeconds ?? 4,
                  ui: null,
                })),
                ...(scenario.videoPartial
                  ? [
                      {
                        job_id: 'video-part',
                        completed_at: 2,
                        status: 'completed',
                        kind: 'video',
                        output_path: '/fixture/result_partial.mp4',
                        output_name: 'result_partial.mp4',
                        available: true,
                        model_id: 'video-part',
                        model_label: 'Stopped result',
                        scale: 2,
                        prompt: '',
                        max_dimension: 0,
                        stages: [],
                        notes: '',
                        elapsed_seconds: 100,
                        output_fps: 15,
                        output_duration_seconds: 2 / 15,
                        partial: true,
                        kept_seconds: 2 / 15,
                        kept_frames: 2,
                        ui: null,
                      },
                    ]
                  : []),
              ],
              total_count: scenario.videoPartial ? 3 : 2,
              completed_count: scenario.videoPartial ? 3 : 2,
              available_count: scenario.videoPartial ? 3 : 2,
              default_result_id: scenario.videoPartial ? 'video-part' : 'video-60',
              next_before: null,
            },
          ]
        : []),
      ...(scenario.videoResults
        ? [
            {
              media_id: 'video-1',
              results: scenario.videoResults.map((entry, idx) => ({
                job_id: entry.id,
                completed_at: 10 + idx,
                status: 'completed',
                kind: 'video',
                output_path: `/fixture/${entry.id}.${entry.sequence ? 'frames' : 'mp4'}`,
                output_name: `${entry.id}.${entry.sequence ? 'frames' : 'mp4'}`,
                available: true,
                model_id: entry.id,
                model_label: entry.label,
                scale: entry.scale ?? 1,
                prompt: '',
                max_dimension: 0,
                stages: [],
                notes: '',
                elapsed_seconds: 1,
                output_fps: entry.fps,
                output_duration_seconds: entry.duration,
                ...(entry.keptFrames
                  ? {
                      partial: true,
                      kept_frames: entry.keptFrames,
                      kept_seconds: entry.keptSeconds ?? entry.duration,
                    }
                  : {}),
                ...(entry.proxy
                  ? {
                      proxy: {
                        state: entry.proxy.state ?? 'ready',
                        progress: entry.proxy.progress ?? 100,
                        ...(entry.proxy.url ? { url: entry.proxy.url } : {}),
                        ...(entry.proxy.message ? { message: entry.proxy.message } : {}),
                      },
                    }
                  : {}),
                ui: null,
              })),
              total_count: scenario.videoResults.length,
              completed_count: scenario.videoResults.length,
              available_count: scenario.videoResults.length,
              default_result_id: scenario.videoResults[0]?.id ?? null,
              next_before: null,
            },
          ]
        : []),
      ...(scenario.videoSyncCompare && !scenario.videoResults
        ? [
            {
              media_id: 'video-1',
              results: [
                ...[
                  { id: 'video-30', label: '30 fps result', fps: 30, dur: 3 },
                  { id: 'video-24', label: '24 fps result', fps: 24, dur: 3 },
                  { id: 'video-60', label: '60 fps result', fps: 60, dur: 3 },
                ].map((entry, idx) => ({
                  job_id: entry.id,
                  completed_at: 10 + idx,
                  status: 'completed',
                  kind: 'video',
                  output_path: `/fixture/${entry.id}.${entry.sequence ? 'frames' : 'mp4'}`,
                  output_name: `${entry.id}.${entry.sequence ? 'frames' : 'mp4'}`,
                  available: true,
                  model_id: entry.id,
                  model_label: entry.label,
                  scale: 1,
                  prompt: '',
                  max_dimension: 0,
                  stages: [],
                  notes: '',
                  elapsed_seconds: 1,
                  output_fps: entry.fps,
                  output_duration_seconds: entry.dur,
                  ui: null,
                })),
                ...[
                  {
                    id: 'video-part-1s',
                    label: 'Stopped 1s result',
                    fps: 30,
                    dur: 1,
                    keptSeconds: 1,
                    keptFrames: 30,
                  },
                  {
                    id: 'video-part-overhang',
                    label: 'Stopped overhang result',
                    fps: 30,
                    dur: 1.5,
                    keptSeconds: 1.5,
                    keptFrames: 30,
                  },
                  {
                    id: 'video-part-24',
                    label: 'Stopped 24 fps result',
                    fps: 24,
                    dur: 1,
                    keptSeconds: 1,
                    keptFrames: 24,
                  },
                ].map((entry, idx) => ({
                  job_id: entry.id,
                  completed_at: 20 + idx,
                  status: 'completed',
                  kind: 'video',
                  output_path: `/fixture/${entry.id}.${entry.sequence ? 'frames' : 'mp4'}`,
                  output_name: `${entry.id}.${entry.sequence ? 'frames' : 'mp4'}`,
                  available: true,
                  model_id: entry.id,
                  model_label: entry.label,
                  scale: 2,
                  prompt: '',
                  max_dimension: 0,
                  stages: [],
                  notes: '',
                  elapsed_seconds: 10,
                  output_fps: entry.fps,
                  output_duration_seconds: entry.dur,
                  partial: true,
                  kept_seconds: entry.keptSeconds,
                  kept_frames: entry.keptFrames,
                  ui: null,
                })),
              ],
              total_count: 6,
              completed_count: 6,
              available_count: 6,
              default_result_id: 'video-part-1s',
              next_before: null,
            },
          ]
        : []),
    ];
  };

  function compareSlots(picks: Json[]): Json[] {
    // An unfinished result reports the size of its saved file, which its tiles are measured in.
    const kept = (pick: Json) =>
      Object.values(scenario.outputs ?? {})
        .flat()
        .some((entry) => entry.id === pick.job_id && entry.partial);
    return picks.map((pick, index) => ({
      pick,
      status: 'ready',
      preview_data_url: picture(30 + index * 70),
      error: '',
      width: kept(pick) ? 6400 : 1600,
      height: kept(pick) ? 4268 : 1067,
      preview_width: 1600,
      preview_height: 1067,
    }));
  }

  // One side of the pair the preview compares: the Original keeps the probe's size and
  // thumbnail, a result is decoded to its own pixel size.
  function pairSlot(mediaId: string, target: string): Json {
    if (target === 'original') {
      return { target_id: target, preview_data_url: '', width: 1600, height: 1067 };
    }
    const hash = target.indexOf('#');
    if (hash > 0) {
      const jobId = target.slice(0, hash);
      const rawIndex = target.slice(hash + 1);
      const index = /^\d+$/.test(rawIndex) ? Number(rawIndex) : -1;
      const lastSteps = snapshot?.runtime?.last_steps;
      const step =
        lastSteps?.job_id === jobId && lastSteps?.media_id === mediaId
          ? lastSteps.steps?.[index]
          : undefined;
      if (
        !step ||
        step.state === 'skipped' ||
        (!step.kept && index !== lastSteps.steps.length - 1)
      ) {
        return { target_id: target, preview_data_url: '', error: 'Step result is unavailable.' };
      }
      const media = snapshot?.media?.find((m: Json) => m.id === mediaId);
      const baseW = media?.width || 1600;
      const baseH = media?.height || 1067;
      const isLast = index === lastSteps.steps.length - 1;
      const scale = isLast ? 4 : 1;
      return {
        target_id: target,
        preview_data_url: step.preview_url || picture(isLast ? 30 : 75 + index * 35),
        error: '',
        width: baseW * scale,
        height: baseH * scale,
        preview_width: Math.min(baseW * scale, 1600),
        preview_height: Math.min(baseH * scale, 1067),
      };
    }
    const n = Number(mediaId.replace('photo-', ''));
    const entry = scenario.outputs?.[n]?.find((candidate) => candidate.id === target);
    const liveJob = snapshot?.jobs?.find(
      (candidate: Json) =>
        candidate.id === target &&
        candidate.media_id === mediaId &&
        candidate.status === 'completed',
    );
    const size = entry?.edit ?? { width: 1600 * 4, height: 1067 * 4 };
    return {
      target_id: target,
      output_path: liveJob?.output_path ?? `/fixture/results/alpine-lake-${n}-${target}.png`,
      preview_data_url: entry?.edit ? picture(190 + n * 25, size.width, size.height) : picture(30),
      error: '',
      ...size,
      preview_width: Math.min(size.width, 1600),
      preview_height: Math.min(size.height, 1067),
    };
  }

  let crashReports = structuredClone(scenario.crashReports ?? []);
  // A portable copy only reports a new version, as the .deb does: nothing to download.
  const updateStatus = (): Json => ({
    configured: scenario.updateConfigured ?? Boolean(scenario.update || scenario.privacyPending),
    managed_by_store: false,
    managed_by_package_manager: false,
    portable: Boolean(scenario.portable),
    channel: 'beta',
    target: scenario.target ?? '',
    stage: scenario.update ? 'available' : 'idle',
    version: scenario.update ?? '',
    notes: scenario.update && scenario.portable ? 'Faster previews and fixes for long videos.' : '',
    skipped_version: snapshot?.settings.skipped_update_version ?? '',
    size: scenario.update && !scenario.portable ? 58 * 1024 ** 2 : 0,
    downloaded: 0,
    message:
      scenario.update && scenario.portable
        ? `This is a portable copy of LocalSR. Download the new zip from the download page and move the folder ${scenario.portable.folderName} into it.`
        : '',
    settings_recovery: false,
  });
  // Suggestions: the check, the plan the host computes from it and the settings, Use and Undo.
  const suggestion = {
    phase: new Map<string, 'checking' | 'checked' | 'failed'>(),
    applied: null as Json | null,
    seq: 0,
  };
  let probeSequence = 0;
  const NAFNET = 'nafnet_sidd_width64';
  const finding = (defect: string, level: string): Json => ({
    defect,
    level,
    severity: level === 'none' ? 0.05 : 0.8,
    sure: true,
    evidence:
      defect === 'noise' ? { iso: 6400, crops_over: 8 } : { table_quality: 40, grid_crops: 7 },
  });
  function autopilotPlan(forUse = false): Json | undefined {
    const config = scenario.suggestions;
    if (!config || !snapshot?.settings.suggestions) return undefined;
    const settings = snapshot.settings;
    const selected: Json[] = snapshot.media.filter((media: Json) => media.selected);
    const plan: Json = {
      plan_id: '',
      media_id: selected.length === 1 ? selected[0].id : '',
      quality: settings.quality,
      data_version: 'e2e',
      measured: true,
      check: 'not_offered',
      findings: [],
      regions: [],
      state: 'none',
      reason: { code: 'no_photo', args: {} },
      notes: [],
      added_cost: 0,
      download_bytes: 0,
    };
    if (config.estimate !== undefined) plan.estimate = config.estimate;
    const stages: Json[] = settings.fix_stages ?? [];
    const sign = JSON.stringify([
      stages,
      settings.quality,
      settings.content,
      settings.output_scale,
      settings.suggest_look ?? 'natural',
    ]);
    const refuse = (code: string, args: Json = {}) => {
      plan.reason = { code, args };
      plan.plan_id = `ap-${code}-${sign}`;
      return plan;
    };
    if (selected.length !== 1)
      return selected.length
        ? refuse('several_photos', { count: selected.length })
        : refuse('no_photo');
    if (settings.task === 'edit') return refuse('edit');
    if (settings.selected_model_id === '__custom__')
      return refuse('main_model', { model_id: 'custom' });
    if (settings.content === 'illustration')
      return refuse('not_photo', { content: 'illustration' });
    if (settings.content === 'astro') return refuse('not_photo', { content: 'astro' });
    if (settings.output_scale === 3 && settings.task !== 'denoise')
      return refuse('size', { scale: 3 });
    if (config.modelMissing) {
      // The check's own model is a catalog entry that downloads like any other.
      let model: Json = snapshot.catalog.models.find(
        (entry: Json) => entry.model_id === 'localsr_diagnosis_v1',
      );
      if (!model) {
        model = {
          ...structuredClone(snapshot.catalog.models[0]),
          model_id: 'localsr_diagnosis_v1',
          name: 'Photo check',
          installed: false,
          size_bytes: config.modelMissing,
          automated_download_allowed: true,
          terms_acceptance_required: false,
        };
        snapshot.catalog.models.push(model);
      }
      if (!model.installed) {
        plan.check = 'model_missing';
        plan.download_bytes = config.modelMissing;
        plan.reason = { code: 'model_missing', args: { model_id: 'localsr_diagnosis_v1' } };
        plan.plan_id = 'ap-model-missing';
        return plan;
      }
    }
    const phase = suggestion.phase.get(plan.media_id);
    plan.applied = suggestion.applied
      ? {
          media_id: suggestion.applied.media_id,
          plan_id: suggestion.applied.plan_id,
          fields: suggestion.applied.fields,
          kind: suggestion.applied.kind,
        }
      : undefined;
    if (!phase) {
      plan.check = 'not_checked';
      plan.reason = { code: 'not_checked', args: {} };
      plan.plan_id = `ap-not-checked-${plan.media_id}`;
      return plan;
    }
    if (phase === 'checking') {
      plan.check = 'checking';
      plan.reason = { code: 'checking', args: {} };
      plan.plan_id = `ap-checking-${plan.media_id}`;
      return plan;
    }
    if (phase === 'failed') {
      plan.check = 'failed';
      plan.reason = { code: 'failed', args: { reason: 'failed', message: 'The check stopped.' } };
      plan.plan_id = `ap-failed-${plan.media_id}`;
      return plan;
    }
    plan.check = 'checked';
    if (
      !forUse &&
      suggestion.applied?.kind === 'more_detail' &&
      suggestion.applied.media_id === plan.media_id &&
      settings.task === 'upscale' &&
      settings.selected_model_id === suggestion.applied.writtenUpscaler &&
      suggestion.applied.lookCard
    ) {
      return {
        ...structuredClone(suggestion.applied.lookCard),
        applied: {
          media_id: suggestion.applied.media_id,
          plan_id: suggestion.applied.plan_id,
          fields: suggestion.applied.fields,
          kind: suggestion.applied.kind,
        },
      };
    }
    if (config.explain) plan.explain = config.explain;
    if (config.lookAvailable !== undefined) plan.look_available = config.lookAvailable;
    if (config.faithfulAvailable !== undefined) plan.faithful_available = config.faithfulAvailable;
    const builtAlternatives: Json[] = config.alternatives
      ? structuredClone(config.alternatives)
      : [];
    const moreDetailRequested =
      selected[0]?.kind !== 'video' &&
      settings.quality === 'best' &&
      (settings.suggest_look ?? 'natural') === 'more_detail';
    if (
      config.moreDetail &&
      moreDetailRequested &&
      !config.moreDetailTooSlow &&
      !builtAlternatives.some((entry) => entry.kind === 'more_detail')
    ) {
      builtAlternatives.push(structuredClone(config.moreDetail));
    }
    if (builtAlternatives.length && !suggestion.applied) plan.alternatives = builtAlternatives;
    if (config.moreDetailTooSlow && moreDetailRequested && !suggestion.applied) {
      plan.more_detail_too_slow = structuredClone(config.moreDetailTooSlow);
    }
    const kind = config.finding ?? 'noise';
    plan.findings = [
      finding('noise', kind === 'noise' || kind === 'both' ? 'strong' : 'none'),
      finding('jpeg', kind === 'jpeg' || kind === 'both' ? 'strong' : 'none'),
    ];
    plan.regions =
      config.regions ??
      Array.from({ length: 9 }, () => ({
        x: 0,
        y: 0,
        size: 224,
        noise: 0.8,
        jpeg: 0.1,
      }));
    // The native snapshot recomputes checked plans while a job or probe is active
    // or a job is queued (state.rs:449-461, autopilot.rs:2572-2574).
    if (
      !forUse &&
      (snapshot.runtime.active_job_id ||
        snapshot.runtime.active_batch_job_ids?.length ||
        snapshot.jobs.some((job: Json) => job.status === 'queued'))
    ) {
      delete plan.change;
      delete plan.estimate;
      delete plan.alternatives;
      plan.explain = [
        { element: 'check', action: 'skip', because: [{ code: 'busy', args: {} }], rejected: [] },
      ];
      return refuse('busy');
    }
    if (config.offers?.length) {
      const stepList: Json[] = settings.step_stages ?? [];
      plan.offers = structuredClone(config.offers).filter((offer: Json) => {
        if (offer.step === 'colour') return !stages.some((stage: Json) => stage.fix === 'colour');
        if (offer.step === 'repair' || offer.step === 'dereflect')
          return !stepList.some((stage: Json) => stage.step === offer.step);
        return true;
      });
    }
    if (kind === 'none') {
      plan.reason = { code: 'no_confident_finding', args: {} };
      plan.plan_id = `ap-none-${plan.media_id}`;
      return plan;
    }
    if (settings.quality === 'quick' && config.quickNothing) {
      plan.state = 'nothing_at_quality';
      plan.reason = { code: 'no_extra_fix', args: { why: 'time', best_would: 'noise' } };
      plan.plan_id = `ap-nothing-${sign}`;
      return plan;
    }
    const fix = kind === 'jpeg' ? 'jpeg' : 'noise';
    const modelId = fix === 'jpeg' ? 'fbcnn_color' : NAFNET;
    plan.change = { fix, model_id: modelId, strength: 1 };
    if (config.faithfulAvailable && settings.suggest_look === 'strict') {
      plan.change = {
        ...plan.change,
        strength: 0.7,
        upscaler_model_id: 'hat_s_x4',
        look: 'strict',
      };
      if (config.strictTiming) plan.strict_timing = structuredClone(config.strictTiming);
    }
    if (kind === 'both')
      plan.notes = [{ code: 'also_found', args: { defect: 'jpeg', level: 'strong' } }];
    if (plan.more_detail_too_slow) {
      plan.notes.push({
        code: 'more_detail_too_slow',
        args: { seconds: plan.more_detail_too_slow.seconds, limit_seconds: 1200 },
      });
    }
    if (config.notes?.length) plan.notes.push(...structuredClone(config.notes));
    const row = stages.find((stage: Json) => stage.fix === fix);
    const same = row && row.model_id === modelId && (row.params?.strength ?? 1) === 1;
    plan.state = same ? 'matches' : 'suggest';
    plan.reason = { code: 'found', args: { defect: fix, level: 'strong' } };
    plan.added_cost = same ? 0 : 79;
    plan.download_bytes = same ? 0 : (config.download ?? 0);
    plan.plan_id = `ap-${plan.state}-${sign}-${suggestion.seq}`;
    return plan;
  }
  function useSuggestion(planId: string, offers: string[] = []): void {
    const plan = autopilotPlan(true);
    const alternative = plan?.alternatives?.find((entry: Json) => entry.plan_id === planId);
    const hasOffers = offers.length > 0;
    if (
      scenario.suggestions?.refuseUse ||
      !plan ||
      (!alternative && (plan.plan_id !== planId || (plan.state !== 'suggest' && !hasOffers))) ||
      (!plan.change && !alternative && !hasOffers)
    )
      throw new Error('The photo or the settings changed.');
    const settings = snapshot!.settings;
    const previousQuality = settings.quality;
    const previousUpscaler = settings.selected_model_id;
    const previousScale = settings.output_scale;
    const previousTask = settings.task;
    const previousTargetSize = structuredClone(settings.target_size ?? null);
    const previousPrimaryParams = structuredClone(settings.primary_params ?? null);
    let lookCard: Json | undefined;
    if (alternative?.kind === 'more_detail') {
      lookCard = structuredClone(plan);
      lookCard.state = 'matches';
      lookCard.look_available = false;
      delete lookCard.alternatives;
      delete lookCard.more_detail_too_slow;
    }
    const baseChange = alternative
      ? alternative.change
      : (plan.change ?? { fix: '', model_id: '', strength: 1 });
    if (alternative) {
      plan.change = alternative.change;
      if (alternative.sets_preset) settings.quality = alternative.sets_preset;
      if (alternative.change.upscaler_model_id)
        settings.selected_model_id = alternative.change.upscaler_model_id;
      if (alternative.change.output_scale !== undefined) {
        settings.output_scale = alternative.change.output_scale;
        settings.target_size = null;
        settings.task =
          alternative.change.output_scale === 1 && !alternative.generative ? 'denoise' : 'upscale';
      }
      if (alternative.generative) {
        settings.task = 'upscale';
        settings.primary_params = {
          ...(settings.primary_params ?? {}),
          creativity: alternative.generative.creativity === 'balanced' ? 4 : 0,
        };
      }
    }
    if (baseChange.look === 'strict') settings.selected_model_id = baseChange.upscaler_model_id;
    const stages: Json[] = (settings.fix_stages ??= []);
    const found = baseChange.fix
      ? stages.find((stage: Json) => stage.fix === baseChange.fix)
      : undefined;
    const before = found ? structuredClone(found) : null;
    if (baseChange.fix && baseChange.model_id) {
      if (found) found.model_id = baseChange.model_id;
      else stages.push({ fix: baseChange.fix, model_id: baseChange.model_id });
    }
    const addedOfferFixes: string[] = [];
    const addedOfferSteps: string[] = [];
    for (const offerStep of offers) {
      if (offerStep === 'colour') {
        if (!stages.some((stage: Json) => stage.fix === 'colour')) {
          stages.push({ fix: 'colour', model_id: 'ddcolor' });
          addedOfferFixes.push('colour');
        }
      } else if (offerStep === 'repair' || offerStep === 'dereflect') {
        const steps: Json[] = (settings.step_stages ??= []);
        if (!steps.some((stage: Json) => stage.step === offerStep)) {
          steps.push({ step: offerStep });
          addedOfferSteps.push(offerStep);
        }
      }
    }
    suggestion.seq += 1;
    suggestion.applied = {
      media_id: plan.media_id,
      plan_id: planId,
      kind: alternative?.kind ?? baseChange.look,
      previousQuality,
      previousUpscaler,
      previousScale,
      previousTask,
      previousTargetSize,
      previousPrimaryParams,
      writtenScale: alternative?.change.output_scale,
      writtenTask: alternative ? settings.task : undefined,
      writtenUpscaler: baseChange.upscaler_model_id,
      writtenCreativity: alternative?.generative
        ? alternative.generative.creativity === 'balanced'
          ? 4
          : 0
        : undefined,
      addedOfferFixes,
      addedOfferSteps,
      lookCard,
      fields: {
        fix: baseChange.fix,
        tick: before === null,
        model_id: baseChange.model_id,
        strength: baseChange.strength,
        previous_model: before?.model_id ?? '',
        ...(hasOffers && !baseChange.fix ? { multi: true } : {}),
      },
    };
  }
  function undoSuggestion(): void {
    const applied = suggestion.applied;
    if (!applied) return;
    const settings = snapshot!.settings;
    const stages: Json[] = settings.fix_stages ?? [];
    if (applied.fields.fix) {
      const row = stages.find((stage: Json) => stage.fix === applied.fields.fix);
      if (row && row.model_id === applied.fields.model_id) {
        if (applied.fields.tick)
          settings.fix_stages = stages.filter((stage: Json) => stage !== row);
        else row.model_id = applied.fields.previous_model;
      }
    }
    if (applied.addedOfferFixes?.length) {
      settings.fix_stages = (settings.fix_stages ?? []).filter(
        (stage: Json) => !applied.addedOfferFixes.includes(stage.fix),
      );
    }
    if (applied.addedOfferSteps?.length) {
      settings.step_stages = (settings.step_stages ?? []).filter(
        (stage: Json) => !applied.addedOfferSteps.includes(stage.step),
      );
    }
    if (applied.kind === 'quicker' && settings.quality === 'quick')
      settings.quality = applied.previousQuality;
    if (applied.writtenUpscaler && settings.selected_model_id === applied.writtenUpscaler)
      settings.selected_model_id = applied.previousUpscaler;
    if (applied.writtenScale !== undefined && settings.output_scale === applied.writtenScale) {
      settings.output_scale = applied.previousScale;
      settings.target_size = applied.previousTargetSize;
    }
    if (applied.writtenTask !== undefined && settings.task === applied.writtenTask)
      settings.task = applied.previousTask;
    if (
      applied.writtenCreativity !== undefined &&
      settings.primary_params?.creativity === applied.writtenCreativity
    ) {
      if (applied.previousPrimaryParams === null) delete settings.primary_params;
      else settings.primary_params = applied.previousPrimaryParams;
    }
    suggestion.applied = null;
    suggestion.seq += 1;
  }
  function previewOutputName(pattern: string, mediaId: string | null): { name: string } {
    const s = snapshot!.settings;
    const task = s.task || 'upscale';
    const media = mediaId ? snapshot!.media.find((item: Json) => item.id === mediaId) : undefined;
    const stem = media?.name
      ? String(media.name).replace(/\.[^.]+$/, '') || 'output'
      : task === 'video'
        ? 'Video'
        : 'Photo';
    const modelSlug = (id: string): string => {
      let slug = '';
      for (const ch of id) {
        if (/[a-zA-Z0-9]/.test(ch)) slug += ch.toLowerCase();
        else if (slug && !slug.endsWith('-')) slug += '-';
        if (slug.length === 24) break;
      }
      slug = slug.replace(/-+$/, '');
      return slug || 'model';
    };
    const steps: Json[] = s.step_stages ?? [];
    const hasAlpha = task !== 'video' && steps.some((st: Json) => st.step === 'remove_background');
    let ext = s.output_format || 'png';
    if (hasAlpha && (ext === 'jpg' || ext === 'heic' || ext === 'dng')) ext = 'png';
    if (task === 'video')
      ext = s.video_container === 'sequence' ? 'frames' : s.video_container || 'mp4';
    if (task === 'edit') ext = 'png';

    if (!pattern) {
      if (task === 'edit') return { name: `${stem}_localsr_edit_….png` };
      let ending = `_upscaled_${s.output_scale || 4}x`;
      if (task === 'denoise') {
        if (hasAlpha && !s.fix_stages?.length) ending = '_cutout';
        else ending = '_denoised';
      } else if (task === 'video') {
        if (s.video_task === 'denoise') ending = '_video_restored';
        else if (s.video_model_id !== 'frame_by_frame' && (s.video_target_resolution ?? 0) > 0)
          ending = `_video_${s.video_target_resolution}px`;
        else if (s.video_slow_motion && ['x2', 'x4'].includes(s.video_interpolation ?? 'off'))
          ending = `_video_${s.output_scale || 4}x_slow`;
        else ending = `_video_${s.output_scale || 4}x`;
      } else if (s.target_size) {
        const ts = s.target_size;
        if (ts.kind === 'width') ending = `_w${ts.pixels}px`;
        else if (ts.kind === 'height') ending = `_h${ts.pixels}px`;
        else if (ts.kind === 'print') ending = `_${ts.width}x${ts.height}${ts.unit}`;
        else ending = `_${ts.pixels}px`;
      }
      return { name: `${stem}${ending}.${ext}` };
    }

    for (const ch of pattern) {
      if ('/\\:*?"<>|'.includes(ch)) throw new Error(`A file name can't contain ${ch}`);
      if (ch.charCodeAt(0) < 32 || ch.charCodeAt(0) === 127)
        throw new Error("A file name can't contain control characters.");
    }
    const parts: ({ type: 'lit'; text: string } | { type: 'part'; key: string })[] = [];
    let i = 0;
    while (i < pattern.length) {
      if (pattern[i] === '}') throw new Error('A part needs both braces, like {name}.');
      if (pattern[i] === '{') {
        const end = pattern.indexOf('}', i + 1);
        const nested = pattern.indexOf('{', i + 1);
        if (end === -1 || (nested !== -1 && nested < end))
          throw new Error('A part needs both braces, like {name}.');
        const key = pattern.slice(i + 1, end);
        if (!key) throw new Error('A part needs both braces, like {name}.');
        if (!['name', 'task', 'scale', 'model', 'date', 'seed'].includes(key))
          throw new Error(`{${key}} is not a part.`);
        parts.push({ type: 'part', key });
        i = end + 1;
      } else {
        const offset = pattern.slice(i).search(/[{}]/);
        const seg = offset === -1 ? pattern.slice(i) : pattern.slice(i, i + offset);
        parts.push({ type: 'lit', text: seg });
        i += seg.length;
      }
    }
    if (pattern.endsWith('.') || pattern.endsWith(' '))
      throw new Error("A name can't end with a dot or a space.");

    const now = new Date();
    const date = `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, '0')}-${String(now.getDate()).padStart(2, '0')}`;
    const taskWord =
      task === 'edit'
        ? 'edit'
        : task === 'video'
          ? s.video_task === 'denoise'
            ? 'video_restored'
            : 'video'
          : task === 'denoise'
            ? hasAlpha && !s.fix_stages?.length
              ? 'cutout'
              : 'denoised'
            : 'upscaled';
    const scaleWord =
      task === 'edit' || task === 'denoise' || (task === 'video' && s.video_task === 'denoise')
        ? ''
        : task === 'video'
          ? s.video_model_id !== 'frame_by_frame' && (s.video_target_resolution ?? 0) > 0
            ? `${s.video_target_resolution}px`
            : s.video_slow_motion && ['x2', 'x4'].includes(s.video_interpolation ?? 'off')
              ? `${s.output_scale || 4}x_slow`
              : `${s.output_scale || 4}x`
          : s.target_size
            ? s.target_size.kind === 'width'
              ? `w${s.target_size.pixels}px`
              : s.target_size.kind === 'height'
                ? `h${s.target_size.pixels}px`
                : s.target_size.kind === 'print'
                  ? `${s.target_size.width}x${s.target_size.height}${s.target_size.unit}`
                  : `${s.target_size.pixels}px`
            : `${s.output_scale || 4}x`;
    const modelId =
      task === 'edit'
        ? s.edit_model_id || ''
        : task === 'video' && s.video_model_id !== 'frame_by_frame'
          ? s.video_model_id || ''
          : s.selected_model_id || '';
    const values: Record<string, string> = {
      name: stem,
      task: taskWord,
      scale: scaleWord,
      model: modelSlug(modelId),
      date,
      seed: task === 'edit' ? String(s.edit_seed ?? 42) : '',
    };
    const isSep = (c: string) => c === '_' || c === '-' || c === ' ' || c === '.';
    let out = '';
    let dropLead = false;
    for (const seg of parts) {
      if (seg.type === 'lit') {
        let text = seg.text;
        if (dropLead && text && isSep(text[0])) text = text.slice(1);
        dropLead = false;
        out += text;
      } else {
        const val = values[seg.key] ?? '';
        if (!val) {
          if (out && isSep(out[out.length - 1])) out = out.slice(0, -1);
          else dropLead = true;
        } else {
          dropLead = false;
          out += val;
        }
      }
    }
    const base = out.replace(/^[_\- .]+|[_\- .]+$/g, '') || 'output';
    const firstSeg = base.split('.')[0].replace(/ +$/, '').toUpperCase();
    if (
      /^(CON|PRN|AUX|NUL|CONIN\$|CONOUT\$)$/.test(firstSeg) ||
      /^(COM|LPT)[0-9¹²³]$/.test(firstSeg)
    ) {
      throw new Error(`${firstSeg} is a reserved name on Windows.`);
    }
    const full = `${base}.${ext}`;
    if (full.length > 255) throw new Error('This name is too long.');
    return { name: full };
  }
  function refreshAutopilot(): void {
    if (!snapshot) return;
    const plan = autopilotPlan();
    if (plan) snapshot.runtime.autopilot = plan;
    else delete snapshot.runtime.autopilot;
  }
  async function handle(command: string, args: Json): Promise<unknown> {
    snapshot ??= await build();
    switch (command) {
      case 'request_diagnosis': {
        const config = scenario.suggestions;
        if (!config) throw new Error('This engine cannot check photos. Update LocalSR.');
        if (config.reject) throw new Error(config.reject);
        suggestion.phase.set(args.mediaId, 'checking');
        emit('state-changed', null);
        setTimeout(() => {
          suggestion.phase.set(args.mediaId, config.fail ? 'failed' : 'checked');
          emit('state-changed', null);
        }, config.delayMs ?? 30);
        return null;
      }
      case 'use_suggestion':
        useSuggestion(args.planId, Array.isArray(args.offers) ? args.offers : []);
        emit('state-changed', null);
        return null;
      case 'suggestion_cost': {
        const plan = autopilotPlan(true);
        if (!plan || plan.plan_id !== args.planId) {
          throw new Error('The photo or the settings changed.');
        }
        const selectedOffers = Array.isArray(args.offers) ? (args.offers as string[]) : [];
        return {
          added_cost: Number(plan.added_cost ?? 0) + selectedOffers.length * 15,
          download_bytes: Number(plan.download_bytes ?? 0),
          estimate: plan.estimate ?? null,
        };
      }
      case 'undo_suggestion':
        undoSuggestion();
        emit('state-changed', null);
        return null;
      case 'bootstrap':
      case 'get_snapshot':
        refreshAutopilot();
        return structuredClone(snapshot);
      case 'list_crash_reports':
        return snapshot.settings.crash_reports ? structuredClone(crashReports) : [];
      case 'delete_crash_report':
        crashReports = crashReports.filter((report) => report.id !== args.id);
        return null;
      case 'delete_all_crash_reports':
        crashReports = [];
        return null;
      case 'record_frontend_error':
        return null;
      case 'set_preference':
        snapshot.settings[args.name] = args.value;
        // The host lists Recover's feature only while its Labs switch is on (engine_for_window).
        if (
          args.name === 'photo_recover' &&
          snapshot.engine?.features?.includes('image_seedvr2_recover_labs')
        ) {
          const others = snapshot.engine.features.filter(
            (feature: string) => feature !== 'image_seedvr2_recover',
          );
          snapshot.engine.features = args.value ? [...others, 'image_seedvr2_recover'] : others;
        }
        // Live ×2: the engine kind and the catalog entry follow its Labs switch (engine_for_window).
        if (
          args.name === 'live_video' &&
          snapshot.engine?.features?.includes('video_live_ane_labs') &&
          liveVideoModel
        ) {
          const engines = (snapshot.engine.video_engines ?? []).filter(
            (kind: string) => kind !== 'live_ane',
          );
          snapshot.engine.video_engines = args.value ? [...engines, 'live_ane'] : engines;
          const others = snapshot.catalog.video_models.filter(
            (model: Json) => model.engine_kind !== 'live_ane' || model.installed,
          );
          snapshot.catalog.video_models =
            args.value && !others.some((model: Json) => model.engine_kind === 'live_ane')
              ? [...others, structuredClone(liveVideoModel)]
              : others;
        }
        try {
          const raw = sessionStorage.getItem('localsr.fakeHost.preferences');
          const parsed = raw
            ? (JSON.parse(raw) as { id?: string; values?: Record<string, unknown> })
            : {};
          const values =
            parsed.id === scenario.hostSessionId && parsed.values ? { ...parsed.values } : {};
          values[String(args.name)] = args.value;
          sessionStorage.setItem(
            'localsr.fakeHost.preferences',
            JSON.stringify({ id: scenario.hostSessionId, values }),
          );
        } catch {
          /* sessionStorage unavailable */
        }
        emit('state-changed', null);
        return null;
      case 'set_privacy_choice': {
        const choices = args.choices;
        Object.assign(snapshot.settings, {
          appearance: choices.appearance,
          colour_blind_palette: choices.colourBlindPalette,
          contrast: choices.contrast,
          check_updates_at_launch: choices.checkAtLaunch,
          anonymous_update_count: choices.anonymousCount,
          crash_reports: choices.crashReports,
          completion_sound: choices.completionSound,
          privacy_choice_made: true,
        });
        if (choices.showInMenuBar !== null)
          snapshot.settings.show_in_menu_bar = choices.showInMenuBar;
        if (choices.completionSound) snapshot.settings.notify_on_finish = true;
        if (!choices.crashReports) crashReports = [];
        try {
          sessionStorage.setItem(
            'localsr.fakeHost.setupSettings',
            JSON.stringify(snapshot.settings),
          );
        } catch {
          /* sessionStorage unavailable */
        }
        return null;
      }
      case 'dismiss_gpu_download_notice':
        snapshot.settings.gpu_download_notice_dismissed = true;
        return null;
      case 'save_settings': {
        if (
          args.onlyIfQueueIdle &&
          (snapshot.runtime.active_job_id ||
            snapshot.jobs.some((job) =>
              ['queued', 'starting', 'running', 'cancelling'].includes(job.status),
            ))
        ) {
          return null;
        }
        if (
          scenario.suggestions?.lookDelayMs &&
          args.settings?.suggest_look !== snapshot.settings.suggest_look
        ) {
          await new Promise((resolve) => setTimeout(resolve, scenario.suggestions!.lookDelayMs));
        }
        snapshot.settings = structuredClone(args.settings);
        if (
          suggestion.applied?.kind === 'more_detail' &&
          (snapshot.settings.task !== 'upscale' ||
            snapshot.settings.selected_model_id !== suggestion.applied.writtenUpscaler)
        ) {
          suggestion.applied = null;
        }
        return null;
      }
      case 'plan_job': {
        if (scenario.plan === 'error') throw new Error('Plan failed in fixture');
        if (typeof scenario.plan === 'object' && scenario.plan?.delayMs) {
          await new Promise((resolve) => setTimeout(resolve, scenario.plan.delayMs));
        }
        const { planLocally } = (await import(
          /* @vite-ignore */ new URL('/src/lib/jobPlanClient.ts', location.href).href
        )) as {
          planLocally: (s: Json, settings: Json, options: Json) => unknown[];
        };
        return planLocally(snapshot!, args.settings, args.options ?? {});
      }
      case 'estimate_start':
        return args.estimateV1
          ? (scenario.startEstimate ?? scenario.estimateSeconds ?? null)
          : (scenario.estimateSeconds ?? null);
      case 'estimate_model_trials':
        return ((args.modelIds as string[]) ?? []).map((model_id) => ({
          model_id,
          model_label:
            snapshot.catalog.models.find((entry: Json) => entry.model_id === model_id)?.name ??
            model_id,
          seconds: null,
          estimate: scenario.trialEstimate ?? null,
        }));
      case 'preview_edit_memory':
        return { device: args.device, busy: false, results: scenario.editMemoryPreviews ?? [] };
      case 'estimate_edit': {
        if (args.estimateV1 && scenario.editEstimate !== undefined) return scenario.editEstimate;
        const same = (call: HostCall) => {
          const a = (call.args as { input: Json }).input;
          const b = args.input as Json;
          return (
            ['model_id', 'speed', 'steps', 'max_dimension', 'device'].every(
              (key) => a[key] === b[key],
            ) && (a.reference_ids?.length ?? 0) === (b.reference_ids?.length ?? 0)
          );
        };
        const runs = calls.filter((call) => call.command === 'start_edit' && same(call));
        const photos = (args.input as Json).media_ids?.length || 1;
        return (scenario.editMeasured || runs.length >= 2) && scenario.estimateEditSeconds
          ? scenario.estimateEditSeconds * photos
          : null;
      }
      case 'start_edit': {
        const askFolder = (args.input as Json | undefined)?.ask_output_directory;
        if (askFolder) {
          snapshot.settings.output_directory = askFolder;
          snapshot.runtime.active_ask_output_directory = askFolder;
        }
        stopSpeedProbe();
        const input = args.input as Json;
        const ids: string[] = input.media_ids?.length ? input.media_ids : [input.media_id];
        // While jobs run the host appends: one waiting job per photo, behind the others. An
        // edit that equals a waiting or running one (apart from ids) is refused.
        if (snapshot.runtime.active_job_id) {
          const key = JSON.stringify([
            input.prompt,
            input.seed,
            input.model_id,
            input.steps,
            input.max_dimension,
            input.speed,
            input.reference_ids ?? [],
          ]);
          const open = ['queued', 'starting', 'running'];
          for (const id of ids) {
            if (
              snapshot.jobs.some(
                (job: Json) =>
                  job.media_id === id && open.includes(job.status) && job.request_key === key,
              )
            ) {
              throw 'This edit is already in the queue.';
            }
          }
          const thenScale = input.then_scale === 3 || input.then_scale === 4 ? input.then_scale : 2;
          const upscaleModel = snapshot.catalog.models.find(
            (entry: Json) => entry.model_id === snapshot.settings.selected_model_id,
          );
          const added: Json[] = [];
          for (const id of ids) {
            const media = snapshot.media.find((item: Json) => item.id === id);
            const editId = `job-queued-${++appended}`;
            added.push({
              id: editId,
              media_id: id,
              media_name: media?.name ?? id,
              media_kind: 'image',
              status: 'queued',
              progress: 0,
              elapsed_seconds: 0,
              output_path: '',
              error: '',
              model_id: input.model_id,
              model_label: 'Qwen Image Edit 2511',
              created_at: 1794160000 + appended,
              kind: 'edit',
              label: editLabel(input.prompt),
              request_key: key,
            });
            if (input.then_upscale) {
              added.push({
                id: `job-queued-${++appended}`,
                chained_from: editId,
                media_id: id,
                media_name: media?.name ?? id,
                media_kind: 'image',
                status: 'queued',
                progress: 0,
                elapsed_seconds: 0,
                output_path: '',
                error: '',
                model_id: upscaleModel?.model_id ?? 'hat_s_x4',
                model_label: upscaleModel?.name ?? 'HAT-S ×4',
                created_at: 1794160000 + appended,
                kind: 'upscale',
                label: `Upscale ${thenScale}×`,
              });
            }
          }
          snapshot.jobs = [...added.reverse(), ...snapshot.jobs];
          emit('state-changed', null);
          return null;
        }
        // One job per photo, in the order the window sends them, as the host queues them.
        if (scenario.running || !scenario.rows) return null;
        const first = calls.filter((call) => call.command === 'start_edit').length === 1;
        const rows = first ? scenario.rows : { 1: { status: 'running', progress: 1 } };
        const run = ++editRuns;
        const list: Json[] = snapshot.media;
        const thenScale = input.then_scale === 3 || input.then_scale === 4 ? input.then_scale : 2;
        const upscaleModel = snapshot.catalog.models.find(
          (entry: Json) => entry.model_id === snapshot.settings.selected_model_id,
        );
        const jobs: Json[] = [];
        ids.forEach((id, index) => {
          const row = rows[index + 1];
          const status = row?.status ?? 'queued';
          const media = list.find((item: Json) => item.id === id);
          const editId = `job-edit-${run}-${index + 1}`;
          jobs.push({
            id: editId,
            media_id: id,
            media_name: media?.name ?? id,
            media_kind: 'image',
            status,
            progress: row?.progress ?? (status === 'completed' ? 100 : 0),
            elapsed_seconds: row?.elapsed_seconds ?? 0,
            output_path:
              status === 'completed'
                ? `/Users/test/Desktop/${String(media?.name ?? id).replace(/\.\w+$/, '')}_localsr_edit_0000000${index + 1}.png`
                : '',
            error: '',
            model_id: input.model_id,
            model_label: 'Qwen Image Edit 2511',
            kind: 'edit',
            label: editLabel(input.prompt),
            created_at: 1794170000 + run,
            // Two measured edits of this size give each one its typical time.
            ...(scenario.editMeasured && scenario.estimateEditSeconds
              ? {
                  work_key: `edit:${input.model_id}:${input.speed}:${input.steps}:512x320`,
                  work_units: 1,
                  seconds_per_unit: scenario.estimateEditSeconds,
                }
              : {}),
          });
          if (input.then_upscale) {
            jobs.push({
              id: `job-upscale-${run}-${index + 1}`,
              chained_from: editId,
              media_id: id,
              media_name: media?.name ?? id,
              media_kind: 'image',
              status: status === 'failed' ? 'failed' : 'queued',
              progress: 0,
              elapsed_seconds: 0,
              output_path: '',
              error: status === 'failed' ? 'Not started: the edit failed.' : '',
              model_id: upscaleModel?.model_id ?? 'hat_s_x4',
              model_label: upscaleModel?.name ?? 'HAT-S ×4',
              kind: 'upscale',
              label: `Upscale ${thenScale}×`,
              created_at: 1794170000 + run,
            });
          }
        });
        // The host lists the newest job first, and the jobs of one Start share its time.
        snapshot.jobs = [...jobs.reverse(), ...snapshot.jobs];
        const running = jobs.find((job) => job.status === 'running');
        const share = (running?.progress ?? 0) / 100;
        const seconds = scenario.editMeasured ? (scenario.estimateEditSeconds ?? 0) : 0;
        Object.assign(snapshot.runtime, {
          active_job_id: running?.id ?? '',
          status_title: running ? 'Editing' : 'Complete',
          status_detail: '',
          progress: running?.progress ?? 0,
          elapsed_seconds: Math.round(seconds * share),
          estimated_remaining_seconds: Math.round(seconds * (1 - share)),
        });
        emit('state-changed', null);
        return null;
      }
      case 'save_recipe': {
        const recipe = structuredClone(args.recipe);
        const trimmedName = String(recipe?.name ?? '')
          .trim()
          .slice(0, 60);
        if (
          !trimmedName ||
          !['upscale', 'denoise', 'video', 'edit'].includes(String(recipe?.task ?? ''))
        ) {
          throw 'recipe name or task is invalid';
        }
        recipe.name = trimmedName;
        const index = snapshot.recipes.findIndex((entry: Json) => entry.id === recipe.id);
        if (index >= 0) {
          snapshot.recipes[index] = recipe;
        } else {
          if (snapshot.recipes.length >= 100) throw 'Recipe limit reached.';
          snapshot.recipes.push(recipe);
        }
        emit('state-changed', null);
        return null;
      }
      case 'delete_recipe': {
        snapshot.recipes = snapshot.recipes.filter((recipe: Json) => recipe.id !== args.id);
        if (Array.isArray(snapshot.settings.recipe_pins)) {
          snapshot.settings.recipe_pins = snapshot.settings.recipe_pins.filter(
            (id: string) => id !== args.id,
          );
        }
        if (Array.isArray(snapshot.settings.recipe_recent)) {
          snapshot.settings.recipe_recent = snapshot.settings.recipe_recent.filter(
            (id: string) => id !== args.id,
          );
        }
        emit('state-changed', null);
        return null;
      }
      case 'list_all_media_results':
        return histories();
      case 'list_media_results':
        return (
          histories().find((entry) => entry.media_id === args.mediaId) ?? {
            media_id: args.mediaId,
            results: [],
            total_count: 0,
            completed_count: 0,
            available_count: 0,
            default_result_id: null,
            next_before: null,
          }
        );
      case 'request_image_comparison': {
        if (!args.showing) return null;
        const seq = ++pairRequestSeq;
        if (scenario.holdPair && args.showing !== 'original')
          await new Promise<void>((resolve) => {
            pairReleaseWaiters.push(resolve);
          });
        else if (scenario.pairDelayMs && args.showing !== 'original')
          await new Promise((resolve) => setTimeout(resolve, scenario.pairDelayMs));
        if (seq !== pairRequestSeq) return null;
        snapshot.runtime.comparison_pair = {
          media_id: args.mediaId,
          generation: ++compareGeneration,
          showing: pairSlot(args.mediaId, args.showing),
          against: pairSlot(args.mediaId, args.against),
        };
        return null;
      }
      case 'prepare_compare_video': {
        if (args.generation !== snapshot.runtime.compare.generation)
          throw new Error('Stale Compare request');
        const slots = snapshot.runtime.compare.slots as {
          pick: { kind: string; job_id?: string };
        }[];
        const keys = slots.map((slot) =>
          slot.pick.kind === 'original' ? 'original' : (slot.pick.job_id ?? 'original'),
        );
        const prefix = scenario.videoSyncCompare ? 'sync_' : 'cmp_';
        const lookup = prefix + [...new Set(keys)].sort().join('__');
        const entry =
          scenario.compareFixtures?.[lookup] ??
          scenario.compareFixtures?.[keys.join('__')] ??
          scenario.compareFixtures?.['default'];
        if (!entry) throw new Error(`No combined Compare fixture for ${lookup}`);
        const audioMap: Record<string, string> = scenario.playbackFixtureMap ?? {
          original: scenario.playbackFixtures?.[0] ?? '',
          'video-15': scenario.playbackFixtures?.[0] ?? '',
          'video-60': scenario.playbackFixtures?.[1] ?? '',
          'video-part': scenario.playbackFixtures?.[2] ?? '',
        };
        return {
          playback_note: scenario.playbackNote ?? '',
          video_path: '',
          video_url: entry.video_url,
          width: entry.width,
          height: entry.height,
          duration: entry.duration,
          slots: keys.map((key) => {
            const tileIndex = entry.keys.indexOf(key);
            const tile = entry.slots[tileIndex];
            return {
              x: tile.x,
              y: tile.y,
              width: tile.width,
              height: tile.height,
              fps: tile.fps,
              duration: tile.duration,
              frames: tile.frames,
              audio_path: '',
              audio_url: audioMap[key] ?? '',
            };
          }),
        };
      }
      case 'prepare_video_comparison': {
        if (scenario.sectionRun && String(args.resultId ?? '').startsWith('job-section')) {
          return {
            original_url: scenario.playbackFixtureMap?.original ?? scenario.playbackFixtures![0],
            enhanced_url: scenario.playbackFixtureMap?.section ?? scenario.playbackFixtures![1],
            playback_note: scenario.playbackNote ?? '',
          };
        }
        if (scenario.playbackFixtureMap) {
          const map = scenario.playbackFixtureMap;
          return {
            original_path: '',
            enhanced_path: '',
            original_url: map.original,
            enhanced_url: args.resultId ? (map[args.resultId] ?? '') : '',
            playback_note: scenario.playbackNote ?? '',
          };
        }
        const fixtureOf = (jobId: string) =>
          scenario.playbackFixtures![jobId === 'video-60' ? 1 : jobId === 'video-part' ? 2 : 0];
        if (scenario.videoPartial || scenario.videoResultSeconds !== undefined)
          return {
            original_path: '',
            enhanced_path: '',
            original_url: fixtureOf(''),
            enhanced_url: args.resultId ? fixtureOf(args.resultId) : '',
            playback_note: scenario.playbackNote ?? '',
          };
        if (scenario.videoSource && !args.resultId)
          return {
            original_path: '',
            enhanced_path: '',
            original_url: scenario.playbackFixtures![0],
            enhanced_url: '',
            playback_note: '',
          };
        throw new Error('No video playback fixture for this request');
      }
      case 'cancel_video_comparison':
        return null;
      case 'request_compare':
        snapshot.runtime.compare = {
          generation: ++compareGeneration,
          slots: compareSlots(args.picks),
        };
        return compareGeneration;
      case 'set_compare_menu_mode':
        return null;
      case 'request_preview_regions': {
        if (!snapshot.engine?.features?.includes('preview_regions')) return null;
        const regions = (args.regions ?? {}) as Record<string, Json | null>;
        snapshot.runtime.preview_original = regions.original
          ? {
              media_id: args.mediaId,
              region: {
                bounds: regions.original,
                data_url: picture(
                  190,
                  regions.original.target_width,
                  regions.original.target_height,
                ),
              },
            }
          : { media_id: '', region: null };
        const pair = snapshot.runtime.comparison_pair;
        if (pair && pair.media_id === args.mediaId && pair.generation === args.generation) {
          pair.showing.region = regions.showing
            ? {
                bounds: regions.showing,
                data_url: picture(30, regions.showing.target_width, regions.showing.target_height),
              }
            : null;
          pair.against.region = regions.against
            ? {
                bounds: regions.against,
                data_url: picture(60, regions.against.target_width, regions.against.target_height),
              }
            : null;
        }
        emit('state-changed', null);
        return null;
      }
      case 'note_preview_crop':
        return null;
      case 'clear_preview_regions': {
        snapshot.runtime.preview_original = { media_id: '', region: null };
        if (snapshot.runtime.comparison_pair) {
          snapshot.runtime.comparison_pair.showing.region = null;
          snapshot.runtime.comparison_pair.against.region = null;
        }
        emit('state-changed', null);
        return null;
      }
      case 'request_patch_preview': {
        if (!snapshot.runtime.patches) return null;
        if (scenario.patch?.reject) throw scenario.patch.reject;
        const slot = args.slot as string;
        const patches = snapshot.runtime.patches;
        stopPatch(slot);
        const run = patchRuns[slot];
        const setting = snapshot.settings.preview_patch ?? 'auto';
        let effectiveInput = args.input ?? {};
        if (args.alternative) {
          if (args.replace || slot !== 'b') {
            throw 'The suggested plan is previewed in slot B, on its own.';
          }
          const altPlan = autopilotPlan();
          const selectedAlternative = altPlan?.alternatives?.find(
            (entry: Json) => entry.plan_id === args.alternative,
          );
          const altOffers: string[] = Array.isArray(args.alternativeOffers)
            ? args.alternativeOffers
            : [];
          if (
            !altPlan ||
            (altPlan.plan_id !== args.alternative && !selectedAlternative) ||
            altPlan.media_id !== args.mediaId ||
            (!['suggest', 'matches'].includes(altPlan.state) && altOffers.length === 0) ||
            (!altPlan.change && !selectedAlternative && altOffers.length === 0)
          ) {
            throw 'The photo or the settings changed.';
          }
          const FIX_ORDER = ['jpeg', 'noise', 'blur', 'colour'];
          const next = structuredClone(effectiveInput);
          const stages: Json[] = (next.fix_stages ??= []);
          const change = selectedAlternative?.change ?? altPlan.change ?? {};
          if (change.upscaler_model_id) next.model_id = change.upscaler_model_id;
          if (change.output_scale !== undefined) next.output_scale = change.output_scale;
          if (selectedAlternative?.generative) {
            next.task = 'upscale';
            next.primary_params = {
              ...(next.primary_params ?? {}),
              creativity: selectedAlternative.generative.creativity === 'balanced' ? 4 : 0,
            };
          }
          if (change.fix && change.model_id) {
            const existing = stages.find((stage: Json) => stage.fix === change.fix);
            const params = change.strength < 1 - 0.005 ? { strength: change.strength } : undefined;
            if (existing) {
              existing.model_id = change.model_id;
              if (params) existing.params = { ...(existing.params ?? {}), ...params };
              else if (existing.params) delete existing.params.strength;
            } else {
              const rank = FIX_ORDER.indexOf(change.fix);
              const at = stages.findIndex((stage: Json) => FIX_ORDER.indexOf(stage.fix) > rank);
              const stage: Json = { fix: change.fix, model_id: change.model_id };
              if (params) stage.params = params;
              stages.splice(at < 0 ? stages.length : at, 0, stage);
            }
          }
          for (const offerStep of altOffers) {
            if (offerStep === 'colour' && !stages.some((stage: Json) => stage.fix === 'colour')) {
              stages.push({ fix: 'colour', model_id: 'ddcolor' });
            } else if (offerStep === 'repair' || offerStep === 'dereflect') {
              const steps: Json[] = (next.step_stages ??= []);
              if (!steps.some((stage: Json) => stage.step === offerStep)) {
                steps.push({ step: offerStep });
              }
            }
          }
          if (next.task === 'denoise' && !selectedAlternative?.generative) {
            next.model_id = stages.at(-1)?.model_id ?? '';
          }
          effectiveInput = next;
        }
        const scale = Math.max(1, effectiveInput.output_scale ?? 1);
        const media = snapshot.media.find((item: Json) => item.id === args.mediaId);
        const hasPatchRemove = Boolean(snapshot.engine?.features?.includes('patch_remove'));
        const plan = patchSteps(effectiveInput, args.replace ?? null, slot, args.stageLimit, media);
        const methods = plan.map((item) => item.method as string | undefined);
        const miganInstalled = Boolean(
          snapshot.catalog?.models?.some(
            (model: Json) => model.model_id === 'migan' && model.installed,
          ),
        );
        const before = patches[slot];
        const samePlace =
          before?.media_id === args.mediaId &&
          before?.region?.x === args.region.x &&
          before?.region?.y === args.region.y;
        const runs = setting !== 'off' && (setting !== 'manual' || args.force);
        const steps = plan.map(({ method: _method, ...step }, index) => {
          const old = before?.steps?.[index];
          // Low light mixed again keeps its picture while it runs, as the host does
          // (request_checked in patch_preview.rs): the analysis is kept, the strength is new.
          const remixed =
            runs &&
            samePlace &&
            step.kind === 'lowlight' &&
            old?.kind === 'lowlight' &&
            old.model_id === step.model_id &&
            old.url &&
            ['done', 'running'].includes(old.state);
          // The host keeps the last picture of a step that is still to run (same photo, place and
          // step, and not for a slider's request): the window shows it dashed until the new one
          // lands (patch_preview.rs, request_checked).
          const kept =
            samePlace &&
            (args.stageLimit === null || args.stageLimit === undefined) &&
            old?.url &&
            old.kind === step.kind &&
            old.fix === step.fix &&
            old.model_id === step.model_id
              ? { url: old.url, width: old.width, height: old.height, seconds: old.seconds }
              : { url: '', width: 0, height: 0, seconds: 0 };
          return remixed
            ? { ...old, ...step, state: 'running' }
            : {
                ...step,
                state:
                  scenario.patch?.missing === index ||
                  (scenario.concurrentDownloads &&
                    snapshot.catalog.models.some(
                      (model: Json) => model.model_id === step.model_id && !model.installed,
                    )) ||
                  (step.kind === 'remove' &&
                    hasPatchRemove &&
                    step.model_id === 'migan' &&
                    !miganInstalled) ||
                  (args.alternative &&
                    snapshot.catalog.models.some(
                      (model: Json) => model.model_id === step.model_id && !model.installed,
                    )) ||
                  (step.kind === 'upscale' &&
                    isBundle(step.model_id) &&
                    !bundleInstalled(step.model_id)) ||
                  // The host reports a step whose model is not on the disk as missing.
                  (step.kind === 'dereflect' &&
                    !snapshot.edit.step_models?.some(
                      (model: Json) => model.model_id === step.model_id && model.installed,
                    ))
                    ? 'missing'
                    : 'waiting',
                ...kept,
                note: '',
              };
        });
        const base = {
          media_id: args.mediaId,
          region: args.region,
          estimate_seconds: 0,
          error: '',
          steps,
        };
        if (setting === 'off') return null;
        // Reflections never runs by itself under Automatic (request_checked in patch_preview.rs):
        // a tile takes about 12 s. The button carries a time only once this computer has one.
        const holdsForClick =
          !args.force &&
          setting === 'auto' &&
          steps.some((step) => step.kind === 'dereflect' && step.state !== 'missing');
        const removeIndex = steps.findIndex((step: Json) => step.kind === 'remove');
        const removeHolds =
          hasPatchRemove &&
          !args.force &&
          setting === 'auto' &&
          removeIndex >= 0 &&
          steps[removeIndex].state !== 'missing' &&
          methods[removeIndex] !== 'generative' &&
          scenario.patch?.removeSeconds !== undefined &&
          (scenario.patch.removeSeconds === 0 || scenario.patch.removeSeconds > 5);
        // A photo bundle loads 4 to 8 GB and runs tiles of its own: Automatic waits for a click
        // until this computer has timed it, then lets the 5 s rule decide.
        const bundleStep = steps.find(
          (step: Json) =>
            step.kind === 'upscale' && isBundle(step.model_id) && step.state !== 'missing',
        );
        const bundleKey = bundleStep ? `${bundleStep.model_id}@x${scale}` : '';
        const bundleSeconds = scenario.patch?.bundleTileSeconds ?? 9;
        const bundleHolds =
          !args.force &&
          setting === 'auto' &&
          Boolean(bundleStep) &&
          (!timedBundles.has(bundleKey) || bundleSeconds * bundleTiles(scale) > 5);
        if (bundleHolds) {
          patches[slot] = {
            ...base,
            state: 'stale',
            estimate_seconds: timedBundles.has(bundleKey) ? bundleSeconds * bundleTiles(scale) : 0,
          };
          emit('state-changed', null);
          return null;
        }
        if (removeHolds) {
          patches[slot] = {
            ...base,
            state: 'stale',
            estimate_seconds: scenario.patch?.removeSeconds ?? 0,
          };
          emit('state-changed', null);
          return null;
        }
        if (holdsForClick) {
          patches[slot] = {
            ...base,
            state: 'stale',
            estimate_seconds: scenario.patch?.reflectionSeconds ?? 0,
          };
          emit('state-changed', null);
          return null;
        }
        if (setting === 'manual' && !args.force) {
          patches[slot] = { ...base, state: 'stale', estimate_seconds: 12 };
          emit('state-changed', null);
          return null;
        }
        patches[slot] = { ...base, state: 'running' };
        emit('state-changed', null);
        const delay = scenario.patch?.delayMs ?? 0;
        const later = (ms: number, work: () => void) => {
          patchTimers[slot].push(
            setTimeout(() => {
              if (patchRuns[slot] === run) work();
            }, ms),
          );
        };
        let clock = 0;
        for (const [index, step] of steps.entries()) {
          // The host stops at the first step whose model is missing.
          if (step.state === 'missing') break;
          const removeWindows = step.kind === 'remove' ? (scenario.patch?.removeWindows ?? 0) : 0;
          later(clock, () => {
            step.state = 'running';
            if (removeWindows > 1) {
              step.done = 2;
              step.total = removeWindows;
            }
            emit('state-changed', null);
          });
          clock += delay;
          if (step.kind === 'remove' && (!hasPatchRemove || methods[index] === 'generative')) {
            const note = hasPatchRemove
              ? 'The Generative fill shows in the result, not in the preview.'
              : 'Remove objects shows in the result, not in the preview patch.';
            later(clock, () => {
              step.state = 'skipped';
              step.note = note;
              step.done = 0;
              step.total = 0;
              emit('state-changed', null);
            });
            continue;
          }
          if (step.kind === 'remove_background') {
            // The engine skips a step that changes transparency (patch_preview.py ALPHA_NOTE).
            later(clock, () => {
              step.state = 'skipped';
              step.note = 'This step changes transparency, which the preview patch cannot show.';
              emit('state-changed', null);
            });
            continue;
          }
          later(clock, () => {
            const upscaled = step.kind === 'upscale' ? scale : 1;
            step.state = 'done';
            step.width = args.region.width * upscaled;
            step.height = args.region.height * upscaled;
            step.seconds = 1 + index;
            step.done = 0;
            step.total = 0;
            if (step.kind === 'remove' && scenario.patch?.removeNote) {
              step.note = scenario.patch.removeNote;
            }
            step.url = picture(step.hue ?? 40 + 50 * index, step.width, step.height);
            emit('state-changed', null);
          });
        }
        later(clock, () => {
          if (bundleKey) timedBundles.add(bundleKey);
          if (scenario.patch?.fail) {
            patches[slot].state = 'failed';
            patches[slot].error = scenario.patch.fail;
          } else {
            patches[slot].state = 'ready';
          }
          emit('state-changed', null);
        });
        return null;
      }
      case 'start_jobs': {
        if (scenario.failStart) {
          throw new Error(scenario.failStart);
        }
        const askFolder = (args.input as Json | undefined)?.ask_output_directory;
        if (askFolder) {
          snapshot.settings.output_directory = askFolder;
          snapshot.runtime.active_ask_output_directory = askFolder;
        }
        stopSpeedProbe();
        const range = (args.input as Json | undefined)?.video_range as
          { start_frame: number; end_frame: number } | undefined;
        if (scenario.sectionRun && range) {
          const total = range.end_frame - range.start_frame;
          const id = `job-section-${++sectionJobs}`;
          Object.assign(snapshot.runtime, {
            active_job_id: id,
            status_title: 'Enhancing video',
            progress: 0,
            frames_processed: 0,
            total_frames: total,
            estimated_remaining_seconds: 12,
          });
          snapshot.jobs = [
            {
              id,
              media_id: 'video-1',
              media_name: 'Alpine lake.mp4',
              media_kind: 'video',
              status: 'running',
              progress: 0,
              elapsed_seconds: 0,
              output_path: '',
              error: '',
              created_at: 1794160000 + sectionJobs,
              section_clip: true,
              section: true,
            },
            ...snapshot.jobs,
          ];
          let done = 0;
          const timer = setInterval(() => {
            const job = snapshot.jobs.find((entry: Json) => entry.id === id);
            const end = (status: string) => {
              clearInterval(timer);
              job.status = status;
              snapshot.runtime.active_job_id = '';
              snapshot.runtime.status_title = status === 'completed' ? 'Complete' : 'Cancelled';
              snapshot.runtime.progress = 0;
              snapshot.runtime.frames_processed = 0;
              snapshot.runtime.total_frames = 0;
              snapshot.runtime.estimated_remaining_seconds = 0;
              emit('state-changed', null);
            };
            if (!job) return clearInterval(timer);
            if (job.status === 'cancelling') return end('cancelled');
            if (scenario.sectionRun?.hold) return;
            done = Math.min(total, done + Math.ceil(total / 4));
            snapshot.runtime.frames_processed = done;
            snapshot.runtime.progress = (done / total) * 100;
            snapshot.runtime.estimated_remaining_seconds = Math.max(0, 12 - done / 10);
            if (done < total) return emit('state-changed', null);
            if (scenario.sectionRun?.fail) {
              job.error = scenario.sectionRun.fail;
              return end('failed');
            }
            job.output_path = `/fixture/sections/${id}.mp4`;
            end('completed');
          }, 200);
          emit('state-changed', null);
          return null;
        }
        // A start while jobs run (or explicit C11 append) appends one waiting job per picture, behind the others.
        const inputForAppend = (args.input ?? {}) as Json;
        if (snapshot.runtime.active_job_id && (inputForAppend.append || !scenario.startRuns)) {
          const input = (args.input ?? {}) as Json;
          const { media_ids: pictures = [], output_directory: _folder, ...recipe } = input;
          const key = JSON.stringify(recipe);
          // The host refuses a job that equals a waiting or running one apart from ids.
          for (const id of pictures as string[]) {
            if (
              snapshot.jobs.some(
                (job: Json) =>
                  job.media_id === id &&
                  ['queued', 'starting', 'running'].includes(job.status) &&
                  job.request_key === key,
              )
            ) {
              throw 'This file is already in the queue with these settings.';
            }
          }
          const maxPosition = snapshot.jobs.reduce(
            (max: number, job: Json) =>
              Math.max(max, typeof job.queue_position === 'number' ? job.queue_position : 0),
            snapshot.jobs.length,
          );
          const added = (pictures as string[]).map((id, idx) => {
            const media = snapshot.media.find((item: Json) => item.id === id);
            return {
              id: `job-queued-${++appended}`,
              media_id: id,
              media_name: media?.name ?? id,
              media_kind: media?.kind ?? 'image',
              status: 'queued',
              progress: 0,
              elapsed_seconds: 0,
              output_path: '',
              error: '',
              created_at: 1794160000 + appended,
              queue_position: maxPosition + idx + 1,
              kind:
                media?.kind === 'video'
                  ? 'video'
                  : input.task === 'denoise'
                    ? 'restore'
                    : 'upscale',
              label:
                media?.kind === 'video'
                  ? 'Video'
                  : input.task === 'denoise'
                    ? 'Restore'
                    : input.output_scale >= 2
                      ? `Upscale ${input.output_scale}×`
                      : 'Upscale',
              request_key: key,
            };
          });
          snapshot.jobs = [...added.reverse(), ...snapshot.jobs];
          emit('state-changed', null);
          return null;
        }
        if (!scenario.startRuns) return null;
        // The host cancels running patches and marks both slots busy when it dispatches a job.
        for (const slot of ['a', 'b']) {
          stopPatch(slot);
          if (snapshot.runtime.patches) {
            snapshot.runtime.patches[slot] = { ...idlePatch(), state: 'busy' };
          }
        }
        const startInput = (args.input ?? {}) as Json;
        const requestedIds = Array.isArray(startInput.media_ids)
          ? (startInput.media_ids as string[])
          : ['photo-1'];
        const format = String(
          startInput.output_format ?? snapshot.settings.output_format ?? 'png',
        ).toLowerCase();
        const limit =
          format === 'webp' ? 16383 : format === 'jpg' || format === 'jpeg' ? 65500 : 65535;
        const limitSentence =
          format === 'webp'
            ? 'A WebP image holds at most 16383 pixels on a side.'
            : format === 'jpg' || format === 'jpeg'
              ? 'A JPEG image holds at most 65500 pixels on a side.'
              : '';
        const runnable: Json[] = [];
        for (const id of requestedIds) {
          const item = snapshot.media.find((entry: Json) => entry.id === id);
          if (!item) continue;
          delete item.skip_reason;
          const scale =
            startInput.task === 'denoise'
              ? 1
              : Number(item.own_settings?.output_scale ?? startInput.output_scale ?? 1);
          if (
            item.kind === 'image' &&
            limitSentence &&
            Math.max(Number(item.width) * scale, Number(item.height) * scale) > limit
          ) {
            item.skip_reason = limitSentence;
            continue;
          }
          runnable.push(item);
        }
        if (runnable.length === 0) {
          throw new Error(limitSentence || 'Nothing to run.');
        }
        snapshot.runtime.active_job_id = `job-${runnable[0].id}`;
        snapshot.runtime.status_title = 'Processing';
        snapshot.runtime.progress = 10;
        snapshot.jobs = runnable.map((item: Json, idx: number) => ({
          id: `job-${item.id}`,
          media_id: item.id,
          media_name: item.name,
          media_kind: item.kind,
          status: idx === 0 ? 'running' : 'queued',
          progress: idx === 0 ? 10 : 0,
          elapsed_seconds: 0,
          output_path: '',
          error: '',
          created_at: 1794160000 + idx,
        }));
        emit('state-changed', null);
        return null;
      }
      case 'cancel_patch_preview': {
        stopPatch(args.slot);
        if (snapshot.runtime.patches) snapshot.runtime.patches[args.slot] = idlePatch();
        emit('state-changed', null);
        return null;
      }
      case 'choose_edit_references': {
        const picked = (answers.choose_edit_references ??
          scenario.editReferences?.picked ??
          []) as string[];
        const maxRefs = Math.max(
          0,
          ...snapshot.edit.models.map((m: Json) => Number(m.max_references ?? 0)),
        );
        for (const path of picked) {
          if (snapshot.edit.references.length >= maxRefs) break;
          if ([...refPaths.values()].includes(path)) continue;
          snapshot.edit.references.push(
            makeRef(path, { preview_data_url: snapshot.media[0]?.preview_data_url ?? '' }),
          );
        }
        emit('state-changed', null);
        return null;
      }
      case 'add_edit_references': {
        const maxRefs = Math.max(
          0,
          ...snapshot.edit.models.map((m: Json) => Number(m.max_references ?? 0)),
        );
        let added = 0;
        let skipped = 0;
        for (const path of args.paths as string[]) {
          if (snapshot.edit.references.length >= maxRefs || [...refPaths.values()].includes(path)) {
            skipped += 1;
            continue;
          }
          snapshot.edit.references.push(
            makeRef(path, { preview_data_url: snapshot.media[0]?.preview_data_url ?? '' }),
          );
          added += 1;
        }
        emit('state-changed', null);
        return { added, skipped };
      }
      case 'remove_edit_references': {
        const drop = new Set(args.ids as string[]);
        for (const id of drop) refPaths.delete(id);
        snapshot.edit.references = snapshot.edit.references.filter(
          (entry: Json) => !drop.has(entry.id),
        );
        emit('state-changed', null);
        return null;
      }
      case 'add_media': {
        const known = new Set(snapshot.media.map((media: Json) => media.path));
        const ids: string[] = [];
        let next = snapshot.media.length;
        for (const path of args.paths as string[]) {
          const existing = snapshot.media.find((media: Json) => media.path === path);
          if (existing) {
            ids.push(existing.id);
            continue;
          }
          if (known.has(path)) continue;
          const media = photo(++next);
          Object.assign(media, {
            path,
            beside_folder: parentFolder(path),
            name: path.split('/').pop(),
            selected: next === 1,
          });
          snapshot.media.push(media);
          ids.push(media.id);
        }
        emit('state-changed', null);
        return { ids, skipped: [], skipped_message: '', skipped_detail: '' };
      }
      case 'add_folder': {
        const folder = String(args.folder ?? scenario.folderQuestion?.folder ?? '/fixture/frames');
        const base = folder.split('/').pop() ?? '';
        const looksLikeFile =
          folder !== scenario.folderQuestion?.folder &&
          folder !== scenario.folderPick?.path &&
          /\.[a-z0-9]{1,5}$/i.test(base);
        if (looksLikeFile) {
          throw 'selected path is not a directory';
        }
        const mode = snapshot.settings.folder_frames ?? 'ask';
        if (scenario.folderQuestion && mode === 'ask') {
          return {
            question: 'sequence',
            count: scenario.folderQuestion.count,
            first: scenario.folderQuestion.first,
            last: scenario.folderQuestion.last,
            folder,
          };
        }
        const targetMode = scenario.folderQuestion && mode === 'sequence' ? 'sequence' : 'photos';
        if (targetMode === 'sequence') {
          const seq = {
            ...photo(snapshot.media.length + 1),
            id: `seq-${snapshot.media.length + 1}`,
            path: folder,
            name: folder.split('/').pop() || 'Sequence',
            kind: 'video',
            image_sequence: true,
            sequence_fps: null,
            fps: 24,
            frame_count: scenario.folderQuestion?.count ?? 24,
            duration_seconds: (scenario.folderQuestion?.count ?? 24) / 24,
          };
          snapshot.media.push(seq);
          emit('state-changed', null);
          return { media_ids: [seq.id], mode: 'sequence', results_left_out: 0 };
        }
        const paths = scenario.folderQuestion?.paths ?? scenario.folderPick?.paths ?? [];
        const addedIds: string[] = [];
        for (const p of paths) {
          const item = photo(snapshot.media.length + 1);
          Object.assign(item, {
            path: p,
            beside_folder: parentFolder(p),
            name: p.split('/').pop(),
          });
          snapshot.media.push(item);
          addedIds.push(item.id);
        }
        emit('state-changed', null);
        return {
          media_ids: addedIds,
          mode: 'photos',
          results_left_out:
            scenario.folderQuestion?.resultsLeftOut ?? scenario.folderPick?.resultsLeftOut ?? 0,
          ...((snapshot.settings.output_location ?? 'folder') === 'folder' &&
          !snapshot.runtime.active_job_id
            ? { output_directory: `${folder}/LocalSR Results` }
            : {}),
        };
      }
      case 'add_folder_as': {
        const folder = String(args.folder ?? scenario.folderQuestion?.folder ?? '/fixture/frames');
        const mode = args.mode === 'sequence' ? 'sequence' : 'photos';
        if (args.remember) snapshot.settings.folder_frames = mode;
        if (mode === 'sequence') {
          const seq = {
            ...photo(snapshot.media.length + 1),
            id: `seq-${snapshot.media.length + 1}`,
            path: folder,
            name: folder.split('/').pop() || 'Sequence',
            kind: 'video',
            image_sequence: true,
            sequence_fps: null,
            fps: 24,
            frame_count: scenario.folderQuestion?.count ?? 24,
            duration_seconds: (scenario.folderQuestion?.count ?? 24) / 24,
          };
          snapshot.media.push(seq);
          emit('state-changed', null);
          return { media_ids: [seq.id], mode: 'sequence', results_left_out: 0 };
        }
        const paths = scenario.folderQuestion?.paths ?? scenario.folderPick?.paths ?? [];
        const addedIds: string[] = [];
        for (const p of paths) {
          const item = photo(snapshot.media.length + 1);
          Object.assign(item, {
            path: p,
            beside_folder: parentFolder(p),
            name: p.split('/').pop(),
          });
          snapshot.media.push(item);
          addedIds.push(item.id);
        }
        emit('state-changed', null);
        return {
          media_ids: addedIds,
          mode: 'photos',
          results_left_out:
            scenario.folderQuestion?.resultsLeftOut ?? scenario.folderPick?.resultsLeftOut ?? 0,
          ...((snapshot.settings.output_location ?? 'folder') === 'folder' &&
          !snapshot.runtime.active_job_id
            ? { output_directory: `${folder}/LocalSR Results` }
            : {}),
        };
      }
      case 'set_media_settings': {
        const media = snapshot.media.find((item: Json) => item.id === args.mediaId);
        if (!media) throw new Error('that photo is no longer in the queue');
        media.own_settings = args.settings ? structuredClone(args.settings) : null;
        emit('state-changed', null);
        return null;
      }
      case 'reorder_queue': {
        const wanted = Array.isArray(args.jobIds) ? (args.jobIds as string[]) : [];
        const waiting = snapshot.jobs.filter((job: Json) => job.status === 'queued');
        const byId = new Map(waiting.map((job: Json) => [String(job.id), job]));
        const reordered = wanted
          .map((id) => byId.get(id))
          .filter((job): job is Json => Boolean(job));
        for (const job of waiting) {
          if (!wanted.includes(String(job.id))) reordered.push(job);
        }
        reordered.forEach((job, idx) => {
          job.queue_position = idx + 1;
        });
        const rest = snapshot.jobs.filter((job: Json) => job.status !== 'queued');
        snapshot.jobs = [...reordered.slice().reverse(), ...rest];
        emit('state-changed', null);
        return reordered.map((job) => String(job.id));
      }
      case 'remove_queued': {
        const target = snapshot.jobs.find((job: Json) => job.id === args.jobId);
        if (!target || target.status !== 'queued') {
          throw new Error('Only a waiting job can be removed from the queue.');
        }
        snapshot.jobs = snapshot.jobs.filter((job: Json) => job.id !== args.jobId);
        emit('state-changed', null);
        return null;
      }
      case 'remove_media':
        snapshot.media = snapshot.media.filter((media: Json) => media.id !== args.id);
        if (snapshot.runtime.last_steps?.media_id === args.id) snapshot.runtime.last_steps = null;
        return null;
      case 'use_result_as_input': {
        const path = String(args.path);
        let media = snapshot.media.find((item: Json) => item.path === path);
        if (!media) {
          media = photo(snapshot.media.length + 1);
          Object.assign(media, {
            path,
            beside_folder: parentFolder(path),
            name: path.split('/').pop(),
          });
          snapshot.media.push(media);
        }
        for (const item of snapshot.media) item.selected = item.id === media.id;
        return media.id;
      }
      case 'save_result_as': {
        if (scenario.saveAs && scenario.saveAs.delayMs) {
          await new Promise((resolve) => setTimeout(resolve, scenario.saveAs?.delayMs));
        }
        if (scenario.saveAs === null) return null;
        if (scenario.saveAs?.fail) throw new Error(scenario.saveAs.fail);
        return { name: scenario.saveAs?.name ?? 'Cliffs at dusk.png' };
      }
      case 'reveal_saved_copy':
        return null;
      case 'select_media':
        for (const media of snapshot.media) media.selected = media.id === args.id;
        return null;
      case 'get_step_strokes':
        return structuredClone(stepStrokes[`${args.step}|${args.mediaId}`] ?? []);
      case 'set_step_strokes': {
        const media = snapshot.media.find((item: Json) => item.id === args.mediaId);
        if (!media) throw new Error('that photo is no longer in the queue');
        stepStrokes[`${args.step}|${args.mediaId}`] = structuredClone(args.strokes);
        if (args.step === 'repair' || args.step === 'remove') {
          media[`${args.step}_marks`] = paintMarks(args.strokes);
          media[`${args.step}_rev`] = (media[`${args.step}_rev`] ?? 0) + 1;
          if (args.step === 'remove' && paintMarks(args.strokes) === 0) {
            media.remove_generative = null;
          }
        } else {
          // The area of any other step (or text edit mask): its active stroke count, listed only above zero.
          const count =
            args.step === 'text'
              ? (args.strokes as Json[]).filter((stroke) => stroke.mode !== 'erase').length
              : paintMarks(args.strokes);
          const areas = { ...(media.step_areas ?? {}) };
          if (count > 0) areas[String(args.step)] = count;
          else delete areas[String(args.step)];
          media.step_areas = areas;
        }
        emit('state-changed', null);
        return null;
      }
      case 'clear_results':
        snapshot.runtime.last_steps = null;
        return null;
      case 'hide_result':
        hiddenResultIds.add(String(args.jobId ?? ''));
        if (snapshot.runtime.last_steps?.job_id === args.jobId) snapshot.runtime.last_steps = null;
        emit('state-changed', null);
        return null;
      case 'trash_result': {
        const jobId = String(args.jobId ?? '');
        if (scenario.trash?.fail) throw new Error(scenario.trash.fail);
        if (scenario.trash?.missingIds?.includes(jobId)) return { code: 'missing' };
        if (scenario.trash?.blockedIds?.includes(jobId)) return { code: 'blocked' };
        const code = scenario.trash?.code ?? 'moved';
        if (code === 'moved') {
          hiddenResultIds.add(jobId);
          if (snapshot.runtime.last_steps?.job_id === jobId) snapshot.runtime.last_steps = null;
          emit('state-changed', null);
        }
        return { code };
      }
      case 'trash_all_results': {
        if (scenario.trash?.fail) throw new Error(scenario.trash.fail);
        if (scenario.trash?.all) {
          return {
            moved: scenario.trash.all.moved ?? 0,
            stayed: scenario.trash.all.stayed ?? 0,
          };
        }
        const requestedIds = Array.isArray(args.jobIds)
          ? new Set((args.jobIds as unknown[]).map((id) => String(id)))
          : null;
        let moved = 0;
        let stayed = 0;
        for (const group of histories()) {
          for (const item of group.results as Json[]) {
            const id = String(item.job_id);
            if (requestedIds && !requestedIds.has(id)) continue;
            if (
              scenario.trash?.missingIds?.includes(id) ||
              scenario.trash?.blockedIds?.includes(id)
            ) {
              stayed += 1;
            } else {
              hiddenResultIds.add(id);
              moved += 1;
            }
          }
        }
        if (moved > 0) emit('state-changed', null);
        return { moved, stayed };
      }
      case 'clear_media':
        snapshot.media = [];
        snapshot.runtime.last_steps = null;
        return null;
      case 'choose_media_files':
        return [];
      case 'choose_media_folder':
        return scenario.folderPick?.path ?? scenario.folderQuestion?.folder ?? null;
      case 'scan_media_folder': {
        const folder = scenario.folderPick;
        if (!folder) return args.withDetails ? { paths: [], results_left_out: 0 } : [];
        if (!args.withDetails) return folder.paths;
        return {
          paths: folder.paths,
          results_left_out: folder.resultsLeftOut ?? 0,
          ...((snapshot.settings.output_location ?? 'folder') === 'folder' &&
          !snapshot.runtime.active_job_id
            ? { output_directory: `${folder.path}/LocalSR Results` }
            : {}),
        };
      }
      case 'choose_output_directory':
        return scenario.outputPick ?? null;
      case 'choose_custom_model':
      case 'start_benchmark':
        benchmarkEnabled = args.input?.model_speeds !== false;
        snapshot.runtime.active_job_id = 'benchmark-1';
        if (scenario.benchmarkWindow)
          snapshot.runtime.benchmark = {
            phase: 'quick',
            phases: [
              { id: 'quick', state: 'running' },
              { id: 'best', state: 'waiting' },
              { id: 'cleanup', state: 'waiting' },
              {
                id: 'model_speeds',
                state: args.input?.model_speeds === false ? 'skipped' : 'waiting',
              },
            ],
          };
        emit('state-changed', null);
        return null;
      case 'benchmark_plan':
        return scenario.benchmarkWindow?.plan ?? null;
      case 'speed_rows':
        return structuredClone(benchmarkRows);
      case 'benchmark_share_model_speeds':
        return structuredClone(benchmarkEnabled ? (scenario.benchmarkWindow?.shared ?? []) : []);
      case 'forget_speeds':
        benchmarkRows = benchmarkRows.map((row) => ({
          ...row,
          state: 'idle',
          estimate: {
            seconds: 10,
            low: 10,
            high: 10,
            source: 'catalog',
            measured_at: null,
            parts: [],
          },
        }));
        snapshot.runtime.speed_revision = (snapshot.runtime.speed_revision ?? 0) + 1;
        emit('state-changed', null);
        return null;
      case 'benchmark_leaderboard_configured':
        return Boolean(scenario.leaderboard);
      case 'fetch_benchmark_leaderboard':
        if (!scenario.leaderboard) throw { code: 'not_configured' };
        return boardAnswer();
      case 'submit_benchmark_leaderboard': {
        if (!scenario.leaderboard) throw { code: 'not_configured' };
        const sent = JSON.parse(String(args.body));
        const mine = {
          id: 'comm-mine',
          hardware_combo: sent.hardware_combo,
          suite_tier: sent.suite_tier,
          benchmark_version: sent.benchmark_version,
          hardware: {
            cpu: { name: sent.hardware.cpu.name },
            gpu: sent.hardware.gpu,
            npu: sent.hardware.npu && { name: sent.hardware.npu.name },
            ram_gb: sent.hardware.ram_gb,
            unified_memory: sent.hardware.unified_memory,
            os: sent.hardware.os,
          },
          scores: sent.scores,
          runs: 1,
          min_overall: sent.scores.overall,
          max_overall: sent.scores.overall,
          app_version: sent.app_version,
        };
        board.push(mine);
        board.sort((a: Json, b: Json) => b.scores.overall - a.scores.overall);
        const rank =
          1 + board.filter((entry: Json) => entry.scores.overall > mine.scores.overall).length;
        return {
          status: 'uploaded',
          message: 'Thanks. Your result is on the leaderboard.',
          rank,
          percentile: 50,
          total_entries: board.length,
          leaderboard_url: 'https://leaderboard.localsr.com/',
          entries: structuredClone(board),
        };
      }
      case 'open_leaderboard_page':
        return null;
      case 'open_result':
      case 'reveal_result':
      case 'open_privacy_page':
      case 'open_user_guide':
      case 'open_download_page':
      case 'open_licences_page':
      case 'open_source_page':
      case 'open_release_notes_page': {
        if (scenario.openNoHandler) {
          const fallbackUrl: Record<string, string> = {
            open_privacy_page: 'https://localsr.com/privacy/',
            open_user_guide: 'https://localsr.com/guide/',
            open_download_page: 'https://localsr.com/download/',
            open_licences_page:
              'https://github.com/HerRei/local-upscale/blob/main/THIRD_PARTY_NOTICES.md',
            open_source_page: 'https://github.com/HerRei/local-upscale',
            open_release_notes_page: 'https://localsr.com/release-notes/#release-v0.8.0-beta',
          };
          throw {
            code: 'no_handler',
            path_or_url: String(
              args.path ?? args.url ?? fallbackUrl[command] ?? 'https://localsr.com/privacy/',
            ),
          };
        }
        return null;
      }
      case 'choose_benchmark_export':
      case 'choose_external_ffmpeg':
      case 'choose_edit_runtime':
      case 'choose_edit_model_file':
        return null;
      case 'check_external_ffmpeg':
        return {
          ok: true,
          path: String(args.path ?? ''),
          version: '7.1',
          h264: true,
          hevc: true,
          prores: true,
          error: '',
        };
      case 'preview_output_name':
        return previewOutputName(String(args.pattern ?? ''), args.mediaId ?? null);
      case 'save_custom_edit_model':
        return null;
      case 'take_launch_intents':
        return [];
      case 'diagnostic_summary':
        return (
          scenario.diagnosticSummary ??
          JSON.stringify({ platform: 'macos', app_version: '0.4.0-beta' }, null, 2)
        );
      case 'model_times': {
        if (!scenario.modelTimesDefault) return scenario.modelTimes ?? [];
        const supplied = new Map((scenario.modelTimes ?? []).map((row) => [row.model_id, row]));
        return [
          ...snapshot.catalog.models,
          ...snapshot.catalog.video_models,
          ...(snapshot.catalog.photo_models ?? []),
          ...(snapshot.catalog.interpolation_models ?? []),
          ...(snapshot.edit.models ?? []),
        ].map(
          (entry: Json) =>
            supplied.get(entry.model_id) ?? {
              model_id: entry.model_id,
              estimate: scenario.modelTimesDefault,
            },
        );
      }
      case 'start_model_trials': {
        stopSpeedProbe();
        const media = snapshot.media.find((entry: Json) => entry.id === args.mediaId);
        const jobs = ((args.modelIds as string[]) ?? []).map((modelId, index) => ({
          id: `trial-${index + 1}`,
          media_id: args.mediaId,
          media_name: media?.name ?? '',
          media_kind: 'image',
          model_id: modelId,
          status: index === 0 ? 'running' : 'queued',
          progress: 0,
          elapsed_seconds: 0,
          output_path: '',
          error: '',
          created_at: Date.now() + index,
        }));
        snapshot.jobs = [...jobs.reverse(), ...snapshot.jobs];
        snapshot.runtime.active_job_id = jobs.at(-1)?.id ?? '';
        emit('state-changed', null);
        return jobs.map((job) => job.id).reverse();
      }
      case 'improve_estimate': {
        const models = scenario.speedProbe?.models ?? [];
        const id = `speed-probe-${++probeSequence}`;
        snapshot.runtime.active_job_id = id;
        snapshot.runtime.speed_probe = {
          state: models.length ? 'running' : 'done',
          scope_key: id,
          done: 0,
          total: models.length,
          fraction: 0,
          current_model_id: models[0] ?? '',
          items: [
            ...models.map((model_id, index) => ({
              model_id,
              state: index === 0 ? 'running' : 'waiting',
            })),
            ...(scenario.speedProbe?.missing ?? []).map((model_id) => ({
              model_id,
              state: 'missing',
            })),
          ],
        };
        if (!models.length) {
          snapshot.runtime.active_job_id = '';
          snapshot.runtime.speed_revision = (snapshot.runtime.speed_revision ?? 0) + 1;
        }
        emit('state-changed', null);
        return id;
      }
      case 'cancel_improve_estimate':
        stopSpeedProbe();
        return null;
      case 'model_speeds':
        return {
          speeds: scenario.modelSpeeds?.speeds ?? [],
          runs: scenario.modelSpeeds?.runs ?? [],
        };
      case 'open_bug_report':
      case 'open_update_discover':
      case 'reveal_data_folder':
        return null;
      case 'skip_update':
        snapshot.settings.skipped_update_version = scenario.update;
        return {
          ...updateStatus(),
          configured: true,
          stage: 'available',
          version: scenario.update,
          skipped_version: scenario.update,
        };
      case 'update_status':
        return updateStatus();
      case 'check_update':
      case 'check_update_at_launch':
      case 'download_update':
        if (scenario.unreachableHosts) {
          const hosts = Array.isArray(scenario.unreachableHosts)
            ? scenario.unreachableHosts
            : scenario.unreachableHosts.hosts;
          const portable_url = Array.isArray(scenario.unreachableHosts)
            ? 'https://localsr.com/download'
            : (scenario.unreachableHosts.portableUrl ?? 'https://localsr.com/download');
          throw { code: 'unreachable', hosts, portable_url };
        }
        return command === 'download_update' ? null : updateStatus();
      case 'refresh_engine_catalog':
      case 'install_engine':
        if (scenario.unreachableHosts) {
          const hosts = Array.isArray(scenario.unreachableHosts)
            ? scenario.unreachableHosts
            : scenario.unreachableHosts.hosts;
          const portable_url = Array.isArray(scenario.unreachableHosts)
            ? 'https://localsr.com/download'
            : (scenario.unreachableHosts.portableUrl ?? 'https://localsr.com/download');
          throw { code: 'unreachable', hosts, portable_url };
        }
        return command === 'install_engine' ? null : structuredClone(snapshot.engines.catalog);
      case 'retry_engine':
        Object.assign(snapshot.runtime, {
          worker: 'starting',
          status_title: 'Starting engine',
          status_detail: 'The inference process is loading.',
          engine_retry: false,
        });
        emit('state-changed', null);
        return null;
      case 'retry_job_on_cpu':
      case 'retry_job':
      case 'retry_job_with': {
        const target = snapshot.jobs.find((job: Json) => job.id === args.jobId);
        if (target) {
          const next = {
            ...structuredClone(target),
            id: `job-retry-${++appended}`,
            status: 'queued',
            progress: 0,
            error: '',
            error_code: undefined,
            created_at: 1794160000 + appended,
          };
          snapshot.jobs = [next, ...snapshot.jobs];
          emit('state-changed', null);
        }
        return null;
      }
      case 'cancel_jobs': {
        if (
          scenario.benchmarkWindow &&
          String(snapshot.runtime.active_job_id).startsWith('benchmark-')
        ) {
          snapshot.runtime.active_job_id = '';
          snapshot.runtime.benchmark = undefined;
          emit('state-changed', null);
          return null;
        }
        for (const job of snapshot.jobs) {
          if (job.status === 'queued') job.status = 'cancelled';
          else if (job.id === snapshot.runtime.active_job_id) job.status = 'cancelling';
        }
        // A stopped edit has no finished part to save: the engine ends it at once.
        if (String(snapshot.runtime.active_job_id).startsWith('job-edit-')) {
          for (const job of snapshot.jobs)
            if (job.status === 'cancelling') job.status = 'cancelled';
          Object.assign(snapshot.runtime, {
            active_job_id: '',
            status_title: 'Cancelled',
            progress: 0,
          });
          emit('state-changed', null);
          return null;
        }
        if (snapshot.runtime.active_job_id) snapshot.runtime.status_title = 'Cancelling';
        emit('state-changed', null);
        return null;
      }
      case 'cancel_jobs_for_media': {
        for (const job of snapshot.jobs) {
          if (job.media_id !== args.mediaId) continue;
          if (job.status === 'queued') job.status = 'cancelled';
          else if (job.status === 'running' || job.status === 'starting') {
            job.status = 'cancelling';
            if (job.id === snapshot.runtime.active_job_id) {
              snapshot.runtime.status_title = 'Cancelling';
            }
          }
        }
        emit('state-changed', null);
        return null;
      }
      case 'diagnostic_summary':
        return 'Fixture host: no inference engine.';
      case 'devdiag_report':
        return null;
      case 'system_accent':
        return scenario.systemAccent ? structuredClone(scenario.systemAccent) : null;
      case 'download_model': {
        if (!scenario.concurrentDownloads) return null;
        const modelId = String(args.modelId ?? '');
        if (activeDownloads.some((item) => item.modelId === modelId)) {
          throw 'this model is already downloading';
        }
        const model = [
          ...snapshot.catalog.models,
          ...snapshot.catalog.video_models,
          ...(snapshot.catalog.photo_models ?? []),
          ...(snapshot.catalog.interpolation_models ?? []),
          ...(snapshot.catalog.audio_models ?? []),
          ...snapshot.edit.models,
          ...(snapshot.edit.addons ?? []),
          ...(snapshot.edit.step_models ?? []),
        ].find((m: Json) => m.model_id === modelId);
        if (model?.availability === 'coming_soon') {
          throw 'This model is coming soon; weights are not published yet.';
        }
        const totalBytes = Number(model?.size_bytes ?? model?.total_size_bytes ?? 10_000_000);
        const runningCount = activeDownloads.filter((item) => item.status === 'downloading').length;
        const status: 'queued' | 'downloading' = runningCount < 3 ? 'downloading' : 'queued';
        return new Promise<void>((resolve, reject) => {
          activeDownloads.push({
            modelId,
            status,
            progress: 0,
            totalBytes,
            phase: 'downloading',
            receivedBytes: 0,
            resolve,
            reject,
          });
          syncDownloads();
          emit('worker-message', {
            type: status === 'downloading' ? 'download-started' : 'download-queued',
            data: { model_id: modelId, total_bytes: totalBytes },
          });
          emit('state-changed', null);
        });
      }
      case 'remove_model': {
        const model = snapshot.catalog.models.find((m: Json) => m.model_id === args.modelId);
        if (win.__fakeHost.failRemoveId === args.modelId) throw 'could not remove';
        if (!model?.installed) throw 'the model is not installed';
        model.installed = false;
        emit('state-changed', null);
        return null;
      }
      case 'cancel_download': {
        if (!scenario.concurrentDownloads) return null;
        const modelId = String(args.modelId ?? '');
        const idx = activeDownloads.findIndex((item) => item.modelId === modelId);
        if (idx < 0) throw 'That model is not being downloaded.';
        const [entry] = activeDownloads.splice(idx, 1);
        promoteDownloads();
        syncDownloads();
        if (activeDownloads.length === 0 && !snapshot.runtime.active_job_id) {
          snapshot.runtime.status_title = 'Download stopped';
          snapshot.runtime.status_detail =
            'What was downloaded is kept. The next download continues from there.';
        }
        emit('worker-message', {
          type: 'download-cancelled',
          data: {
            model_id: modelId,
            downloaded_bytes: Math.round((entry.progress / 100) * entry.totalBytes),
            total_bytes: entry.totalBytes,
          },
        });
        emit('state-changed', null);
        entry.reject('download cancelled');
        return null;
      }
      case 'plugin:event|listen':
        (listeners[args.event] ??= []).push(args.handler);
        return Math.floor(Math.random() * 1e9);
      case 'plugin:path|join':
        return (args.paths as string[]).join('/');
      case 'import_image_sequence':
        return null;
      case 'find_marks': {
        const media = snapshot.media.find((item: Json) => item.id === args.mediaId);
        if (!media) throw new Error('that photo is no longer in the queue');
        if (scenario.dust?.fail) throw new Error(scenario.dust.fail);
        const count = scenario.dust?.count ?? 312;
        if (scenario.dust?.delayMs) {
          await new Promise((resolve) => setTimeout(resolve, scenario.dust?.delayMs));
        }
        // A new search replaces the marks an earlier one found and keeps the person's paint.
        const own = (media.repair_marks ?? 0) - (media.repair_found ?? 0);
        media.repair_found = count;
        media.repair_marks = own + count;
        media.repair_rev = (media.repair_rev ?? 0) + 1;
        emit('state-changed', null);
        return {
          count,
          marks: [],
          seconds: 1.2,
          rev: media.repair_rev,
          marks_per_megapixel: scenario.dust?.many ? 40 : 0.3,
          many: Boolean(scenario.dust?.many),
        };
      }
      case 'cancel_find_marks':
        return null;
      case 'clear_found_marks': {
        const media = snapshot.media.find((item: Json) => item.id === args.mediaId);
        if (media) {
          media.repair_marks = (media.repair_marks ?? 0) - (media.repair_found ?? 0);
          media.repair_found = 0;
          media.repair_rev = (media.repair_rev ?? 0) + 1;
          emit('state-changed', null);
        }
        return null;
      }
      case 'get_found_marks': {
        const media = snapshot.media.find((item: Json) => item.id === args.mediaId);
        // Three marks, top to bottom: [left, top, right, bottom, kind, area].
        return (media?.repair_found ?? 0) > 0
          ? [
              [320, 100, 344, 124, 0, 576],
              [900, 600, 924, 624, 0, 576],
              [500, 900, 524, 924, 1, 576],
            ]
          : [];
      }
      case 'get_found_mask': {
        // The photo's size in grey with one white block (the right half of the sky's top), as the host draws it.
        const media = snapshot.media.find((item: Json) => item.id === args.mediaId);
        return (media?.repair_found ?? 0) > 0 ? FOUND_MASK : null;
      }
      case 'text_detect': {
        const media = snapshot.media.find((item: Json) => item.id === args.mediaId);
        if (!media) throw new Error('that photo is no longer in the queue');
        if (
          snapshot.jobs.some((job: Json) => job.status === 'queued' || job.status === 'running')
        ) {
          throw new Error('Text can be searched when the queue is done.');
        }
        if (scenario.textDetect?.delayMs) {
          await new Promise((resolve) => setTimeout(resolve, scenario.textDetect?.delayMs));
        }
        if (scenario.textDetect?.fail) throw new Error(scenario.textDetect.fail);
        const sensitivity = typeof args.sensitivity === 'number' ? args.sensitivity : 0.5;
        const lines = scenario.textDetect?.bySensitivity?.[sensitivity] ??
          scenario.textDetect?.lines ?? [
            [120, 140, 560, 140, 560, 185, 120, 185],
            [140, 260, 480, 260, 480, 305, 140, 305],
          ];
        return {
          lines: structuredClone(lines),
          width: media.width,
          height: media.height,
        };
      }
      case 'cancel_text_detect':
        return null;
      case 'find_stamps': {
        const media = snapshot.media.find((item: Json) => item.id === args.mediaId);
        if (!media)
          throw new Error('Date stamps and text can be found on a photo that has been opened.');
        if (
          snapshot.jobs.some((job: Json) => job.status === 'queued' || job.status === 'running')
        ) {
          throw new Error('Date stamps and text can be searched when the queue is done.');
        }
        if (scenario.stamps?.delayMs) {
          await new Promise((resolve) => setTimeout(resolve, scenario.stamps?.delayMs));
        }
        if (scenario.stamps?.fail) throw new Error(scenario.stamps.fail);
        const allRegions = scenario.stamps?.regions ?? [
          { kind: 'date', corners: [120, 920, 280, 920, 280, 960, 120, 960] },
          { kind: 'text', corners: [120, 140, 560, 140, 560, 185, 120, 185] },
        ];
        const wanted = Array.isArray(args.kinds) ? (args.kinds as string[]) : [];
        const regions =
          wanted.length > 0 ? allRegions.filter((r) => wanted.includes(r.kind)) : allRegions;
        return {
          regions: structuredClone(regions),
          width: media.width,
          height: media.height,
        };
      }
      case 'cancel_find_stamps':
        return null;
      case 'set_image_sequence_fps': {
        // The host stores the override and probes the sequence again: its rate follows it.
        const media = snapshot.media.find((item: Json) => item.id === args.mediaId);
        if (media) {
          media.sequence_fps = args.fps ?? null;
          media.fps = args.fps ?? 24;
        }
        return null;
      }
      case 'make_sequence_proxy': {
        const media = snapshot.media.find((item: Json) => item.id === args.mediaId);
        if (!media || !media.image_sequence) {
          throw new Error('Only an image sequence can build a playback copy.');
        }
        const prevTimer = proxyTimers.get(media.id);
        if (prevTimer) clearTimeout(prevTimer);
        if (scenario.sequenceProxy?.fail) {
          media.proxy = {
            state: 'failed',
            progress: 0,
            message: scenario.sequenceProxy.fail,
          };
          emit('state-changed', null);
          return structuredClone(media.proxy);
        }
        media.proxy = { state: 'making', progress: 0 };
        emit('state-changed', null);
        const readyUrl =
          scenario.sequenceProxy?.url ??
          scenario.playbackFixtureMap?.['seq-source'] ??
          videoFixtures[0];
        const timer = setTimeout(() => {
          proxyTimers.delete(media.id);
          if (media.proxy?.state !== 'making') return;
          media.proxy = { state: 'ready', progress: 100, url: readyUrl };
          emit('state-changed', null);
        }, scenario.sequenceProxy?.delayMs ?? 30);
        proxyTimers.set(media.id, timer);
        return structuredClone(media.proxy);
      }
      case 'cancel_sequence_proxy': {
        const media = snapshot.media.find((item: Json) => item.id === args.mediaId);
        if (media) {
          const prevTimer = proxyTimers.get(media.id);
          if (prevTimer) {
            clearTimeout(prevTimer);
            proxyTimers.delete(media.id);
          }
          media.proxy = { state: 'none', progress: 0 };
          emit('state-changed', null);
        }
        return null;
      }
      default:
        return null;
    }
  }

  const callbacks = new Map<number, unknown>();
  let nextCallback = 1;
  win.__TAURI_EVENT_PLUGIN_INTERNALS__ = { unregisterListener: () => {} };
  win.__TAURI_INTERNALS__ = {
    metadata: {
      currentWindow: { label: 'main' },
      currentWebview: { windowLabel: 'main', label: 'main' },
    },
    transformCallback: (callback: unknown) => {
      const id = nextCallback++;
      callbacks.set(id, callback);
      return id;
    },
    unregisterCallback: (id: number) => callbacks.delete(id),
    convertFileSrc: (path: string) => path,
    invoke: async (command: string, args: Json = {}) => {
      calls.push({ command, args: structuredClone(args) });
      if (command === 'get_snapshot_changes') {
        // Refusing or fixing `get_snapshot` in a test applies to the changes too.
        return snapshotChanges(await answerOf('get_snapshot', {}), Number(args.since ?? 0));
      }
      return answerOf(command, args);
    },
  };

  async function answerOf(command: string, args: Json): Promise<unknown> {
    if (command in failures) throw failures[command];
    if (command in failOnce) {
      const text = failOnce[command];
      delete failOnce[command];
      throw text;
    }
    if (command in answers && command !== 'choose_edit_references') return answers[command];
    return handle(command, args);
  }

  // The host's `get_snapshot_changes` (src-tauri/src/snapshot_changes.rs): the snapshot as the
  // top-level parts and media and job items that changed since a revision the window holds.
  type ListPrints = { order: string[]; items: Map<string, string> };
  type Prints = { sections: Map<string, string>; lists: Record<string, ListPrints> };
  const recentStates: Array<{ revision: number; prints: Prints }> = [];
  let lastRevision = 0;
  function samePrints(left: Prints, right: Prints): boolean {
    const sameMap = (a: Map<string, string>, b: Map<string, string>) =>
      a.size === b.size && [...a].every(([key, value]) => b.get(key) === value);
    return (
      sameMap(left.sections, right.sections) &&
      ['media', 'jobs'].every(
        (name) =>
          left.lists[name].order.join('\n') === right.lists[name].order.join('\n') &&
          sameMap(left.lists[name].items, right.lists[name].items),
      )
    );
  }
  function snapshotChanges(state: unknown, since: number): Json {
    const fields = { ...(JSON.parse(JSON.stringify(state)) as Json) };
    const lists: Record<string, Json[]> = {};
    for (const name of ['media', 'jobs']) {
      lists[name] = Array.isArray(fields[name]) ? fields[name] : [];
      delete fields[name];
    }
    const prints: Prints = {
      sections: new Map(Object.entries(fields).map(([key, value]) => [key, JSON.stringify(value)])),
      lists: Object.fromEntries(
        Object.entries(lists).map(([name, items]) => [
          name,
          {
            order: items.map((item) => String(item.id)),
            items: new Map(items.map((item) => [String(item.id), JSON.stringify(item)])),
          },
        ]),
      ),
    };
    const newest = recentStates[recentStates.length - 1];
    if (!newest || !samePrints(newest.prints, prints)) {
      lastRevision += 1;
      recentStates.push({ revision: lastRevision, prints });
      if (recentStates.length > 8) recentStates.shift();
    }
    const revision = recentStates[recentStates.length - 1].revision;
    const base = since ? recentStates.find((kept) => kept.revision === since)?.prints : undefined;
    if (!base) {
      return {
        revision,
        since: 0,
        full: true,
        sections: fields,
        media: { order: prints.lists.media.order, items: lists.media },
        jobs: { order: prints.lists.jobs.order, items: lists.jobs },
      };
    }
    const changes: Json = {
      revision,
      since,
      full: false,
      sections: Object.fromEntries(
        Object.entries(fields).filter(
          ([key]) => base.sections.get(key) !== prints.sections.get(key),
        ),
      ),
    };
    const removed = [...base.sections.keys()].filter((key) => !prints.sections.has(key));
    if (removed.length) changes.removed = removed;
    for (const name of ['media', 'jobs']) {
      const before = base.lists[name];
      const now = prints.lists[name];
      const order = before.order.join('\n') === now.order.join('\n') ? undefined : now.order;
      const items = lists[name].filter(
        (item) => before.items.get(String(item.id)) !== now.items.get(String(item.id)),
      );
      if (order || items.length) changes[name] = order ? { order, items } : { items };
    }
    return changes;
  }
}

// Generated from ffmpeg testsrc2, H.264/yuv420p at 15 and 60 fps, four seconds.
// Embedded data URLs keep the test self-contained; neither fixture exceeds 50 kB.
const videoFixtures = [
  'data:video/mp4;base64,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',
  'data:video/mp4;base64,AAAAIGZ0eXBpc29tAAACAGlzb21pc28yYXZjMW1wNDEAAA5hbW9vdgAAAGxtdmhkAAAAAAAAAAAAAAAAAAAD6AAAD6AAAQAAAQAAAAAAAAAAAAAAAAEAAAAAAAAAAAAAAAAAAAABAAAAAAAAAAAAAAAAAABAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAgAADYx0cmFrAAAAXHRraGQAAAADAAAAAAAAAAAAAAABAAAAAAAAD6AAAAAAAAAAAAAAAAAAAAAAAAEAAAAAAAAAAAAAAAAAAAABAAAAAAAAAAAAAAAAAABAAAAAADAAAAAcAAAAAAAkZWR0cwAAABxlbHN0AAAAAAAAAAEAAA+gAAACAAABAAAAAA0EbWRpYQAAACBtZGhkAAAAAAAAAAAAAAAAAAA8AAAA8ABVxAAAAAAALWhkbHIAAAAAAAAAAHZpZGUAAAAAAAAAAAAAAABWaWRlb0hhbmRsZXIAAAAMr21pbmYAAAAUdm1oZAAAAAEAAAAAAAAAAAAAACRkaW5mAAAAHGRyZWYAAAAAAAAAAQAAAAx1cmwgAAAAAQAADG9zdGJsAAAAv3N0c2QAAAAAAAAAAQAAAK9hdmMxAAAAAAAAAAEAAAAAAAAAAAAAAAAAAAAAADAAHABIAAAASAAAAAAAAAABFExhdmM2My4xLjEwMiBsaWJ4MjY0AAAAAAAAAAAAAAAAGP//AAAANWF2Y0MBZAAK/+EAGGdkAAqs2U1+8BEAAAMAAQAAAwB4DxIllgEABmjr48siwP34+AAAAAAQcGFzcAAAAAEAAAABAAAAFGJ0cnQAAAAAAAArCgAAAAAAAAAYc3R0cwAAAAAAAAABAAAA8AAAAQAAAAAUc3RzcwAAAAAAAAABAAAAAQAAB3hjdHRzAAAAAAAAAO0AAAABAAACAAAAAAEAAAUAAAAAAQAAAgAAAAABAAAAAAAAAAEAAAEAAAAAAQAABQAAAAABAAACAAAAAAEAAAAAAAAAAQAAAQAAAAABAAAFAAAAAAEAAAIAAAAAAQAAAAAAAAABAAABAAAAAAEAAAUAAAAAAQAAAgAAAAABAAAAAAAAAAEAAAEAAAAAAQAABQAAAAABAAACAAAAAAEAAAAAAAAAAQAAAQAAAAABAAAFAAAAAAEAAAIAAAAAAQAAAAAAAAABAAABAAAAAAEAAAUAAAAAAQAAAgAAAAABAAAAAAAAAAEAAAEAAAAAAQAABQAAAAABAAACAAAAAAEAAAAAAAAAAQAAAQAAAAABAAAFAAAAAAEAAAIAAAAAAQAAAAAAAAABAAABAAAAAAEAAAUAAAAAAQAAAgAAAAABAAAAAAAAAAEAAAEAAAAAAQAABQAAAAABAAACAAAAAAEAAAAAAAAAAQAAAQAAAAABAAAFAAAAAAEAAAIAAAAAAQAAAAAAAAABAAABAAAAAAEAAAUAAAAAAQAAAgAAAAABAAAAAAAAAAEAAAEAAAAAAQAABQAAAAABAAACAAAAAAEAAAAAAAAAAQAAAQAAAAABAAAFAAAAAAEAAAIAAAAAAQAAAAAAAAABAAABAAAAAAEAAAUAAAAAAQAAAgAAAAABAAAAAAAAAAEAAAEAAAAAAQAABQAAAAABAAACAAAAAAEAAAAAAAAAAQAAAQAAAAABAAAFAAAAAAEAAAIAAAAAAQAAAAAAAAABAAABAAAAAAEAAAUAAAAAAQAAAgAAAAABAAAAAAAAAAEAAAEAAAAAAQAABQAAAAABAAACAAAAAAEAAAAAAAAAAQAAAQAAAAABAAAFAAAAAAEAAAIAAAAAAQAAAAAAAAABAAABAAAAAAEAAAUAAAAAAQAAAgAAAAABAAAAAAAAAAEAAAEAAAAAAQAABQAAAAABAAACAAAAAAEAAAAAAAAAAQAAAQAAAAABAAAFAAAAAAEAAAIAAAAAAQAAAAAAAAABAAABAAAAAAEAAAUAAAAAAQAAAgAAAAABAAAAAAAAAAEAAAEAAAAAAQAABQAAAAABAAACAAAAAAEAAAAAAAAAAQAAAQAAAAABAAAFAAAAAAEAAAIAAAAAAQAAAAAAAAABAAABAAAAAAEAAAUAAAAAAQAAAgAAAAABAAAAAAAAAAEAAAEAAAAAAQAABQAAAAABAAACAAAAAAEAAAAAAAAAAQAAAQAAAAABAAAFAAAAAAEAAAIAAAAAAQAAAAAAAAABAAABAAAAAAEAAAQAAAAAAgAAAQAAAAABAAAFAAAAAAEAAAIAAAAAAQAAAAAAAAABAAABAAAAAAEAAAUAAAAAAQAAAgAAAAABAAAAAAAAAAEAAAEAAAAAAQAABQAAAAABAAACAAAAAAEAAAAAAAAAAQAAAQAAAAABAAAFAAAAAAEAAAIAAAAAAQAAAAAAAAABAAABAAAAAAEAAAUAAAAAAQAAAgAAAAABAAAAAAAAAAEAAAEAAAAAAQAABQAAAAABAAACAAAAAAEAAAAAAAAAAQAAAQAAAAABAAAFAAAAAAEAAAIAAAAAAQAAAAAAAAABAAABAAAAAAEAAAUAAAAAAQAAAgAAAAABAAAAAAAAAAEAAAEAAAAAAQAABQAAAAABAAACAAAAAAEAAAAAAAAAAQAAAQAAAAABAAAEAAAAAAIAAAEAAAAAAQAABQAAAAABAAACAAAAAAEAAAAAAAAAAQAAAQAAAAABAAAFAAAAAAEAAAIAAAAAAQAAAAAAAAABAAABAAAAAAEAAAUAAAAAAQAAAgAAAAABAAAAAAAAAAEAAAEAAAAAAQAAAwAAAAABAAABAAAAAAEAAAUAAAAAAQAAAgAAAAABAAAAAAAAAAEAAAEAAAAAAQAABQAAAAABAAACAAAAAAEAAAAAAAAAAQAAAQAAAAABAAAFAAAAAAEAAAIAAAAAAQAAAAAAAAABAAABAAAAAAEAAAUAAAAAAQAAAgAAAAABAAAAAAAAAAEAAAEAAAAAAQAABQAAAAABAAACAAAAAAEAAAAAAAAAAQAAAQAAAAABAAAFAAAAAAEAAAIAAAAAAQAAAAAAAAABAAABAAAAAAEAAAUAAAAAAQAAAgAAAAABAAAAAAAAAAEAAAEAAAAAAQAABQAAAAABAAACAAAAAAEAAAAAAAAAAQAAAQAAAAABAAAFAAAAAAEAAAIAAAAAAQAAAAAAAAABAAABAAAAAAEAAAUAAAAAAQAAAgAAAAABAAAAAAAAAAEAAAEAAAAAAQAABQAAAAABAAACAAAAAAEAAAAAAAAAAQAAAQAAAAABAAAFAAAAAAEAAAIAAAAAAQAAAAAAAAABAAABAAAAAAEAAAUAAAAAAQAAAgAAAAABAAAAAAAAAAEAAAEAAAAAAQAABQAAAAABAAACAAAAAAEAAAAAAAAAAQAAAQAAAAABAAAFAAAAAAEAAAIAAAAAAQAAAAAAAAABAAABAAAAAAEAAAQAAAAAAgAAAQAAAAAcc3RzYwAAAAAAAAABAAAAAQAAAPAAAAABAAAD1HN0c3oAAAAAAAAAAAAAAPAAAATDAAAADAAAAAwAAAAMAAAADAAAABEAAAAOAAAADAAAAAwAAABXAAAALwAAAA0AAAANAAAAEQAAAA4AAAAMAAAADAAAABEAAAAOAAAADAAAAAwAAAAxAAAADwAAAAwAAAANAAAAMQAAAA8AAAAMAAAADQAAABEAAAAOAAAADAAAAAwAAAAmAAAADwAAAAwAAAANAAAAEgAAAA4AAAAMAAAADAAAADwAAAAPAAAADAAAAA0AAAAzAAAADwAAAAwAAAANAAAAEQAAAA4AAAAMAAAADAAAABEAAAAOAAAADAAAAAwAAAAvAAAADgAAAAwAAAAMAAAAOAAAAA8AAAANAAAADAAAABEAAAAOAAAADAAAAAwAAAARAAAADgAAAAwAAAAMAAAAWAAAAA8AAAANAAAADQAAABEAAAAOAAAADAAAAAwAAAARAAAADgAAAAwAAAAMAAAARQAAAA8AAAAOAAAADAAAAFEAAAARAAAADAAAAA0AAAARAAAADgAAAAwAAAAMAAAARgAAABAAAAANAAAADQAAABEAAAAOAAAADAAAAAwAAAA4AAAADwAAAA0AAAANAAAAJQAAAA8AAAAOAAAADgAAABEAAAAOAAAADAAAAAwAAAARAAAADgAAAAwAAAAMAAAAOQAAAA8AAAANAAAAIgAAAA8AAAAOAAAADgAAABEAAAAOAAAADAAAAAwAAAARAAAADgAAAAwAAAAMAAAAPgAAABAAAAAOAAAADgAAABEAAAAQAAAADQAAAA0AAAARAAAADgAAAAwAAAAMAAAAJQAAAA8AAAANAAAADQAAABwAAAAQAAAADAAAAA0AAAAWAAAADgAAAAwAAAAMAAAAIAAAAA4AAAANAAAAIgAAAA8AAAAOAAAADAAAABEAAAAOAAAADAAAAAwAAAARAAAADgAAAAwAAAAMAAAAKQAAAA0AAAAWAAAADgAAAA0AAAAMAAAAEwAAAA4AAAAMAAAADAAAABkAAAAOAAAADAAAAA0AAAARAAAADgAAAAwAAAAMAAAAFQAAAA4AAAAMAAAADAAAABEAAAAOAAAADAAAAAwAAAAkAAAADwAAAA0AAAANAAAAFAAAAA4AAAAMAAAADAAAABMAAAAOAAAADQAAAAwAAAArAAAADgAAAA0AAAAMAAAAEQAAAA4AAAAMAAAADAAAABIAAAAPAAAADAAAAA0AAAApAAAADgAAAA0AAAAMAAAAEgAAAA4AAAAMAAAADAAAABIAAAAOAAAADAAAAAwAAAAVAAAADwAAAA0AAAAUc3RjbwAAAAAAAAABAAAOkQAAAGF1ZHRhAAAAWW1ldGEAAAAAAAAAIWhkbHIAAAAAAAAAAG1kaXJhcHBsAAAAAAAAAAAAAAAALGlsc3QAAAAkqXRvbwAAABxkYXRhAAAAAQAAAABMYXZmNjMuMS4xMDIAAAAIZnJlZQAAFY1tZGF0AAACrgYF//+q3EXpvebZSLeWLNgg2SPu73gyNjQgLSBjb3JlIDE2NSByMzIyMiBiMzU2MDVhIC0gSC4yNjQvTVBFRy00IEFWQyBjb2RlYyAtIENvcHlsZWZ0IDIwMDMtMjAyNSAtIGh0dHA6Ly93d3cudmlkZW9sYW4ub3JnL3gyNjQuaHRtbCAtIG9wdGlvbnM6IGNhYmFjPTEgcmVmPTMgZGVibG9jaz0xOjA6MCBhbmFseXNlPTB4MzoweDExMyBtZT1oZXggc3VibWU9NyBwc3k9MSBwc3lfcmQ9MS4wMDowLjAwIG1peGVkX3JlZj0xIG1lX3JhbmdlPTE2IGNocm9tYV9tZT0xIHRyZWxsaXM9MSA4eDhkY3Q9MSBjcW09MCBkZWFkem9uZT0yMSwxMSBmYXN0X3Bza2lwPTEgY2hyb21hX3FwX29mZnNldD0tMiB0aHJlYWRzPTEgbG9va2FoZWFkX3RocmVhZHM9MSBzbGljZWRfdGhyZWFkcz0wIG5yPTAgZGVjaW1hdGU9MSBpbnRlcmxhY2VkPTAgYmx1cmF5X2NvbXBhdD0wIGNvbnN0cmFpbmVkX2ludHJhPTAgYmZyYW1lcz0zIGJfcHlyYW1pZD0yIGJfYWRhcHQ9MSBiX2JpYXM9MCBkaXJlY3Q9MSB3ZWlnaHRiPTEgb3Blbl9nb3A9MCB3ZWlnaHRwPTIga2V5aW50PTI1MCBrZXlpbnRfbWluPTI1IHNjZW5lY3V0PTQwIGludHJhX3JlZnJlc2g9MCByY19sb29rYWhlYWQ9NDAgcmM9Y3JmIG1idHJlZT0xIGNyZj0yMy4wIHFjb21wPTAuNjAgcXBtaW49MCBxcG1heD02OSBxcHN0ZXA9NCBpcF9yYXRpbz0xLjQwIGFxPTE6MS4wMACAAAACDWWIhABH2uOYNvXrqtY+g4mWy8UbQiKtgrohm5Ss5oMHtr9fnqOArvIzw/B9zYEnV+TaSe5/e111kl6xBqOYmI7OCirizRh6toIM1WcQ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',
  // Two frames of testsrc2 at 15 fps (0.133 s), 64 x 36: what a job stopped at once keeps.
  'data:video/mp4;base64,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',
];

function loadSyncFixtures(): Record<string, string> {
  const dir = resolve(dirname(fileURLToPath(import.meta.url)), 'video-fixtures');
  const mp4 = (name: string) =>
    'data:video/mp4;base64,' + readFileSync(resolve(dir, name)).toString('base64');
  return {
    original: mp4('orig_30.mp4'),
    'video-30': mp4('res_30.mp4'),
    'video-24': mp4('res_24.mp4'),
    'video-60': mp4('res_60.mp4'),
    'video-part-1s': mp4('part_30_1s.mp4'),
    'video-part-overhang': mp4('part_30_overhang.mp4'),
    'video-part-24': mp4('part_24_1s.mp4'),
    'seq-source': mp4('seq_source_24.mp4'),
    'seq-result': mp4('seq_result_24.mp4'),
  };
}

function loadCompareFixtures(): {
  meta: NonNullable<Scenario['compareFixtures']>;
  bytes: Record<string, Buffer>;
} {
  const dir = resolve(dirname(fileURLToPath(import.meta.url)), 'video-fixtures');
  const meta: NonNullable<Scenario['compareFixtures']> = {};
  const bytes: Record<string, Buffer> = {};
  for (const name of readdirSync(dir)) {
    if (name.endsWith('.mp4') && name.startsWith('seq_')) {
      bytes[name] = readFileSync(resolve(dir, name));
      continue;
    }
    if (!name.endsWith('.json') || (!name.startsWith('sync_') && !name.startsWith('cmp_')))
      continue;
    const stem = name.slice(0, -5);
    const manifest = JSON.parse(readFileSync(resolve(dir, name), 'utf-8'));
    bytes[`${stem}.webm`] = readFileSync(resolve(dir, `${stem}.webm`));
    meta[stem] = {
      video_url: `/__e2e_fixture__/${stem}.webm`,
      width: manifest.width,
      height: manifest.height,
      duration: manifest.duration,
      keys: manifest.keys,
      slots: manifest.slots,
    };
  }
  return { meta, bytes };
}

/** Install the fake Tauri bridge before the page loads. */
export async function installFakeHost(page: Page, scenario: Scenario): Promise<void> {
  const compare =
    scenario.videoCompare || scenario.videoSyncCompare ? loadCompareFixtures() : undefined;
  const extraFiles = scenario.routeFiles;
  if (compare || extraFiles) {
    await page.route('**/__e2e_fixture__/*', async (route) => {
      const name = decodeURIComponent(route.request().url().split('/__e2e_fixture__/').pop() ?? '');
      const memBody = compare?.bytes[name];
      const filePath = !memBody ? extraFiles?.[name] : undefined;
      if (!memBody && !filePath) {
        await route.fulfill({ status: 404 });
        return;
      }
      const totalSize = memBody ? memBody.length : statSync(filePath!).size;
      const sliceBytes = (start: number, end: number): Buffer => {
        if (memBody) return memBody.subarray(start, end + 1);
        const len = end - start + 1;
        const buf = Buffer.allocUnsafe(len);
        const fd = openSync(filePath!, 'r');
        try {
          readSync(fd, buf, 0, len, start);
        } finally {
          closeSync(fd);
        }
        return buf;
      };
      const contentType = name.endsWith('.mp4') ? 'video/mp4' : 'video/webm';
      const range = route.request().headers()['range'];
      if (range) {
        const match = /^bytes=(\d+)-(\d*)$/.exec(range);
        if (match) {
          const start = Number(match[1]);
          const end = match[2] ? Math.min(totalSize - 1, Number(match[2])) : totalSize - 1;
          await route.fulfill({
            status: 206,
            contentType,
            headers: {
              'Accept-Ranges': 'bytes',
              'Content-Range': `bytes ${start}-${end}/${totalSize}`,
            },
            body: sliceBytes(start, end),
          });
          return;
        }
      }
      await route.fulfill({
        status: 200,
        contentType,
        headers: { 'Accept-Ranges': 'bytes' },
        body: memBody ?? readFileSync(filePath!),
      });
    });
  }
  const enriched: Scenario = {
    ...scenario,
    hostSessionId: `${Date.now()}-${Math.random().toString(36).slice(2)}`,
    ...(scenario.videoCompare || scenario.videoSource ? { playbackFixtures: videoFixtures } : {}),
    ...(scenario.videoSyncCompare ? { playbackFixtureMap: loadSyncFixtures() } : {}),
    ...(compare || scenario.compareFixtures
      ? { compareFixtures: { ...(compare?.meta ?? {}), ...(scenario.compareFixtures ?? {}) } }
      : {}),
  };
  await page.addInitScript(hostScript, enriched);
}

export async function hostCalls(page: Page, command: string): Promise<HostCall[]> {
  const calls = await page.evaluate(
    () => (window as unknown as { __fakeHost: { calls: HostCall[] } }).__fakeHost.calls,
  );
  return calls.filter((call) => call.command === command);
}

type FakeHostControls = {
  advanceSpeedProbe: () => void;
  advanceBenchmark: () => void;
  events: HostEvent[];
  playSave: () => Promise<void>;
  finishSave: () => Promise<void>;
  failSave: (message: string) => Promise<void>;
  releasePair: () => void;
  failures: Record<string, unknown>;
  failOnce: Record<string, unknown>;
  startBenchmark: () => void;
  finishBenchmark: (modelTypes?: boolean) => void;
  answers: Record<string, unknown>;
  emit: (event: string, payload: unknown) => void;
  finishDownload: (modelId: string) => void;
  failDownload: (
    modelId: string,
    errorMessage: string,
    extra?: { reason?: 'offline' | 'server' | 'damaged' | 'disk_full' | 'folder' | 'other' },
  ) => void;
  progressDownload: (
    modelId: string,
    progress: number,
    extra?: { phase?: 'downloading' | 'verifying'; receivedBytes?: number },
  ) => void;
};

export async function progressDownload(
  page: Page,
  modelId: string,
  progress: number,
  extra?: { phase?: 'downloading' | 'verifying'; receivedBytes?: number },
): Promise<void> {
  await page.evaluate(
    ([id, pct, details]) =>
      (window as unknown as { __fakeHost: FakeHostControls }).__fakeHost.progressDownload(
        id as string,
        pct as number,
        details as { phase?: 'downloading' | 'verifying'; receivedBytes?: number } | undefined,
      ),
    [modelId, progress, extra] as const,
  );
}

export async function finishDownload(page: Page, modelId: string): Promise<void> {
  await page.evaluate(
    (id) => (window as unknown as { __fakeHost: FakeHostControls }).__fakeHost.finishDownload(id),
    modelId,
  );
}

export async function failDownload(
  page: Page,
  modelId: string,
  message: string,
  extra?: { reason?: 'offline' | 'server' | 'damaged' | 'disk_full' | 'folder' | 'other' },
): Promise<void> {
  await page.evaluate(
    ([id, text, details]) =>
      (window as unknown as { __fakeHost: FakeHostControls }).__fakeHost.failDownload(
        id as string,
        text as string,
        details as
          | { reason?: 'offline' | 'server' | 'damaged' | 'disk_full' | 'folder' | 'other' }
          | undefined,
      ),
    [modelId, message, extra] as const,
  );
}
/** From now on the host refuses `command` with this message. */
export async function refuse(page: Page, command: string, message: unknown): Promise<void> {
  await page.evaluate(
    ([name, text]) =>
      ((window as unknown as { __fakeHost: FakeHostControls }).__fakeHost.failures[name] = text),
    [command, message],
  );
}

/** The host refuses the next `command` with this message, then answers it again. */
export async function refuseOnce(page: Page, command: string, message: string): Promise<void> {
  await page.evaluate(
    ([name, text]) =>
      ((window as unknown as { __fakeHost: FakeHostControls }).__fakeHost.failOnce[name] = text),
    [command, message],
  );
}

/** The host answers `command` as it did before `refuse`. */
export async function allow(page: Page, command: string): Promise<void> {
  await page.evaluate(
    (name) =>
      delete (window as unknown as { __fakeHost: FakeHostControls }).__fakeHost.failures[name],
    command,
  );
}

/** The benchmark run starts, or ends with the result of the scenario's Mac. */
export async function benchmarkRun(
  page: Page,
  step: 'start' | 'finish' | 'finish-without-model-types',
): Promise<void> {
  await page.evaluate((what) => {
    const host = (window as unknown as { __fakeHost: FakeHostControls }).__fakeHost;
    if (what === 'start') host.startBenchmark();
    else host.finishBenchmark(what === 'finish');
  }, step);
}

/** From now on the host answers `command` with this value, whatever the arguments. */
export async function answer(page: Page, command: string, value: unknown): Promise<void> {
  await page.evaluate(
    ([name, result]) =>
      ((window as unknown as { __fakeHost: FakeHostControls }).__fakeHost.answers[name as string] =
        result),
    [command, value] as const,
  );
}

/**
 * The running photo's save (`Scenario.saving`): resolves once its events up to the end were
 * sent, or, with `hold`, once only the end is left (`finishSave` or `failSave` sends it).
 */
export async function playSave(page: Page): Promise<void> {
  await page.evaluate(() =>
    (window as unknown as { __fakeHost: FakeHostControls }).__fakeHost.playSave(),
  );
}

/** The held save's file is in place: `job_completed`. */
export async function finishSave(page: Page): Promise<void> {
  await page.evaluate(() =>
    (window as unknown as { __fakeHost: FakeHostControls }).__fakeHost.finishSave(),
  );
}

/** The held save's write failed: `job_failed` with this message. */
export async function failSave(page: Page, message: string): Promise<void> {
  await page.evaluate(
    (text) =>
      (window as unknown as { __fakeHost: FakeHostControls }).__fakeHost.failSave(text as string),
    message,
  );
}

/** Release held `request_image_comparison` answers (`Scenario.holdPair`). */
export async function releasePair(page: Page): Promise<void> {
  await page.evaluate(() =>
    (window as unknown as { __fakeHost: FakeHostControls }).__fakeHost.releasePair(),
  );
}

/** The events the fake host delivered to the window so far, oldest first. */
export async function hostEvents(page: Page): Promise<HostEvent[]> {
  return page.evaluate(
    () => (window as unknown as { __fakeHost: FakeHostControls }).__fakeHost.events,
  );
}

/** Deliver a Tauri event to the window's listeners. */
export async function emit(page: Page, event: string, payload: unknown): Promise<void> {
  await page.evaluate(
    ([name, data]) =>
      (window as unknown as { __fakeHost: FakeHostControls }).__fakeHost.emit(name as string, data),
    [event, payload] as const,
  );
}

/** Files dropped on the window, as the operating system delivers them. */
export const dropFiles = (page: Page, paths: string[]): Promise<void> =>
  emit(page, 'tauri://drag-drop', { paths, position: { x: 5, y: 5 } });

/** Files dropped on the window at a specific CSS position. */
export const dropFilesAt = (
  page: Page,
  paths: string[],
  position: { x: number; y: number },
): Promise<void> => emit(page, 'tauri://drag-drop', { paths, position });

/** Advances a scripted benchmark model-speed phase. */
export async function advanceBenchmark(page: Page): Promise<void> {
  await page.evaluate(() =>
    (window as unknown as { __fakeHost: FakeHostControls }).__fakeHost.advanceBenchmark(),
  );
}
