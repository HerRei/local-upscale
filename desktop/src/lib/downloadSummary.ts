import { DownloadDetail, type DownloadPhase } from './downloadProgress';
import { formatNumber, translate, type Translator } from './i18n';
import type { ModelDownloadStatus } from './types';

export interface DownloadLine {
  title: string;
  percent: number;
  resuming?: boolean;
  preparingOnly?: boolean;
  detail: string;
  names: string;
  count: number;
}

type DownloadStatusInput = ModelDownloadStatus & {
  phase?: 'downloading' | 'verifying' | 'preparing' | 'waiting_for_connection';
  received_bytes?: number;
};

interface RunEntry {
  modelId: string;
  status: DownloadStatusInput;
  completed: boolean;
  present: boolean;
  totalBytes: number;
  receivedBytes: number;
  detail: DownloadDetail;
}

function formatSpeed(bytesPerSecond: number): string {
  if (!Number.isFinite(bytesPerSecond) || bytesPerSecond <= 0) return '';
  const units = ['B/s', 'KB/s', 'MB/s', 'GB/s', 'TB/s'];
  const index = Math.min(units.length - 1, Math.max(0, Math.floor(Math.log10(bytesPerSecond) / 3)));
  const value = bytesPerSecond / 1000 ** index;
  const decimals =
    index >= 3 || (index === 2 && value < 10 && !Number.isInteger(Number(value.toFixed(1))))
      ? 1
      : 0;
  const shown = formatNumber(Number(value.toFixed(decimals)), {
    minimumFractionDigits: decimals,
    maximumFractionDigits: decimals,
    useGrouping: false,
  });
  return `${shown} ${units[index]}`;
}

function itemDoneBytes(status: DownloadStatusInput, total: number): number {
  if (status.status === 'queued') return 0;
  if (status.phase === 'preparing') return Math.min(total, (total * status.progress) / 100);
  return Math.min(total, status.downloaded_bytes ?? (total * status.progress) / 100);
}

/** Tracks one active download run so completed models hold their share of the total progress. */
export class DownloadRun {
  private readonly entries = new Map<string, RunEntry>();
  private readonly knownSizes = new Map<string, number>();
  private droppedReceived = 0;
  private runDetail = new DownloadDetail();

  observe(
    downloads: DownloadStatusInput[],
    now: number,
    keptBytes?: Readonly<Record<string, number>>,
  ): void {
    if (!downloads.length) {
      this.entries.clear();
      this.knownSizes.clear();
      this.droppedReceived = 0;
      this.runDetail = new DownloadDetail();
      return;
    }

    for (const entry of this.entries.values()) {
      entry.present = false;
    }

    for (const item of downloads) {
      let entry = this.entries.get(item.model_id);
      if (!entry) {
        entry = {
          modelId: item.model_id,
          status: item,
          completed: false,
          present: true,
          totalBytes: 0,
          receivedBytes: 0,
          detail: new DownloadDetail(),
        };
        this.entries.set(item.model_id, entry);
      }
      entry.present = true;
      entry.completed = false;
      entry.status = item;

      if (item.total_bytes && item.total_bytes > 0) {
        entry.totalBytes = item.total_bytes;
        this.knownSizes.set(item.model_id, item.total_bytes);
      } else if (!entry.totalBytes) {
        entry.totalBytes = this.knownSizes.get(item.model_id) ?? 0;
      }

      const phase: DownloadPhase =
        item.status === 'queued'
          ? 'waiting'
          : item.phase === 'waiting_for_connection' ||
              item.phase === 'preparing' ||
              item.phase === 'verifying'
            ? item.phase
            : 'downloading';
      const done = itemDoneBytes(item, entry.totalBytes);
      const hasKept = Boolean(keptBytes && (keptBytes[item.model_id] ?? 0) > 0);
      const received =
        item.status === 'queued' || item.phase === 'preparing'
          ? 0
          : (item.received_bytes ?? (hasKept && done === 0 ? 0 : (item.downloaded_bytes ?? done)));
      entry.receivedBytes = received;
      entry.detail.observe(
        { done, total: entry.totalBytes, received, phase, resumed: hasKept },
        now,
      );
    }

    const active = [...this.entries.values()].filter((entry) => entry.present && !entry.completed);
    const hasReceiving = active.some(
      (entry) =>
        entry.status.status === 'downloading' &&
        entry.status.phase !== 'verifying' &&
        entry.status.phase !== 'preparing' &&
        entry.status.phase !== 'waiting_for_connection',
    );
    const hasConnectionWait = active.some(
      (entry) =>
        entry.status.status === 'downloading' && entry.status.phase === 'waiting_for_connection',
    );
    const hasPreparing = active.some(
      (entry) => entry.status.status === 'downloading' && entry.status.phase === 'preparing',
    );
    const hasVerifying = active.some(
      (entry) => entry.status.status === 'downloading' && entry.status.phase === 'verifying',
    );
    const runPhase: DownloadPhase = hasReceiving
      ? 'downloading'
      : hasConnectionWait
        ? 'waiting_for_connection'
        : hasPreparing
          ? 'preparing'
          : hasVerifying
            ? 'verifying'
            : 'waiting';

    let runDone = 0;
    let runTotal = 0;
    let runReceived = this.droppedReceived;
    for (const entry of this.entries.values()) {
      if (!entry.present && !entry.completed) continue;
      runReceived += entry.receivedBytes;
      runTotal += entry.totalBytes;
      runDone += entry.completed ? entry.totalBytes : itemDoneBytes(entry.status, entry.totalBytes);
    }

    const runResumed = active.some((entry) => entry.detail.isResuming());
    this.runDetail.observe(
      {
        done: runDone,
        total: runTotal,
        received: runReceived,
        phase: runPhase,
        resumed: runResumed,
      },
      now,
    );
  }

  completed(modelId: string): void {
    const entry = this.entries.get(modelId);
    if (!entry) return;
    entry.completed = true;
    entry.present = false;
  }

  dropped(modelId: string): void {
    const entry = this.entries.get(modelId);
    if (!entry) return;
    // Keep received bytes across a cancel/failure so remaining downloads keep their speed sample.
    this.droppedReceived += entry.receivedBytes;
    this.entries.delete(modelId);
  }

  line(
    now: number,
    name: (id: string) => string,
    size: (id: string) => number,
    tr: Translator = translate,
  ): DownloadLine | null {
    const runEntries = [...this.entries.values()].filter(
      (entry) => entry.present || entry.completed,
    );
    const activeEntries = runEntries.filter((entry) => entry.present && !entry.completed);
    if (!runEntries.length || !activeEntries.length) {
      return null;
    }

    const preparingOnly = activeEntries.every((entry) => entry.status.phase === 'preparing');
    const displayedEntries = preparingOnly ? activeEntries : runEntries;

    let done = 0;
    let total = 0;
    let unknownSize = false;
    let percentSum = 0;

    for (const entry of displayedEntries) {
      const itemSize = entry.status.total_bytes || size(entry.modelId) || 0;
      if (itemSize > 0) {
        this.knownSizes.set(entry.modelId, itemSize);
        entry.totalBytes = itemSize;
      }
      if (preparingOnly) {
        percentSum += entry.status.progress;
      } else if (entry.completed) {
        if (!itemSize) unknownSize = true;
        else {
          total += itemSize;
          done += itemSize;
        }
        percentSum += 100;
      } else if (entry.status.status === 'queued') {
        if (!itemSize) unknownSize = true;
        else total += itemSize;
        percentSum += entry.status.progress;
        entry.detail.setRange(0, itemSize);
      } else if (!itemSize) {
        unknownSize = true;
        percentSum += entry.status.progress;
      } else {
        const itemDone = itemDoneBytes(entry.status, itemSize);
        total += itemSize;
        done += itemDone;
        percentSum += (itemDone / itemSize) * 100;
        entry.detail.setRange(itemDone, itemSize);
      }
    }

    this.runDetail.setRange(
      preparingOnly || unknownSize ? 0 : done,
      preparingOnly || unknownSize ? 0 : total,
    );
    const percent =
      preparingOnly || unknownSize
        ? percentSum / displayedEntries.length
        : total > 0
          ? (done / total) * 100
          : 0;
    const clampedPercent = Math.max(0, Math.min(100, percent));

    const count = displayedEntries.length;
    const singleName = count === 1 ? name(displayedEntries[0].modelId) : undefined;
    const title = preparingOnly
      ? count === 1
        ? tr('download.summary.preparingOne', { model: singleName! })
        : tr('download.summary.preparingMany', { count })
      : count === 1
        ? tr('download.summary.downloadingOne', { model: singleName! })
        : tr('download.summary.downloadingMany', { count });
    const detail = this.runDetail.text(now, tr);
    const currentSpeed = preparingOnly ? null : this.runDetail.speed(now);
    const speedLine = currentSpeed !== null && currentSpeed > 0 ? formatSpeed(currentSpeed) : '';

    let names = speedLine;
    if (count > 1) {
      const modelLines = displayedEntries.map((entry) => {
        const label = name(entry.modelId);
        if (entry.completed) return `${label} · 100%`;
        if (entry.status.status === 'queued') return `${label} · ${tr('benchmark.speeds.waiting')}`;
        if (entry.status.phase === 'preparing')
          return `${label} · ${tr('download.phase.preparingMac')}`;
        if (entry.status.phase === 'verifying')
          return `${label} · ${tr('download.summary.verifyingLower')}`;
        if (entry.status.phase === 'waiting_for_connection')
          return `${label} · ${tr('download.phase.waitingForConnection')}`;
        if (entry.detail.isResuming()) return `${label} · ${tr('common.resumingEllipsis')}`;
        const entryPercent =
          entry.totalBytes > 0
            ? Math.min(
                100,
                (itemDoneBytes(entry.status, entry.totalBytes) / entry.totalBytes) * 100,
              )
            : entry.status.progress;
        return `${label} · ${Math.round(entryPercent)}%`;
      });
      names = [...modelLines, ...(speedLine ? [speedLine] : [])].join('\n');
    }

    const resuming = !preparingOnly && this.runDetail.isResuming();
    return {
      title,
      percent: clampedPercent,
      ...(resuming ? { resuming: true } : {}),
      ...(preparingOnly ? { preparingOnly: true } : {}),
      detail,
      names,
      count,
    };
  }

  detail(modelId: string, now: number, tr: Translator = translate): string {
    return this.entries.get(modelId)?.detail.text(now, tr) ?? '';
  }
}
