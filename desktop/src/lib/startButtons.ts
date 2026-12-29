import { formatBytes } from './format';
import { translate, type Translator } from './i18n';
import type { PendingDownloads } from './plan';
import type { MediaItem } from './types';

/** `one` stands under the open file, `all` under the file list. */
export type StartScope = 'one' | 'all';

/** What the two start buttons read. Their names and places never change; only whether they can
 *  be pressed, the count and the note beside them do. */
export interface StartView {
  selectedKind: MediaItem['kind'];
  taskKind: MediaItem['kind'];
  /** More than one listed file suits the task, so there is an "all". */
  offerAll: boolean;
  /** The files a press on "all" would take now. */
  allCount: number;
  asksFolder: boolean;
  /** A press was taken and its job is not running yet. */
  starting: boolean;
  /** Jobs run: a press queues behind them. */
  running: boolean;
  /** Work that takes no additions: a benchmark or a section preview. */
  exclusive: boolean;
  preparing: boolean;
  addOneDisabled: boolean;
  addOneTitle: string;
  addAllDisabled: boolean;
  addAllTitle: string;
  /** Both scopes can be started, and each has its own readiness. */
  scopeChoice: boolean;
  canStartOne: boolean;
  canPrepareOne: boolean;
  oneTitle: string;
  startBlockReason: string;
  canStartAll: boolean;
  canPrepareAll: boolean;
  allTitle: string;
  allBlockReason: string;
  canStart: boolean;
  canPrepare: boolean;
  singleHint: string;
  /** The missing model is downloading: a press starts by itself when it is there. */
  startAfterOffer: boolean;
  startAfterArmed: boolean;
  downloads: PendingDownloads;
  allDownloads: PendingDownloads;
  /** The photos of the last Edit batch without a result; 0 when there is no rest to offer. */
  editRestCount: number;
  canStartRest: boolean;
  editSeed: number;
  /** The next seed after a finished expand with these settings. */
  tryAnotherSeed: number | null;
}

export interface StartActions {
  addToQueue: (all: boolean) => Promise<void>;
  startScope: (batch: boolean) => Promise<void>;
  startEditRest: () => Promise<void>;
  prepareAndStart: () => Promise<void>;
  armStartAfterDownload: () => Promise<void>;
  start: () => Promise<boolean>;
  tryAnother: () => Promise<boolean>;
}

export type StartPress = 'add' | 'scope' | 'prepare' | 'arm' | 'start';

export interface StartButtonState {
  label: string;
  disabled: boolean;
  title: string;
  /** Said beside the button, so the button keeps its name: a download that comes first. */
  note: string;
  /** The size alone, for the bar, where a sentence per button does not fit. */
  noteShort: string;
  /** Set only while the press is a toggle. */
  pressed: boolean | undefined;
  press: StartPress;
}

export function startButtonFor(
  view: StartView,
  scope: StartScope,
  tr: Translator = translate,
): StartButtonState {
  const all = scope === 'all';
  const kind = all ? view.taskKind : view.selectedKind;
  const name = all
    ? kind === 'video'
      ? tr('startButtons.allVideos')
      : tr('startButtons.allImages')
    : kind === 'video'
      ? tr('startButtons.thisVideo')
      : tr('startButtons.thisImage');
  const state = (press: StartPress, part: Partial<StartButtonState> = {}): StartButtonState => ({
    label: `${name}${view.asksFolder ? '…' : ''}`,
    disabled: false,
    title: '',
    note: '',
    noteShort: '',
    pressed: undefined,
    press,
    ...part,
  });
  const downloadNote = (needed: boolean) => {
    const size = needed ? formatBytes((all ? view.allDownloads : view.downloads).bytes) : '';
    return {
      note: size ? tr('startReasons.downloadsFirst', { size }) : '',
      noteShort: size ? `↓ ${size}` : '',
    };
  };

  if (view.exclusive || view.starting) {
    return state('start', { disabled: true, title: tr('startReasons.waitCurrentJob') });
  }
  if (view.running) {
    return state('add', {
      disabled: all ? view.addAllDisabled : view.addOneDisabled,
      title: all ? view.addAllTitle : view.addOneTitle,
    });
  }
  if (view.preparing) {
    return state('start', { disabled: true, title: tr('startReasons.waitDownload') });
  }
  if (all || view.scopeChoice) {
    const prepare = all ? view.canPrepareAll : view.canPrepareOne;
    const ready = view.scopeChoice && (prepare || (all ? view.canStartAll : view.canStartOne));
    return state('scope', {
      disabled: !ready,
      title:
        (all ? view.allTitle : view.oneTitle) ||
        (ready ? '' : all ? view.allBlockReason : view.startBlockReason),
      ...downloadNote(ready && prepare),
    });
  }
  if (view.canPrepare) {
    return state('prepare', { title: view.singleHint, ...downloadNote(true) });
  }
  if (view.startAfterOffer) {
    return state('arm', {
      pressed: view.startAfterArmed,
      title: view.startAfterArmed
        ? tr('statusBar.action.startAfterArmedTitle')
        : tr('statusBar.action.startAfterTitle'),
      note: view.startAfterArmed ? tr('statusBar.action.startsWhenDownloaded') : '',
    });
  }
  return state('start', {
    disabled: !view.canStart,
    title: view.singleHint || (view.canStart ? '' : view.startBlockReason),
  });
}

/** Whether the extra buttons stand beside the main ones: only while nothing runs or starts. */
export function startExtras(view: StartView): { rest: boolean; another: boolean } {
  const idle = !view.running && !view.starting && !view.exclusive && !view.preparing;
  return { rest: idle && view.editRestCount > 0, another: idle && view.tryAnotherSeed !== null };
}
