import { writable, type Readable } from 'svelte/store';
import * as defaultApi from './api';
import { translate } from './i18n';
import type { AppSnapshot } from './types';

export type HostNoticesApi = Pick<
  typeof defaultApi,
  | 'isTauri'
  | 'installLinuxMenu'
  | 'uninstallLinuxMenu'
  | 'dismissLinuxMenuPrompt'
  | 'dismissGpuDownloadNotice'
>;

export interface HostNoticesDeps {
  getSnapshot: () => AppSnapshot;
  onSnapshot: (next: AppSnapshot) => void;
  showModal: (title: string, message: string) => void;
  api?: HostNoticesApi;
}

export interface HostNoticesController {
  linuxMenuBusy: Readable<boolean>;
  acceptLinuxMenu(): Promise<void>;
  removeLinuxMenu(): Promise<void>;
  dismissLinuxMenu(): Promise<void>;
  dismissGpuDownloadNotice(): Promise<void>;
}

/** Linux AppImage menu prompt and GPU download notice actions. */
export function createHostNotices(deps: HostNoticesDeps): HostNoticesController {
  const api = deps.api ?? defaultApi;
  const busyStore = writable(false);
  let busy = false;

  const setBusy = (next: boolean): void => {
    busy = next;
    busyStore.set(next);
  };

  async function acceptLinuxMenu(): Promise<void> {
    if (busy) return;
    setBusy(true);
    try {
      await api.installLinuxMenu();
      const snapshot = deps.getSnapshot();
      deps.onSnapshot({
        ...snapshot,
        linux_menu_offer: false,
        linux_menu_installed: true,
        settings: { ...snapshot.settings, linux_menu_prompt_dismissed: true },
      });
    } catch (error) {
      deps.showModal(translate('notices.linuxMenu.addFailed'), String(error));
    } finally {
      setBusy(false);
    }
  }

  async function removeLinuxMenu(): Promise<void> {
    if (busy) return;
    setBusy(true);
    try {
      await api.uninstallLinuxMenu();
      const snapshot = deps.getSnapshot();
      deps.onSnapshot({
        ...snapshot,
        linux_menu_installed: false,
        settings: { ...snapshot.settings, linux_menu_prompt_dismissed: true },
      });
    } catch (error) {
      deps.showModal(translate('notices.linuxMenu.removeFailed'), String(error));
    } finally {
      setBusy(false);
    }
  }

  async function dismissLinuxMenu(): Promise<void> {
    const snapshot = deps.getSnapshot();
    deps.onSnapshot({
      ...snapshot,
      linux_menu_offer: false,
      settings: { ...snapshot.settings, linux_menu_prompt_dismissed: true },
    });
    if (api.isTauri()) {
      await api
        .dismissLinuxMenuPrompt()
        .catch((error) => deps.showModal(translate('notices.saveSettingsFailed'), String(error)));
    }
  }

  async function dismissGpuDownloadNotice(): Promise<void> {
    const snapshot = deps.getSnapshot();
    deps.onSnapshot({
      ...snapshot,
      settings: { ...snapshot.settings, gpu_download_notice_dismissed: true },
      gpu_download_notice: null,
      // Not now also turns down the engine a moved portable folder is offered.
      engines: snapshot.engines && { ...snapshot.engines, offer_after_move: null },
    });
    if (api.isTauri()) {
      await api
        .dismissGpuDownloadNotice()
        .catch((error) => deps.showModal(translate('notices.saveSettingsFailed'), String(error)));
    }
  }

  return {
    linuxMenuBusy: { subscribe: busyStore.subscribe },
    acceptLinuxMenu,
    removeLinuxMenu,
    dismissLinuxMenu,
    dismissGpuDownloadNotice,
  };
}
