import { existsSync, readFileSync, statSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const FIXTURE_DIR = resolve(dirname(fileURLToPath(import.meta.url)), 'video-fixtures');

export interface ClipSpec {
  name: string;
  width: number;
  height: number;
  fps: string;
  duration: number;
  audio: boolean;
  vfr?: boolean;
  /** Distinct visual tint / pattern so original vs result differ visually. */
  variant?: 'original' | 'enhanced';
}

function requireFixture(name: string): string {
  const path = resolve(FIXTURE_DIR, name);
  if (!existsSync(path) || statSync(path).size === 0) {
    throw new Error(`Missing or empty video e2e fixture: ${path}`);
  }
  return path;
}

/** Return the path to a committed H.264/AAC MP4 fixture in `desktop/e2e/video-fixtures/`. */
export function ensureTestClip(spec: ClipSpec): string {
  return requireFixture(spec.name);
}

export interface StackedCompareResult {
  webmPath: string;
  audioPaths: (string | null)[];
  width: number;
  height: number;
  duration: number;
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

interface StackedCompareManifest {
  width: number;
  height: number;
  duration: number;
  audioFiles: (string | null)[];
  slots: StackedCompareResult['slots'];
}

/**
 * Load a committed VP9/WebM stacked comparison fixture and its optional Opus audio tracks
 * from `desktop/e2e/video-fixtures/`, matching the layout contract of `prepare_compare_playback`.
 */
export function ensureStackedCompare(
  stem: string,
  _clipPaths?: string[],
  _maxSlotHeight = 360,
): StackedCompareResult {
  const webmPath = requireFixture(`${stem}.webm`);
  const manifestPath = requireFixture(`${stem}.json`);
  const manifest = JSON.parse(readFileSync(manifestPath, 'utf-8')) as StackedCompareManifest;
  const audioPaths = manifest.audioFiles.map((file) => (file ? requireFixture(file) : null));
  return {
    webmPath,
    audioPaths,
    width: manifest.width,
    height: manifest.height,
    duration: manifest.duration,
    slots: manifest.slots,
  };
}
