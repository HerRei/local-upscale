<script lang="ts">
  import ArmNotice from './ArmNotice.svelte';
  import AutoSkippedDeviceNotice from './AutoSkippedDeviceNotice.svelte';
  import EngineRecommendationCard from './EngineRecommendationCard.svelte';
  import GpuDownloadNotice from './GpuDownloadNotice.svelte';
  import LinuxMenuNotice from './LinuxMenuNotice.svelte';
  import UpdateNotice from './UpdateNotice.svelte';
  import UpdatePanel from './UpdatePanel.svelte';
  import WelcomeNotice from './WelcomeNotice.svelte';
  import * as api from './lib/api';
  import type { EngineOffer } from './lib/engines';
  import { t } from './lib/i18n';
  import type { AppSnapshot, FeedUnreachableError, UiSettings } from './lib/types';

  export let snapshot: AppSnapshot;
  export let settings: UiSettings;
  export let busy: boolean;
  export let updateNoticeVisible: boolean;
  export let engineOffer: EngineOffer | null;
  export let engineError: string;
  export let engineUnreachable: FeedUnreachableError | null = null;
  export let linuxMenuBusy: boolean;
  export let booting = false;
  export let setupPending = false;
  export let setupFinishedInSession = false;
  export let onOpenHardware: () => void = () => undefined;
  export let onRetrySkippedDevice: (
    deviceId: string,
    family?: string,
  ) => Promise<void> | void = () => undefined;
  export let downloadEngine: (backend: string) => Promise<void> | void;
  export let cancelEngineDownload: () => Promise<void> | void;
  export let dismissGpuDownloadNotice: () => Promise<void> | void;
  export let acceptLinuxMenu: () => Promise<void> | void;
  export let dismissLinuxMenu: () => Promise<void> | void;
  export let attempt: (title: string, run: () => Promise<unknown>) => Promise<void> | void;

  let welcomeVisible = false;
</script>

<UpdatePanel processing={busy} portableFolder={snapshot.portable?.folder_name ?? ''} />
{#if !booting}
  <WelcomeNotice
    anonymousUpdateCount={settings.anonymous_update_count ?? false}
    checkAtLaunch={settings.check_updates_at_launch ?? true}
    {setupPending}
    {setupFinishedInSession}
    bind:visible={welcomeVisible}
  />
{/if}

<div class="top-notices">
  <UpdateNotice
    bind:visible={updateNoticeVisible}
    processing={busy}
    portableFolder={snapshot.portable?.folder_name ?? ''}
  />
  {#if !updateNoticeVisible}
    {#if engineOffer}
      <EngineRecommendationCard
        offer={engineOffer}
        download={snapshot.engines?.download ?? {
          stage: 'idle',
          backend: '',
          engine_id: '',
          downloaded: 0,
          total: 0,
        }}
        processing={busy}
        error={engineUnreachable ?? engineError}
        onDownload={() => void downloadEngine(engineOffer.backend)}
        onCancel={() => void cancelEngineDownload()}
        onDismiss={() => void dismissGpuDownloadNotice()}
        onOpenPortableDownload={(url) => api.openDownloadPage(url)}
      />
    {:else if settings.privacy_choice_made !== false && snapshot.gpu_download_notice && !settings.gpu_download_notice_dismissed}
      <GpuDownloadNotice
        message={snapshot.gpu_download_notice}
        onOpenDownloadPage={() =>
          attempt($t('notices.openDownloadPageFailed'), () => api.openDownloadPage())}
        onDismiss={() => void dismissGpuDownloadNotice()}
      />
    {/if}
    {#if !booting && !setupPending && !welcomeVisible}
      <AutoSkippedDeviceNotice
        capabilities={snapshot.capabilities}
        automaticDevice={Boolean(settings.automatic_device)}
        onRetry={onRetrySkippedDevice}
      />
    {/if}
    {#if !booting && !setupPending && !welcomeVisible && snapshot.build}
      <ArmNotice
        build={snapshot.build}
        capabilities={snapshot.capabilities}
        appVersion={snapshot.app_version}
        {onOpenHardware}
        onOpenDownloadPage={() => api.openDownloadPage()}
        onOpenIntelMacHelp={() => api.openIntelMacHelp()}
      />
    {/if}
    {#if settings.privacy_choice_made !== false && snapshot.linux_menu_offer && !settings.linux_menu_prompt_dismissed}
      <LinuxMenuNotice
        busy={linuxMenuBusy}
        onAdd={() => void acceptLinuxMenu()}
        onDismiss={() => void dismissLinuxMenu()}
      />
    {/if}
  {/if}
</div>
