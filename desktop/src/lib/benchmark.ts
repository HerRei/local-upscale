import { formatNumber, translate, type Translator } from './i18n';
import type { BenchmarkDeviceResult } from './types';

export function benchmarkDeviceBarWidth(score: number, devices: BenchmarkDeviceResult[]): number {
  const fastest = Math.max(1, ...devices.map((device) => device.score));
  return Math.max(5, Math.min(100, (score / fastest) * 100));
}

export function benchmarkSpeedBarWidth(
  secondsPerInputMp: number | null | undefined,
  devices: BenchmarkDeviceResult[],
): number {
  if (secondsPerInputMp == null || secondsPerInputMp <= 0) return 0;
  const valid = devices
    .map((device) => device.seconds_per_input_mp)
    .filter((value): value is number => value != null && value > 0);
  if (!valid.length) return 0;
  const fastest = Math.min(...valid);
  return Math.max(5, Math.min(100, (fastest / secondsPerInputMp) * 100));
}

export function benchmarkOneMpExample(
  secondsPerInputMp: number,
  scale = 4,
  tr: Translator = translate,
): string {
  const outputMp = formatNumber(scale * scale, { useGrouping: false });
  const seconds =
    secondsPerInputMp < 1
      ? formatNumber(secondsPerInputMp, {
          minimumFractionDigits: 1,
          maximumFractionDigits: 1,
          useGrouping: false,
        })
      : formatNumber(Math.max(1, Math.round(secondsPerInputMp)), { useGrouping: false });
  return tr('benchmark.oneMpExample', { outputMp, seconds });
}

export function benchmarkSceneLabel(sceneId: string, tr: Translator = translate): string {
  switch (sceneId) {
    case 's1-classroom':
      return tr('benchmark.scene.classroom');
    case 's2-gallery':
      return tr('benchmark.scene.galleryTiled');
    case 's3-gallery-encode':
      return tr('benchmark.scene.galleryEncode');
    default:
      return sceneId;
  }
}
