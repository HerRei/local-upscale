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
  import type { BenchmarkDownloadView } from './lib/benchmarkDownload';
  import { formatBytes, formatDuration } from './lib/format';
  import { activeLocale, formatDateTime } from './lib/i18n';
  import type {
    AppSnapshot,
    BenchmarkDeviceResult,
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

  $: fmtDateTime = (ms: number) => {
    void $activeLocale;
    return formatDateTime(ms);
  };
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

<section class="crash-reports-panel" aria-label="Crash reports">
  {#if !settings.crash_reports}
    <div class="crash-reports-row">
      <span>Crash reports are off. Turn them on in Settings.</span>
      <button
        type="button"
        class="button"
        on:click={() => {
          closeModal();
          openSettings('privacy');
        }}>Open Settings</button
      >
    </div>
  {/if}
  <div class="crash-reports-row">
    <span>Stored crash reports: {crashReports.length}</span>
    <div class="crash-reports-actions">
      <button class="button" disabled={!crashReports.length} on:click={reviewCrash}>Review</button>
      <button class="button" disabled={!crashReports.length} on:click={removeAllCrashes}
        >Delete all</button
      >
    </div>
  </div>
</section>
<section class="benchmark-panel" aria-labelledby="benchmark-title">
  <div class="benchmark-heading">
    <div>
      <span class="eyebrow">Benchmark v3</span>
      <h3 id="benchmark-title">CPU & GPU Benchmarks</h3>
    </div>
    <span class="benchmark-private">On this computer until shared</span>
  </div>
  <p class="benchmark-intro">
    Measures every available processor side by side on your downloaded Quick and Best Quality preset
    models, plus a built-in CPU cleanup pass. You can also run and compare scores in{' '}
    <button
      type="button"
      class="link-button"
      on:click={() => {
        closeModal();
        openSettings('benchmark');
      }}>Settings › Benchmark</button
    >.
  </p>

  <div class="benchmark-actions">
    <button
      class="button primary"
      disabled={benchmarkRunning
        ? cancelling
        : benchmarkSetup !== 'idle' || Boolean(benchmarkStartBlockReason)}
      title={benchmarkStartBlockReason ||
        (benchmarkMissingPresets.length
          ? `Downloads ${benchmarkMissingPresets.map((entry) => entry.model.name).join(', ')} for the test.`
          : undefined)}
      on:click={() => (benchmarkRunning ? cancelWork() : runBenchmark())}
      >{cancelling && benchmarkRunning
        ? 'Cancelling…'
        : benchmarkRunning
          ? 'Cancel Benchmark'
          : benchmarkError && benchmarkMissingPresets.length
            ? 'Try again'
            : benchmarkMissingPresets.length
              ? `Download ${formatBytes(benchmarkMissingPresets.reduce((sum, entry) => sum + entry.model.size_bytes, 0))}, then run`
              : 'Run Benchmark'}</button
    >
    {#if benchmarkMissingPresets.length && benchmarkInstalledPresets.length && !benchmarkRunning && benchmarkSetup === 'idle'}
      <button
        class="link-button"
        disabled={Boolean(benchmarkStartBlockReason)}
        title={`Runs the short test with ${benchmarkInstalledPresets.map((entry) => entry.model.name).join(', ')}.`}
        on:click={() => runBenchmark(true)}>Run with what is installed</button
      >
    {/if}
    {#if snapshot.latest_benchmark}<button
        class="button"
        disabled={benchmarkRunning}
        on:click={copyBenchmark}>Copy JSON</button
      ><button class="button" disabled={benchmarkRunning} on:click={exportBenchmark}
        >Export JSON…</button
      >{/if}
  </div>
  {#if benchmarkDownloadId}
    <p role="status">
      Downloading {benchmarkPresetModels.find(
        (entry) => entry.model.model_id === benchmarkDownloadId,
      )?.model.name ?? benchmarkDownloadId}… {Math.round(
        downloadMap.get(benchmarkDownloadId)?.progress ?? 0,
      )}%
    </p>
    <button class="button compact" on:click={cancelBenchmarkDownload}>Cancel download</button>
  {/if}
  {#if benchmarkError}<p class="error-message" role="alert">{benchmarkError}</p>{/if}
  {#if !benchmarkRunning && benchmarkStartBlockReason}<p role="status">
      {benchmarkStartBlockReason}
    </p>{/if}
  {#if snapshot.latest_benchmark && !benchmarkRunning && benchmarkAddedModels.length}
    <p>
      Downloaded for this test: {benchmarkAddedModels.map((model) => model.name).join(', ')} ({formatBytes(
        benchmarkAddedModels.reduce((sum, model) => sum + model.size_bytes, 0),
      )}).
      <button
        class="link-button"
        disabled={benchmarkDownloadView.removalBusy}
        title={benchmarkDownloadView.removalBusy
          ? 'Finish or cancel the current work first.'
          : 'Quick and Best use these models. If you remove them, LocalSR downloads them again when you upscale.'}
        on:click={removeBenchmarkModels}>Remove them</button
      >
      ·
      <button class="link-button" on:click={() => setBenchmarkAdded([])}>Keep</button>
    </p>
  {/if}
  {#if benchmarkRemovalMessage}<p role="status">{benchmarkRemovalMessage}</p>{/if}
  {#if benchmarkRunning}
    <div class="benchmark-running-card" role="status" aria-live="polite">
      <div>
        <strong>{snapshot.runtime.status_title}</strong><b
          >{Math.round(snapshot.runtime.progress)}%</b
        >
      </div>
      <span>{snapshot.runtime.status_detail}</span>
      <Progress
        class="benchmark-progress"
        gap="9px"
        label={`Benchmark ${Math.round(snapshot.runtime.progress)}%`}
        value={snapshot.runtime.progress / 100}
      />
    </div>
  {/if}

  <p class="setting-desc">
    Live benchmark tiles are in <button
      type="button"
      class="link-button"
      on:click={() => openSettings('benchmark')}>Settings › Benchmark</button
    >.
  </p>

  {#if snapshot.latest_benchmark && !benchmarkRunning}
    {#if snapshot.latest_benchmark.workload_version.startsWith('localsr-benchmark-v3')}
      <div class:unstable={!snapshot.latest_benchmark.stable} class="benchmark-hero">
        <div class="benchmark-score-block">
          <div class="benchmark-score-label">
            <span>Recommended device</span>
            <span class:unstable={!snapshot.latest_benchmark.stable} class="benchmark-status-pill">
              {snapshot.latest_benchmark.stable
                ? '● Stable result'
                : snapshot.latest_benchmark.cv_percent == null
                  ? '● Consistency unmeasured'
                  : '● Unstable result'}
            </span>
          </div>
          {#if snapshot.latest_benchmark.recommended_device_name && snapshot.latest_benchmark.recommended_device_seconds_per_input_mp != null}
            <div class="benchmark-score-value">
              <strong
                >{snapshot.latest_benchmark.recommended_device_seconds_per_input_mp.toFixed(
                  1,
                )}</strong
              >
              <span>s / input MP</span>
            </div>
            <p>
              {snapshot.latest_benchmark.recommended_device_name} · {benchmarkOneMpExample(
                snapshot.latest_benchmark.recommended_device_seconds_per_input_mp,
                snapshot.latest_benchmark.scale || 4,
              )}
            </p>
          {:else}
            <div class="benchmark-score-value text-score">
              <strong>No verified device</strong>
            </div>
            <p>No device matched the CPU output within the accuracy threshold.</p>
          {/if}
        </div>

        <div class="benchmark-comparison">
          <span>Recommended CPU threads</span>
          <strong>{snapshot.latest_benchmark.recommended_cpu_threads ?? '—'}</strong>
          {#if snapshot.latest_benchmark.cpu_threads?.tested}
            <b>
              {snapshot.latest_benchmark.cpu_threads.physical_cores} physical ({snapshot.latest_benchmark.cpu_threads.physical_seconds_per_input_mp?.toFixed(
                1,
              )} s/MP) vs {snapshot.latest_benchmark.cpu_threads.logical_cores} logical ({snapshot.latest_benchmark.cpu_threads.logical_seconds_per_input_mp?.toFixed(
                1,
              )} s/MP)
            </b>
          {:else if snapshot.latest_benchmark.cpu_threads}
            <b>
              {snapshot.latest_benchmark.cpu_threads.physical_cores} physical / {snapshot
                .latest_benchmark.cpu_threads.logical_cores} logical cores
            </b>
          {:else}
            <b>Lower s / input MP is faster</b>
          {/if}
        </div>
      </div>

      <dl class="benchmark-facts">
        <div>
          <dt>Consistency</dt>
          <dd class:warning-value={!snapshot.latest_benchmark.stable}>
            {snapshot.latest_benchmark.cv_percent == null
              ? 'Too few repetitions'
              : `${snapshot.latest_benchmark.cv_percent.toFixed(1)}% spread`}
          </dd>
        </div>
        <div>
          <dt>Total time</dt>
          <dd>
            {formatDuration(
              snapshot.latest_benchmark.result_elapsed_seconds ??
                snapshot.latest_benchmark.total_elapsed_seconds,
            )}
          </dd>
        </div>
        <div>
          <dt>CPU tensor layout</dt>
          <dd>
            {snapshot.latest_benchmark.cpu_avx2 === false
              ? 'NCHW (pre-AVX2)'
              : (snapshot.latest_benchmark.cpu_memory_format ?? 'nchw').toUpperCase()}
          </dd>
        </div>
      </dl>

      {#if snapshot.latest_benchmark.missing_presets?.length}
        <p class="benchmark-note">
          Skipped (not downloaded): {snapshot.latest_benchmark.missing_presets
            .map((entry) => `${entry.model_name} (${entry.preset_label})`)
            .join(', ')}.
        </p>
      {/if}

      {#each snapshot.latest_benchmark.benchmarked_models?.length ? snapshot.latest_benchmark.benchmarked_models : [{ preset: 'quick', preset_label: 'Preset', model_id: snapshot.latest_benchmark.model_id, model_name: snapshot.latest_benchmark.model_name, scale: snapshot.latest_benchmark.scale || 4 }] as modelSummary (modelSummary.model_id)}
        {@const modelDevices = benchmarkScores.filter(
          (entry) => !entry.model_id || entry.model_id === modelSummary.model_id,
        )}
        {#if modelDevices.length}
          <div class="benchmark-section-title">
            <strong>{modelSummary.preset_label} · {modelSummary.model_name}</strong>
            <span
              >{modelSummary.recommended_device_name &&
              modelSummary.recommended_seconds_per_input_mp != null
                ? `Fastest: ${modelSummary.recommended_device_name} · ${benchmarkOneMpExample(modelSummary.recommended_seconds_per_input_mp, modelSummary.scale)}`
                : 'Seconds per input megapixel (lower is faster)'}</span
            >
          </div>
          <div
            class="benchmark-devices"
            aria-label={`${modelSummary.model_name} per-device benchmark results`}
          >
            {#each modelDevices as device (`${modelSummary.model_id}:${device.device}`)}
              {@const mismatch = device.matched_cpu === false || device.status === 'mismatch'}
              {@const validSpeed = !mismatch && device.seconds_per_input_mp != null}
              <article
                class="benchmark-device"
                class:cpu={device.device_type === 'cpu'}
                class:recommended={Boolean(device.recommended)}
                aria-label={`${device.device_name} benchmark result`}
              >
                <div class="benchmark-device-heading">
                  <div>
                    <span
                      >{device.recommended
                        ? 'Recommended'
                        : device.device_type === 'cpu'
                          ? 'CPU'
                          : device.device_type === 'coreml'
                            ? 'Neural Engine'
                            : device.device_type === 'npu'
                              ? 'NPU'
                              : 'GPU'}</span
                    ><strong><FileName name={device.device_name} /></strong>
                  </div>
                  <div class="benchmark-device-score">
                    {#if mismatch}
                      <strong class="warning-value">No score</strong>
                      <span>did not match the CPU</span>
                    {:else if validSpeed && device.seconds_per_input_mp != null}
                      <strong>{device.seconds_per_input_mp.toFixed(1)}</strong>
                      <span>s / input MP</span>
                    {:else}
                      <strong>—</strong>
                      <span>{device.status_note ?? 'Unavailable'}</span>
                    {/if}
                  </div>
                </div>
                <div class="benchmark-device-track" aria-hidden="true">
                  <i
                    style={`width:${validSpeed ? benchmarkSpeedBarWidth(device.seconds_per_input_mp, modelDevices) : 0}%`}
                  ></i>
                </div>
                {#if validSpeed && device.seconds_per_input_mp != null}
                  <div class="benchmark-device-example">
                    {benchmarkOneMpExample(device.seconds_per_input_mp, modelSummary.scale || 4)}
                  </div>
                {/if}
                <div class="benchmark-device-meta">
                  {#if mismatch}
                    <span class="warning-value">did not match the CPU</span>
                    {#if device.psnr_db != null}
                      <span>{device.psnr_db.toFixed(1)} dB</span>
                    {/if}
                  {:else if validSpeed}
                    <span class:warning-value={!device.stable}
                      >{device.stable
                        ? '● Stable'
                        : device.cv_percent == null
                          ? '● Unmeasured consistency'
                          : '● Unstable'}</span
                    >
                    <span
                      >{device.cv_percent == null
                        ? 'Too few repetitions'
                        : `${device.cv_percent.toFixed(1)}% spread`}</span
                    >
                    {#if device.psnr_db != null}
                      <span>{device.psnr_db.toFixed(1)} dB vs CPU</span>
                    {:else if device.device_type !== 'cpu' && device.matched_cpu}
                      <span>Exact CPU match</span>
                    {/if}
                    <span>{device.thermal_state}</span>
                  {:else}
                    <span class="warning-value"
                      >{device.status_note ?? device.status ?? 'Skipped'}</span
                    >
                  {/if}
                </div>
                {#if device.scenes.length}
                  <details class="benchmark-scenes">
                    <summary>Scene breakdown</summary>
                    {#each device.scenes as scene (scene.scene_id)}
                      <div class="benchmark-scene">
                        <span class="scene-name">{benchmarkSceneLabel(scene.scene_id)}</span>
                        <strong
                          >{scene.seconds_per_input_mp != null
                            ? `${scene.seconds_per_input_mp.toFixed(1)} s/MP`
                            : `${scene.megapixels_per_second.toFixed(2)} MP/s`}</strong
                        >
                        <span class="scene-metric">{scene.median_ms.toFixed(0)} ms</span>
                        <span class="scene-metric subtle">{scene.iterations} runs</span>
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
        Lower seconds per input megapixel is faster. Devices that fail the CPU output check receive
        no score and are not recommended.
      </p>
    {:else if snapshot.latest_benchmark.workload_version.startsWith('localsr-benchmark-v2')}
      <div class:unstable={!snapshot.latest_benchmark.stable} class="benchmark-hero">
        <div class="benchmark-score-block">
          <div class="benchmark-score-label">
            <span
              >Latest {snapshot.latest_benchmark.device_results?.[0]?.device_type === 'cpu'
                ? 'CPU'
                : 'GPU'} score · Older v2 benchmark</span
            >
            <span class:unstable={!snapshot.latest_benchmark.stable} class="benchmark-status-pill">
              {snapshot.latest_benchmark.stable
                ? '● Stable result'
                : snapshot.latest_benchmark.cv_percent == null
                  ? '● Consistency unmeasured'
                  : '● Unstable result'}
            </span>
          </div>
          {#if snapshot.latest_benchmark.stable}
            {#if snapshot.latest_benchmark.system_score != null}
              <div class="benchmark-score-value">
                <strong>{snapshot.latest_benchmark.system_score.toFixed(2)}</strong>
                <span>output MP/s</span>
              </div>
              <p>Higher is faster · GPU score across all three scenes</p>
            {:else}
              <div class="benchmark-score-value">
                <strong>{(snapshot.latest_benchmark.cpu_score ?? 0).toFixed(2)}</strong><span
                  >output MP/s</span
                >
              </div>
              <p>CPU score across all three scenes</p>
            {/if}
          {:else if snapshot.latest_benchmark.cv_percent == null}
            <div class="benchmark-score-value text-score">
              <strong>Consistency unmeasured</strong>
            </div>
            <p>
              This device completed too few repetitions within the measurement window. Scene timings
              are saved below.
            </p>
          {:else}
            <div class="benchmark-score-value text-score">
              <strong>Run varied too much</strong>
            </div>
            <p>Close background apps and rerun for a publishable score.</p>
          {/if}
        </div>

        <div class="benchmark-comparison">
          {#if snapshot.latest_benchmark.stable && snapshot.latest_benchmark.reference_label && snapshot.latest_benchmark.reference_ratio != null}
            <span>Compared with reference</span>
            <strong>{snapshot.latest_benchmark.reference_ratio.toFixed(2)}×</strong>
            <b>{snapshot.latest_benchmark.reference_label}</b>
            <div
              class="benchmark-reference-track"
              aria-label={`${snapshot.latest_benchmark.reference_ratio.toFixed(2)} times the ${snapshot.latest_benchmark.reference_label} reference`}
            >
              <i
                style={`width:${Math.max(4, Math.min(100, snapshot.latest_benchmark.reference_ratio * 50))}%`}
              ></i>
              <span>1×</span>
            </div>
          {:else}
            <span>Result confidence</span>
            <strong
              >{snapshot.latest_benchmark.cv_percent == null
                ? '—'
                : `${snapshot.latest_benchmark.cv_percent.toFixed(1)}%`}</strong
            >
            <b
              >{snapshot.latest_benchmark.cv_percent == null
                ? 'more repetitions needed'
                : 'timing spread · target ≤ 5%'}</b
            >
          {/if}
        </div>
      </div>

      <dl class="benchmark-facts">
        {#if snapshot.latest_benchmark.cv_percent == null}
          <div>
            <dt>Consistency</dt>
            <dd>Too few repetitions</dd>
          </div>
        {:else if snapshot.latest_benchmark.stable}
          <div>
            <dt>Consistency</dt>
            <dd>{(snapshot.latest_benchmark.cv_percent ?? 0).toFixed(1)}% spread</dd>
          </div>
        {:else}
          <div>
            <dt>Consistency</dt>
            <dd class="warning-value">
              {(snapshot.latest_benchmark.cv_percent ?? 0).toFixed(1)}% spread
            </dd>
          </div>
        {/if}
        <div>
          <dt>Total time</dt>
          <dd>
            {formatDuration(
              snapshot.latest_benchmark.result_elapsed_seconds ??
                snapshot.latest_benchmark.total_elapsed_seconds,
            )}
          </dd>
        </div>
        <div>
          <dt>Workload</dt>
          <dd>Older v2 benchmark · SPAN</dd>
        </div>
      </dl>

      {#if benchmarkScores.length}
        <div class="benchmark-section-title">
          <strong>Hardware results</strong><span>Relative throughput</span>
        </div>
        <div class="benchmark-devices" aria-label="Per-device benchmark results">
          {#each benchmarkScores as device (device.device)}
            <article
              class="benchmark-device"
              class:cpu={device.device_type === 'cpu'}
              aria-label={`${device.device_name} benchmark result`}
            >
              <div class="benchmark-device-heading">
                <div>
                  <span>{device.device_type === 'cpu' ? 'CPU' : 'GPU'}</span><strong
                    ><FileName name={device.device_name} /></strong
                  >
                </div>
                <div class="benchmark-device-score">
                  <strong>{device.score.toFixed(2)}</strong><span>output MP/s</span>
                </div>
              </div>
              <div class="benchmark-device-track" aria-hidden="true">
                <i style={`width:${benchmarkDeviceBarWidth(device.score, benchmarkScores)}%`}></i>
              </div>
              <div class="benchmark-device-meta">
                <span class:warning-value={!device.stable}
                  >{device.stable
                    ? '● Stable'
                    : device.cv_percent == null
                      ? '● Unmeasured consistency'
                      : '● Unstable'}</span
                >
                <span
                  >{device.cv_percent == null
                    ? 'Too few repetitions'
                    : `${device.cv_percent.toFixed(1)}% spread`}</span
                >
                <span>{device.thermal_state}</span>
                {#if device.completed_at_unix}<span
                    >Saved {fmtDateTime(device.completed_at_unix * 1000)}</span
                  >{/if}
              </div>
              <details class="benchmark-scenes">
                <summary>Scene breakdown</summary>
                {#each device.scenes as scene (scene.scene_id)}
                  <div class="benchmark-scene">
                    <span class="scene-name">{benchmarkSceneLabel(scene.scene_id)}</span>
                    <strong>{scene.megapixels_per_second.toFixed(2)} MP/s</strong>
                    <span class="scene-metric">{scene.median_ms.toFixed(0)} ms</span>
                    <span class="scene-metric subtle"
                      >{scene.encode_ms != null
                        ? `+${scene.encode_ms.toFixed(0)} ms encode`
                        : `${scene.iterations} runs`}</span
                    >
                  </div>
                {/each}
              </details>
            </article>
          {/each}
        </div>
      {/if}
      <p class="benchmark-note">
        This is an older v2 benchmark (SPAN only). Run the benchmark again to compare every device
        on your current Quick and Best preset models.
      </p>
    {:else}
      <div class="benchmark-hero legacy-score">
        <div class="benchmark-score-block">
          <div class="benchmark-score-label">
            <span>Legacy score</span><span class="benchmark-status-pill">Older v1 benchmark</span>
          </div>
          <div class="benchmark-score-value">
            <strong>{snapshot.latest_benchmark.score.toFixed(2)}</strong><span>points</span>
          </div>
          <p>Keep this result for comparison with other v1 runs only.</p>
        </div>
      </div>
      <dl class="benchmark-facts legacy-facts">
        <div>
          <dt>Median / p95</dt>
          <dd>
            {snapshot.latest_benchmark.median_inference_ms.toFixed(1)} / {snapshot.latest_benchmark.p95_inference_ms.toFixed(
              1,
            )} ms
          </dd>
        </div>
        <div>
          <dt>Throughput</dt>
          <dd>
            {snapshot.latest_benchmark.end_to_end_fps.toFixed(2)} fps · {snapshot.latest_benchmark.processed_megapixels_per_second.toFixed(
              3,
            )} MP/s
          </dd>
        </div>
        <div>
          <dt>Device</dt>
          <dd>
            {snapshot.latest_benchmark.device} · {snapshot.latest_benchmark.model_name}
          </dd>
        </div>
        <div>
          <dt>Peak process memory</dt>
          <dd>
            {snapshot.latest_benchmark.peak_memory_bytes
              ? formatBytes(snapshot.latest_benchmark.peak_memory_bytes)
              : 'Not reliably available'}
          </dd>
        </div>
      </dl>
      <p class="benchmark-note">
        This is an older v1 result. Run the benchmark again to compare every device on your current
        Quick and Best preset models.
      </p>
    {/if}
  {:else if !benchmarkRunning}
    <div class="benchmark-empty">
      <div class="benchmark-empty-gauge" aria-hidden="true"><i></i></div>
      <div>
        <strong>No benchmark result yet</strong><span
          >Run the v3 benchmark to measure every processor and recommend the fastest one.</span
        >
      </div>
    </div>
  {/if}
</section>

{#if benchmarkRunning}
  <div class="performance-section-heading">
    <strong>Benchmark scope</strong><span>All available devices</span>
  </div>
  <dl class="performance-grid">
    <div>
      <dt>Devices</dt>
      <dd>{snapshot.capabilities.devices.map((device) => device.name).join(', ')}</dd>
    </div>
    <div>
      <dt>Preset models</dt>
      <dd>{benchmarkInstalledPresets.map((entry) => entry.model.name).join(', ')}</dd>
    </div>
    <div>
      <dt>Timing and memory</dt>
      <dd>Measurements appear in the completed results.</dd>
    </div>
  </dl>
{:else}
  <div class="performance-section-heading">
    <strong>Live hardware</strong><span>Current worker state</span>
  </div>
  <dl class="performance-grid">
    <div>
      <dt>Backend</dt>
      <dd>{activeDevice?.type?.toUpperCase() ?? 'Detecting'}</dd>
    </div>
    <div>
      <dt>Device</dt>
      <dd>{activeDevice?.name ?? 'Detecting'}</dd>
    </div>
    <div>
      <dt>Worker</dt>
      <dd>{snapshot.runtime.worker}</dd>
    </div>
    <div>
      <dt>Device memory</dt>
      <dd>
        {snapshot.runtime.device_free_memory
          ? `${formatBytes(snapshot.runtime.device_free_memory)} free · ${formatBytes(snapshot.runtime.device_allocated_memory)} used`
          : activeDevice?.free_memory
            ? `${formatBytes(activeDevice.free_memory)} free`
            : 'Not reported'}
      </dd>
    </div>
    <div>
      <dt>System memory</dt>
      <dd>
        {formatBytes(
          snapshot.runtime.live_system_ram_available || snapshot.capabilities.system_ram_available,
        )} available
      </dd>
    </div>
    <div>
      <dt>Memory pressure</dt>
      <dd>
        {Math.round(
          snapshot.runtime.live_memory_pressure_percent ||
            snapshot.capabilities.system_memory_pressure_percent,
        )}% · {snapshot.capabilities.system_memory_pressure_level}
      </dd>
    </div>
    <div>
      <dt>Throughput</dt>
      <dd>
        {snapshot.runtime.throughput
          ? `${snapshot.runtime.throughput.toFixed(2)} ${snapshot.runtime.throughput_unit}`
          : 'Waiting for a job'}
      </dd>
    </div>
    <div>
      <dt>Elapsed / ETA</dt>
      <dd>
        {formatDuration(snapshot.runtime.elapsed_seconds)} / {shownEta.job ?? '—'}
      </dd>
    </div>
    <div>
      <dt>Tile</dt>
      <dd>
        {snapshot.runtime.active_tile_size || settings.tile_size}px · halo {settings.halo}px
      </dd>
    </div>
    <div>
      <dt>Thermals</dt>
      <dd>{snapshot.runtime.thermal_status}</dd>
    </div>
  </dl>
{/if}
