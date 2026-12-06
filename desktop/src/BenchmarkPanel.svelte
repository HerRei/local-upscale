<script lang="ts">
  import { onMount } from 'svelte';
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
    type LeaderboardSource,
  } from './lib/benchmarkScore';
  import type { LeaderboardFetchResponse, LeaderboardSubmitResponse } from './lib/api';
  import type { AppSnapshot } from './lib/types';

  const UPLOADED_STORAGE_KEY = 'localsr.benchmark.uploaded.v1';
  const LIVE_BOARD_OPT_IN_KEY = 'localsr.benchmark.live_board.v1';
  const DEFAULT_VISIBLE_LIMIT = 12;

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
  export let initialCommunityEntries: unknown = undefined;
  export let onRun: () => Promise<void> | void = () => {};
  export let onCancel: () => Promise<void> | void = () => {};
  export let onExport: () => Promise<void> | void = () => {};
  export let onFetchLeaderboard: () => Promise<LeaderboardFetchResponse> = async () => ({
    status: 'endpoint_not_configured',
    message: 'Public leaderboard is not live yet. Showing built-in reference baselines.',
    entries: [],
  });
  export let onSubmitLeaderboard: (
    payload: unknown,
  ) => Promise<LeaderboardSubmitResponse> = async () => ({
    status: 'endpoint_not_configured',
    message:
      "The public LocalSR leaderboard server isn't live yet. Your anonymized submission JSON is ready to copy or export locally.",
  });

  let activeBucket: LeaderboardBucket = 'overall';
  let boardSource: LeaderboardSource = 'all';
  let osFilter: LeaderboardOsFilter = 'all';
  let searchQuery = '';
  let visibleLimit = DEFAULT_VISIBLE_LIMIT;

  let communityEntries: LeaderboardEntry[] =
    initialCommunityEntries !== undefined ? parseCommunityEntries(initialCommunityEntries) : [];
  let loadingBoard = false;
  let boardNote = '';
  let boardLeaderboardUrl: string | null = null;

  let showUploadPrompt = false;
  let inspectPayload = false;
  let submitting = false;
  let submitResult: LeaderboardSubmitResponse | null = null;
  let submitError = '';
  let persistedUpload: PersistedUploadRecord | null = null;
  let copiedFeedback = '';
  let copiedTimer: ReturnType<typeof setTimeout> | undefined;
  let pendingUploadPrompt = false;
  let lastPromptedTimestamp = snapshot.latest_benchmark?.completed_at_unix ?? 0;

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
      message: typeof parsed.message === 'string' ? parsed.message : 'Uploaded to leaderboard.',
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
    try {
      if (
        communityEntries.length === 0 &&
        localStorage.getItem(LIVE_BOARD_OPT_IN_KEY) === '1'
      ) {
        void refreshLeaderboard(true);
      }
    } catch {
      // Ignore storage access errors.
    }
  });

  $: if (initialCommunityEntries !== undefined) {
    communityEntries = parseCommunityEntries(initialCommunityEntries);
  }

  $: currentCompletedAt = snapshot.latest_benchmark?.completed_at_unix ?? 0;
  $: isCurrentRunUploaded = Boolean(
    submitResult?.status === 'uploaded' ||
      (persistedUpload &&
        currentCompletedAt > 0 &&
        persistedUpload.completedAtUnix === currentCompletedAt),
  );
  $: activeServerRank =
    submitResult?.status === 'uploaded'
      ? (submitResult.rank ?? null)
      : isCurrentRunUploaded
        ? (persistedUpload?.rank ?? null)
        : null;
  $: activeServerTotal =
    submitResult?.status === 'uploaded'
      ? (submitResult.total_entries ?? null)
      : isCurrentRunUploaded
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
  $: submissionJson = submission ? JSON.stringify(submission, null, 2) : '';
  $: effectiveSource =
    communityEntries.length === 0 && boardSource === 'community' ? 'all' : boardSource;
  $: placement = computePlacement(summary, activeBucket, {
    communityEntries,
    source: effectiveSource,
    osFilter,
    isUploaded: isCurrentRunUploaded,
    serverRank: activeServerRank,
    serverTotal: activeServerTotal,
  });
  $: totalCommunityRunsAll = communityEntries.reduce(
    (sum, entry) => sum + Math.max(1, entry.runs ?? 1),
    0,
  );
  $: windowed = windowLeaderboardEntries(placement.entries, searchQuery, visibleLimit);
  $: maxAccelScore = Math.max(
    1,
    ...(summary?.accelerators.map((a) => a.score ?? 0) ?? [1]),
  );
  $: maxLeaderboardScore = Math.max(
    1,
    ...placement.entries.map((entry) => entryScore(entry)),
  );
  $: progressPercent = Math.max(0, Math.min(100, Math.round(snapshot.runtime.progress ?? 0)));
  $: stageLabel =
    snapshot.runtime.status_detail ||
    snapshot.runtime.status_title ||
    'Preparing benchmark workloads…';

  // Reset pagination when switching bucket, source, OS filter, or search text.
  $: {
    void activeBucket;
    void effectiveSource;
    void osFilter;
    void searchQuery;
    visibleLimit = DEFAULT_VISIBLE_LIMIT;
  }

  // Prompt the user once after a benchmark run completes (even if latest_benchmark lands a tick after running turns false).
  $: {
    const completedAt = snapshot.latest_benchmark?.completed_at_unix ?? 0;
    if (running) {
      pendingUploadPrompt = true;
    } else if (
      pendingUploadPrompt &&
      summary &&
      summary.overallScore &&
      completedAt !== lastPromptedTimestamp
    ) {
      pendingUploadPrompt = false;
      lastPromptedTimestamp = completedAt;
      submitResult = null;
      submitError = '';
      showUploadPrompt = true;
    }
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
      flashCopied('JSON copied');
    } catch {
      flashCopied('Copy failed');
    }
  }

  async function refreshLeaderboard(silentWhenUnconfigured = false): Promise<void> {
    if (loadingBoard) return;
    loadingBoard = true;
    if (!silentWhenUnconfigured) boardNote = '';
    try {
      try {
        localStorage.setItem(LIVE_BOARD_OPT_IN_KEY, '1');
      } catch {
        // Ignore storage errors.
      }
      const res = await onFetchLeaderboard();
      if (res.leaderboard_url && res.leaderboard_url.startsWith('https://')) {
        boardLeaderboardUrl = res.leaderboard_url;
      }
      if (res.status === 'endpoint_not_configured') {
        if (!silentWhenUnconfigured) {
          boardNote =
            res.message ||
            'Public leaderboard is not live yet. Showing built-in reference baselines.';
        }
        return;
      }
      const parsed = parseCommunityEntries(res.entries);
      communityEntries = parsed;
      boardNote =
        parsed.length === 0
          ? 'No community runs uploaded yet. Be the first to submit a benchmark.'
          : '';
    } catch (err) {
      if (!silentWhenUnconfigured) {
        boardNote = String(err).replace(/^Error:\s*/, '');
      }
    } finally {
      loadingBoard = false;
    }
  }

  async function confirmUpload(): Promise<void> {
    if (!submission || !summary?.uploadEligible || submitting || isCurrentRunUploaded) return;
    submitting = true;
    submitError = '';
    try {
      const response = await onSubmitLeaderboard(submission);
      submitResult = response;
      if (response.status === 'uploaded') {
        if (response.entries !== undefined) {
          const parsed = parseCommunityEntries(response.entries);
          if (parsed.length > 0) communityEntries = parsed;
        } else {
          void refreshLeaderboard(true);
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
      }
    } catch (err) {
      submitError = String(err).replace(/^Error:\s*/, '');
    } finally {
      submitting = false;
    }
  }

  function openUploadDialog(): void {
    submitError = '';
    if (isCurrentRunUploaded && persistedUpload && !submitResult) {
      submitResult = {
        status: 'uploaded',
        message: persistedUpload.message,
        rank: persistedUpload.rank,
        percentile: persistedUpload.percentile,
        total_entries: persistedUpload.totalEntries,
        leaderboard_url: persistedUpload.leaderboardUrl,
      };
    } else if (!isCurrentRunUploaded) {
      submitResult = null;
    }
    showUploadPrompt = true;
  }

  function resetFilters(): void {
    searchQuery = '';
    osFilter = 'all';
    boardSource = 'all';
  }

  function entryScore(entry: LeaderboardEntry): number {
    if (activeBucket === 'gpu') return entry.gpuScore ?? 0;
    if (activeBucket === 'cpu') return entry.cpuScore ?? 0;
    if (activeBucket === 'npu') return entry.npuScore ?? 0;
    return entry.overall;
  }

  function formatPeerComparison(deltaPercent: number, runs: number): string {
    const noun = runs === 1 ? 'peer run' : 'peer runs';
    if (Math.abs(deltaPercent) <= 3) {
      return `Matches ${runs} ${noun}`;
    }
    const sign = deltaPercent > 0 ? '+' : '';
    return `${sign}${deltaPercent}% vs ${runs} ${noun}`;
  }
</script>

<div class="benchmark-panel">
  <div class="setting-block benchmark-hw-card">
    <div class="benchmark-hw-top">
      <div>
        <div class="setting-label">This machine</div>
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
            title={blockReason || undefined}
            on:click={() => void onRun()}
            >{summary ? 'Run again' : 'Run benchmark'}</button
          >
        {/if}
      </div>
    </div>
    <p class="setting-desc benchmark-hw-note">
      Tests CPU (with core-thread check), GPU, and Neural Engine across LocalSR's upscaling and
      cleanup workloads with PSNR accuracy verification. Results stay local unless you choose to
      upload after finishing.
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
            <span class="benchmark-hero-caption">Overall Score (Ref = 1,000)</span>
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
        {#if placement.rankHeadline}
          <div class="benchmark-rank-box">
            <div class="benchmark-rank-main">{placement.rankHeadline}</div>
            <div class="benchmark-rank-sub">{placement.rankSubline}</div>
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
        <button
          type="button"
          class={isCurrentRunUploaded ? 'button compact' : 'button primary compact'}
          on:click={openUploadDialog}
          >{isCurrentRunUploaded ? 'Uploaded' : 'Upload to leaderboard…'}</button
        >
      </div>
    </div>

    <div class="setting-block benchmark-tasks-card">
      <div class="setting-label" id="benchmark-tasks-heading">Task breakdown</div>
      <p class="setting-desc">
        Each workload is timed in seconds per input megapixel and normalized against a reference
        Apple M1 Pro baseline (1,000 pts).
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
      <div>
        <div class="setting-label">Leaderboard placement</div>
        <p class="setting-desc">
          {#if communityEntries.length > 0}
            Comparing against {totalCommunityRunsAll.toLocaleString()} uploaded community
            {totalCommunityRunsAll === 1 ? 'run' : 'runs'}{effectiveSource === 'all'
              ? ' and 9 reference baselines'
              : ''}.
          {:else}
            Compare your CPU, GPU, NPU, and RAM setup against reference hardware baselines.
          {/if}
        </p>
      </div>
      <div class="seg-inline" role="tablist" aria-label="Leaderboard category">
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
    </div>

    <div class="benchmark-board-toolbar">
      <input
        type="search"
        class="benchmark-search-input"
        aria-label="Filter leaderboard hardware"
        placeholder="Filter CPU, GPU, OS…"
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
              >{os === 'all' ? 'All OS' : os}</button
            >
          {/each}
        </div>

        {#if communityEntries.length > 0}
          <div class="seg-inline compact" role="group" aria-label="Leaderboard source">
            <button
              type="button"
              class:active={effectiveSource === 'all'}
              aria-pressed={effectiveSource === 'all'}
              on:click={() => (boardSource = 'all')}>All</button
            >
            <button
              type="button"
              class:active={effectiveSource === 'community'}
              aria-pressed={effectiveSource === 'community'}
              on:click={() => (boardSource = 'community')}
              >Community ({communityEntries.length})</button
            >
            <button
              type="button"
              class:active={effectiveSource === 'reference'}
              aria-pressed={effectiveSource === 'reference'}
              on:click={() => (boardSource = 'reference')}>Baselines</button
            >
          </div>
          <button
            type="button"
            class="button compact"
            disabled={loadingBoard}
            on:click={() => void refreshLeaderboard(false)}
            >{loadingBoard ? 'Refreshing…' : 'Refresh'}</button
          >
        {:else}
          <button
            type="button"
            class="button compact"
            disabled={loadingBoard}
            on:click={() => void refreshLeaderboard(false)}
            >{loadingBoard ? 'Loading…' : 'Load community scores'}</button
          >
        {/if}
      </div>
    </div>

    {#if boardNote}
      <p class="benchmark-upload-notice benchmark-board-note" role="status">{boardNote}</p>
    {/if}

    {#if summary && !running && placement.score === null}
      <p class="benchmark-upload-notice benchmark-board-note" role="status">
        This machine has no verified {activeBucket.toUpperCase()} score in the latest benchmark run.
      </p>
    {/if}

    {#if windowed.items.length === 0}
      <div class="benchmark-board-empty">
        <p class="setting-desc">No leaderboard entries match the current filter.</p>
        <button type="button" class="button compact" on:click={resetFilters}>Reset filters</button>
      </div>
    {:else}
      <div class="benchmark-board-list">
        {#each windowed.items as item (item.type === 'entry' ? item.entry.id : `gap-${item.fromRank}`)}
          {#if item.type === 'gap'}
            <button
              type="button"
              class="benchmark-board-gap"
              on:click={() => (visibleLimit = windowed.totalMatched)}
            >
              Show {item.hiddenCount.toLocaleString()}
              {item.hiddenCount === 1 ? 'entry' : 'entries'} between #{item.fromRank} and #{item.toRank}
            </button>
          {:else}
            {@const entry = item.entry}
            {@const val = entryScore(entry)}
            {@const hw = formatEntryHardware(entry)}
            <div class="benchmark-board-row" class:current={entry.isCurrent}>
              <span class="benchmark-board-rank">#{entry.rank}</span>
              <div class="benchmark-board-info">
                <div class="benchmark-board-combo">
                  <span class="benchmark-board-headline">{hw.headline}</span>
                  <span class="benchmark-board-badges">
                    {#if entry.isCurrent}
                      <span class="benchmark-pill accent"
                        >{entry.isUploaded ? 'This machine (uploaded)' : 'This machine'}</span
                      >
                    {:else if entry.reference && communityEntries.length > 0}
                      <span class="benchmark-pill muted">Baseline</span>
                    {:else if !entry.reference && (entry.runs ?? 1) > 1}
                      <span class="benchmark-pill muted">{entry.runs?.toLocaleString()} runs</span>
                    {/if}
                    {#if entry.suiteTier === 'quick'}
                      <span class="benchmark-pill muted">Quick suite</span>
                    {/if}
                  </span>
                </div>
                {#if hw.details}
                  <div class="benchmark-board-details">{hw.details}</div>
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

      {#if windowed.hasMore}
        <div class="benchmark-board-more">
          <span class="setting-desc">
            Showing {windowed.items.filter((i) => i.type === 'entry').length} of {windowed.totalMatched.toLocaleString()}
            hardware configurations
          </span>
          <button
            type="button"
            class="button compact"
            on:click={() => (visibleLimit += 50)}>Show more</button
          >
        </div>
      {/if}
    {/if}
  </div>
</div>

{#if showUploadPrompt && summary}
  <div class="modal-backdrop benchmark-upload-backdrop" role="presentation">
    <div
      class="modal-card benchmark-upload-dialog"
      role="dialog"
      aria-modal="true"
      aria-labelledby="bench-upload-title"
      tabindex="-1"
      use:modal={() => (showUploadPrompt = false)}
    >
      <h3 id="bench-upload-title">Upload benchmark to the LocalSR leaderboard?</h3>
      <p class="setting-desc">
        Share your anonymous hardware combo ({summary.hardware.display}) and verified scores so
        other users can compare real-world performance. No images, file paths, usernames, or device
        identifiers are included.
      </p>

      {#if !summary.uploadEligible}
        <p class="benchmark-upload-notice warn" role="alert">{summary.ineligibleReason}</p>
      {/if}

      {#if submitResult}
        <p
          class="benchmark-upload-notice"
          class:ok={submitResult.status === 'uploaded'}
          role="status"
        >
          {submitResult.message}
          {#if submitResult.rank && submitResult.total_entries}
            {' '}Live rank: #{submitResult.rank.toLocaleString()} of {submitResult.total_entries.toLocaleString()}.
          {/if}
          {#if activeLeaderboardUrl}
            {' '}Board: {activeLeaderboardUrl}
          {/if}
        </p>
      {/if}
      {#if submitError}
        <p class="benchmark-upload-notice warn" role="alert">{submitError}</p>
      {/if}

      <div class="benchmark-payload-toggle">
        <button
          type="button"
          class="link-button"
          aria-expanded={inspectPayload}
          on:click={() => (inspectPayload = !inspectPayload)}
          >{inspectPayload ? 'Hide JSON payload' : 'Inspect exact JSON payload'}</button
        >
        <button type="button" class="link-button" on:click={() => void copyPayloadJson()}
          >Copy JSON</button
        >
      </div>
      {#if inspectPayload}
        <pre class="benchmark-payload-pre">{submissionJson}</pre>
      {/if}

      <div class="benchmark-upload-actions">
        <button
          type="button"
          class="button"
          data-autofocus
          on:click={() => (showUploadPrompt = false)}
          >{isCurrentRunUploaded ? 'Close' : 'Keep local'}</button
        >
        <button
          type="button"
          class="button primary"
          disabled={!summary.uploadEligible || submitting || isCurrentRunUploaded}
          on:click={() => void confirmUpload()}
          >{submitting
            ? 'Uploading…'
            : isCurrentRunUploaded
              ? 'Uploaded'
              : 'Upload anonymously'}</button
        >
      </div>
    </div>
  </div>
{/if}
