<script lang="ts">
  import { onMount } from 'svelte';
  import HelpTip from './HelpTip.svelte';
  import * as api from './lib/api';
  import { formatBytes } from './lib/format';
  import type { BenchmarkDownloadView } from './lib/benchmarkDownload';
  import { modal } from './lib/modal';
  import {
    buildLeaderboardSubmission,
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
    fetchFailureText,
    finishedBenchmarkRun,
    leaderboardFailure,
    markBenchmarkAsked,
    submissionLines,
    submitFailureText,
    trackBenchmarkRun,
    wasBenchmarkAsked,
    type LeaderboardFailure,
  } from './lib/leaderboardShare';
  import type { LeaderboardFetchResponse, LeaderboardSubmitResponse } from './lib/api';
  import type { AppSnapshot } from './lib/types';

  const UPLOADED_STORAGE_KEY = 'localsr.benchmark.uploaded.v1';
  const LIVE_BOARD_OPT_IN_KEY = 'localsr.benchmark.live_board.v1';
  const DEFAULT_VISIBLE_LIMIT = 12;
  const PRIVACY_URL = 'https://localsr.com/privacy/';
  const SCORE_HELP =
    "The score says how fast this computer upscales and cleans up LocalSR's test photos. 1,000 is a fixed reference score. A score of 2,000 means twice the speed on this test. It is built from seconds per megapixel, and a test counts only when its picture matches the expected one.";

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
  export let initialCommunityEntries: unknown = undefined;
  export let onRun: () => Promise<void> | void = () => {};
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

  let activeBucket: LeaderboardBucket = 'overall';
  let osFilter: LeaderboardOsFilter = 'all';
  let searchQuery = '';
  let visibleLimit = DEFAULT_VISIBLE_LIMIT;

  let communityEntries: LeaderboardEntry[] =
    initialCommunityEntries !== undefined ? parseCommunityEntries(initialCommunityEntries) : [];
  // The board is on screen once one load of this session has answered.
  let boardLoaded = initialCommunityEntries !== undefined;
  let loadingBoard = false;
  let boardFailure: LeaderboardFailure | null = null;
  let boardLoadedAt: Date | null = initialCommunityEntries !== undefined ? new Date() : null;
  let boardUpdatedAt: Date | null = null;
  let boardTotalRuns: number | null = null;
  let boardLeaderboardUrl: string | null = null;

  let showUploadPrompt = false;
  let inspectPayload = false;
  let submitting = false;
  let submitResult: LeaderboardSubmitResponse | null = null;
  let submitFailure: LeaderboardFailure | null = null;
  let showFailureDetails = false;
  let persistedUpload: PersistedUploadRecord | null = null;
  let copiedFeedback = '';
  let copiedTimer: ReturnType<typeof setTimeout> | undefined;
  let linkProblem: { where: 'dialog' | 'board'; url: string } | null = null;
  let linkCopied = false;

  function readPersistedUpload(): PersistedUploadRecord | null {
    let raw: string | null = null;
    try {
      raw = localStorage.getItem(UPLOADED_STORAGE_KEY);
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
      localStorage.setItem(UPLOADED_STORAGE_KEY, JSON.stringify(record));
      localStorage.setItem(LIVE_BOARD_OPT_IN_KEY, '1');
    } catch {
      // Storage may be unavailable in restricted contexts; in-memory state still updates.
    }
  }

  onMount(() => {
    persistedUpload = readPersistedUpload();
    // A build without an address has no board and no share button; asking sends nothing.
    void onCheckConfigured().then(
      (configured) => {
        if (!configured) boardFailure = { code: 'not_configured' };
      },
      () => {},
    );
    // Only a board that was asked for once before loads by itself; nothing else is fetched.
    try {
      if (!boardLoaded && localStorage.getItem(LIVE_BOARD_OPT_IN_KEY) === '1') {
        void loadBoard();
      }
    } catch {
      // Ignore storage access errors.
    }
  });

  $: if (initialCommunityEntries !== undefined) {
    communityEntries = parseCommunityEntries(initialCommunityEntries);
    boardLoaded = true;
  }

  $: currentCompletedAt = snapshot.latest_benchmark?.completed_at_unix ?? 0;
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
  $: summary = summarizeBenchmark(snapshot.latest_benchmark, snapshot.capabilities);
  $: legacyBenchmarkVersion =
    snapshot.latest_benchmark && !summary
      ? snapshot.latest_benchmark.workload_version || 'previous format'
      : '';
  $: suiteLabel =
    summary?.suiteTier === 'standard'
      ? 'Standard suite'
      : summary?.suiteTier === 'quick'
        ? 'Quick suite'
        : 'CPU suite';
  $: appVersion = snapshot.app_version || '0.7.0';
  $: submission = summary
    ? buildLeaderboardSubmission(summary, appVersion, Boolean(snapshot.latest_benchmark?.cpu_avx2))
    : null;
  // The text that is sent and the text under "Show the exact data" are this one string.
  $: submissionJson = submission ? JSON.stringify(submission, null, 2) : '';
  $: shareLines = submission ? submissionLines(submission) : [];
  $: placement = computePlacement(summary, activeBucket, {
    communityEntries,
    osFilter,
    isShared: isCurrentRunShared,
    serverRank: activeServerRank,
    serverTotal: activeServerTotal,
  });
  $: totalCommunityRuns =
    boardTotalRuns ??
    communityEntries.reduce((sum, entry) => sum + Math.max(1, entry.runs ?? 1), 0);
  $: windowed = windowLeaderboardEntries(placement.entries, searchQuery, visibleLimit);
  $: maxAccelScore = Math.max(1, ...(summary?.accelerators.map((a) => a.score ?? 0) ?? [1]));
  $: maxLeaderboardScore = placement.entries.reduce(
    (most, entry) => Math.max(most, entryScore(entry)),
    1,
  );
  $: progressPercent = Math.max(0, Math.min(100, Math.round(snapshot.runtime.progress ?? 0)));
  $: stageLabel =
    snapshot.runtime.status_detail ||
    snapshot.runtime.status_title ||
    'Preparing benchmark workloads…';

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
    $finishedBenchmarkRun !== null &&
    $finishedBenchmarkRun === currentCompletedAt &&
    !wasBenchmarkAsked(currentCompletedAt)
  ) {
    markBenchmarkAsked(currentCompletedAt);
    if (summary?.overallScore && summary.uploadEligible && !isCurrentRunShared) openShareDialog();
  }

  function flashCopied(label: string): void {
    copiedFeedback = label;
    clearTimeout(copiedTimer);
    copiedTimer = setTimeout(() => {
      copiedFeedback = '';
    }, 2000);
  }

  async function copySummary(): Promise<void> {
    if (!summary) return;
    try {
      await navigator.clipboard.writeText(formatPlainBenchmarkSummary(summary, appVersion));
      flashCopied('Summary copied');
    } catch {
      flashCopied('Copy failed');
    }
  }

  async function copyPayloadJson(): Promise<void> {
    if (!submissionJson) return;
    try {
      await navigator.clipboard.writeText(submissionJson);
      flashCopied('Copied');
    } catch {
      flashCopied('Copy failed');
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
      boardTotalRuns = typeof res.total_runs === 'number' ? res.total_runs : null;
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
    if (!submission || !summary?.uploadEligible || submitting || isCurrentRunShared) return;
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
        boardTotalRuns = null;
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
    submitFailure = null;
    showFailureDetails = false;
    inspectPayload = false;
    linkProblem = null;
    showUploadPrompt = true;
  }

  function dontShare(): void {
    if (submitting) return;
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

  function formatPeerComparison(deltaPercent: number, runs: number): string {
    const noun = runs === 1 ? 'other result' : 'other results';
    if (Math.abs(deltaPercent) <= 3) {
      return `Same as ${runs} ${noun} for this hardware`;
    }
    const sign = deltaPercent > 0 ? '+' : '';
    return `${sign}${deltaPercent}% against ${runs} ${noun} for this hardware`;
  }

  function when(date: Date): string {
    const time = date.toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' });
    return date.toDateString() === new Date().toDateString()
      ? `today ${time}`
      : `${date.toLocaleDateString([], { day: 'numeric', month: 'short' })} ${time}`;
  }

  $: boardStats =
    communityEntries.length > 0
      ? `${totalCommunityRuns.toLocaleString()} ${totalCommunityRuns === 1 ? 'result' : 'results'} from ${communityEntries.length.toLocaleString()} ${communityEntries.length === 1 ? 'computer' : 'computers'}${boardUpdatedAt ? ` · updated ${when(boardUpdatedAt)}` : ''}`
      : '';
  $: boardFailureText = boardFailure ? fetchFailureText(boardFailure.code) : '';
  $: noLeaderboard = boardFailure?.code === 'not_configured';
  $: canShare = Boolean(summary?.overallScore) && !noLeaderboard;
  $: categoryLabel = activeBucket === 'overall' ? 'Overall' : activeBucket.toUpperCase();
</script>

<div class="benchmark-panel">
  <div class="setting-block benchmark-hw-card">
    <div class="benchmark-hw-top">
      <div>
        <div class="setting-label">This computer</div>
        <p class="setting-desc benchmark-hw-combo">{hardware.display}</p>
      </div>
      <div class="benchmark-hw-actions">
        {#if running}
          <button type="button" class="button danger compact" on:click={() => void onCancel()}
            >Cancel</button
          >
        {:else}
          <button
            type="button"
            class="button primary compact"
            disabled={busy || Boolean(blockReason)}
            title={blockReason ||
              (downloadView?.missing.length
                ? `Downloads ${downloadView.missing.map((model) => model.name).join(', ')} for the test.`
                : undefined)}
            on:click={() => void onRun()}
            >{error && downloadView?.missing.length
              ? 'Try again'
              : downloadView?.missing.length
                ? `Download ${formatBytes(downloadView.missing.reduce((sum, model) => sum + model.size_bytes, 0))}, then run`
                : summary
                  ? 'Run again'
                  : 'Run benchmark'}</button
          >
        {/if}
      </div>
    </div>
    {#if downloadView?.missing.length && downloadView.installed.length && !running && !downloadView.downloading}
      <button
        type="button"
        class="link-button"
        disabled={busy || Boolean(blockReason)}
        title={`Runs the short test with ${downloadView.installed.map((model) => model.name).join(', ')}.`}
        on:click={downloadView.onShortRun}>Run with what is installed</button
      >
    {/if}
    {#if downloadView?.downloading}
      <p role="status">
        Downloading {downloadView.missing.find(
          (model) => model.model_id === downloadView?.downloading,
        )?.name ?? downloadView.downloading}… {Math.round(downloadView.progress)}%
      </p>
      <button type="button" class="button compact" on:click={downloadView.onCancelDownload}
        >Cancel download</button
      >
    {/if}
    <p class="setting-desc benchmark-hw-note">
      Tests CPU (with core-thread check), GPU, and Neural Engine across LocalSR's upscaling and
      cleanup workloads with PSNR accuracy verification. Results stay on this computer unless you
      share them.
    </p>
    {#if legacyBenchmarkVersion && !running && !error}
      <p class="benchmark-upload-notice" role="status">
        Saved benchmark is from an earlier format ({legacyBenchmarkVersion}). Run benchmark to
        measure CPU, GPU, and NPU scores.
      </p>
    {/if}
    {#if blockReason && !running}
      <p class="benchmark-upload-notice" role="status">{blockReason}</p>
    {/if}
    {#if error}
      <p class="benchmark-upload-notice warn" role="alert">{error}</p>
    {/if}
  </div>

  {#if running}
    <div class="setting-block benchmark-live-card" role="status" aria-live="polite">
      <div class="benchmark-live-head">
        <span class="setting-label">Running benchmark…</span>
        <span class="benchmark-pct">{progressPercent}%</span>
      </div>
      <div class="benchmark-progress-track">
        <div class="benchmark-progress-fill" style={`width:${progressPercent}%`}></div>
      </div>
      <p class="setting-desc">{stageLabel}</p>
    </div>
  {/if}

  {#if summary && !running}
    <div class="setting-block benchmark-hero-card">
      <div class="benchmark-hero-top">
        <div class="benchmark-hero-score-wrap">
          <div class="benchmark-hero-score">{summary.overallScore?.toLocaleString() ?? '—'}</div>
          <div class="benchmark-hero-meta">
            <span class="benchmark-hero-caption"
              >Overall score<HelpTip label="Overall score" text={SCORE_HELP} /></span
            >
            <span class="benchmark-pill" class:warn={!summary.stable}>
              {summary.stable
                ? `Stable, ${summary.maxCvPercent.toFixed(1)}% CV`
                : `High variance, ${summary.maxCvPercent.toFixed(1)}% CV`}
            </span>
            <span class="benchmark-pill muted">{suiteLabel}</span>
            {#if placement.peerComparison}
              <span class="benchmark-pill">
                {formatPeerComparison(
                  placement.peerComparison.deltaPercent,
                  placement.peerComparison.runs,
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

      <div class="benchmark-accel-grid">
        {#each summary.accelerators as accel (accel.bucket)}
          <div class="benchmark-accel-card" class:absent={accel.score === null}>
            <div class="benchmark-accel-head">
              <span class="benchmark-accel-tag">{accel.label}</span>
              {#if accel.verified}
                <span class="benchmark-verified">Verified</span>
              {/if}
            </div>
            <div class="benchmark-accel-score">
              {accel.score !== null ? accel.score.toLocaleString() : '—'}
            </div>
            <div class="benchmark-accel-name" title={accel.deviceName || accel.statusNote}>
              {accel.deviceName || accel.statusNote || 'Not present'}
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
          <button type="button" class="button compact" on:click={() => void copySummary()}
            >Copy summary</button
          >
          <button type="button" class="button compact" on:click={() => void onExport()}
            >Export JSON…</button
          >
          {#if copiedFeedback}<span class="benchmark-copied">{copiedFeedback}</span>{/if}
        </div>
        {#if isCurrentRunShared}
          <div class="benchmark-actions-right">
            <button type="button" class="button compact" disabled>Shared</button>
            {#if activeLeaderboardUrl}
              <button type="button" class="link-button" on:click={() => void openBoardPage()}
                >Open the full board</button
              >
            {/if}
          </div>
        {:else if canShare}
          <button
            type="button"
            class="button compact"
            disabled={!summary.uploadEligible}
            title={summary.uploadEligible ? undefined : summary.ineligibleReason}
            on:click={openShareDialog}>Share this result…</button
          >
        {/if}
      </div>
      {#if downloadView?.added.length && !showUploadPrompt}
        <p class="benchmark-upload-notice">
          Downloaded for this test: {downloadView.added.map((model) => model.name).join(', ')} ({formatBytes(
            downloadView.added.reduce((sum, model) => sum + model.size_bytes, 0),
          )}).
          <button
            type="button"
            class="link-button"
            disabled={downloadView.removalBusy}
            title={downloadView.removalBusy
              ? 'Finish or cancel the current work first.'
              : 'Quick and Best use these models. If you remove them, LocalSR downloads them again when you upscale.'}
            on:click={downloadView.onRemove}>Remove them</button
          >
          ·
          <button type="button" class="link-button" on:click={downloadView.onKeep}>Keep</button>
        </p>
      {/if}
      {#if downloadView?.removalMessage}<p role="status">{downloadView.removalMessage}</p>{/if}
      {#if canShare && !isCurrentRunShared && !summary.uploadEligible}
        <p class="benchmark-upload-notice benchmark-share-reason" role="status">
          {summary.ineligibleReason}
        </p>
      {/if}
    </div>

    <div class="setting-block benchmark-tasks-card">
      <div class="setting-label" id="benchmark-tasks-heading">Task breakdown</div>
      <p class="setting-desc">
        Each workload is timed in seconds per input megapixel and scored on the same speed scale as
        the overall score.
      </p>
      <div class="benchmark-table-wrap" role="region" aria-labelledby="benchmark-tasks-heading">
        <table class="benchmark-table">
          <thead>
            <tr>
              <th>Workload</th>
              <th>Device</th>
              <th class="num">Time / MP</th>
              <th class="num">Score</th>
              <th class="num">Accuracy</th>
            </tr>
          </thead>
          <tbody>
            {#each summary.tasks as task (task.id)}
              <tr class:unverified={!task.verified}>
                <td>{task.label}</td>
                <td>{task.deviceName}</td>
                <td class="num">
                  {task.secondsPerInputMp ? `${task.secondsPerInputMp.toFixed(2)} s` : '—'}
                </td>
                <td class="num strong">
                  {task.score !== null ? task.score.toLocaleString() : '—'}
                </td>
                <td class="num">
                  {#if !task.verified}
                    <span class="benchmark-warn-text">{task.status}</span>
                  {:else if task.psnrDb !== null}
                    {task.psnrDb.toFixed(1)} dB
                  {:else}
                    Reference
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
          Public leaderboard<HelpTip label="Public leaderboard" text={SCORE_HELP} />
        </div>
      </div>
      {#if boardLoaded && communityEntries.length > 0}
        <div
          class="view-switch pane-tabs benchmark-tabs"
          role="tablist"
          aria-label="Leaderboard category"
        >
          {#each ['overall', 'gpu', 'cpu', 'npu'] as bucket (bucket)}
            <button
              type="button"
              role="tab"
              class:active={activeBucket === bucket}
              aria-selected={activeBucket === bucket}
              on:click={() => (activeBucket = bucket as LeaderboardBucket)}
              >{bucket === 'overall' ? 'Overall' : bucket.toUpperCase()}</button
            >
          {/each}
        </div>
      {/if}
    </div>

    {#if noLeaderboard}
      <p class="setting-desc benchmark-board-state" role="status">{boardFailureText}</p>
    {:else if !boardLoaded}
      {#if boardFailure}
        <div class="benchmark-board-state" role="alert">
          <p class="setting-desc">{boardFailureText}</p>
          <button
            type="button"
            class="button compact"
            disabled={loadingBoard}
            on:click={() => void loadBoard()}>{loadingBoard ? 'Loading…' : 'Try again'}</button
          >
        </div>
      {:else}
        <div class="benchmark-board-state">
          <p class="setting-desc">
            See how other computers score. Loading it contacts localsr.com.
          </p>
          <button
            type="button"
            class="button compact"
            disabled={loadingBoard}
            on:click={() => void loadBoard()}>{loadingBoard ? 'Loading…' : 'Load the board'}</button
          >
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
          <span
            >{boardFailureText}{boardLoadedAt
              ? ` Showing the board from ${when(boardLoadedAt)}.`
              : ''}</span
          >
          <button
            type="button"
            class="link-button"
            disabled={loadingBoard}
            on:click={() => void loadBoard()}>{loadingBoard ? 'Loading…' : 'Try again'}</button
          >
        </div>
      {/if}

      {#if communityEntries.length === 0}
        <div class="benchmark-board-empty benchmark-board-state">
          <div>
            <div class="setting-label">No results yet</div>
            <p class="setting-desc">Run the benchmark and share your result to be the first.</p>
          </div>
          <button
            type="button"
            class="button compact"
            disabled={loadingBoard}
            on:click={() => void loadBoard()}>{loadingBoard ? 'Loading…' : 'Refresh'}</button
          >
        </div>
      {:else}
        <div class="benchmark-board-toolbar">
          <input
            type="search"
            class="benchmark-search-input"
            aria-label="Search hardware"
            placeholder="Search hardware"
            bind:value={searchQuery}
          />
          <div class="benchmark-board-filters">
            <div class="seg-inline compact" role="group" aria-label="Operating system filter">
              {#each ['all', 'macOS', 'Windows', 'Linux'] as os (os)}
                <button
                  type="button"
                  class:active={osFilter === os}
                  aria-pressed={osFilter === os}
                  on:click={() => (osFilter = os as LeaderboardOsFilter)}
                  >{os === 'all' ? 'All' : os}</button
                >
              {/each}
            </div>
            <button
              type="button"
              class="button compact"
              disabled={loadingBoard}
              on:click={() => void loadBoard()}>{loadingBoard ? 'Loading…' : 'Refresh'}</button
            >
          </div>
        </div>

        {#if summary && !running && placement.score === null}
          <p class="benchmark-upload-notice benchmark-board-note" role="status">
            This computer has no verified {categoryLabel} score in the latest benchmark run.
          </p>
        {/if}

        {#if windowed.items.length === 0}
          <div class="benchmark-board-empty">
            <div>
              <div class="setting-label">No computers match</div>
            </div>
            <button type="button" class="button compact" on:click={resetFilters}
              >Reset filters</button
            >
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
                  Show {item.hiddenCount.toLocaleString()} more between {item.fromRank} and {item.toRank}
                </button>
              {:else}
                {@const entry = item.entry}
                {@const val = entryScore(entry)}
                {@const hw = formatEntryHardware(entry, activeBucket)}
                <div class="benchmark-board-row" class:current={entry.isCurrent}>
                  <span class="benchmark-board-rank">{entry.rank ?? '–'}</span>
                  <div class="benchmark-board-info">
                    <div class="benchmark-board-combo">
                      <span class="benchmark-board-headline" title={hw.headline}>{hw.headline}</span
                      >
                      <span class="benchmark-board-badges">
                        {#if entry.isCurrent}
                          <span class="benchmark-pill accent"
                            >{entry.isShared ? 'This computer' : 'This computer · not shared'}</span
                          >
                        {/if}
                        {#if entry.suiteTier === 'quick'}
                          <span class="benchmark-pill muted">Quick test</span>
                        {/if}
                      </span>
                    </div>
                    {#if entry.isCurrent && !entry.isShared}
                      <div class="benchmark-board-details">
                        would be {placement.wouldBe?.rank.toLocaleString()} of {placement.wouldBe?.total.toLocaleString()}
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
                  <span class="benchmark-board-score">{val.toLocaleString()}</span>
                </div>
              {/if}
            {/each}
          </div>

          <div class="benchmark-board-more">
            <span class="setting-desc">
              Showing {windowed.shown.toLocaleString()} of {windowed.totalMatched.toLocaleString()} computers
            </span>
            <span class="benchmark-board-foot-actions">
              {#if windowed.hasMore}
                <button type="button" class="link-button" on:click={() => (visibleLimit += 50)}
                  >Show more</button
                >
              {/if}
              {#if activeLeaderboardUrl}
                <button type="button" class="link-button" on:click={() => void openBoardPage()}
                  >Open the full board</button
                >
              {/if}
            </span>
          </div>
          {#if linkProblem?.where === 'board'}
            <p class="benchmark-upload-notice benchmark-board-note" role="status">
              No web browser is set up on this system.
              <button type="button" class="link-button" on:click={() => void copyLink()}
                >{linkCopied ? 'Copied' : 'Copy link'}</button
              >
            </p>
          {/if}
        {/if}
      {/if}
    {/if}
  </div>
</div>

{#if showUploadPrompt && summary}
  <div class="modal-backdrop benchmark-upload-backdrop" role="presentation">
    <div
      class="modal benchmark-upload-dialog"
      role="dialog"
      aria-modal="true"
      aria-labelledby="bench-upload-title"
      aria-describedby="bench-upload-lead"
      tabindex="-1"
      use:modal={dontShare}
    >
      <h3 id="bench-upload-title">Share this result on the public leaderboard?</h3>
      <p class="setting-desc" id="bench-upload-lead">
        {#if !submitFailure}Nothing has been sent.
        {/if}If you share, LocalSR sends the list below to leaderboard.localsr.com, where anyone can
        see it.
      </p>

      <div class="benchmark-share-sent">
        <div class="setting-label">What is sent</div>
        <dl class="benchmark-share-list">
          {#each shareLines as line (line.label)}
            <dt>{line.label}</dt>
            <dd>{line.value}</dd>
          {/each}
        </dl>
        <div class="benchmark-payload-toggle">
          <button
            type="button"
            class="link-button"
            aria-expanded={inspectPayload}
            on:click={() => (inspectPayload = !inspectPayload)}
            >{inspectPayload ? '▾' : '▸'} Show the exact data</button
          >
          {#if inspectPayload}
            <button type="button" class="link-button" on:click={() => void copyPayloadJson()}
              >{copiedFeedback === 'Copied' ? 'Copied' : 'Copy'}</button
            >
          {/if}
        </div>
        {#if inspectPayload}
          <pre class="benchmark-payload-pre" aria-label="The exact data">{submissionJson}</pre>
        {/if}
      </div>

      <p class="setting-desc benchmark-share-not-sent">
        Not sent: files, pictures, file names, your name or an account. Your IP address is not
        stored. The service stores the submission and time rounded to the hour, but nothing about
        the sender. To request removal, describe the hardware via Privacy; the app cannot remove it.
        <button type="button" class="link-button" on:click={() => void openPrivacy()}
          >Privacy</button
        >
      </p>
      {#if linkProblem?.where === 'dialog'}
        <p class="benchmark-upload-notice" role="status">
          No web browser is set up on this system.
          <button type="button" class="link-button" on:click={() => void copyLink()}
            >{linkCopied ? 'Copied' : 'Copy link'}</button
          >
        </p>
      {/if}

      {#if !summary.uploadEligible}
        <p class="benchmark-upload-notice warn" role="alert">{summary.ineligibleReason}</p>
      {/if}
      {#if submitFailure}
        <div class="benchmark-upload-notice warn" role="alert">
          {submitFailureText(submitFailure.code)}
          {#if submitFailure.code === 'unreachable'}
            <button
              type="button"
              class="link-button"
              disabled={submitting}
              on:click={() => void share()}>Try again</button
            >
          {:else if submitFailure.code === 'refused' && submitFailure.detail}
            <button
              type="button"
              class="link-button"
              aria-expanded={showFailureDetails}
              on:click={() => (showFailureDetails = !showFailureDetails)}>Details</button
            >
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
          disabled={!summary.uploadEligible || submitting}
          on:click={() => void share()}>{submitting ? 'Sharing…' : 'Share'}</button
        >
        <button
          type="button"
          class="button"
          data-autofocus
          disabled={submitting}
          on:click={dontShare}>Don't share</button
        >
      </div>
    </div>
  </div>
{/if}
