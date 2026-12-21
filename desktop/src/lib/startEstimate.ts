import { writable, type Readable } from 'svelte/store';
import { estimateEdit, estimateStart } from './api';
import { asEstimate } from './timeText';
import type { Estimate, StartBatchInput, StartEditInput } from './types';

/** What Start would send, and a stamp for what else changes the answer. */
export interface StartWanted<Input = StartBatchInput> {
  mediaIds: string[];
  input: Input;
  /** Anything outside the input that changes the answer: installed models, measured runs. */
  stamp: string;
}

export type StartFetcher<Input = StartBatchInput> = (
  mediaIds: string[],
  input: Input,
) => Promise<Estimate | number | null>;

/** Long enough that a run of clicks or a slider drag is one call, short enough to feel live. */
export const ESTIMATE_DELAY_MS = 400;

/**
 * The run time shown on the cost line. `want(null)` means "no honest request right now"
 * (a job is running, no plan, nothing to process) and clears the time. A new request keeps
 * the last answer on screen until its own answer arrives, so the line does not blink on
 * every click. An error or a missing estimate is the same as no estimate: null.
 */
export function createStartEstimate<Input = StartBatchInput>(
  fetchSeconds: StartFetcher<Input> = estimateStart as unknown as StartFetcher<Input>,
  delayMs: number = ESTIMATE_DELAY_MS,
): {
  seconds: Readable<number | null>;
  estimate: Readable<Estimate | null>;
  /** True from a new request until its answer (or failure) arrives; false for `want(null)`. */
  pending: Readable<boolean>;
  want(wanted: StartWanted<Input> | null): void;
  /** Ends the pending request and ignores any answer still on its way. */
  dispose(): void;
} {
  const store = writable<number | null>(null);
  const estimateStore = writable<Estimate | null>(null);
  const seconds: Readable<number | null> = { subscribe: store.subscribe };
  const pendingStore = writable(false);
  let current: number | null = null;
  const publish = (value: Estimate | null) => {
    estimateStore.set(value);
    const next = value?.seconds ?? null;
    if (next !== current) {
      current = next;
      store.set(next);
    }
    // After the answer, so a reader never sees "no longer waiting" with the old answer.
    pendingStore.set(false);
  };
  let timer: ReturnType<typeof setTimeout> | undefined;
  let lastKey: string | null = null;
  let generation = 0;

  function want(wanted: StartWanted<Input> | null): void {
    if (wanted === null) {
      generation += 1;
      clearTimeout(timer);
      lastKey = null;
      publish(null);
      return;
    }
    const key = JSON.stringify([wanted.mediaIds, wanted.input, wanted.stamp]);
    if (key === lastKey) return;
    lastKey = key;
    generation += 1;
    const mine = generation;
    pendingStore.set(true);
    clearTimeout(timer);
    timer = setTimeout(() => {
      fetchSeconds(wanted.mediaIds, wanted.input).then(
        (value) => {
          if (mine !== generation) return;
          const estimate = asEstimate(value);
          publish(estimate && estimate.seconds > 0 ? estimate : null);
        },
        () => {
          if (mine === generation) publish(null);
        },
      );
    }, delayMs);
  }

  function dispose(): void {
    generation += 1;
    clearTimeout(timer);
    timer = undefined;
    lastKey = null;
    pendingStore.set(false);
  }

  return {
    seconds,
    estimate: { subscribe: estimateStore.subscribe },
    pending: { subscribe: pendingStore.subscribe },
    want,
    dispose,
  };
}

/** The estimate of the edits Start would queue, one per photo, answered by the host. */
export const createEditEstimate = (delayMs: number = ESTIMATE_DELAY_MS) =>
  createStartEstimate<StartEditInput>(
    (mediaIds, input) => estimateEdit({ ...input, media_ids: mediaIds }),
    delayMs,
  );
