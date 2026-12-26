import { formatNumber, translate, type Translator } from './i18n';
import type { RuntimeStatus } from './types';

export function benchmarkNumber(value: number, digits = 0): string {
  return formatNumber(value, { minimumFractionDigits: digits, maximumFractionDigits: digits });
}

function phaseName(stage: string, tr: Translator): string {
  switch (stage.split(/:| · /)[0]) {
    case 'quick':
      return tr('benchmark.role.quick');
    case 'best':
      return tr('benchmark.role.best');
    case 'cleanup':
      return tr('benchmark.phase.cleanup');
    case 'models':
    case 'model_speeds':
      return tr('benchmark.share.field.modelSpeeds');
    default:
      // Older workloads use device and scene IDs without a named phase.
      return tr('worker.benchmark.measurement');
  }
}

export function benchmarkProgressDetail(
  stage: string,
  done: number,
  total: number,
  tr: Translator = translate,
): string {
  const counts = { done: benchmarkNumber(done), total: benchmarkNumber(total) };
  return stage
    ? tr('worker.benchmark.phaseProgress', { ...counts, stage: phaseName(stage, tr) })
    : tr('worker.benchmark.measuredFrames', counts);
}

export function benchmarkStageDetail(
  stage: string,
  event: string,
  done: number,
  total: number,
  tr: Translator = translate,
): string {
  const name = phaseName(stage, tr);
  if (event === 'progress' && done > 0) {
    return total > 0
      ? tr('worker.benchmark.stageIterationOf', {
          stage: name,
          done: benchmarkNumber(done),
          total: benchmarkNumber(total),
        })
      : tr('worker.benchmark.stageIteration', { stage: name, done: benchmarkNumber(done) });
  }
  return event === 'started'
    ? tr('worker.benchmark.stageStarted', { stage: name })
    : event === 'completed'
      ? tr('worker.benchmark.stageCompleted', { stage: name })
      : tr('worker.benchmark.stageMeasuring', { stage: name });
}

export function benchmarkRecommendation(
  device: string,
  seconds: number,
  tr: Translator = translate,
): string {
  return tr('worker.benchmark.recommended', { device, seconds: benchmarkNumber(seconds, 1) });
}

/** Host refreshes carry English detail strings, even after localized worker events. Translate the
 * benchmark formats emitted by worker.rs and commands.rs before showing those snapshots. */
export function benchmarkRuntimeDetail(
  runtime: Pick<RuntimeStatus, 'status_title' | 'status_detail'>,
  tr: Translator = translate,
): string {
  const detail = runtime.status_detail;
  if (!runtime.status_title.startsWith('Benchmark ')) return detail;

  let match = /^Phase (.+) · (\d+) of (\d+)\.$/.exec(detail);
  if (match) return benchmarkProgressDetail(match[1], Number(match[2]), Number(match[3]), tr);

  match = /^Measured (\d+) of (\d+) frames\.$/.exec(detail);
  if (match) return benchmarkProgressDetail('', Number(match[1]), Number(match[2]), tr);

  match = /^(.+) · iteration (\d+)(?: of (\d+))?\.$/.exec(detail);
  if (match)
    return benchmarkStageDetail(match[1], 'progress', Number(match[2]), Number(match[3] ?? 0), tr);

  match = /^(.+) · (started|progress|completed)\.$/.exec(detail);
  if (match) return benchmarkStageDetail(match[1], match[2], 0, 0, tr);

  match = /^Recommended: (.+) \((\d+(?:\.\d+)?) s \/ input MP\)\.$/.exec(detail);
  if (match) return benchmarkRecommendation(match[1], Number(match[2]), tr);

  match = /^Benchmark · (\d+) stages · warming up\.$/.exec(detail);
  if (match) return tr('worker.benchmark.hostStart', { phases: benchmarkNumber(Number(match[1])) });

  match = /^Warming up (\d+) iteration\(s\), then measuring (\d+) frames\.$/.exec(detail);
  if (match)
    return tr('worker.benchmark.warmup', {
      count: Number(match[1]),
      formatted: benchmarkNumber(Number(match[1])),
      frames: benchmarkNumber(Number(match[2])),
    });

  match = /^Loading the LocalSR (v[34]) benchmark workload\.$/.exec(detail);
  if (match) return tr('worker.benchmark.loading', { version: match[1] });

  match = /^(GPU|CPU) score (\d+\.\d+) output MP\/s · stable \((\d+\.\d+)% spread\)\.$/.exec(
    detail,
  );
  if (match)
    return tr(match[1] === 'GPU' ? 'worker.benchmark.gpuScore' : 'worker.benchmark.cpuScore', {
      score: benchmarkNumber(Number(match[2]), 2),
      cv: benchmarkNumber(Number(match[3]), 1),
    });

  match = /^Unstable run \((\d+\.\d+)% spread\) — close background apps and retry\.$/.exec(detail);
  if (match) return tr('worker.benchmark.unstable', { cv: benchmarkNumber(Number(match[1]), 1) });

  match = /^Score (\d+\.\d+) · (\d+\.\d+) frames\/s · local result saved\.$/.exec(detail);
  if (match)
    return tr('worker.benchmark.hostScoreLegacy', {
      score: benchmarkNumber(Number(match[1]), 2),
      fps: benchmarkNumber(Number(match[2]), 2),
    });

  switch (detail) {
    case 'Benchmark complete · no device passed verification.':
      return tr('worker.benchmark.noDevicePassed');
    case 'Measurements saved. Too few repetitions to assess consistency on this device.':
      return tr('worker.benchmark.tooFewReps');
    case 'The benchmark score was discarded.':
      return tr('worker.benchmark.cancelledDetail');
    case "The engine's benchmark result could not be read. Nothing was saved.":
      return tr('worker.benchmark.unreadableResult');
    default:
      return detail;
  }
}
