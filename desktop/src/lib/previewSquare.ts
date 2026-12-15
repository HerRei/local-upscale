import * as api from './api';
import { patchRequestKey } from './previewPatch';
import type { PatchRegion, PatchReplace, PatchState, StartBatchInput } from './types';

export type PatchSlot = 'a' | 'b';
export type PatchWanted = {
  mediaId: string;
  slot: PatchSlot;
  region: PatchRegion;
  frameIndex?: number;
  input: StartBatchInput;
  replace?: PatchReplace;
  alternative?: string;
  repairRev?: number;
  removeRev?: number;
  /** A slider is moving: only the stages up to and including this many are mixed again. */
  stageLimit?: number | null;
};

interface PreviewSquareBindings {
  isOpen: () => boolean;
  patchState: (slot: PatchSlot) => PatchState | undefined;
  setPending: (value: Record<PatchSlot, boolean>) => void;
  setErrors: (value: Record<PatchSlot, string>) => void;
  onWantedKeyChange: () => void;
  onAnsweredKeyChange: () => void;
  onSettleTimersChange: () => void;
}

const PATCH_REPORT_DELAY = 300;
const PATCH_DRAG_INTERVAL = 100;

export class PreviewSquare {
  // Per slot: the last request's key and place, its pending timer, and the request itself.
  private readonly patchKeys: Record<PatchSlot, string> = { a: '', b: '' };
  private readonly patchPlaces: Record<PatchSlot, string> = { a: '', b: '' };
  private readonly patchTimers: Record<PatchSlot, ReturnType<typeof setTimeout> | undefined> = {
    a: undefined,
    b: undefined,
  };
  private readonly patchLatest: Record<PatchSlot, PatchWanted | null> = { a: null, b: null };
  // Set by Download and preview: the request that follows the install must run, not wait.
  patchForceNext = false;
  // A request the host refused: shown as that slot's failed state until the next request.
  private patchErrors: Record<PatchSlot, string> = { a: '', b: '' };
  private readonly patchSentCount: Record<PatchSlot, number> = { a: 0, b: 0 };
  // The request of a slot that the host has not answered yet, and the force flag a request has to
  // go out with again once its answer was dropped (the plan was worked out again meanwhile).
  private readonly patchInFlight: Record<PatchSlot, { force: boolean } | null> = {
    a: null,
    b: null,
  };
  private readonly patchRedo: Record<PatchSlot, { force: boolean } | null> = { a: null, b: null };
  // The picture on a slot is of earlier settings from the moment the wanted request differs from
  // the last one the host answered, until the host has had time to report the new run.
  readonly patchWantedKey: Record<PatchSlot, string> = { a: '', b: '' };
  readonly patchAnsweredKey: Record<PatchSlot, string> = { a: '', b: '' };
  readonly patchSettleTimers: Record<PatchSlot, ReturnType<typeof setTimeout> | undefined> = {
    a: undefined,
    b: undefined,
  };
  private patchPending: Record<PatchSlot, boolean> = { a: false, b: false };
  private readonly patchDragSent: Record<PatchSlot, number> = { a: 0, b: 0 };

  constructor(private readonly bindings: PreviewSquareBindings) {}

  setPatchPending(slot: PatchSlot, pending: boolean): void {
    if (this.patchPending[slot] !== pending) {
      this.patchPending = { ...this.patchPending, [slot]: pending };
      this.bindings.setPending(this.patchPending);
    }
  }

  private markPatchPending(slot: PatchSlot): void {
    const differs =
      this.patchWantedKey[slot] !== '' && this.patchWantedKey[slot] !== this.patchAnsweredKey[slot];
    if (differs || !this.patchSettleTimers[slot]) this.setPatchPending(slot, differs);
  }

  private setPatchError(slot: PatchSlot, error: string): void {
    this.patchErrors = { ...this.patchErrors, [slot]: error };
    this.bindings.setErrors(this.patchErrors);
  }

  holdPatch(slot: PatchSlot): void {
    this.patchLatest[slot] = null;
    this.patchSentCount[slot]++;
    // The answer of a request still on its way is dropped now: the plan that follows asks again.
    const flying = this.patchInFlight[slot];
    if (flying) {
      this.patchInFlight[slot] = null;
      this.patchRedo[slot] = flying;
      this.patchKeys[slot] = '';
    }
    // What is on the square is about to be of earlier settings.
    if (this.patchWantedKey[slot]) this.setPatchPending(slot, true);
    if (this.patchTimers[slot]) {
      clearTimeout(this.patchTimers[slot]);
      this.patchTimers[slot] = undefined;
      // Never sent: the request is made again from the plan that follows.
      this.patchKeys[slot] = '';
    }
  }

  private sendPatch(request: PatchWanted, force: boolean): void {
    const { slot } = request;
    if (this.patchTimers[slot]) clearTimeout(this.patchTimers[slot]);
    this.patchTimers[slot] = undefined;
    if (!api.isTauri()) return;
    const forced = force || this.patchForceNext;
    this.patchForceNext = false;
    const sentAt = ++this.patchSentCount[slot];
    this.patchInFlight[slot] = { force: forced };
    this.patchRedo[slot] = null;
    const sentKey = patchRequestKey(request);
    if (this.patchErrors[slot]) this.setPatchError(slot, '');
    const before = this.bindings.patchState(slot);
    const hadPicture = Boolean(
      before &&
      before.media_id === request.mediaId &&
      before.region?.x === request.region.x &&
      before.region?.y === request.region.y &&
      before.steps.some((step) => step.url !== ''),
    );
    api
      .requestPatchPreview({
        mediaId: request.mediaId,
        slot,
        region: request.region,
        frameIndex: request.frameIndex ?? null,
        input: request.input,
        replace: request.replace ?? null,
        alternative: request.alternative ?? null,
        stageLimit: request.stageLimit ?? null,
        force: forced,
      })
      .then(() => {
        if (sentAt !== this.patchSentCount[slot]) return;
        this.patchInFlight[slot] = null;
        this.patchAnsweredKey[slot] = sentKey;
        this.bindings.onAnsweredKeyChange();
        // The host reports the run a moment after it has answered; only an older picture at this
        // place needs to stay marked while waiting for that report.
        clearTimeout(this.patchSettleTimers[slot]);
        if (!hadPicture) {
          this.patchSettleTimers[slot] = undefined;
          this.bindings.onSettleTimersChange();
          this.markPatchPending(slot);
          return;
        }
        this.patchSettleTimers[slot] = setTimeout(() => {
          this.patchSettleTimers[slot] = undefined;
          this.bindings.onSettleTimersChange();
          this.markPatchPending(slot);
        }, PATCH_REPORT_DELAY);
        this.bindings.onSettleTimersChange();
      })
      .catch((error) => {
        console.error('Could not ask for the preview patch', error);
        // Only the newest request of a slot says what is on screen.
        if (sentAt === this.patchSentCount[slot]) this.patchInFlight[slot] = null;
        if (this.bindings.isOpen() && sentAt === this.patchSentCount[slot]) {
          this.setPatchError(slot, String(error));
        }
      });
  }

  syncPatch(
    slot: PatchSlot,
    request: PatchWanted | null,
    installed: string,
    renewed = false,
    dragReady = false,
  ): void {
    this.patchLatest[slot] = request;
    if (!request) {
      this.patchInFlight[slot] = null;
      this.patchRedo[slot] = null;
      this.patchWantedKey[slot] = '';
      this.bindings.onWantedKeyChange();
      this.patchAnsweredKey[slot] = '';
      this.bindings.onAnsweredKeyChange();
      clearTimeout(this.patchSettleTimers[slot]);
      this.patchSettleTimers[slot] = undefined;
      this.bindings.onSettleTimersChange();
      this.setPatchPending(slot, false);
      if (this.patchErrors[slot]) this.setPatchError(slot, '');
      if (this.patchTimers[slot]) clearTimeout(this.patchTimers[slot]);
      this.patchTimers[slot] = undefined;
      if (this.patchKeys[slot] && api.isTauri()) {
        void api.cancelPatchPreview(slot).catch(() => undefined);
      }
      this.patchKeys[slot] = '';
      this.patchPlaces[slot] = '';
      return;
    }
    this.patchWantedKey[slot] = patchRequestKey(request);
    this.bindings.onWantedKeyChange();
    this.markPatchPending(slot);
    const key = `${patchRequestKey(request)}|${installed}`;
    if (key === this.patchKeys[slot]) return;
    if (request.stageLimit != null) {
      // The slider moves: at most one request every 100 ms, the last one always, and only
      // once the photo has been analysed (the step is done), so the model runs no more.
      if (!dragReady) return;
      this.patchKeys[slot] = key;
      this.patchPlaces[slot] = `${request.mediaId}|${request.region.x}|${request.region.y}`;
      if (this.patchTimers[slot]) clearTimeout(this.patchTimers[slot]);
      const wait = Math.max(0, PATCH_DRAG_INTERVAL - (Date.now() - this.patchDragSent[slot]));
      const fire = (): void => {
        this.patchTimers[slot] = undefined;
        const latest = this.patchLatest[slot];
        if (!latest || latest.stageLimit == null) return;
        this.patchDragSent[slot] = Date.now();
        this.sendPatch(latest, false);
      };
      if (wait === 0) fire();
      else this.patchTimers[slot] = setTimeout(fire, wait);
      return;
    }
    this.patchKeys[slot] = key;
    const place = `${request.mediaId}|${request.frameIndex ?? -1}|${request.region.x}|${request.region.y}`;
    if (this.patchTimers[slot]) clearTimeout(this.patchTimers[slot]);
    const redo = this.patchRedo[slot];
    if (place !== this.patchPlaces[slot] || renewed) {
      // Opening, deliberately moving the square, or seeking to a new video frame auto-updates immediately.
      this.patchPlaces[slot] = place;
      this.sendPatch(request, true);
    } else if (redo) {
      // The answer of the request before was dropped: it goes out again as it was.
      this.sendPatch(request, redo.force);
    } else {
      this.patchTimers[slot] = setTimeout(() => this.sendPatch(request, false), 400);
    }
  }

  updatePatch(): void {
    for (const slot of ['a', 'b'] as const) {
      const request = this.patchLatest[slot];
      if (request) this.sendPatch(request, true);
    }
  }

  clearRequestTimers(): void {
    for (const timer of Object.values(this.patchTimers)) if (timer) clearTimeout(timer);
  }
}
