import { execFileSync } from 'node:child_process';
import { existsSync, mkdirSync, renameSync, statSync, unlinkSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const CLIP_DIR = resolve(dirname(fileURLToPath(import.meta.url)), '../test-results/video-clips');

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

function ensureClipDir(): void {
  mkdirSync(CLIP_DIR, { recursive: true });
}

function runFfmpeg(args: string[]): void {
  execFileSync('ffmpeg', ['-hide_banner', '-loglevel', 'error', '-y', ...args], {
    stdio: 'pipe',
  });
}

/**
 * Generate a realistic H.264/AAC MP4 clip at test time (cached in `desktop/test-results/video-clips/`).
 * Uses atomic write + rename so parallel Playwright workers never observe a partial file.
 */
export function ensureTestClip(spec: ClipSpec): string {
  ensureClipDir();
  const outPath = resolve(CLIP_DIR, spec.name);
  if (existsSync(outPath) && statSync(outPath).size > 0) return outPath;

  const tmpPath = resolve(CLIP_DIR, `.${spec.name}.${process.pid}.${Date.now()}.tmp.mp4`);
  const src =
    spec.variant === 'enhanced'
      ? `testsrc2=s=${spec.width}x${spec.height}:r=${spec.fps}:d=${spec.duration}`
      : `smptebars=s=${spec.width}x${spec.height}:r=${spec.fps}:d=${spec.duration}`;

  const args: string[] = ['-f', 'lavfi', '-i', src];
  if (spec.audio) {
    const freq = spec.variant === 'enhanced' ? 523.25 : 440;
    args.push('-f', 'lavfi', '-i', `sine=f=${freq}:r=44100:d=${spec.duration}`);
  }

  const filters: string[] = [];
  if (spec.variant === 'enhanced') {
    filters.push('eq=brightness=0.04:saturation=1.15');
  }
  if (spec.vfr) {
    // Variable frame intervals (~22–50 fps) while preserving monotonic millisecond timestamps.
    filters.push("settb=expr=1/1000,setpts='if(eq(N,0),0,PREV_OUTPTS+round(33+18*sin(N*0.4)))'");
  }
  if (filters.length > 0) {
    args.push('-vf', filters.join(','));
  }
  if (spec.vfr) {
    args.push('-fps_mode', 'vfr');
  }

  const gop = spec.fps.includes('/') ? '30' : String(Math.max(15, Math.round(Number(spec.fps) / 2)));
  args.push(
    '-c:v',
    'libx264',
    '-preset',
    'ultrafast',
    '-crf',
    spec.width >= 3840 ? '32' : '28',
    '-g',
    gop,
    '-pix_fmt',
    'yuv420p',
  );
  if (spec.audio) {
    args.push('-c:a', 'aac', '-b:a', '96k', '-shortest');
  } else {
    args.push('-an');
  }
  args.push('-movflags', '+faststart', tmpPath);

  runFfmpeg(args);
  if (!existsSync(outPath)) {
    renameSync(tmpPath, outPath);
  } else {
    unlinkSync(tmpPath);
  }
  return outPath;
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

function probeClip(path: string): { width: number; height: number; fps: number; duration: number; frames: number; hasAudio: boolean } {
  const out = execFileSync(
    'ffprobe',
    ['-v', 'error', '-show_entries', 'stream=codec_type,width,height,avg_frame_rate,nb_frames', '-show_entries', 'format=duration', '-of', 'json', path],
    { encoding: 'utf-8' },
  );
  const parsed = JSON.parse(out) as {
    streams: { codec_type: string; width?: number; height?: number; avg_frame_rate?: string; nb_frames?: string }[];
    format: { duration?: string };
  };
  const v = parsed.streams.find((s) => s.codec_type === 'video')!;
  const [num, den] = (v.avg_frame_rate ?? '30/1').split('/').map(Number);
  const fps = den ? num / den : num || 30;
  const duration = Number(parsed.format.duration ?? 0);
  const frames = Number(v.nb_frames ?? 0) || Math.round(duration * fps);
  return {
    width: v.width ?? 1280,
    height: v.height ?? 720,
    fps,
    duration,
    frames,
    hasAudio: parsed.streams.some((s) => s.codec_type === 'audio'),
  };
}

/**
 * Stack 2–4 MP4 clips vertically into a single VP9/WebM + optional per-slot Opus WebM audio
 * matching the layout contract of `prepare_compare_playback`.
 */
export function ensureStackedCompare(
  stem: string,
  clipPaths: string[],
  maxSlotHeight = 360,
): StackedCompareResult {
  ensureClipDir();
  const webmPath = resolve(CLIP_DIR, `${stem}.webm`);
  const probes = clipPaths.map(probeClip);
  const slotWidth = Math.round((maxSlotHeight * 16) / 9 / 2) * 2;
  const slotHeight = Math.round(maxSlotHeight / 2) * 2;
  const gutter = 4;
  const totalHeight = slotHeight * clipPaths.length + gutter * (clipPaths.length - 1);
  const maxDuration = Math.max(...probes.map((p) => p.duration));
  const maxFps = Math.max(...probes.map((p) => p.fps));

  if (!existsSync(webmPath) || statSync(webmPath).size === 0) {
    const tmpWebm = resolve(CLIP_DIR, `.${stem}.${process.pid}.${Date.now()}.tmp.webm`);
    const args: string[] = [];
    for (const path of clipPaths) {
      args.push('-i', path);
    }
    const filterParts: string[] = [];
    const stackInputs: string[] = [];
    for (let i = 0; i < clipPaths.length; i++) {
      const padH = i < clipPaths.length - 1 ? slotHeight + gutter : slotHeight;
      filterParts.push(
        `[${i}:v]scale=${slotWidth}:${slotHeight}:flags=fast_bilinear,fps=${maxFps.toFixed(3)},pad=${slotWidth}:${padH}:0:0:color=black[v${i}]`,
      );
      stackInputs.push(`[v${i}]`);
    }
    filterParts.push(`${stackInputs.join('')}vstack=inputs=${clipPaths.length}[out]`);
    args.push(
      '-filter_complex',
      filterParts.join(';'),
      '-map',
      '[out]',
      '-c:v',
      'libvpx-vp9',
      '-deadline',
      'realtime',
      '-cpu-used',
      '8',
      '-crf',
      '36',
      '-b:v',
      '0',
      '-pix_fmt',
      'yuv420p',
      '-an',
      tmpWebm,
    );
    runFfmpeg(args);
    if (!existsSync(webmPath)) {
      renameSync(tmpWebm, webmPath);
    } else {
      unlinkSync(tmpWebm);
    }
  }

  const audioPaths = probes.map((p, idx) => {
    if (!p.hasAudio) return null;
    const audioPath = resolve(CLIP_DIR, `${stem}_a${idx}.webm`);
    if (!existsSync(audioPath) || statSync(audioPath).size === 0) {
      const tmpAudio = resolve(CLIP_DIR, `.${stem}_a${idx}.${process.pid}.${Date.now()}.tmp.webm`);
      runFfmpeg(['-i', clipPaths[idx], '-vn', '-c:a', 'libopus', '-b:a', '64k', tmpAudio]);
      if (!existsSync(audioPath)) {
        renameSync(tmpAudio, audioPath);
      } else {
        unlinkSync(tmpAudio);
      }
    }
    return audioPath;
  });

  return {
    webmPath,
    audioPaths,
    width: slotWidth,
    height: totalHeight,
    duration: maxDuration,
    slots: probes.map((p, idx) => ({
      x: 0,
      y: idx * (slotHeight + gutter),
      width: slotWidth,
      height: slotHeight,
      fps: p.fps,
      duration: p.duration,
      frames: p.frames,
    })),
  };
}
