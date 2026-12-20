<script lang="ts">
  import FileName from './FileName.svelte';
  import Progress from './Progress.svelte';
  import type { StoredCrashReport } from './lib/api';
  import {
    benchmarkDeviceBarWidth,
    benchmarkOneMpExample,
    benchmarkSceneLabel,
    benchmarkSpeedBarWidth,
  } from './lib/benchmark';
  import { summarizeBenchmark } from './lib/benchmarkScore';
  import type { BenchmarkDownloadView } from './lib/benchmarkDownload';
  import { benchmarkRuntimeDetail } from './lib/benchmarkStatus';
  import { translateRuntimeTitle } from './lib/statusText';
  import { automaticCpuFallbackShown } from './lib/workerEvents';
  import { formatBytes, formatDuration } from './lib/format';
  import { activeLocale, formatDateTime, formatNumber, t, type Translator } from './lib/i18n';
  import type {
    AppSnapshot,
    BenchmarkDeviceResult,
    BenchmarkedModelSummary,
    CatalogModel,
    DeviceInfo,
    ModelDownloadStatus,
    SettingsSection,
    UiSettings,
  } from './lib/types';

  type BenchmarkPresetEntry = {
    preset: string;
    label: string;
    model: CatalogModel;
  };

  export let snapshot: AppSnapshot;
  export let settings: UiSettings;
  export let cancelling: boolean;
  export let downloadMap: Map<string, ModelDownloadStatus>;
  export let activeDevice: DeviceInfo | undefined;
  export let shownEta: { job: string | null };
  export let crashReports: StoredCrashReport[];

  $: cpuFallback = Boolean(
    snapshot.runtime.active_job_id && automaticCpuFallbackShown(snapshot.runtime.hardware_note, $t),
  );
  $: liveDevice = cpuFallback
    ? snapshot.capabilities.devices.find((device) => device.id === 'cpu')
    : activeDevice;

  $: fmtDateTime = (ms: number) => {
    void $activeLocale;
    return formatDateTime(ms);
  };
  $: fmtBytes = (bytes: number) => {
    void $activeLocale;
    return formatBytes(bytes);
  };
  $: fmtDuration = (seconds: number) => {
    void $activeLocale;
    return formatDuration(seconds);
  };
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
  $: v4Engine = snapshot.engine?.features.includes('benchmark_v4') === true;
  $: latestVersion = snapshot.latest_benchmark?.workload_version ?? '';
  $: isV4Result = latestVersion.startsWith('localsr-benchmark-v4');
  $: isV3Result = latestVersion.startsWith('localsr-benchmark-v3');
  $: isV4 = v4Engine || isV4Result;
  $: introParts = $t(isV4 ? 'performance.benchmark.introV4' : 'performance.benchmark.intro', {
    link: '\0',
  }).split('\0');
  $: liveTilesParts = $t('performance.benchmark.liveTilesNote', { link: '\0' }).split('\0');
  $: v4Summary = isV4Result
    ? summarizeBenchmark(snapshot.latest_benchmark, snapshot.capabilities, $t)
    : null;
  $: v4OverallScore = isV4Result
    ? (snapshot.latest_benchmark?.scores?.overall ?? v4Summary?.overallScore ?? null)
    : null;
  $: v4RecommendedRows = isV4Result
    ? benchmarkScores.filter(
        (row) =>
          row.recommended &&
          row.preset !== 'cleanup' &&
          row.status !== 'mismatch' &&
          row.matched_cpu !== false &&
          row.seconds_per_input_mp != null &&
          row.seconds_per_input_mp > 0,
      )
    : [];
  $: recommendedDeviceName =
    snapshot.latest_benchmark?.recommended_device_name ?? v4RecommendedRows[0]?.device_name ?? null;
  $: recommendedDeviceSeconds =
    snapshot.latest_benchmark?.recommended_device_seconds_per_input_mp ??
    (v4RecommendedRows.length
      ? Math.pow(
          v4RecommendedRows.reduce((prod, row) => prod * (row.seconds_per_input_mp ?? 1), 1),
          1 / v4RecommendedRows.length,
        )
      : null);
  $: recommendedCpuThreads =
    snapshot.latest_benchmark?.recommended_cpu_threads ??
    snapshot.latest_benchmark?.cpu_threads?.recommended_threads ??
    null;
  function presetLabel(preset: string, tr: Translator): string {
    if (preset === 'quick') return tr('benchmark.role.quick');
    if (preset === 'best') return tr('benchmark.role.best');
    if (preset === 'cleanup') return tr('benchmark.phase.cleanup');
    return tr('performance.v3.defaultPresetLabel');
  }
  $: displayedModels = ((): BenchmarkedModelSummary[] => {
    const latest = snapshot.latest_benchmark;
    if (!latest) return [];
    if (latest.benchmarked_models?.length) return latest.benchmarked_models;
    if (isV4Result && benchmarkScores.length) {
      const groups = new Map<string, BenchmarkDeviceResult[]>();
      for (const row of benchmarkScores) {
        const key = row.model_id || row.preset || 'quick';
        const list = groups.get(key);
        if (list) list.push(row);
        else groups.set(key, [row]);
      }
      return [...groups.entries()].map(([modelId, rows]) => {
        const first = rows[0];
        const preset = first.preset || 'quick';
        const verified = rows.filter(
          (row) =>
            (row.status === undefined || row.status === 'ok') &&
            (row.device_type === 'cpu' || row.matched_cpu === true) &&
            row.seconds_per_input_mp != null &&
            row.seconds_per_input_mp > 0,
        );
        const fastest = verified.reduce<BenchmarkDeviceResult | null>(
          (best, row) =>
            !best ||
            (row.seconds_per_input_mp ?? Infinity) < (best.seconds_per_input_mp ?? Infinity)
              ? row
              : best,
          null,
        );
        return {
          preset,
          preset_label: presetLabel(preset, $t),
          model_id: modelId,
          model_name: first.model_name || latest.model_name || modelId,
          scale: preset === 'cleanup' ? 1 : latest.scale || 4,
          recommended_device: fastest?.device ?? null,
          recommended_device_name: fastest?.device_name ?? null,
          recommended_seconds_per_input_mp: fastest?.seconds_per_input_mp ?? null,
        };
      });
    }
    return [
      {
        preset: 'quick',
        preset_label: $t('performance.v3.defaultPresetLabel'),
        model_id: latest.model_id,
        model_name: latest.model_name,
        scale: latest.scale || 4,
      },
    ];
  })();
  export let benchmarkScores: BenchmarkDeviceResult[];
  export let benchmarkSetup: 'idle' | 'downloading' | 'starting' | 'removing';
  export let benchmarkDownloadId: string;
  export let benchmarkError: string;
  export let benchmarkRemovalMessage: string;
  export let benchmarkAddedModels: CatalogModel[];
  export let benchmarkDownloadView: BenchmarkDownloadView;
  export let benchmarkInstalledPresets: BenchmarkPresetEntry[];
  export let benchmarkMissingPresets: BenchmarkPresetEntry[];
  export let benchmarkPresetModels: BenchmarkPresetEntry[];
  export let benchmarkRunning: boolean;
  export let benchmarkStartBlockReason: string;
  export let closeModal: () => void;
  export let openSettings: (
    section?: SettingsSection,
    focusTarget?: 'hardware' | 'ffmpeg' | null,
  ) => void;
  export let cancelWork: () => Promise<void> | void;
  export let setBenchmarkAdded: (ids: string[]) => void;
  export let reviewCrash: () => void;
  export let removeAllCrashes: () => Promise<void> | void;
  export let runBenchmark: (installedOnly?: boolean) => Promise<void> | void;
  export let cancelBenchmarkDownload: () => Promise<void> | void;
  export let removeBenchmarkModels: () => Promise<void> | void;
  export let copyBenchmark: () => Promise<void> | void;
  export let exportBenchmark: () => Promise<void> | void;
</script>

<section class="crash-reports-panel" aria-label={$t('performance.crashReports.aria')}>
  {#if !settings.crash_reports}
    <div class="crash-reports-row">
      <span>{$t('performance.crashReports.offNote')}</span>
      <button
        type="button"
        class="button"
        on:click={() => {
          closeModal();
          openSettings('privacy');
        }}
      >
        {$t('performance.crashReports.openSettings')}
      </button>
    </div>
  {/if}
  <div class="crash-reports-row">
    <span>
      {$t('performance.crashReports.storedCount', { count: fmtInt(crashReports.length) })}
    </span>
    <div class="crash-reports-actions">
      <button class="button" disabled={!crashReports.length} on:click={reviewCrash}>
        {$t('performance.crashReports.review')}
      </button>
      <button class="button" disabled={!crashReports.length} on:click={removeAllCrashes}>
        {$t('performance.crashReports.deleteAll')}
      </button>
    </div>
  </div>
</section>
<section class="benchmark-panel" aria-labelledby="benchmark-title">
  <div class="benchmark-heading">
    <div>
      <span class="eyebrow">{$t('benchmark.versionLabel', { version: isV4 ? 'v4' : 'v3' })}</span>
      <h3 id="benchmark-title">{$t('performance.benchmark.title')}</h3>
    </div>
    <span class="benchmark-private">{$t('performance.benchmark.privateBadge')}</span>
  </div>
  <p class="benchmark-intro">
    {introParts[0]}<button
      type="button"
      class="link-button"
      on:click={() => {
        closeModal();
        openSettings('benchmark');
      }}
    >
      {$t('performance.benchmark.settingsBenchmarkLink')}
    </button>{introParts[1] ?? ''}
  </p>

  <div class="benchmark-actions">
    <button
      class="button primary"
      disabled={benchmarkRunning
        ? cancelling
        : benchmarkSetup !== 'idle' || Boolean(benchmarkStartBlockReason)}
      title={benchmarkStartBlockReason ||
        (benchmarkMissingPresets.length
          ? $t('benchmark.download.downloadsForTest', {
              models: benchmarkMissingPresets.map((entry) => entry.model.name).join(', '),
            })
          : undefined)}
      on:click={() => (benchmarkRunning ? cancelWork() : runBenchmark())}
    >
      {cancelling && benchmarkRunning
        ? $t('statusBar.action.cancelling')
        : benchmarkRunning
          ? $t('performance.benchmark.cancel')
          : benchmarkError && benchmarkMissingPresets.length
            ? $t('common.tryAgain')
            : benchmarkMissingPresets.length
              ? $t('benchmark.download.downloadThenRun', {
                  size: fmtBytes(
                    benchmarkMissingPresets.reduce((sum, entry) => sum + entry.model.size_bytes, 0),
                  ),
                })
              : $t('performance.benchmark.run')}
    </button>
    {#if benchmarkMissingPresets.length && benchmarkInstalledPresets.length && !benchmarkRunning && benchmarkSetup === 'idle'}
      <button
        class="link-button"
        disabled={Boolean(benchmarkStartBlockReason)}
        title={$t('benchmark.download.shortRunTitle', {
          models: benchmarkInstalledPresets.map((entry) => entry.model.name).join(', '),
        })}
        on:click={() => runBenchmark(true)}
      >
        {$t('benchmark.download.runInstalled')}
      </button>
    {/if}
    {#if snapshot.latest_benchmark}<button
        class="button"
        disabled={benchmarkRunning}
        on:click={copyBenchmark}
      >
        {$t('performance.benchmark.copyJson')}
      </button><button class="button" disabled={benchmarkRunning} on:click={exportBenchmark}>
        {$t('benchmark.action.exportJson')}
      </button>{/if}
  </div>
  {#if benchmarkDownloadId}
    <p role="status">
      {$t('benchmark.download.downloading', {
        name:
          benchmarkPresetModels.find((entry) => entry.model.model_id === benchmarkDownloadId)?.model
            .name ?? benchmarkDownloadId,
        percent: fmtInt(Math.round(downloadMap.get(benchmarkDownloadId)?.progress ?? 0)),
      })}
    </p>
    <button class="button compact" on:click={cancelBenchmarkDownload}>
      {$t('statusBar.action.cancelDownload', { count: 1 })}
    </button>
  {/if}
  {#if benchmarkError}<p class="error-message" role="alert">{benchmarkError}</p>{/if}
  {#if !benchmarkRunning && benchmarkStartBlockReason}<p role="status">
      {benchmarkStartBlockReason}
    </p>{/if}
  {#if snapshot.latest_benchmark && !benchmarkRunning && benchmarkAddedModels.length}
    <p>
      {$t('benchmark.download.downloadedForTest', {
        models: benchmarkAddedModels.map((model) => model.name).join(', '),
        size: fmtBytes(benchmarkAddedModels.reduce((sum, model) => sum + model.size_bytes, 0)),
      })}
      <button
        class="link-button"
        disabled={benchmarkDownloadView.removalBusy}
        title={benchmarkDownloadView.removalBusy
          ? $t('benchmark.download.removalBusyTitle')
          : $t('benchmark.download.removeTitle')}
        on:click={removeBenchmarkModels}
      >
        {$t('benchmark.download.removeThem')}
      </button>
      ·
      <button class="link-button" on:click={() => setBenchmarkAdded([])}>
        {$t('benchmark.action.keep')}
      </button>
    </p>
  {/if}
  {#if benchmarkRemovalMessage}<p role="status">{benchmarkRemovalMessage}</p>{/if}
  {#if benchmarkRunning}
    <div class="benchmark-running-card" role="status" aria-live="polite">
      <div>
        <strong>{translateRuntimeTitle(snapshot.runtime.status_title, $t)}</strong><b>
          {formatNumber(snapshot.runtime.progress / 100, {
            style: 'percent',
            maximumFractionDigits: 0,
          })}
        </b>
      </div>
      <span>{benchmarkRuntimeDetail(snapshot.runtime, $t)}</span>
      <Progress
        class="benchmark-progress"
        gap="9px"
        label={$t('performance.benchmark.progressLabel', {
          percent: fmtInt(Math.round(snapshot.runtime.progress)),
        })}
        value={snapshot.runtime.progress / 100}
      />
    </div>
  {/if}

  <p class="setting-desc">
    {liveTilesParts[0]}<button
      type="button"
      class="link-button"
      on:click={() => openSettings('benchmark')}
    >
      {$t('performance.benchmark.settingsBenchmarkLink')}
    </button>{liveTilesParts[1] ?? ''}
  </p>

  {#if snapshot.latest_benchmark && !benchmarkRunning}
    {#if isV4Result || isV3Result}
      <div class:unstable={!snapshot.latest_benchmark.stable} class="benchmark-hero">
        <div class="benchmark-score-block">
          <div class="benchmark-score-label">
            <span>{$t('performance.v3.recommendedDevice')}</span>
            <span class:unstable={!snapshot.latest_benchmark.stable} class="benchmark-status-pill">
              {snapshot.latest_benchmark.stable
                ? $t('performance.status.stableResult')
                : snapshot.latest_benchmark.cv_percent == null
                  ? $t('performance.status.consistencyUnmeasured')
                  : $t('performance.status.unstableResult')}
            </span>
          </div>
          {#if recommendedDeviceName && recommendedDeviceSeconds != null}
            <div class="benchmark-score-value">
              <strong>
                {fmtFixed(recommendedDeviceSeconds, 1)}
              </strong>
              <span>{$t('performance.v3.secondsPerInputMp')}</span>
            </div>
            <p>
              {recommendedDeviceName} · {benchmarkOneMpExample(
                recommendedDeviceSeconds,
                snapshot.latest_benchmark.scale || 4,
                $t,
              )}
            </p>
          {:else}
            <div class="benchmark-score-value text-score">
              <strong>{$t('performance.v3.noVerifiedDevice')}</strong>
            </div>
            <p>{$t('performance.v3.noVerifiedDeviceDesc')}</p>
          {/if}
        </div>

        <div class="benchmark-comparison">
          <span>{$t('performance.v3.recommendedCpuThreads')}</span>
          <strong>
            {recommendedCpuThreads != null ? fmtInt(recommendedCpuThreads) : '—'}
          </strong>
          {#if snapshot.latest_benchmark.cpu_threads?.tested}
            <b>
              {$t('performance.v3.cpuThreadsTested', {
                physical: fmtInt(snapshot.latest_benchmark.cpu_threads.physical_cores),
                physicalRate:
                  snapshot.latest_benchmark.cpu_threads.physical_seconds_per_input_mp != null
                    ? fmtFixed(
                        snapshot.latest_benchmark.cpu_threads.physical_seconds_per_input_mp,
                        1,
                      )
                    : '',
                logical: fmtInt(snapshot.latest_benchmark.cpu_threads.logical_cores),
                logicalRate:
                  snapshot.latest_benchmark.cpu_threads.logical_seconds_per_input_mp != null
                    ? fmtFixed(
                        snapshot.latest_benchmark.cpu_threads.logical_seconds_per_input_mp,
                        1,
                      )
                    : '',
              })}
            </b>
          {:else if snapshot.latest_benchmark.cpu_threads}
            <b>
              {$t('performance.v3.cpuThreadsUntested', {
                physical: fmtInt(snapshot.latest_benchmark.cpu_threads.physical_cores),
                logical: fmtInt(snapshot.latest_benchmark.cpu_threads.logical_cores),
              })}
            </b>
          {:else}
            <b>{$t('performance.v3.lowerIsFasterShort')}</b>
          {/if}
        </div>
      </div>

      <dl class="benchmark-facts">
        <div>
          <dt>{$t('performance.facts.consistency')}</dt>
          <dd class:warning-value={!snapshot.latest_benchmark.stable}>
            {snapshot.latest_benchmark.cv_percent == null
              ? $t('performance.facts.tooFewRepetitions')
              : $t('performance.facts.cvSpread', {
                  cv: fmtFixed(snapshot.latest_benchmark.cv_percent, 1),
                })}
          </dd>
        </div>
        <div>
          <dt>{$t('performance.facts.totalTime')}</dt>
          <dd>
            {fmtDuration(
              snapshot.latest_benchmark.result_elapsed_seconds ??
                snapshot.latest_benchmark.total_elapsed_seconds,
            )}
          </dd>
        </div>
        {#if isV4Result && v4OverallScore != null}
          <div>
            <dt>{$t('performance.facts.cpuTensorLayout')}</dt>
            <dd>
              {snapshot.latest_benchmark.cpu_avx2 === false
                ? $t('performance.v3.nchwPreAvx2')
                : (snapshot.latest_benchmark.cpu_memory_format ?? 'nchw').toUpperCase()}
            </dd>
          </div>
          <div>
            <dt>{$t('benchmark.hero.overallScore')}</dt>
            <dd>{fmtNumber(v4OverallScore)}</dd>
          </div>
        {:else}
          <div>
            <dt>{$t('performance.facts.cpuTensorLayout')}</dt>
            <dd>
              {snapshot.latest_benchmark.cpu_avx2 === false
                ? $t('performance.v3.nchwPreAvx2')
                : (snapshot.latest_benchmark.cpu_memory_format ?? 'nchw').toUpperCase()}
            </dd>
          </div>
        {/if}
      </dl>

      {#if snapshot.latest_benchmark.missing_presets?.length}
        <p class="benchmark-note">
          {$t('performance.v3.skippedPresets', {
            presets: snapshot.latest_benchmark.missing_presets
              .map((entry) => `${entry.model_name} (${entry.preset_label})`)
              .join(', '),
          })}
        </p>
      {/if}

      {#each displayedModels as modelSummary (modelSummary.model_id)}
        {@const modelDevices = benchmarkScores.filter(
          (entry) => !entry.model_id || entry.model_id === modelSummary.model_id,
        )}
        {#if modelDevices.length}
          <div class="benchmark-section-title">
            <strong>{modelSummary.preset_label} · {modelSummary.model_name}</strong>
            <span>
              {modelSummary.preset !== 'cleanup' &&
              modelSummary.recommended_device_name &&
              modelSummary.recommended_seconds_per_input_mp != null
                ? $t('performance.v3.fastestDevice', {
                    device: modelSummary.recommended_device_name,
                    example: benchmarkOneMpExample(
                      modelSummary.recommended_seconds_per_input_mp,
                      modelSummary.scale,
                      $t,
                    ),
                  })
                : $t('performance.v3.secondsPerMpDesc')}
            </span>
          </div>
          <div
            class="benchmark-devices"
            aria-label={$t('performance.v3.modelDevicesAria', { model: modelSummary.model_name })}
          >
            {#each modelDevices as device (`${modelSummary.model_id}:${device.device}`)}
              {@const mismatch = device.matched_cpu === false || device.status === 'mismatch'}
              {@const validSpeed = !mismatch && device.seconds_per_input_mp != null}
              <article
                class="benchmark-device"
                class:cpu={device.device_type === 'cpu'}
                class:recommended={Boolean(device.recommended)}
                aria-label={$t('performance.deviceResultAria', { device: device.device_name })}
              >
                <div class="benchmark-device-heading">
                  <div>
                    <span>
                      {device.recommended
                        ? $t('performance.v3.recommendedTag')
                        : device.device_type === 'cpu'
                          ? 'CPU'
                          : device.device_type === 'coreml'
                            ? 'Neural Engine'
                            : device.device_type === 'npu'
                              ? 'NPU'
                              : 'GPU'}
                    </span><strong><FileName name={device.device_name} /></strong>
                  </div>
                  <div class="benchmark-device-score">
                    {#if mismatch}
                      <strong class="warning-value">{$t('performance.v3.noScore')}</strong>
                      <span>{$t('performance.v3.didNotMatchCpu')}</span>
                    {:else if validSpeed && device.seconds_per_input_mp != null}
                      <strong>{fmtFixed(device.seconds_per_input_mp, 1)}</strong>
                      <span>{$t('performance.v3.secondsPerInputMp')}</span>
                    {:else}
                      <strong>—</strong>
                      <span>{device.status_note ?? $t('performance.v3.unavailable')}</span>
                    {/if}
                  </div>
                </div>
                <div class="benchmark-device-track" aria-hidden="true">
                  <i
                    style={`width:${validSpeed ? benchmarkSpeedBarWidth(device.seconds_per_input_mp, modelDevices) : 0}%`}
                  ></i>
                </div>
                {#if validSpeed && device.seconds_per_input_mp != null && modelSummary.preset !== 'cleanup'}
                  <div class="benchmark-device-example">
                    {benchmarkOneMpExample(
                      device.seconds_per_input_mp,
                      modelSummary.scale || 4,
                      $t,
                    )}
                  </div>
                {/if}
                <div class="benchmark-device-meta">
                  {#if mismatch}
                    <span class="warning-value">{$t('performance.v3.didNotMatchCpu')}</span>
                    {#if device.psnr_db != null}
                      <span>
                        {$t('benchmark.plainSummary.psnr', {
                          db: fmtFixed(device.psnr_db, 1),
                        })}
                      </span>
                    {/if}
                  {:else if validSpeed}
                    <span class:warning-value={!device.stable}>
                      {device.stable
                        ? $t('performance.status.stable')
                        : device.cv_percent == null
                          ? $t('performance.status.unmeasuredConsistency')
                          : $t('performance.status.unstable')}
                    </span>
                    <span>
                      {device.cv_percent == null
                        ? $t('performance.facts.tooFewRepetitions')
                        : $t('performance.facts.cvSpread', {
                            cv: fmtFixed(device.cv_percent, 1),
                          })}
                    </span>
                    {#if device.psnr_db != null}
                      <span>
                        {$t('performance.v3.psnrVsCpu', { db: fmtFixed(device.psnr_db, 1) })}
                      </span>
                    {:else if device.device_type !== 'cpu' && device.matched_cpu}
                      <span>{$t('performance.v3.exactCpuMatch')}</span>
                    {/if}
                    <span>{device.thermal_state}</span>
                  {:else}
                    <span class="warning-value">
                      {device.status_note ?? device.status ?? $t('performance.v3.skipped')}
                    </span>
                  {/if}
                </div>
                {#if device.scenes.length}
                  <details class="benchmark-scenes">
                    <summary>{$t('performance.scenes.summary')}</summary>
                    {#each device.scenes as scene (scene.scene_id)}
                      <div class="benchmark-scene">
                        <span class="scene-name">{benchmarkSceneLabel(scene.scene_id, $t)}</span>
                        <strong>
                          {scene.seconds_per_input_mp != null
                            ? $t('benchmark.plainSummary.rate', {
                                seconds: fmtFixed(scene.seconds_per_input_mp, 1),
                              })
                            : $t('performance.scenes.mpPerSec', {
                                mp: fmtFixed(scene.megapixels_per_second, 2),
                              })}
                        </strong>
                        <span class="scene-metric">
                          {$t('performance.scenes.medianMs', {
                            ms: fmtFixed(scene.median_ms, 0),
                          })}
                        </span>
                        <span class="scene-metric subtle">
                          {$t('performance.scenes.runs', {
                            count: scene.iterations,
                            formatted: fmtInt(scene.iterations),
                          })}
                        </span>
                      </div>
                    {/each}
                  </details>
                {/if}
              </article>
            {/each}
          </div>
        {/if}
      {/each}
      <p class="benchmark-note">
        {$t('performance.v3.footnote')}
      </p>
    {:else if snapshot.latest_benchmark.workload_version.startsWith('localsr-benchmark-v2')}
      <div class:unstable={!snapshot.latest_benchmark.stable} class="benchmark-hero">
        <div class="benchmark-score-block">
          <div class="benchmark-score-label">
            <span>
              {$t('performance.v2.latestScore', {
                device:
                  snapshot.latest_benchmark.device_results?.[0]?.device_type === 'cpu'
                    ? 'CPU'
                    : 'GPU',
              })}
            </span>
            <span class:unstable={!snapshot.latest_benchmark.stable} class="benchmark-status-pill">
              {snapshot.latest_benchmark.stable
                ? $t('performance.status.stableResult')
                : snapshot.latest_benchmark.cv_percent == null
                  ? $t('performance.status.consistencyUnmeasured')
                  : $t('performance.status.unstableResult')}
            </span>
          </div>
          {#if snapshot.latest_benchmark.stable}
            {#if snapshot.latest_benchmark.system_score != null}
              <div class="benchmark-score-value">
                <strong>{fmtFixed(snapshot.latest_benchmark.system_score, 2)}</strong>
                <span>{$t('performance.v2.outputMpPerSec')}</span>
              </div>
              <p>{$t('performance.v2.gpuScoreDesc')}</p>
            {:else}
              <div class="benchmark-score-value">
                <strong>{fmtFixed(snapshot.latest_benchmark.cpu_score ?? 0, 2)}</strong><span>
                  {$t('performance.v2.outputMpPerSec')}
                </span>
              </div>
              <p>{$t('performance.v2.cpuScoreDesc')}</p>
            {/if}
          {:else if snapshot.latest_benchmark.cv_percent == null}
            <div class="benchmark-score-value text-score">
              <strong>{$t('performance.v2.consistencyUnmeasured')}</strong>
            </div>
            <p>
              {$t('performance.v2.consistencyUnmeasuredDesc')}
            </p>
          {:else}
            <div class="benchmark-score-value text-score">
              <strong>{$t('performance.v2.runVariedTooMuch')}</strong>
            </div>
            <p>{$t('performance.v2.runVariedTooMuchDesc')}</p>
          {/if}
        </div>

        <div class="benchmark-comparison">
          {#if snapshot.latest_benchmark.stable && snapshot.latest_benchmark.reference_label && snapshot.latest_benchmark.reference_ratio != null}
            <span>{$t('performance.v2.comparedWithReference')}</span>
            <strong>{fmtFixed(snapshot.latest_benchmark.reference_ratio, 2)}×</strong>
            <b>{snapshot.latest_benchmark.reference_label}</b>
            <div
              class="benchmark-reference-track"
              aria-label={$t('performance.v2.referenceAria', {
                ratio: fmtFixed(snapshot.latest_benchmark.reference_ratio, 2),
                reference: snapshot.latest_benchmark.reference_label,
              })}
            >
              <i
                style={`width:${Math.max(4, Math.min(100, snapshot.latest_benchmark.reference_ratio * 50))}%`}
              ></i>
              <span>1×</span>
            </div>
          {:else}
            <span>{$t('performance.v2.resultConfidence')}</span>
            <strong>
              {snapshot.latest_benchmark.cv_percent == null
                ? '—'
                : `${fmtFixed(snapshot.latest_benchmark.cv_percent, 1)}%`}
            </strong>
            <b>
              {snapshot.latest_benchmark.cv_percent == null
                ? $t('performance.v2.moreRepetitionsNeeded')
                : $t('performance.v2.timingSpreadTarget')}
            </b>
          {/if}
        </div>
      </div>

      <dl class="benchmark-facts">
        {#if snapshot.latest_benchmark.cv_percent == null}
          <div>
            <dt>{$t('performance.facts.consistency')}</dt>
            <dd>{$t('performance.facts.tooFewRepetitions')}</dd>
          </div>
        {:else if snapshot.latest_benchmark.stable}
          <div>
            <dt>{$t('performance.facts.consistency')}</dt>
            <dd>
              {$t('performance.facts.cvSpread', {
                cv: fmtFixed(snapshot.latest_benchmark.cv_percent ?? 0, 1),
              })}
            </dd>
          </div>
        {:else}
          <div>
            <dt>{$t('performance.facts.consistency')}</dt>
            <dd class="warning-value">
              {$t('performance.facts.cvSpread', {
                cv: fmtFixed(snapshot.latest_benchmark.cv_percent ?? 0, 1),
              })}
            </dd>
          </div>
        {/if}
        <div>
          <dt>{$t('performance.facts.totalTime')}</dt>
          <dd>
            {fmtDuration(
              snapshot.latest_benchmark.result_elapsed_seconds ??
                snapshot.latest_benchmark.total_elapsed_seconds,
            )}
          </dd>
        </div>
        <div>
          <dt>{$t('benchmark.tasks.colWorkload')}</dt>
          <dd>{$t('performance.v2.workloadValue')}</dd>
        </div>
      </dl>

      {#if benchmarkScores.length}
        <div class="benchmark-section-title">
          <strong>{$t('performance.v2.hardwareResults')}</strong><span>
            {$t('performance.v2.relativeThroughput')}
          </span>
        </div>
        <div class="benchmark-devices" aria-label={$t('performance.v2.devicesAria')}>
          {#each benchmarkScores as device (device.device)}
            <article
              class="benchmark-device"
              class:cpu={device.device_type === 'cpu'}
              aria-label={$t('performance.deviceResultAria', { device: device.device_name })}
            >
              <div class="benchmark-device-heading">
                <div>
                  <span>{device.device_type === 'cpu' ? 'CPU' : 'GPU'}</span><strong>
                    <FileName name={device.device_name} />
                  </strong>
                </div>
                <div class="benchmark-device-score">
                  <strong>{fmtFixed(device.score, 2)}</strong><span>
                    {$t('performance.v2.outputMpPerSec')}
                  </span>
                </div>
              </div>
              <div class="benchmark-device-track" aria-hidden="true">
                <i style={`width:${benchmarkDeviceBarWidth(device.score, benchmarkScores)}%`}></i>
              </div>
              <div class="benchmark-device-meta">
                <span class:warning-value={!device.stable}>
                  {device.stable
                    ? $t('performance.status.stable')
                    : device.cv_percent == null
                      ? $t('performance.status.unmeasuredConsistency')
                      : $t('performance.status.unstable')}
                </span>
                <span>
                  {device.cv_percent == null
                    ? $t('performance.facts.tooFewRepetitions')
                    : $t('performance.facts.cvSpread', {
                        cv: fmtFixed(device.cv_percent, 1),
                      })}
                </span>
                <span>{device.thermal_state}</span>
                {#if device.completed_at_unix}<span>
                    {$t('performance.v2.savedAt', {
                      date: fmtDateTime(device.completed_at_unix * 1000),
                    })}
                  </span>{/if}
              </div>
              <details class="benchmark-scenes">
                <summary>{$t('performance.scenes.summary')}</summary>
                {#each device.scenes as scene (scene.scene_id)}
                  <div class="benchmark-scene">
                    <span class="scene-name">{benchmarkSceneLabel(scene.scene_id, $t)}</span>
                    <strong>
                      {$t('performance.scenes.mpPerSec', {
                        mp: fmtFixed(scene.megapixels_per_second, 2),
                      })}
                    </strong>
                    <span class="scene-metric">
                      {$t('performance.scenes.medianMs', {
                        ms: fmtFixed(scene.median_ms, 0),
                      })}
                    </span>
                    <span class="scene-metric subtle">
                      {scene.encode_ms != null
                        ? $t('performance.v2.encodeMs', { ms: fmtFixed(scene.encode_ms, 0) })
                        : $t('performance.scenes.runs', {
                            count: scene.iterations,
                            formatted: fmtInt(scene.iterations),
                          })}
                    </span>
                  </div>
                {/each}
              </details>
            </article>
          {/each}
        </div>
      {/if}
      <p class="benchmark-note">
        {$t('performance.v2.footnote')}
      </p>
    {:else}
      <div class="benchmark-hero legacy-score">
        <div class="benchmark-score-block">
          <div class="benchmark-score-label">
            <span>{$t('performance.v1.legacyScore')}</span><span class="benchmark-status-pill">
              {$t('performance.v1.olderBenchmark')}
            </span>
          </div>
          <div class="benchmark-score-value">
            <strong>{fmtFixed(snapshot.latest_benchmark.score, 2)}</strong><span>
              {$t('performance.v1.points')}
            </span>
          </div>
          <p>{$t('performance.v1.keepForComparison')}</p>
        </div>
      </div>
      <dl class="benchmark-facts legacy-facts">
        <div>
          <dt>{$t('performance.v1.medianP95')}</dt>
          <dd>
            {$t('performance.v1.medianP95Value', {
              median: fmtFixed(snapshot.latest_benchmark.median_inference_ms, 1),
              p95: fmtFixed(snapshot.latest_benchmark.p95_inference_ms, 1),
            })}
          </dd>
        </div>
        <div>
          <dt>{$t('performance.facts.throughput')}</dt>
          <dd>
            {$t('performance.v1.throughputValue', {
              fps: fmtFixed(snapshot.latest_benchmark.end_to_end_fps, 2),
              mp: fmtFixed(snapshot.latest_benchmark.processed_megapixels_per_second, 3),
            })}
          </dd>
        </div>
        <div>
          <dt>{$t('benchmark.col.device')}</dt>
          <dd>
            {snapshot.latest_benchmark.device} · {snapshot.latest_benchmark.model_name}
          </dd>
        </div>
        <div>
          <dt>{$t('performance.v1.peakProcessMemory')}</dt>
          <dd>
            {snapshot.latest_benchmark.peak_memory_bytes
              ? fmtBytes(snapshot.latest_benchmark.peak_memory_bytes)
              : $t('performance.v1.notReliablyAvailable')}
          </dd>
        </div>
      </dl>
      <p class="benchmark-note">
        {$t('performance.v1.footnote')}
      </p>
    {/if}
  {:else if !benchmarkRunning}
    <div class="benchmark-empty">
      <div class="benchmark-empty-gauge" aria-hidden="true"><i></i></div>
      <div>
        <strong>{$t('performance.empty.title')}</strong><span>
          {$t(isV4 ? 'performance.empty.descV4' : 'performance.empty.desc')}
        </span>
      </div>
    </div>
  {/if}
</section>

{#if benchmarkRunning}
  <div class="performance-section-heading">
    <strong>{$t('performance.scope.heading')}</strong><span>
      {$t('performance.scope.subtitle')}
    </span>
  </div>
  <dl class="performance-grid">
    <div>
      <dt>{$t('performance.scope.devices')}</dt>
      <dd>{snapshot.capabilities.devices.map((device) => device.name).join(', ')}</dd>
    </div>
    <div>
      {#if isV4}
        <dt>{$t('performance.scope.workloads')}</dt>
        <dd>{$t('performance.scope.builtInWorkloads')}</dd>
      {:else}
        <dt>{$t('performance.scope.presetModels')}</dt>
        <dd>{benchmarkInstalledPresets.map((entry) => entry.model.name).join(', ')}</dd>
      {/if}
    </div>
    <div>
      <dt>{$t('performance.scope.timingAndMemory')}</dt>
      <dd>{$t('performance.scope.timingDesc')}</dd>
    </div>
  </dl>
{:else}
  <div class="performance-section-heading">
    <strong>{$t('performance.live.heading')}</strong><span>{$t('performance.live.subtitle')}</span>
  </div>
  <dl class="performance-grid">
    <div>
      <dt>{$t('performance.live.backend')}</dt>
      <dd>{liveDevice?.type?.toUpperCase() ?? $t('performance.live.detecting')}</dd>
    </div>
    <div>
      <dt>{$t('benchmark.col.device')}</dt>
      <dd>{liveDevice?.name ?? $t('performance.live.detecting')}</dd>
    </div>
    <div>
      <dt>{$t('performance.live.worker')}</dt>
      <dd>{snapshot.runtime.worker}</dd>
    </div>
    <div>
      <dt>{$t('performance.live.deviceMemory')}</dt>
      <dd>
        {!cpuFallback && snapshot.runtime.device_free_memory
          ? $t('performance.live.deviceMemoryFreeUsed', {
              free: fmtBytes(snapshot.runtime.device_free_memory),
              used: fmtBytes(snapshot.runtime.device_allocated_memory),
            })
          : liveDevice?.free_memory
            ? $t('performance.live.deviceMemoryFree', {
                free: fmtBytes(liveDevice.free_memory),
              })
            : $t('performance.live.notReported')}
      </dd>
    </div>
    <div>
      <dt>{$t('performance.live.systemMemory')}</dt>
      <dd>
        {$t('performance.live.systemMemoryAvailable', {
          available: fmtBytes(
            snapshot.runtime.live_system_ram_available ||
              snapshot.capabilities.system_ram_available,
          ),
        })}
      </dd>
    </div>
    <div>
      <dt>{$t('performance.live.memoryPressure')}</dt>
      <dd>
        {fmtInt(
          Math.round(
            snapshot.runtime.live_memory_pressure_percent ||
              snapshot.capabilities.system_memory_pressure_percent,
          ),
        )}% · {snapshot.capabilities.system_memory_pressure_level}
      </dd>
    </div>
    <div>
      <dt>{$t('performance.facts.throughput')}</dt>
      <dd>
        {snapshot.runtime.throughput
          ? `${fmtFixed(snapshot.runtime.throughput, 2)} ${snapshot.runtime.throughput_unit}`
          : $t('performance.live.waitingForJob')}
      </dd>
    </div>
    <div>
      <dt>{$t('performance.live.elapsedEta')}</dt>
      <dd>
        {fmtDuration(snapshot.runtime.elapsed_seconds)} / {shownEta.job ?? '—'}
      </dd>
    </div>
    <div>
      <dt>{$t('performance.live.tile')}</dt>
      <dd>
        {$t('performance.live.tileValue', {
          tile: fmtInt(snapshot.runtime.active_tile_size || settings.tile_size),
          halo: fmtInt(settings.halo),
        })}
      </dd>
    </div>
    <div>
      <dt>{$t('performance.live.thermals')}</dt>
      <dd>{snapshot.runtime.thermal_status}</dd>
    </div>
  </dl>
{/if}
