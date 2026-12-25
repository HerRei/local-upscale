import { backendDetail, splitModelNamePrefix } from './backendText';
import { formatBytes } from './format';
import { formatNumber, translate, type Translator } from './i18n';

export type DownloadPhase =
  'waiting' | 'downloading' | 'verifying' | 'preparing' | 'waiting_for_connection';

const WINDOW_SECONDS = 10;
const MIN_SAMPLE_GAP_SECONDS = 0.5;
const MIN_SPEED_SPAN_SECONDS = 3;
const SILENCE_SECONDS = 8;
const VERIFY_DELAY_SECONDS = 1;
const HOLD = 0.7;

export function progressBytes(done: number, total: number, tr: Translator = translate): string {
  if (!Number.isFinite(total) || total <= 0) {
    return Number.isFinite(done) && done > 0 ? formatBytes(done) : '';
  }
  if (!Number.isFinite(done) || done <= 0 || done >= total) {
    return formatBytes(total);
  }
  const doneText = formatBytes(done);
  const totalText = formatBytes(total);
  const doneSpace = doneText.indexOf(' ');
  const totalSpace = totalText.indexOf(' ');
  if (
    doneSpace > 0 &&
    totalSpace > 0 &&
    doneText.slice(doneSpace + 1) === totalText.slice(totalSpace + 1)
  ) {
    return tr('download.progressOf', {
      done: doneText.slice(0, doneSpace),
      total: totalText,
    });
  }
  return tr('download.progressOf', { done: doneText, total: totalText });
}

function timeStep(seconds: number): number {
  if (seconds < 45) return 0;
  if (seconds < 59.5 * 60) return 60;
  if (seconds < 3 * 3600) return 300;
  return 3600;
}

function formatTimeLeft(seconds: number, tr: Translator): string {
  if (seconds < 45) return tr('download.timeLeft.underMinute');
  if (seconds < 59.5 * 60) {
    const minutes = Math.max(1, Math.round(seconds / 60));
    return tr('download.timeLeft.minutes', {
      minutes: formatNumber(minutes, { useGrouping: false }),
    });
  }
  if (seconds < 3 * 3600) {
    const totalMinutes = Math.round(seconds / 300) * 5;
    const hours = Math.floor(totalMinutes / 60);
    const minutes = totalMinutes % 60;
    return minutes
      ? tr('download.timeLeft.hoursMinutes', {
          hours: formatNumber(hours, { useGrouping: false }),
          minutes: formatNumber(minutes, { useGrouping: false }),
        })
      : tr('download.timeLeft.hours', {
          hours: formatNumber(hours, { useGrouping: false }),
        });
  }
  const hours = Math.round(seconds / 3600);
  return tr('download.timeLeft.hours', {
    hours: formatNumber(hours, { useGrouping: false }),
  });
}

export function timeLeftText(seconds: number): string {
  return formatTimeLeft(seconds, translate);
}

export class TimeLeftLabel {
  private shown: number | null = null;

  text(seconds: number | null | undefined, tr: Translator = translate): string | null {
    if (typeof seconds !== 'number' || !Number.isFinite(seconds) || seconds <= 0) {
      this.shown = null;
      return null;
    }
    if (this.shown !== null) {
      const heldStep = timeStep(this.shown);
      if (heldStep > 0 && Math.abs(seconds - this.shown) <= HOLD * heldStep) {
        return formatTimeLeft(this.shown, tr);
      }
    }
    const step = timeStep(seconds);
    this.shown = step === 0 ? 0 : Math.max(step, Math.round(seconds / step) * step);
    return formatTimeLeft(this.shown, tr);
  }
}

export class DownloadDetail {
  private samples: { received: number; at: number }[] = [];
  private phase: DownloadPhase | null = null;
  private done = 0;
  private total = 0;
  private verifyingSince: number | null = null;
  private heldTime: string | null = null;
  private resumed = false;
  private hasReceivedBytes = false;
  private readonly label = new TimeLeftLabel();

  constructor(private readonly options: { waitForConnection?: boolean } = {}) {}

  reset(): void {
    this.samples = [];
    this.phase = null;
    this.done = 0;
    this.total = 0;
    this.verifyingSince = null;
    this.heldTime = null;
    this.resumed = false;
    this.hasReceivedBytes = false;
    this.label.text(null);
  }

  isResuming(): boolean {
    return this.phase === 'downloading' && this.resumed && !this.hasReceivedBytes;
  }

  observe(
    sample: {
      done: number;
      total: number;
      received: number;
      phase: DownloadPhase;
      resumed?: boolean;
    },
    now: number,
  ): void {
    const lastSample = this.samples[this.samples.length - 1];
    const bytesDropped =
      (lastSample && sample.received < lastSample.received) || sample.done < this.done;
    if (bytesDropped) {
      this.samples = [];
      this.label.text(null);
      this.heldTime = null;
    }

    if (sample.phase === 'downloading') {
      if (sample.resumed || (sample.done > 0 && sample.received === 0)) {
        this.resumed = true;
      }
      if (sample.received > 0) {
        this.hasReceivedBytes = true;
      }
    }

    if (sample.phase !== 'downloading') {
      // Preserve the displayed time across brief hashes between files of a bundle.
      if (this.phase === 'downloading' && sample.phase === 'verifying') {
        const currentSpeed = this.speed(now);
        if (currentSpeed !== null && currentSpeed > 0 && sample.total > sample.done) {
          this.heldTime = this.label.text((sample.total - sample.done) / currentSpeed);
        }
      }
      this.samples = [];
    }

    if (sample.phase === 'verifying') {
      if (this.verifyingSince === null) this.verifyingSince = now;
    } else {
      this.verifyingSince = null;
    }

    this.phase = sample.phase;
    this.done = sample.done;
    this.total = sample.total;

    if (sample.phase === 'downloading') {
      const currentLast = this.samples[this.samples.length - 1];
      if (!currentLast) {
        this.samples.push({ received: sample.received, at: now });
      } else if (sample.received > currentLast.received) {
        if (now - currentLast.at < MIN_SAMPLE_GAP_SECONDS) {
          this.samples[this.samples.length - 1] = { received: sample.received, at: now };
        } else {
          this.samples.push({ received: sample.received, at: now });
        }
      }
      this.samples = this.samples.filter((entry) => now - entry.at <= WINDOW_SECONDS);
    }
  }

  /** Adjust displayed totals when catalog sizes arrive later than `observe`. */
  setRange(done: number, total: number): void {
    this.done = done;
    this.total = total;
  }

  speed(now: number): number | null {
    if (this.phase !== 'downloading' || this.samples.length < 2) return null;
    const first = this.samples[0];
    const last = this.samples[this.samples.length - 1];
    if (now - last.at >= SILENCE_SECONDS) return null;
    const span = last.at - first.at;
    if (span < MIN_SPEED_SPAN_SECONDS) return null;
    const delta = last.received - first.received;
    return delta > 0 ? delta / span : null;
  }

  text(now: number, tr: Translator = translate): string {
    if (this.phase === null) return '';
    if (this.phase === 'waiting') {
      return this.total > 0 ? formatBytes(this.total) : '';
    }
    if (this.phase === 'preparing') {
      return tr('download.phase.preparingMac');
    }
    if (this.phase === 'waiting_for_connection') {
      this.label.text(null);
      this.heldTime = null;
      return [progressBytes(this.done, this.total, tr), tr('download.phase.waitingForConnection')]
        .filter(Boolean)
        .join(' · ');
    }
    if (this.isResuming()) {
      return tr('common.resumingEllipsis');
    }
    const size = progressBytes(this.done, this.total, tr);
    if (this.phase === 'verifying') {
      if (this.verifyingSince !== null && now - this.verifyingSince >= VERIFY_DELAY_SECONDS) {
        const verifying = tr('download.phase.verifying');
        if (this.total > 0 && this.done >= this.total) return verifying;
        return size ? `${size} · ${verifying}` : verifying;
      }
      const time = this.done < this.total ? this.heldTime : null;
      return [size, time].filter(Boolean).join(' · ');
    }
    const last = this.samples[this.samples.length - 1];
    if (last && now - last.at >= SILENCE_SECONDS) {
      this.label.text(null);
      this.heldTime = null;
      return this.options.waitForConnection !== false
        ? [size, tr('download.phase.waitingForConnection')].filter(Boolean).join(' · ')
        : size;
    }
    const currentSpeed = this.speed(now);
    const remaining =
      currentSpeed !== null && currentSpeed > 0 && this.total > this.done
        ? (this.total - this.done) / currentSpeed
        : null;
    const time = this.label.text(remaining, tr);
    this.heldTime = time;
    return [size, time].filter(Boolean).join(' · ');
  }
}

/** Tracks one engine or app-update download whose host sends cumulative bytes without phases. */
export class SingleDownloadLine {
  private readonly detail = new DownloadDetail({ waitForConnection: false });
  private key = '';

  get resuming(): boolean {
    return this.detail.isResuming();
  }

  update(
    active: boolean,
    key: string,
    done: number,
    total: number,
    now: number,
    options?: { resumed?: boolean; received?: number; tr?: Translator },
  ): string {
    if (!active) {
      this.key = '';
      this.detail.reset();
      return '';
    }
    if (key !== this.key) {
      this.key = key;
      this.detail.reset();
    }
    const received = options?.received ?? done;
    this.detail.observe(
      { done, total, received, phase: 'downloading', resumed: options?.resumed },
      now,
    );
    return this.detail.text(now, options?.tr ?? translate);
  }
}

export interface DownloadFailure {
  modelId: string;
  name: string;
  reason: 'offline' | 'server' | 'damaged' | 'disk_full' | 'folder' | 'other';
  done: number;
  total: number;
  message: string;
}

function sentenceCase(text: string): string {
  const trimmed = text.trim();
  if (!trimmed) return translate('download.failure.fallback');
  const capitalized = trimmed[0].toUpperCase() + trimmed.slice(1);
  return /[.!?]$/.test(capitalized) ? capitalized : `${capitalized}.`;
}

export function downloadFailureText(
  failure: DownloadFailure,
  withName: boolean,
): { title: string; detail: string } {
  if (failure.reason === 'offline') {
    if (failure.done > 0) {
      const size = progressBytes(failure.done, failure.total);
      return {
        title: translate('download.failure.interruptedTitle'),
        detail: withName
          ? translate('download.failure.offlineKeptWithName', { name: failure.name, size })
          : translate('download.failure.offlineKept', { size }),
      };
    }
    return {
      title: translate('download.failure.interruptedTitle'),
      detail: translate('download.failure.offlineStart'),
    };
  }
  if (failure.reason === 'server') {
    return {
      title: translate('download.failure.failedTitle'),
      detail: withName
        ? translate('download.failure.serverWithName', { name: failure.name })
        : translate('download.failure.server'),
    };
  }
  if (failure.reason === 'damaged') {
    return {
      title: translate('download.failure.failedTitle'),
      detail: withName
        ? translate('download.failure.damagedWithName', { name: failure.name })
        : translate('download.failure.damaged'),
    };
  }
  // The host puts the model's name in front of its message (downloads.rs with_model_name), and
  // for an edit model that name carries the variant the row's name leaves out (bug hunt F3).
  const named = splitModelNamePrefix(failure.message);
  if (named) {
    return {
      title: translate('download.failure.failedTitle'),
      detail: withName
        ? translate('backend.format.namedDetail', { name: named.name, detail: named.detail })
        : named.detail,
    };
  }
  // The row names the model already: drop the host's name, variant included, from the text.
  const nameEnd = failure.message.indexOf(': ');
  const head = nameEnd > 0 ? failure.message.slice(0, nameEnd) : '';
  const raw =
    !withName && failure.name && (head === failure.name || head.startsWith(`${failure.name} · `))
      ? failure.message.slice(nameEnd + 2)
      : failure.message;
  return {
    title: translate('download.failure.failedTitle'),
    detail: backendDetail(sentenceCase(raw)),
  };
}
