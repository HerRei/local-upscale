<script lang="ts">
  import Icon from './Icon.svelte';
  import { onMount, tick } from 'svelte';
  import HelpTip from './HelpTip.svelte';
  import InlineMessage from './InlineMessage.svelte';
  import * as api from './lib/api';
  import { benchmarkGpuEngine, engineDisplayName } from './lib/engines';
  import { formatBytes, formatRoughDuration, keepUnits } from './lib/format';
  import {
    activeLocale,
    formatDate,
    formatDayMonth,
    formatNumber,
    formatTime,
    t,
    type Translator,
  } from './lib/i18n';
  import { isOldMeasurement, timeText } from './lib/timeText';
  import { choosePresetModel, displayName, fixesOf } from './lib/plan';
  import BenchmarkStudio from './BenchmarkStudio.svelte';
  import { benchmarkRuntimeDetail } from './lib/benchmarkStatus';
  import { translateRuntimeTitle } from './lib/statusText';
  import type { BenchmarkDownloadView } from './lib/benchmarkDownload';
  import { readBenchmarkRunPrefs, writeBenchmarkRunPrefs } from './lib/benchmarkPrefs';
  import Dialog from './Dialog.svelte';
  import {
    backendDisplay,
    boardVersionFor,
    buildLeaderboardSubmission,
    comparableBoardEntries,
    computePlacement,
    extractHardwareCombo,
    formatEntryHardware,
    formatPlainBenchmarkSummary,
    parseCommunityEntries,
    summarizeBenchmark,
    windowLeaderboardEntries,
    type LeaderboardBucket,
    type LeaderboardEntry,
    type LeaderboardOsFilter,
  } from './lib/benchmarkScore';
  import {
    UPLOADED_BENCHMARK_STORAGE_KEY,
    fetchFailureText,
    finishedBenchmarkRun,
    leaderboardFailure,
    markBenchmarkAsked,
    notifyBenchmarkUploaded,
    requestedBenchmarkShare,
    submissionLines,
    submitFailureText,
    trackBenchmarkRun,
    wasBenchmarkAsked,
    type LeaderboardFailure,
  } from './lib/leaderboardShare';
  import type { LeaderboardFetchResponse, LeaderboardSubmitResponse } from './lib/api';
  import type {
    AppSnapshot,
    BenchmarkPlanAnswer,
    BenchmarkSpeedRow,
    LeaderboardArchSpeed,
    WorkerEnvelope,
    BenchmarkRender,
    BenchmarkModelSpeedEvent,
  } from './lib/types';

  const LIVE_BOARD_OPT_IN_KEY = 'localsr.benchmark.live_board.v1';
  const DEFAULT_VISIBLE_LIMIT = 12;
  const PRIVACY_URL = 'https://localsr.com/privacy/';

  interface PersistedUploadRecord {
    completedAtUnix: number;
    message: string;
    rank: number | null;
    percentile: number | null;
    totalEntries: number | null;
    leaderboardUrl: string | null;
  }

  export let snapshot: AppSnapshot;
  export let running = false;
  export let busy = false;
  export let blockReason = '';
  export let error = '';
  export let downloadView: BenchmarkDownloadView | undefined = undefined;
  export let tileMessage: WorkerEnvelope | undefined = undefined;
  export let renders: BenchmarkRender[] = [];
  export let onPlan: () => Promise<BenchmarkPlanAnswer | null> = api.benchmarkPlan;
  export let onRows: () => Promise<BenchmarkSpeedRow[]> = api.benchmarkSpeedRows;
  export let onForget: () => Promise<void> = api.forgetSpeeds;
  export let onShareSpeeds: (completedAt: number) => Promise<LeaderboardArchSpeed[]> =
    api.benchmarkShareModelSpeeds;
  export let initialCommunityEntries: unknown = undefined;
  export let onRun: () => Promise<void> | void = () => {};
  export let onChangeEngine: () => void = () => {};
  export let onCancel: () => Promise<void> | void = () => {};
  export let onExport: () => Promise<void> | void = () => {};
  export let onFetchLeaderboard: () => Promise<LeaderboardFetchResponse> = () =>
    api.fetchBenchmarkLeaderboard();
  export let onSubmitLeaderboard: (body: string) => Promise<LeaderboardSubmitResponse> = (body) =>
    api.submitBenchmarkLeaderboard(body);
  export let onCheckConfigured: () => Promise<boolean> = () => api.benchmarkLeaderboardConfigured();
  export let onOpenLeaderboard: (url: string) => Promise<void> = (url) =>
    api.openLeaderboardPage(url);
  export let onOpenPrivacy: () => Promise<void> = () => api.openPrivacyPage();

  let plan: BenchmarkPlanAnswer | null = null;
  let planRequest = 0;
  let lastCatalog = snapshot.catalog;
  let speedRows: BenchmarkSpeedRow[] = [];
  let hasShownSpeeds = false;
  $: if (running || speedRows.some((row) => row.estimate)) hasShownSpeeds = true;
  let modelSpeeds = true;
  let kandinsky = false;
  let shareSpeeds: LeaderboardArchSpeed[] | undefined;
  let shareLoading = false;
  let shareRequest = 0;
  let sharePreparedAt: number | null = null;
  let shareError = false;
  let confirmForget = false;
  let forgetStatus: '' | 'done' | 'error' = '';
  let rowRequest = 0;
  let lastSpeedRevision: number | undefined;
  let lastRunning = false;
  let lastBenchmark = snapshot.runtime.benchmark;
  let finishedRows = new Set<string>();
  let failedRows = new Set<string>();
  let runStartCompletedAt = 0;
  let liveAnnouncementState:
    | { kind: 'finished'; score: number | null; count: number }
    | { kind: 'cancelled'; count: number }
    | null = null;
  let frozenOrder: string[] = [];
  function saveTicks(): void {
    writeBenchmarkRunPrefs({ modelSpeeds, kandinsky });
  }
  async function refreshPlan(): Promise<void> {
    const request = ++planRequest;
    try {
      const value = await onPlan();
      if (request === planRequest) plan = value ?? null;
    } catch {
      /* Keep the last known plan. */
    }
  }
  $: if (snapshot.catalog !== lastCatalog) {
    lastCatalog = snapshot.catalog;
    void refreshPlan();
    void refreshRows();
  }
  async function refreshRows(): Promise<void> {
    const request = ++rowRequest;
    try {
      const rows = await onRows();
      if (request === rowRequest) speedRows = Array.isArray(rows) ? rows : [];
    } catch {
      /* Keep the last known rows. */
    }
  }
  async function forgetMeasured(): Promise<void> {
    try {
      await onForget();
      await refreshRows();
      confirmForget = false;
      forgetStatus = 'done';
    } catch {
      forgetStatus = 'error';
    }
  }
  function speedLabel(row: BenchmarkSpeedRow, label: string, tr: Translator): string {
    if (row.estimate?.source !== 'job' || isOldMeasurement(row.estimate))
      return label || tr('benchmark.speeds.notMeasured');
    const seconds = row.estimate.measured_at;
    if (!seconds) return tr('benchmark.speeds.inYourJobs');
    const date = new Date(seconds * 1000);
    if (Number.isNaN(date.getTime())) return tr('benchmark.speeds.inYourJobs');
    const day =
      date.toDateString() === new Date().toDateString()
        ? tr('benchmark.speeds.today')
        : formatDayMonth(date, {
            includeYear: date.getFullYear() !== new Date().getFullYear(),
          });
    return tr('benchmark.speeds.inYourJobsDate', { day });
  }
  function speedRole(current: AppSnapshot, row: BenchmarkSpeedRow, tr: Translator): string {
    if (row.group === 'upscale') {
      const quick = choosePresetModel(current, 'upscale', 'quick', 'photo', {});
      const best = choosePresetModel(current, 'upscale', 'best', 'photo', {});
      if (quick?.model_id === row.model_id) return tr('benchmark.role.quick');
      if (best?.model_id === row.model_id) return tr('benchmark.role.best');
      return '';
    }
    if (row.group === 'fix') {
      const model = current.catalog.models.find((item) => item.model_id === row.model_id);
      const fix = model ? fixesOf(model)[0] : undefined;
      const labels = {
        noise: tr('benchmark.role.noise'),
        jpeg: 'JPEG',
        blur: tr('benchmark.role.blur'),
        colour: tr('benchmark.role.colour'),
        faces: tr('benchmark.role.faces'),
      };
      return fix ? labels[fix] : '';
    }
    return '';
  }
  /** The backend after a device name ("Apple M3 Pro · Metal"), so the CPU row and the GPU row
   * of one chip read differently; empty when the name already says it. */
  function deviceBackendSuffix(name: string, deviceType: string): string {
    const backend = backendDisplay(deviceType);
    return name.toLowerCase().includes(backend.toLowerCase()) ? '' : backend;
  }
  function rowKey(row: BenchmarkSpeedRow): string {
    return `${row.model_id}/${row.device_id}`;
  }
  function rowSeconds(row: BenchmarkSpeedRow): number {
    return row.estimate?.seconds ?? Infinity;
  }
  function modelKey(row: BenchmarkSpeedRow): string {
    return `${row.group}/${row.model_id}`;
  }
  function modelOrder(a: BenchmarkSpeedRow[], b: BenchmarkSpeedRow[]): number {
    return rowSeconds(a[0]) - rowSeconds(b[0]) || a[0].name.localeCompare(b[0].name);
  }
  $: preferredDevice =
    snapshot.latest_benchmark?.recommended_device ||
    snapshot.capabilities.devices.find((device) => device.type !== 'cpu')?.id ||
    'cpu';
  $: rowGroups = (() => {
    const models = new Map<string, BenchmarkSpeedRow[]>();
    for (const row of speedRows) {
      const key = modelKey(row);
      models.set(key, [...(models.get(key) ?? []), row]);
    }
    return [...models.values()].map((rows) => {
      const main =
        rows.find((row) => row.device_id === preferredDevice) ??
        rows.find((row) => row.device_id !== 'neural-engine') ??
        rows[0];
      const neural = rows.find((row) => row.device_id === 'neural-engine' && row !== main);
      return neural ? [main, neural] : [main];
    });
  })();
  $: if (
    snapshot.runtime.speed_revision !== lastSpeedRevision ||
    running !== lastRunning ||
    snapshot.runtime.benchmark !== lastBenchmark
  ) {
    lastSpeedRevision = snapshot.runtime.speed_revision;
    lastBenchmark = snapshot.runtime.benchmark;
    if (running && !lastRunning) {
      frozenOrder = [...rowGroups].sort(modelOrder).map((rows) => modelKey(rows[0]));
      finishedRows = new Set();
      failedRows = new Set();
      liveAnnouncementState = null;
      forgetStatus = '';
      runStartCompletedAt = snapshot.latest_benchmark?.completed_at_unix ?? 0;
    } else if (!running && lastRunning) {
      const result = snapshot.latest_benchmark;
      const count = finishedRows.size;
      if ((result?.completed_at_unix ?? 0) !== runStartCompletedAt && result) {
        const score = summarizeBenchmark(result, snapshot.capabilities)?.overallScore ?? null;
        liveAnnouncementState = { kind: 'finished', score, count };
      } else liveAnnouncementState = { kind: 'cancelled', count };
    }
    lastRunning = running;
    void refreshRows();
  }
  $: if (running && frozenOrder.length === 0 && rowGroups.length > 0) {
    frozenOrder = [...rowGroups].sort(modelOrder).map((rows) => modelKey(rows[0]));
  }
  // The library's name for a row (display name, `×4`, no role suffix): the Role column says the role.
  $: rowName = (row: BenchmarkSpeedRow): string =>
    displayName(snapshot.catalog.models.find((model) => model.model_id === row.model_id) ?? row);
  $: sortedRows = [...rowGroups]
    .sort((a, b) => {
      if (running && frozenOrder.length) {
        const ai = frozenOrder.indexOf(modelKey(a[0]));
        const bi = frozenOrder.indexOf(modelKey(b[0]));
        return (ai < 0 ? Infinity : ai) - (bi < 0 ? Infinity : bi) || modelOrder(a, b);
      }
      return modelOrder(a, b);
    })
    .flat();
  $: noOtherModels = Boolean(
    plan &&
    downloadView &&
    plan.model_speeds.models <= downloadView.installed.length &&
    !plan.kandinsky?.installed,
  );
  $: totalEstimate = plan
    ? {
        ...plan.score,
        seconds:
          plan.score.seconds +
          (modelSpeeds
            ? plan.model_speeds.estimate.seconds +
              (kandinsky && plan.kandinsky?.installed ? plan.kandinsky.estimate.seconds : 0)
            : 0),
        low:
          plan.score.low +
          (modelSpeeds
            ? plan.model_speeds.estimate.low +
              (kandinsky && plan.kandinsky?.installed ? plan.kandinsky.estimate.low : 0)
            : 0),
        high:
          plan.score.high +
          (modelSpeeds
            ? plan.model_speeds.estimate.high +
              (kandinsky && plan.kandinsky?.installed ? plan.kandinsky.estimate.high : 0)
            : 0),
      }
    : null;
  // Benchmark v4: the score needs no download, and the unscored phase that every run adds tests
  // each kind of model so every catalog model gets a time, downloaded or not.
  $: v4 = snapshot.engine?.features.includes('benchmark_v4') === true;
  $: timesModels = v4 || modelSpeeds;
  // v4: the whole last run as this computer measured it (a run from before every run timed model
  // types gets the estimate for them added), else the plan's estimate; one figure, no range.
  $: lastV4Run =
    snapshot.latest_benchmark?.workload_version === 'localsr-benchmark-v4' &&
    snapshot.latest_benchmark.total_elapsed_seconds > 0
      ? snapshot.latest_benchmark
      : null;
  $: v4Seconds = plan
    ? lastV4Run
      ? lastV4Run.total_elapsed_seconds +
        (lastV4Run.sweep_revision ? 0 : plan.model_speeds.estimate.seconds)
      : plan.score.seconds + plan.model_speeds.estimate.seconds
    : 0;
  $: totalTime = v4
    ? $t('benchmark.speeds.axisMinutes', {
        minutes: fmtInt(Math.max(1, Math.round(v4Seconds / 60))),
      })
    : totalEstimate
      ? (timeText(totalEstimate, { form: 'line' }, $t).bareText ??
        timeText(totalEstimate, { form: 'line' }, $t).text)
      : '';
  $: sourceCounts = sortedRows.reduce(
    (counts, row) => {
      // As the Source column reads: measured, or an estimate from this computer's tests
      // (model types, another model's speed, shared results); rough estimates are not counted.
      if (!row.estimate || row.device_id === 'neural-engine') return counts;
      if (['job', 'benchmark', 'probe'].includes(row.estimate.source)) counts.measured += 1;
      else if (row.estimate.source !== 'catalog') counts.estimated += 1;
      return counts;
    },
    { measured: 0, estimated: 0 },
  );
  $: phases = snapshot.runtime.benchmark?.phases ?? [];
  $: phase = snapshot.runtime.benchmark?.phase ?? 'quick';
  $: phaseNames = {
    quick: $t('benchmark.role.quick'),
    best: $t('benchmark.role.best'),
    cleanup: $t('benchmark.phase.cleanup'),
    model_speeds: $t('benchmark.share.field.modelSpeeds'),
  } as Record<string, string>;
  function phaseStateLabel(state: string, tr: Translator): string {
    if (state === 'running') return tr('benchmark.phase.stateRunning');
    if (state === 'done') return tr('benchmark.phase.stateDone');
    if (state === 'waiting') return tr('benchmark.speeds.waiting');
    if (state === 'skipped') return tr('benchmark.speeds.skipped');
    return state;
  }
  $: axisMax = Math.max(
    10,
    10 **
      (Math.floor(Math.log10(Math.max(1, ...sortedRows.map((row) => row.estimate?.seconds ?? 0)))) +
        1),
  );
  $: axisMarks = [
    { seconds: 1, label: $t('benchmark.share.durationSeconds', { seconds: fmtInt(1) }) },
    { seconds: 10, label: $t('benchmark.share.durationSeconds', { seconds: fmtInt(10) }) },
    { seconds: 60, label: $t('benchmark.speeds.axisMinutes', { minutes: fmtInt(1) }) },
    { seconds: 600, label: $t('benchmark.speeds.axisMinutes', { minutes: fmtInt(10) }) },
  ].filter((mark) => mark.seconds <= axisMax);
  function barWidth(seconds: number): number {
    return Math.max(
      0,
      Math.min(100, (Math.log10(Math.max(1, seconds)) / Math.log10(axisMax)) * 100),
    );
  }
  let activeBucket: LeaderboardBucket = 'overall';
  let osFilter: LeaderboardOsFilter = 'all';
  let searchQuery = '';
  let visibleLimit = DEFAULT_VISIBLE_LIMIT;

  let communityEntries: LeaderboardEntry[] =
    initialCommunityEntries !== undefined ? parseCommunityEntries(initialCommunityEntries) : [];
  // The board is on screen once one load of this session has answered.
  let boardLoaded = initialCommunityEntries !== undefined;
  let loadingBoard = false;
  let leaderboardConfigured: boolean | null = null;
  let boardFailure: LeaderboardFailure | null = null;
  let boardLoadedAt: Date | null = initialCommunityEntries !== undefined ? new Date() : null;
  let boardUpdatedAt: Date | null = null;
  let boardLeaderboardUrl: string | null = null;

  let showUploadPrompt = false;
  let inspectPayload = false;
  let submitting = false;
  let submitResult: LeaderboardSubmitResponse | null = null;
  let submitFailure: LeaderboardFailure | null = null;
  let showFailureDetails = false;
  let persistedUpload: PersistedUploadRecord | null = null;
  let copiedState: '' | 'summary' | 'copied' | 'failed' = '';
  let copiedTimer: ReturnType<typeof setTimeout> | undefined;
  let linkProblem: { where: 'dialog' | 'board'; url: string } | null = null;
  let linkCopied = false;

  function readPersistedUpload(): PersistedUploadRecord | null {
    let raw: string | null = null;
    try {
      raw = localStorage.getItem(UPLOADED_BENCHMARK_STORAGE_KEY);
    } catch (err) {
      if (err instanceof Error) raw = null;
    }
    if (!raw) return null;
    let parsed: Partial<PersistedUploadRecord>;
    try {
      parsed = JSON.parse(raw) as Partial<PersistedUploadRecord>;
    } catch (err) {
      if (err instanceof SyntaxError) return null;
      throw err;
    }
    if (typeof parsed.completedAtUnix !== 'number' || parsed.completedAtUnix <= 0) return null;
    return {
      completedAtUnix: parsed.completedAtUnix,
      message: typeof parsed.message === 'string' ? parsed.message : '',
      rank: typeof parsed.rank === 'number' ? parsed.rank : null,
      percentile: typeof parsed.percentile === 'number' ? parsed.percentile : null,
      totalEntries: typeof parsed.totalEntries === 'number' ? parsed.totalEntries : null,
      leaderboardUrl:
        typeof parsed.leaderboardUrl === 'string' && parsed.leaderboardUrl.startsWith('https://')
          ? parsed.leaderboardUrl
          : null,
    };
  }

  function savePersistedUpload(record: PersistedUploadRecord): void {
    persistedUpload = record;
    try {
      localStorage.setItem(UPLOADED_BENCHMARK_STORAGE_KEY, JSON.stringify(record));
      localStorage.setItem(LIVE_BOARD_OPT_IN_KEY, '1');
    } catch {
      // Storage may be unavailable in restricted contexts; in-memory state still updates.
    }
    notifyBenchmarkUploaded();
  }

  onMount(() => {
    persistedUpload = readPersistedUpload();
    ({ modelSpeeds, kandinsky } = readBenchmarkRunPrefs());
    void refreshPlan();
    void refreshRows();
    let disposed = false;
    let unlisten: (() => void) | undefined;
    void api
      .listenForWorker((message) => {
        if (
          message.type !== 'benchmark_model_speed' ||
          message.data.job_id !== snapshot.runtime.active_job_id
        )
          return;
        // The engine's message can arrive without data (api.listenForWorker passes {}).
        const row: Partial<BenchmarkModelSpeedEvent['data']['measurement']> | undefined = (
          message as BenchmarkModelSpeedEvent
        ).data.measurement;
        if (row?.model_id && row.device) {
          const key = `${row.model_id}/${row.neural_engine ? 'neural-engine' : row.device}`;
          if (row.status && row.status !== 'ok') failedRows = new Set([...failedRows, key]);
          else finishedRows = new Set([...finishedRows, key]);
        }
        void refreshRows();
      })
      .then(
        (stop) => {
          if (disposed) stop();
          else unlisten = stop;
        },
        () => {},
      );
    // A build without an address has no board and no share button; asking sends nothing.
    void onCheckConfigured().then(
      (configured) => {
        if (disposed) return;
        leaderboardConfigured = configured;
        if (!configured) boardFailure = { code: 'not_configured' };
      },
      () => {
        if (!disposed) leaderboardConfigured = true;
      },
    );
    // Only a board that was asked for once before loads by itself; nothing else is fetched.
    try {
      if (!boardLoaded && localStorage.getItem(LIVE_BOARD_OPT_IN_KEY) === '1') {
        void loadBoard();
      }
    } catch {
      // Ignore storage access errors.
    }
    return () => {
      disposed = true;
      unlisten?.();
    };
  });

  $: if (initialCommunityEntries !== undefined) {
    communityEntries = parseCommunityEntries(initialCommunityEntries);
    boardLoaded = true;
  }

  let lastCompletedAt = 0;
  $: currentCompletedAt = snapshot.latest_benchmark?.completed_at_unix ?? 0;
  $: if (currentCompletedAt !== lastCompletedAt) {
    lastCompletedAt = currentCompletedAt;
    submitResult = null;
    submitFailure = null;
  }
  $: isCurrentRunShared = Boolean(
    submitResult?.status === 'uploaded' ||
    (persistedUpload &&
      currentCompletedAt > 0 &&
      persistedUpload.completedAtUnix === currentCompletedAt),
  );
  $: activeServerRank =
    submitResult?.status === 'uploaded'
      ? (submitResult.rank ?? null)
      : isCurrentRunShared
        ? (persistedUpload?.rank ?? null)
        : null;
  $: activeServerTotal =
    submitResult?.status === 'uploaded'
      ? (submitResult.total_entries ?? null)
      : isCurrentRunShared
        ? (persistedUpload?.totalEntries ?? null)
        : null;
  $: activeLeaderboardUrl =
    submitResult?.leaderboard_url || persistedUpload?.leaderboardUrl || boardLeaderboardUrl;

  $: hardware = extractHardwareCombo(snapshot.capabilities, snapshot.latest_benchmark);
  $: summary = summarizeBenchmark(snapshot.latest_benchmark, snapshot.capabilities, $t);
  $: legacyBenchmarkVersion =
    snapshot.latest_benchmark && !summary
      ? snapshot.latest_benchmark.workload_version || $t('benchmark.legacy.previousFormat')
      : '';
  $: suiteLabel =
    summary?.suiteTier === 'standard'
      ? $t('benchmark.suite.standard')
      : summary?.suiteTier === 'quick'
        ? $t('benchmark.suite.quick')
        : $t('benchmark.suite.cpu');
  $: appVersion = snapshot.app_version || '0.7.0';
  $: submission = summary
    ? buildLeaderboardSubmission(
        summary,
        appVersion,
        Boolean(snapshot.latest_benchmark?.cpu_avx2),
        shareSpeeds,
      )
    : null;
  // The text that is sent and the text under "Show the exact data" are this one string.
  $: submissionJson = submission ? JSON.stringify(submission, null, 2) : '';
  $: shareLines = submission ? submissionLines(submission, communityEntries, $t) : [];
  $: if (
    showUploadPrompt &&
    !shareLoading &&
    sharePreparedAt !== null &&
    sharePreparedAt !== currentCompletedAt
  ) {
    shareError = true;
    shareSpeeds = undefined;
    sharePreparedAt = null;
  }
  $: placement = computePlacement(
    summary,
    activeBucket,
    {
      communityEntries,
      osFilter,
      isShared: isCurrentRunShared,
      serverRank: activeServerRank,
      serverTotal: activeServerTotal,
    },
    $t,
  );
  $: boardVersion = boardVersionFor(summary, communityEntries);
  $: comparableEntries = comparableBoardEntries(communityEntries, boardVersion);
  $: totalCommunityRuns = comparableEntries.reduce(
    (sum, entry) => sum + Math.max(1, entry.runs ?? 1),
    0,
  );
  $: windowed = windowLeaderboardEntries(placement.entries, searchQuery, visibleLimit, $t);
  $: maxAccelScore = Math.max(1, ...(summary?.accelerators.map((a) => a.score ?? 0) ?? [1]));
  $: maxLeaderboardScore = placement.entries.reduce(
    (most, entry) => Math.max(most, entryScore(entry)),
    1,
  );
  $: progressPercent = Math.max(
    0,
    Math.min(running ? 99 : 100, Math.floor(snapshot.runtime.progress ?? 0)),
  );
  $: stageLabel =
    benchmarkRuntimeDetail(snapshot.runtime, $t) ||
    translateRuntimeTitle(snapshot.runtime.status_title, $t) ||
    $t('benchmark.running.preparing');

  // Reset pagination when switching category, system filter or search text.
  $: {
    void activeBucket;
    void osFilter;
    void searchQuery;
    visibleLimit = DEFAULT_VISIBLE_LIMIT;
  }

  // The window and this panel both watch for the end of a run: the window when this panel is
  // closed, so that the question waits here instead of opening over other work.
  $: trackBenchmarkRun(running, currentCompletedAt);
  $: if (
    !running &&
    leaderboardConfigured !== null &&
    $requestedBenchmarkShare !== null &&
    $requestedBenchmarkShare === currentCompletedAt
  ) {
    requestedBenchmarkShare.set(null);
    markBenchmarkAsked(currentCompletedAt);
    if (leaderboardConfigured && canShare && summary?.uploadEligible && !isCurrentRunShared)
      openShareDialog();
  }
  $: if (
    !running &&
    leaderboardConfigured !== null &&
    $finishedBenchmarkRun !== null &&
    $finishedBenchmarkRun === currentCompletedAt &&
    !wasBenchmarkAsked(currentCompletedAt)
  ) {
    markBenchmarkAsked(currentCompletedAt);
    if (leaderboardConfigured && canShare && summary?.uploadEligible && !isCurrentRunShared)
      openShareDialog();
  }

  // A run on the CPU engine leaves the graphics card out of the score, so the first press of a
  // run button says so. Once answered, it is not asked again while this panel is open.
  let cpuRunAsked: 'full' | 'installed' | null = null;
  let cpuRunAccepted = false;
  let cpuRunNotice: HTMLDivElement | undefined;
  $: gpuEngine = benchmarkGpuEngine(snapshot.engines, snapshot.capabilities);
  $: if (running || !gpuEngine) cpuRunAsked = null;

  async function startRun(kind: 'full' | 'installed'): Promise<void> {
    if (gpuEngine && !cpuRunAccepted) {
      cpuRunAsked = kind;
      await tick();
      cpuRunNotice?.querySelector('button')?.focus();
      return;
    }
    cpuRunAsked = null;
    if (kind === 'installed') downloadView?.onShortRun();
    else await onRun();
  }
  function runOnCpu(): void {
    const kind = cpuRunAsked ?? 'full';
    cpuRunAccepted = true;
    void startRun(kind);
  }

  function flashCopied(kind: 'summary' | 'copied' | 'failed'): void {
    copiedState = kind;
    clearTimeout(copiedTimer);
    copiedTimer = setTimeout(() => {
      copiedState = '';
    }, 2000);
  }

  async function copySummary(): Promise<void> {
    if (!summary) return;
    try {
      await navigator.clipboard.writeText(formatPlainBenchmarkSummary(summary, appVersion, $t));
      flashCopied('summary');
    } catch {
      flashCopied('failed');
    }
  }

  async function copyPayloadJson(): Promise<void> {
    if (!submissionJson) return;
    try {
      await navigator.clipboard.writeText(submissionJson);
      flashCopied('copied');
    } catch {
      flashCopied('failed');
    }
  }

  async function loadBoard(): Promise<void> {
    if (loadingBoard) return;
    loadingBoard = true;
    try {
      try {
        localStorage.setItem(LIVE_BOARD_OPT_IN_KEY, '1');
      } catch {
        // Ignore storage errors.
      }
      const res = await onFetchLeaderboard();
      communityEntries = parseCommunityEntries(res.entries);
      boardLoaded = true;
      boardFailure = null;
      boardLoadedAt = new Date();
      const updated = res.updated_at ? new Date(res.updated_at) : null;
      boardUpdatedAt = updated && !Number.isNaN(updated.getTime()) ? updated : boardLoadedAt;
      if (res.leaderboard_url && res.leaderboard_url.startsWith('https://')) {
        boardLeaderboardUrl = res.leaderboard_url;
      }
    } catch (err) {
      boardFailure = leaderboardFailure(err);
      try {
        localStorage.removeItem(LIVE_BOARD_OPT_IN_KEY);
      } catch {
        // Ignore storage errors.
      }
    } finally {
      loadingBoard = false;
    }
  }

  async function share(): Promise<void> {
    if (
      !submission ||
      !summary?.uploadEligible ||
      submitting ||
      isCurrentRunShared ||
      shareLoading ||
      shareError ||
      !shareSpeeds ||
      sharePreparedAt !== currentCompletedAt
    )
      return;
    submitting = true;
    submitFailure = null;
    showFailureDetails = false;
    try {
      const response = await onSubmitLeaderboard(submissionJson);
      submitResult = response;
      if (response.leaderboard_url && response.leaderboard_url.startsWith('https://')) {
        boardLeaderboardUrl = response.leaderboard_url;
      }
      if (currentCompletedAt > 0) {
        savePersistedUpload({
          completedAtUnix: currentCompletedAt,
          message: response.message,
          rank: response.rank ?? null,
          percentile: response.percentile ?? null,
          totalEntries: response.total_entries ?? null,
          leaderboardUrl: response.leaderboard_url ?? null,
        });
      }
      // The dialog closes; the board reloads from the answer, or from the server when the
      // answer carries none.
      showUploadPrompt = false;
      if (response.entries !== undefined) {
        communityEntries = parseCommunityEntries(response.entries);
        boardLoaded = true;
        boardFailure = null;
        boardLoadedAt = new Date();
        boardUpdatedAt = boardLoadedAt;
      } else {
        void loadBoard();
      }
    } catch (err) {
      submitFailure = leaderboardFailure(err);
    } finally {
      submitting = false;
    }
  }

  function openShareDialog(): void {
    shareSpeeds = undefined;
    sharePreparedAt = null;
    const request = ++shareRequest;
    shareLoading = true;
    shareError = false;
    const completed = currentCompletedAt;
    void onShareSpeeds(completed)
      .then(
        (rows) => {
          if (request !== shareRequest) return;
          if (completed === currentCompletedAt && Array.isArray(rows)) {
            shareSpeeds = rows;
            sharePreparedAt = completed;
          } else {
            shareError = true;
          }
        },
        () => {
          if (request === shareRequest) shareError = true;
        },
      )
      .finally(() => {
        if (request === shareRequest) shareLoading = false;
      });
    submitFailure = null;
    showFailureDetails = false;
    inspectPayload = false;
    linkProblem = null;
    showUploadPrompt = true;
  }

  function dontShare(): void {
    if (submitting) return;
    shareRequest += 1;
    showUploadPrompt = false;
  }

  async function openBoardPage(): Promise<void> {
    if (!activeLeaderboardUrl) return;
    linkProblem = null;
    try {
      await onOpenLeaderboard(activeLeaderboardUrl);
    } catch {
      linkProblem = { where: 'board', url: activeLeaderboardUrl };
    }
  }

  async function openPrivacy(): Promise<void> {
    linkProblem = null;
    try {
      await onOpenPrivacy();
    } catch {
      linkProblem = { where: 'dialog', url: PRIVACY_URL };
    }
  }

  async function copyLink(): Promise<void> {
    if (!linkProblem) return;
    try {
      await navigator.clipboard.writeText(linkProblem.url);
      linkCopied = true;
      setTimeout(() => (linkCopied = false), 2000);
    } catch {
      // Nothing to copy into; the link stays on screen.
    }
  }

  function resetFilters(): void {
    searchQuery = '';
    osFilter = 'all';
  }

  function entryScore(entry: LeaderboardEntry): number {
    if (activeBucket === 'gpu') return entry.gpuScore ?? 0;
    if (activeBucket === 'cpu') return entry.cpuScore ?? 0;
    if (activeBucket === 'npu') return entry.npuScore ?? 0;
    return entry.overall;
  }

  function formatPeerComparison(deltaPercent: number, runs: number, tr: Translator): string {
    const formatted = fmtNumber(runs);
    if (Math.abs(deltaPercent) <= 3) {
      return tr('benchmark.peer.same', { count: runs, formatted });
    }
    const delta = `${deltaPercent > 0 ? '+' : ''}${fmtInt(deltaPercent)}`;
    return tr('benchmark.peer.delta', { delta, count: runs, formatted });
  }

  function when(date: Date, tr: Translator, loc?: string): string {
    const time = formatTime(date, { hour: 'numeric', minute: '2-digit' }, loc);
    return date.toDateString() === new Date().toDateString()
      ? tr('benchmark.leaderboard.updatedToday', { time })
      : tr('benchmark.leaderboard.updatedDate', {
          date: formatDate(date, { day: 'numeric', month: 'short' }, loc),
          time,
        });
  }

  function formatVersionLabel(version: string, tr: Translator): string {
    return version.startsWith('localsr-benchmark-')
      ? tr('benchmark.versionLabel', { version: version.slice('localsr-benchmark-'.length) })
      : version;
  }

  function remainingLabel(seconds: number, tr: Translator): string {
    const raw = formatRoughDuration(seconds);
    return raw.startsWith('≈ ')
      ? tr('benchmark.running.remainingAbout', { time: raw.slice(2) })
      : tr('benchmark.running.remaining', { time: raw });
  }

  $: fmtNumber = (value: number) => {
    void $activeLocale;
    return formatNumber(value);
  };
  $: fmtInt = (value: number) => {
    void $activeLocale;
    return formatNumber(value, { useGrouping: false });
  };
  $: fmtFixed = (value: number, digits: number) => {
    void $activeLocale;
    return formatNumber(value, {
      minimumFractionDigits: digits,
      maximumFractionDigits: digits,
      useGrouping: false,
    });
  };
  $: fmtBytes = (bytes: number) => {
    void $activeLocale;
    return formatBytes(bytes);
  };
  $: scoreHelp = $t('benchmark.scoreHelp', { ref: fmtNumber(1000), double: fmtNumber(2000) });
  $: forgetMessage =
    forgetStatus === 'done'
      ? $t('benchmark.speeds.forgotten')
      : forgetStatus === 'error'
        ? $t('benchmark.speeds.forgetFailed')
        : '';
  $: copiedFeedback =
    copiedState === 'summary'
      ? $t('benchmark.feedback.summaryCopied')
      : copiedState === 'copied'
        ? $t('benchmark.feedback.copied')
        : copiedState === 'failed'
          ? $t('benchmark.feedback.copyFailed')
          : '';
  $: liveAnnouncement = (() => {
    if (!liveAnnouncementState) return '';
    const timed = $t('benchmark.announcement.modelsTimed', {
      count: liveAnnouncementState.count,
      formatted: fmtInt(liveAnnouncementState.count),
    });
    if (liveAnnouncementState.kind === 'cancelled') {
      return $t('benchmark.announcement.cancelled', { timed });
    }
    return liveAnnouncementState.score
      ? $t('benchmark.announcement.finishedWithScore', {
          score: fmtNumber(liveAnnouncementState.score),
          timed,
        })
      : $t('benchmark.announcement.finished', { timed });
  })();

  $: boardStats = (() => {
    if (comparableEntries.length === 0) return '';
    const results = $t('benchmark.leaderboard.resultCount', {
      count: totalCommunityRuns,
      formatted: fmtNumber(totalCommunityRuns),
    });
    const computers = $t('benchmark.leaderboard.computerCount', {
      count: comparableEntries.length,
      formatted: fmtNumber(comparableEntries.length),
    });
    return boardUpdatedAt
      ? $t('benchmark.leaderboard.statsUpdated', {
          results,
          computers,
          when: when(boardUpdatedAt, $t),
        })
      : $t('benchmark.leaderboard.stats', { results, computers });
  })();
  $: boardFailureText = boardFailure ? fetchFailureText(boardFailure.code, $t) : '';
  $: noLeaderboard = boardFailure?.code === 'not_configured';
  $: canShare = Boolean(summary?.overallScore) && !noLeaderboard;
  $: categoryLabel =
    activeBucket === 'overall' ? $t('benchmark.bucket.overall') : activeBucket.toUpperCase();
</script>

<div class="benchmark-panel">
  <div class="setting-block benchmark-hw-card">
    <div class="benchmark-hw-top">
      <div>
        <div class="setting-label">
          {$t('benchmark.thisComputer')}<HelpTip
            label={$t('benchmark.thisComputer')}
            text={$t('benchmark.thisComputerTip')}
          />
        </div>
        <p class="setting-desc benchmark-hw-combo">{keepUnits(hardware.display)}</p>
      </div>
      <div class="benchmark-hw-actions">
        {#if running}
          <button type="button" class="button danger compact" on:click={() => void onCancel()}>
            {$t('statusBar.action.cancel')}
          </button>
        {:else}
          <button
            type="button"
            class="button primary compact"
            disabled={busy || Boolean(blockReason)}
            title={blockReason ||
              (downloadView?.missing.length
                ? $t('benchmark.download.downloadsForTest', {
                    models: downloadView.missing.map(displayName).join(', '),
                  })
                : undefined)}
            on:click={() => void startRun('full')}
          >
            {error && downloadView?.missing.length
              ? $t('common.tryAgain')
              : downloadView?.missing.length
                ? $t('benchmark.download.downloadThenRun', {
                    size: fmtBytes(
                      downloadView.missing.reduce((sum, model) => sum + model.size_bytes, 0),
                    ),
                  })
                : summary
                  ? $t('benchmark.action.runAgain')
                  : $t('benchmark.action.run')}
          </button>
        {/if}
      </div>
    </div>
    {#if downloadView?.missing.length && downloadView.installed.length && !running && !downloadView.downloading}
      <button
        type="button"
        class="link-button"
        disabled={busy || Boolean(blockReason)}
        title={$t('benchmark.download.shortRunTitle', {
          models: downloadView.installed.map(displayName).join(', '),
        })}
        on:click={() => void startRun('installed')}
      >
        {$t('benchmark.download.runInstalled')}
      </button>
    {/if}
    {#if gpuEngine && cpuRunAsked}
      <div class="benchmark-cpu-run" bind:this={cpuRunNotice}>
        <InlineMessage
          tone="warning"
          message={$t('benchmark.cpuRun.notice', { engine: engineDisplayName(gpuEngine) })}
          busy={busy || Boolean(blockReason)}
          actions={[
            { label: $t('benchmark.cpuRun.changeEngine'), onClick: onChangeEngine },
            { label: $t('benchmark.cpuRun.runAnyway'), onClick: runOnCpu },
          ]}
        />
      </div>
    {/if}
    {#if downloadView?.downloading}
      <p role="status">
        {$t('benchmark.download.downloading', {
          name: displayName(
            downloadView.missing.find((model) => model.model_id === downloadView?.downloading) ?? {
              name: downloadView.downloading,
            },
          ),
          percent: fmtInt(Math.round(downloadView.progress)),
        })}
      </p>
      <button type="button" class="button compact" on:click={downloadView.onCancelDownload}>
        {$t('statusBar.action.cancelDownload', { count: 1 })}
      </button>
    {/if}
    {#if plan && v4}
      <p class="setting-desc benchmark-hw-note">
        {$t('benchmark.plan.takesAbout', { time: totalTime })}<HelpTip
          label={$t('benchmark.share.field.modelSpeeds')}
          text={$t('benchmark.plan.estimateAllTip')}
        />
      </p>
    {:else if plan}
      <p class="setting-desc benchmark-hw-note">
        {$t('benchmark.plan.takesAbout', { time: totalTime })}
      </p>
      <div class="benchmark-tick">
        <label>
          <input
            type="checkbox"
            bind:checked={modelSpeeds}
            aria-describedby="model-speeds-time"
            disabled={running || plan.model_speeds.models === 0 || noOtherModels}
            title={plan.model_speeds.models === 0 || noOtherModels
              ? $t('benchmark.plan.noOtherModels')
              : undefined}
            on:change={saveTicks}
          />
          {$t('benchmark.plan.timeEachModel')}
        </label>
        <span id="model-speeds-time">
          {$t('benchmark.plan.modelSpeedsEstimate', {
            count: plan.model_speeds.models,
            formatted: fmtInt(plan.model_speeds.models),
            time: formatRoughDuration(plan.model_speeds.estimate.seconds).replace(/^≈ /, ''),
          })}
        </span>
        <HelpTip
          label={$t('benchmark.plan.timeEachModel')}
          text={$t('benchmark.plan.timeEachModelTip')}
        />
      </div>
      {#if modelSpeeds && plan.kandinsky?.installed}<div class="benchmark-tick">
          <label>
            <input
              type="checkbox"
              bind:checked={kandinsky}
              aria-describedby="kandinsky-time"
              disabled={running}
              on:change={saveTicks}
            />
            {$t('benchmark.plan.includeKandinsky')}
          </label>
          <span id="kandinsky-time">
            {$t('benchmark.plan.kandinskyMore', {
              time: formatRoughDuration(plan.kandinsky.estimate.seconds).replace(/^≈ /, ''),
            })}
          </span>
        </div>{/if}
    {/if}
    {#if legacyBenchmarkVersion && !running && !error}
      <p class="benchmark-upload-notice" role="status">
        {$t('benchmark.legacy.notice', { version: legacyBenchmarkVersion })}
      </p>
    {/if}
    {#if blockReason && !running}
      <p class="benchmark-upload-notice" role="status">{blockReason}</p>
    {/if}
    {#if error}
      <p class="benchmark-upload-notice warn" role="alert">{error}</p>
    {/if}
  </div>

  {#if !running && liveAnnouncement}<div
      role="status"
      aria-live="polite"
      class="benchmark-announcement"
    >
      {liveAnnouncement}
    </div>{/if}

  {#if running}
    <div class="setting-block benchmark-live-card">
      <div class="benchmark-live-head">
        <span class="setting-label">
          {v4 && phase === 'model_speeds' && snapshot.runtime.benchmark?.model_total
            ? $t('benchmark.running.testingTypes', {
                index: fmtInt(snapshot.runtime.benchmark.model_index ?? 0),
                total: fmtInt(snapshot.runtime.benchmark.model_total),
              })
            : phase === 'model_speeds' && snapshot.runtime.benchmark?.model_total
              ? $t('benchmark.running.headingModels', {
                  phase: phaseNames[phase],
                  index: fmtInt(snapshot.runtime.benchmark.model_index ?? 0),
                  total: fmtInt(snapshot.runtime.benchmark.model_total),
                })
              : $t('benchmark.running.headingPercent', {
                  phase: phaseNames[phase],
                  percent: fmtInt(progressPercent),
                })}
        </span>
      </div>
      <div
        class="benchmark-progress-track"
        role="progressbar"
        aria-label={$t('benchmark.running.progressAria')}
        aria-valuemin="0"
        aria-valuemax="100"
        aria-valuenow={progressPercent}
      >
        <div class="benchmark-progress-fill" style={`width:${progressPercent}%`}></div>
      </div>
      <p class="setting-desc" role="status" aria-live="polite">
        {phases
          .map((item) =>
            $t('benchmark.running.phaseState', {
              phase: phaseNames[item.id],
              state: phaseStateLabel(item.state, $t),
            }),
          )
          .join(' · ')}
      </p>
      <BenchmarkStudio {tileMessage} {renders} {running} />
      <p class="setting-desc">
        {snapshot.runtime.estimated_remaining_seconds > 0
          ? $t('benchmark.running.stageWithRemaining', {
              stage: stageLabel,
              remaining: remainingLabel(snapshot.runtime.estimated_remaining_seconds, $t),
            })
          : stageLabel}
      </p>
    </div>
  {/if}

  {#if summary && !running}
    <div class="setting-block benchmark-hero-card">
      <div class="benchmark-hero-top">
        <div class="benchmark-hero-score-wrap">
          <div class="benchmark-hero-score">
            {summary.overallScore !== null && summary.overallScore !== undefined
              ? fmtNumber(summary.overallScore)
              : '—'}
          </div>
          <div class="benchmark-hero-meta">
            <span class="benchmark-hero-caption">
              {$t('benchmark.hero.overallScore')}<HelpTip
                label={$t('benchmark.hero.overallScore')}
                text={scoreHelp}
              />
            </span>
            <span class="benchmark-pill" class:warn={!summary.stable}>
              {summary.stable
                ? $t('benchmark.hero.stableCv', { cv: fmtFixed(summary.maxCvPercent, 1) })
                : $t('benchmark.hero.highVarianceCv', { cv: fmtFixed(summary.maxCvPercent, 1) })}
            </span>
            <span class="benchmark-pill muted">{suiteLabel}</span>
            {#if placement.peerComparison}
              <span class="benchmark-pill">
                {formatPeerComparison(
                  placement.peerComparison.deltaPercent,
                  placement.peerComparison.runs,
                  $t,
                )}
              </span>
            {/if}
          </div>
        </div>
        {#if placement.rankBox}
          <div class="benchmark-rank-box">
            <div class="benchmark-rank-main">{placement.rankBox.text}</div>
            <div class="benchmark-rank-sub">{placement.rankBox.label}</div>
          </div>
        {/if}
      </div>

      {#if (snapshot.latest_benchmark?.workload_version === 'localsr-benchmark-v3.1' || snapshot.latest_benchmark?.workload_version === 'localsr-benchmark-v4') && !snapshot.latest_benchmark.model_speeds?.length}
        <p class="setting-desc">{$t('benchmark.hero.modelSpeedsNotMeasured')}</p>
      {/if}
      <div class="benchmark-accel-grid">
        {#each summary.accelerators as accel (accel.bucket)}
          <div class="benchmark-accel-card" class:absent={accel.score === null}>
            <div class="benchmark-accel-head">
              <span class="benchmark-accel-tag">{accel.label}</span>
              {#if accel.verified}
                <span class="benchmark-verified">{$t('benchmark.hero.verified')}</span>
              {/if}
            </div>
            <div class="benchmark-accel-score">
              {accel.score !== null ? fmtNumber(accel.score) : '—'}
            </div>
            <div class="benchmark-accel-name" title={accel.deviceName || accel.statusNote}>
              {accel.deviceName || accel.statusNote || $t('benchmark.accel.notPresent')}
            </div>
            <div class="benchmark-accel-bar">
              <div
                class="benchmark-accel-bar-fill"
                style={`width:${accel.score ? Math.max(6, Math.round((accel.score / maxAccelScore) * 100)) : 0}%`}
              ></div>
            </div>
          </div>
        {/each}
      </div>

      <div class="benchmark-actions-bar">
        <div class="benchmark-actions-left">
          <button type="button" class="button compact" on:click={() => void copySummary()}>
            {$t('benchmark.action.copySummary')}
          </button>
          <button type="button" class="button compact" on:click={() => void onExport()}>
            {$t('benchmark.action.exportJson')}
          </button>
          {#if copiedFeedback}<span class="benchmark-copied">{copiedFeedback}</span>{/if}
        </div>
        {#if isCurrentRunShared}
          <div class="benchmark-actions-right">
            <button type="button" class="button compact" disabled>
              {$t('benchmark.action.shared')}
            </button>
            {#if activeLeaderboardUrl}
              <button type="button" class="link-button" on:click={() => void openBoardPage()}>
                {$t('benchmark.action.openFullBoard')}
              </button>
            {/if}
          </div>
        {:else if canShare}
          <button
            type="button"
            class="button compact"
            disabled={!summary.uploadEligible}
            title={summary.uploadEligible ? undefined : summary.ineligibleReason}
            on:click={openShareDialog}
          >
            {$t('benchmark.action.shareResult')}
          </button>
        {/if}
      </div>
      {#if downloadView?.added.length && !showUploadPrompt}
        <p class="benchmark-upload-notice">
          {$t('benchmark.download.downloadedForTest', {
            models: downloadView.added.map(displayName).join(', '),
            size: fmtBytes(downloadView.added.reduce((sum, model) => sum + model.size_bytes, 0)),
          })}
          <button
            type="button"
            class="link-button"
            disabled={downloadView.removalBusy}
            title={downloadView.removalBusy
              ? $t('benchmark.download.removalBusyTitle')
              : $t('benchmark.download.removeTitle')}
            on:click={downloadView.onRemove}
          >
            {$t('benchmark.download.removeThem')}
          </button>
          ·
          <button type="button" class="link-button" on:click={downloadView.onKeep}>
            {$t('benchmark.action.keep')}
          </button>
        </p>
      {/if}
      {#if downloadView?.removalMessage}<p role="status">{downloadView.removalMessage}</p>{/if}
      {#if canShare && !isCurrentRunShared && !summary.uploadEligible}
        <p class="benchmark-upload-notice benchmark-share-reason" role="status">
          {summary.ineligibleReason}
        </p>
      {/if}
    </div>
  {/if}

  {#if speedRows.length && hasShownSpeeds}
    <div class="setting-block benchmark-speed-card">
      <div class="benchmark-live-head">
        <span class="setting-label">
          {$t('benchmark.speeds.heading')}<HelpTip
            label={$t('benchmark.speeds.tableLabel')}
            text={$t('benchmark.speeds.tableTip')}
          />
        </span><span class="setting-desc">
          {v4 && !running && summary && sourceCounts.measured + sourceCounts.estimated > 0
            ? `${$t('benchmark.speeds.sourceCounts', {
                measured: fmtInt(sourceCounts.measured),
                estimated: fmtInt(sourceCounts.estimated),
              })} · `
            : ''}{$t('benchmark.speeds.shorterIsFaster')}
        </span>
      </div>
      <!-- svelte-ignore a11y_no_noninteractive_tabindex: the scrollable table region must be keyboard reachable -->
      <div
        class="benchmark-table-wrap"
        role="region"
        aria-label={$t('benchmark.share.field.modelSpeeds')}
        tabindex="0"
      >
        <table class="benchmark-table speed-table">
          <caption>{$t('benchmark.speeds.heading')}</caption><thead>
            <tr>
              <th>{$t('benchmark.task.defaultModel')}</th><th>
                {$t('benchmark.speeds.colRole')}
              </th><th class="speed-chart" aria-hidden="true">
                <div
                  class="speed-axis"
                  class:staggered={axisMarks.length > 3}
                  style:min-width={`${Math.log10(axisMax) * (axisMarks.length > 3 ? 2.5 : 4.5)}em`}
                >
                  {#each axisMarks as mark}<span
                      style={`--axis-position:${(Math.log10(mark.seconds) / Math.log10(axisMax)) * 100}%`}
                    >
                      {mark.label}
                    </span>{/each}
                </div>
              </th><th>{$t('benchmark.speeds.colTime')}</th><th>
                {$t('benchmark.col.device')}
              </th><th>{$t('benchmark.speeds.colMeasured')}</th>
            </tr>
          </thead>
          {#each ['upscale', 'fix', 'redraw'] as group}
            {#if sortedRows.some((row) => row.group === group)}<tbody>
                <tr>
                  <th scope="rowgroup" colspan="6">
                    {group === 'upscale'
                      ? $t('benchmark.speeds.groupUpscale')
                      : group === 'fix'
                        ? $t('benchmark.speeds.groupFix')
                        : $t('benchmark.speeds.groupRedraw')}
                  </th>
                </tr>
                {#each sortedRows.filter((row) => row.group === group) as row (rowKey(row))}
                  {@const cell = timeText(
                    row.estimate,
                    {
                      form: 'cell',
                      deviceName: row.device_name,
                    },
                    $t,
                  )}
                  {@const skipped =
                    row.state === 'skipped' || (running && row.group === 'redraw' && !kandinsky)}
                  <tr>
                    <th scope="row" class:subrow={row.device_id === 'neural-engine'}>
                      {#if row.device_id === 'neural-engine' && sortedRows.some((other) => other.model_id === row.model_id && other.device_id !== 'neural-engine')}<span
                          class="speed-hidden"
                        >
                          {rowName(row)}
                        </span>{:else}{rowName(row)}{#if row.installed === false}<span
                            class="speed-not-downloaded"
                          >
                            {$t('benchmark.speeds.notDownloaded')}
                          </span>{/if}{/if}
                    </th><td>
                      {row.device_id === 'neural-engine' ? '' : speedRole(snapshot, row, $t)}
                    </td><td aria-hidden="true">
                      <div class="speed-track">
                        {#each axisMarks as mark}<span
                            class="speed-axis-line"
                            style={`left:${(Math.log10(mark.seconds) / Math.log10(axisMax)) * 100}%`}
                          ></span>{/each}{#if row.estimate}<div
                            class="speed-bar"
                            class:estimate={!['job', 'benchmark', 'probe'].includes(
                              row.estimate.source,
                            )}
                            style={`width:${barWidth(row.estimate.seconds)}%`}
                          ></div>{/if}
                      </div>
                    </td><td class="speed-time">
                      {row.state === 'running'
                        ? $t('benchmark.speeds.measuring')
                        : row.state === 'skipped' ||
                            row.state === 'rejected' ||
                            failedRows.has(rowKey(row))
                          ? '—'
                          : running &&
                              timesModels &&
                              row.state !== 'measured' &&
                              !finishedRows.has(rowKey(row)) &&
                              !failedRows.has(rowKey(row))
                            ? $t('benchmark.speeds.waiting')
                            : row.estimate
                              ? cell.text
                              : $t('benchmark.speeds.noTimeYet')}
                    </td><td>{row.device_name}</td><td
                      title={row.estimate ? cell.title : undefined}
                    >
                      {failedRows.has(rowKey(row)) || row.state === 'rejected'
                        ? $t('benchmark.speeds.couldNotRun', { device: row.device_name })
                        : skipped
                          ? $t('benchmark.speeds.skipped')
                          : row.estimate
                            ? speedLabel(row, cell.label, $t)
                            : $t('benchmark.speeds.notMeasured')}
                    </td>
                  </tr>
                {/each}
              </tbody>{/if}
          {/each}
        </table>
      </div>
      {#if confirmForget}<p>
          {$t('benchmark.speeds.forgetConfirm')}
          <button
            class="button compact"
            disabled={running || snapshot.runtime.speed_probe?.state === 'running'}
            on:click={() => void forgetMeasured()}
          >
            {$t('benchmark.speeds.forgetButton')}
          </button>
          <button class="link-button" on:click={() => (confirmForget = false)}>
            {$t('benchmark.action.keep')}
          </button>
        </p>{:else}<button
          class="link-button"
          disabled={running || snapshot.runtime.speed_probe?.state === 'running'}
          on:click={() => {
            confirmForget = true;
            forgetStatus = '';
          }}
        >
          {$t('benchmark.speeds.forgetTrigger')}
        </button>{/if}
    </div>
  {/if}
  {#if forgetMessage}<p role="status">{forgetMessage}</p>{/if}

  {#if summary && !running}
    <div class="setting-block benchmark-tasks-card">
      <div class="setting-label" id="benchmark-tasks-heading">{$t('benchmark.tasks.heading')}</div>
      <p class="setting-desc">
        {$t('benchmark.tasks.desc')}
      </p>
      <div class="benchmark-table-wrap" role="region" aria-labelledby="benchmark-tasks-heading">
        <table class="benchmark-table">
          <thead>
            <tr>
              <th>{$t('benchmark.tasks.colWorkload')}</th>
              <th>{$t('benchmark.col.device')}</th>
              <th class="num">{$t('benchmark.tasks.colTimePerMp')}</th>
              <th class="num">{$t('benchmark.tasks.colScore')}</th>
              <th class="num">{$t('benchmark.tasks.colAccuracy')}</th>
            </tr>
          </thead>
          <tbody>
            {#each summary.tasks as task (task.id)}
              <tr class:unverified={!task.verified}>
                <td>{task.label}</td>
                <td>
                  {task.deviceName}{#if deviceBackendSuffix(task.deviceName, task.deviceType)}<span
                      class="device-backend"
                    >
                      {` · ${deviceBackendSuffix(task.deviceName, task.deviceType)}`}
                    </span>{/if}
                </td>
                <td class="num">
                  {task.secondsPerInputMp
                    ? $t('benchmark.share.durationSeconds', {
                        seconds: fmtFixed(task.secondsPerInputMp, 2),
                      })
                    : '—'}
                </td>
                <td class="num strong">
                  {task.score !== null ? fmtNumber(task.score) : '—'}
                </td>
                <td class="num">
                  {#if !task.verified}
                    <span class="benchmark-warn-text">{task.status}</span>
                  {:else if task.psnrDb !== null}
                    {$t('benchmark.plainSummary.psnr', { db: fmtFixed(task.psnrDb, 1) })}
                  {:else}
                    {$t('benchmark.tasks.reference')}
                  {/if}
                </td>
              </tr>
            {/each}
          </tbody>
        </table>
      </div>
    </div>
  {/if}

  <div class="setting-block benchmark-board-card">
    <div class="benchmark-board-head">
      <div class="benchmark-board-title">
        <div class="setting-label">
          {$t('benchmark.leaderboard.title')}<HelpTip
            label={$t('benchmark.leaderboard.title')}
            text={scoreHelp}
          />
          {#if boardLoaded}<span class="setting-desc">
              · {formatVersionLabel(boardVersion, $t)}
            </span>{/if}
        </div>
      </div>
      {#if boardLoaded && comparableEntries.length > 0}
        <div
          class="view-switch pane-tabs benchmark-tabs"
          role="tablist"
          aria-label={$t('benchmark.leaderboard.categoryAria')}
        >
          {#each ['overall', 'gpu', 'cpu', 'npu'] as bucket (bucket)}
            <button
              type="button"
              role="tab"
              class:active={activeBucket === bucket}
              aria-selected={activeBucket === bucket}
              on:click={() => (activeBucket = bucket as LeaderboardBucket)}
            >
              {bucket === 'overall' ? $t('benchmark.bucket.overall') : bucket.toUpperCase()}
            </button>
          {/each}
        </div>
      {/if}
    </div>

    {#if noLeaderboard}
      <p class="setting-desc benchmark-board-state" role={running ? undefined : 'status'}>
        {boardFailureText}
      </p>
    {:else if !boardLoaded}
      {#if boardFailure}
        <div class="benchmark-board-state" role="alert">
          <p class="setting-desc">{boardFailureText}</p>
          <button
            type="button"
            class="button compact"
            disabled={loadingBoard}
            on:click={() => void loadBoard()}
          >
            {loadingBoard ? $t('benchmark.leaderboard.loading') : $t('common.tryAgain')}
          </button>
        </div>
      {:else}
        <div class="benchmark-board-state">
          <p class="setting-desc">
            {$t('benchmark.leaderboard.loadIntro')}
          </p>
          <button
            type="button"
            class="button compact"
            disabled={loadingBoard}
            on:click={() => void loadBoard()}
          >
            {loadingBoard
              ? $t('benchmark.leaderboard.loading')
              : $t('benchmark.leaderboard.loadButton')}
          </button>
        </div>
      {/if}
    {:else}
      <p class="setting-desc benchmark-board-stats">
        {boardStats}
      </p>

      {#if boardFailure}
        <div
          class="benchmark-upload-notice benchmark-board-note warn benchmark-board-failure"
          role="alert"
        >
          <span>
            {boardLoadedAt
              ? $t('benchmark.leaderboard.failureWithCached', {
                  error: boardFailureText,
                  when: when(boardLoadedAt, $t),
                })
              : boardFailureText}
          </span>
          <button
            type="button"
            class="link-button"
            disabled={loadingBoard}
            on:click={() => void loadBoard()}
          >
            {loadingBoard ? $t('benchmark.leaderboard.loading') : $t('common.tryAgain')}
          </button>
        </div>
      {/if}

      {#if comparableEntries.length === 0}
        <div class="benchmark-board-empty benchmark-board-state">
          <div>
            <div class="setting-label">
              {communityEntries.length
                ? $t('benchmark.leaderboard.noResultsVersion', {
                    version: formatVersionLabel(boardVersion, $t),
                  })
                : $t('benchmark.leaderboard.noResults')}
            </div>
            <p class="setting-desc">{$t('benchmark.leaderboard.noResultsDesc')}</p>
          </div>
          <button
            type="button"
            class="button compact"
            disabled={loadingBoard}
            on:click={() => void loadBoard()}
          >
            {loadingBoard
              ? $t('benchmark.leaderboard.loading')
              : $t('settings.performance.hardware.refresh')}
          </button>
        </div>
      {:else}
        <div class="benchmark-board-toolbar">
          <input
            type="search"
            class="benchmark-search-input"
            aria-label={$t('benchmark.leaderboard.searchHardware')}
            placeholder={$t('benchmark.leaderboard.searchHardware')}
            bind:value={searchQuery}
          />
          <div class="benchmark-board-filters">
            <div
              class="seg-inline compact"
              role="group"
              aria-label={$t('benchmark.leaderboard.osFilterAria')}
            >
              {#each ['all', 'macOS', 'Windows', 'Linux'] as os (os)}
                <button
                  type="button"
                  class:active={osFilter === os}
                  aria-pressed={osFilter === os}
                  on:click={() => (osFilter = os as LeaderboardOsFilter)}
                >
                  {os === 'all' ? $t('benchmark.leaderboard.osAll') : os}
                </button>
              {/each}
            </div>
            <button
              type="button"
              class="button compact"
              disabled={loadingBoard}
              on:click={() => void loadBoard()}
            >
              {loadingBoard
                ? $t('benchmark.leaderboard.loading')
                : $t('settings.performance.hardware.refresh')}
            </button>
          </div>
        </div>

        {#if summary && !running && placement.score === null}
          <p class="benchmark-upload-notice benchmark-board-note" role="status">
            {$t('benchmark.leaderboard.noCategoryScore', { category: categoryLabel })}
          </p>
        {/if}

        {#if windowed.items.length === 0}
          <div class="benchmark-board-empty">
            <div>
              <div class="setting-label">{$t('benchmark.leaderboard.noMatch')}</div>
            </div>
            <button type="button" class="button compact" on:click={resetFilters}>
              {$t('benchmark.leaderboard.resetFilters')}
            </button>
          </div>
        {:else}
          <div class="benchmark-board-list">
            {#each windowed.items as item (item.type === 'entry' ? item.entry.key : `gap-${item.fromRank}`)}
              {#if item.type === 'gap'}
                <button
                  type="button"
                  class="benchmark-board-gap"
                  on:click={() => (visibleLimit = item.revealLimit)}
                >
                  {$t('benchmark.leaderboard.showGap', {
                    count: fmtNumber(item.hiddenCount),
                    from: item.fromRank !== null ? fmtNumber(item.fromRank) : '',
                    to: item.toRank !== null ? fmtNumber(item.toRank) : '',
                  })}
                </button>
              {:else}
                {@const entry = item.entry}
                {@const val = entryScore(entry)}
                {@const hw = formatEntryHardware(entry, activeBucket, $t)}
                <div class="benchmark-board-row" class:current={entry.isCurrent}>
                  <span class="benchmark-board-rank">{entry.rank ?? '–'}</span>
                  <div class="benchmark-board-info">
                    <div class="benchmark-board-combo">
                      <span class="benchmark-board-headline" title={hw.headline}>
                        {hw.headline}
                      </span>
                      <span class="benchmark-board-badges">
                        {#if entry.isCurrent}
                          <span class="benchmark-pill accent">
                            {entry.isShared
                              ? $t('benchmark.thisComputer')
                              : $t('benchmark.leaderboard.thisComputerNotShared')}
                          </span>
                        {/if}
                        {#if entry.suiteTier === 'quick'}
                          <span class="benchmark-pill muted">
                            {$t('benchmark.leaderboard.quickTest')}
                          </span>
                        {/if}
                      </span>
                    </div>
                    {#if entry.isCurrent && !entry.isShared}
                      <div class="benchmark-board-details">
                        {$t('benchmark.leaderboard.wouldBeRankOf', {
                          rank: placement.wouldBe ? fmtNumber(placement.wouldBe.rank) : '',
                          total: placement.wouldBe ? fmtNumber(placement.wouldBe.total) : '',
                        })}
                      </div>
                    {:else if hw.details}
                      <div class="benchmark-board-details" title={hw.details}>{hw.details}</div>
                    {/if}
                    <div class="benchmark-board-bar">
                      <div
                        class="benchmark-board-bar-fill"
                        style={`width:${Math.max(4, Math.round((val / maxLeaderboardScore) * 100))}%`}
                      ></div>
                    </div>
                  </div>
                  <span class="benchmark-board-score">{fmtNumber(val)}</span>
                </div>
              {/if}
            {/each}
          </div>

          <div class="benchmark-board-more">
            <span class="setting-desc">
              {$t('benchmark.leaderboard.showingCount', {
                count: windowed.totalMatched,
                shown: fmtNumber(windowed.shown),
                total: fmtNumber(windowed.totalMatched),
              })}
            </span>
            <span class="benchmark-board-foot-actions">
              {#if windowed.hasMore}
                <button type="button" class="link-button" on:click={() => (visibleLimit += 50)}>
                  {$t('benchmark.leaderboard.showMore')}
                </button>
              {/if}
              {#if activeLeaderboardUrl}
                <button type="button" class="link-button" on:click={() => void openBoardPage()}>
                  {$t('benchmark.action.openFullBoard')}
                </button>
              {/if}
            </span>
          </div>
          {#if linkProblem?.where === 'board'}
            <p class="benchmark-upload-notice benchmark-board-note" role="status">
              {$t('benchmark.leaderboard.noBrowser')}
              <button type="button" class="link-button" on:click={() => void copyLink()}>
                {linkCopied
                  ? $t('benchmark.feedback.copied')
                  : $t('benchmark.leaderboard.copyLink')}
              </button>
            </p>
          {/if}
        {/if}
      {/if}
    {/if}
  </div>
</div>

{#if showUploadPrompt && summary}
  <Dialog
    backdropClass="benchmark-upload-backdrop"
    dialogClass="benchmark-upload-dialog"
    titleId="bench-upload-title"
    describedBy="bench-upload-lead"
    onClose={dontShare}
  >
    <h3 id="bench-upload-title">{$t('benchmark.share.dialogTitle')}</h3>
    <p class="setting-desc" id="bench-upload-lead">
      {submitFailure
        ? $t('benchmark.share.dialogLeadRetry')
        : $t('benchmark.share.dialogLeadFresh')}
    </p>

    {#if shareLoading}<p>{$t('benchmark.share.preparing')}</p>{:else if shareError}<p role="alert">
        {$t('benchmark.share.prepareFailed')}
      </p>{/if}
    {#if !shareLoading && !shareError}<div class="benchmark-share-sent">
        <div class="setting-label">{$t('benchmark.share.whatIsSent')}</div>
        <dl class="benchmark-share-list">
          {#each shareLines as line (line.label)}
            <dt>{line.label}</dt>
            <dd>{line.value}</dd>
          {/each}
        </dl>
        <div class="benchmark-payload-toggle">
          <button
            type="button"
            class="link-button disclosure-link"
            aria-expanded={inspectPayload}
            on:click={() => (inspectPayload = !inspectPayload)}
          >
            <Icon name={inspectPayload ? 'chevron-down' : 'chevron-right'} size={12} />
            {$t('benchmark.share.showExactData')}
          </button>
          {#if inspectPayload}
            <button type="button" class="link-button" on:click={() => void copyPayloadJson()}>
              {copiedState === 'copied'
                ? $t('benchmark.feedback.copied')
                : $t('benchmark.share.copy')}
            </button>
          {/if}
        </div>
        {#if inspectPayload}
          <pre
            class="benchmark-payload-pre"
            aria-label={$t('benchmark.share.exactDataAria')}>{submissionJson}</pre>
        {/if}
      </div>
    {/if}
    <p class="setting-desc benchmark-share-not-sent">
      {$t('benchmark.share.notSent')}
      <button type="button" class="link-button" on:click={() => void openPrivacy()}>
        {$t('settings.section.privacy')}
      </button>
    </p>
    {#if linkProblem?.where === 'dialog'}
      <p class="benchmark-upload-notice" role="status">
        {$t('benchmark.leaderboard.noBrowser')}
        <button type="button" class="link-button" on:click={() => void copyLink()}>
          {linkCopied ? $t('benchmark.feedback.copied') : $t('benchmark.leaderboard.copyLink')}
        </button>
      </p>
    {/if}

    {#if !summary.uploadEligible}
      <p class="benchmark-upload-notice warn" role="alert">{summary.ineligibleReason}</p>
    {/if}
    {#if submitFailure}
      <div class="benchmark-upload-notice warn" role="alert">
        {submitFailureText(submitFailure.code, $t)}
        {#if submitFailure.code === 'unreachable'}
          <button
            type="button"
            class="link-button"
            disabled={submitting}
            on:click={() => void share()}
          >
            {$t('common.tryAgain')}
          </button>
        {:else if submitFailure.code === 'refused' && submitFailure.detail}
          <button
            type="button"
            class="link-button"
            aria-expanded={showFailureDetails}
            on:click={() => (showFailureDetails = !showFailureDetails)}
          >
            {$t('benchmark.share.details')}
          </button>
          {#if showFailureDetails}<div class="benchmark-failure-detail">
              {submitFailure.detail}
            </div>{/if}
        {/if}
      </div>
    {/if}

    <div class="benchmark-upload-actions">
      <button
        type="button"
        class="button"
        disabled={!summary.uploadEligible ||
          submitting ||
          shareLoading ||
          shareError ||
          !shareSpeeds ||
          sharePreparedAt !== currentCompletedAt}
        on:click={() => void share()}
      >
        {submitting ? $t('benchmark.share.sharing') : $t('benchmark.share.shareButton')}
      </button>
      <button
        type="button"
        class="button"
        data-autofocus
        disabled={submitting}
        on:click={dontShare}
      >
        {$t('benchmark.share.dontShare')}
      </button>
    </div>
  </Dialog>
{/if}

<style>
  .speed-hidden,
  .benchmark-announcement {
    position: absolute;
    width: 1px;
    height: 1px;
    overflow: hidden;
    clip-path: inset(50%);
  }
  .benchmark-live-card {
    container-type: inline-size;
  }
  .device-backend {
    color: var(--secondary);
  }
  .speed-not-downloaded {
    display: block;
    color: var(--secondary);
    font-size: var(--text-sm);
    font-weight: normal;
  }
  .benchmark-tick {
    display: flex;
    align-items: center;
    flex-wrap: wrap;
    gap: var(--space-3);
    font-size: var(--text-md);
  }
  .benchmark-tick label {
    display: flex;
    align-items: center;
    gap: var(--space-3);
  }
  .speed-chart {
    width: 140px;
  }
  .speed-time {
    white-space: nowrap;
  }
  .speed-axis,
  .speed-track {
    position: relative;
  }
  .speed-axis {
    height: 1.5em;
  }
  /* Leave room for the time column while keeping nearby logarithmic ticks legible. */
  .speed-axis.staggered {
    height: 2.6em;
  }
  .speed-axis span {
    position: absolute;
    top: 0;
    left: var(--axis-position);
    transform: translateX(calc(-1 * var(--axis-position)));
    white-space: nowrap;
    font-weight: normal;
    line-height: 1.3;
  }
  .speed-axis.staggered span:nth-child(even) {
    top: 1.3em;
  }
  .speed-axis-line {
    position: absolute;
    height: 12px;
    top: -4px;
    border-left: 1px solid var(--hairline);
  }
  .speed-table .subrow {
    padding-left: 1.5em;
  }
  .speed-table {
    width: 100%;
  }
  .speed-table caption {
    position: absolute;
    width: 1px;
    height: 1px;
    overflow: hidden;
    clip-path: inset(50%);
  }
  .speed-track {
    height: 3px;
    background: var(--hairline);
  }
  .speed-bar {
    min-width: 4px;
    height: 3px;
    background: var(--accent);
    transition: width var(--dur-2) var(--ease);
  }
  .speed-bar.estimate {
    background: transparent;
    outline: 1px solid var(--secondary);
  }
  @media (prefers-reduced-motion: reduce) {
    .speed-bar {
      transition: none;
    }
  }
</style>
