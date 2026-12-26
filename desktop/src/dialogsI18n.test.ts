// @vitest-environment jsdom
import { cleanup, render } from '@testing-library/svelte';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import AboutDialog from './AboutDialog.svelte';
import ArmNotice from './ArmNotice.svelte';
import CrashNotice from './CrashNotice.svelte';
import EngineManagerDialog from './EngineManagerDialog.svelte';
import EngineRecommendationCard from './EngineRecommendationCard.svelte';
import FFmpegNotice from './FFmpegNotice.svelte';
import GpuDownloadNotice from './GpuDownloadNotice.svelte';
import InlineMessage from './InlineMessage.svelte';
import LinuxMenuNotice from './LinuxMenuNotice.svelte';
import OpenerFeedback from './OpenerFeedback.svelte';
import ReportDialog from './ReportDialog.svelte';
import SetupScreen from './SetupScreen.svelte';
import StopPrompt from './StopPrompt.svelte';
import UpdateNotice from './UpdateNotice.svelte';
import UpdatePanel from './UpdatePanel.svelte';
import WelcomeNotice from './WelcomeNotice.svelte';
import { demoSnapshot } from './lib/demo';
import { engineErrorActions, recommendedEngineOffer } from './lib/engines';
import { resetLocaleForTests, setLocalePreference } from './lib/i18n';
import { parseOpenerError } from './lib/openers';
import { updateDialogOpen, updateState } from './lib/updates';

const PSEUDO_RE = /^\[.+\]$/;

beforeEach(() => {
  localStorage.clear();
  localStorage.setItem('localsr.i18n.pseudo', '1');
  setLocalePreference('pseudo');
});

afterEach(() => {
  cleanup();
  localStorage.clear();
  resetLocaleForTests();
  updateDialogOpen.set(false);
});

describe('Lane A dialogs, notices, and helpers under pseudo-locale', () => {
  it('pseudo-localizes AboutDialog, ReportDialog, CrashNotice, and StopPrompt', () => {
    const about = render(AboutDialog, {
      version: '0.8.0-beta',
      onClose: vi.fn(),
      onOpenLicences: vi.fn(),
      onOpenSource: vi.fn(),
    });
    expect(about.container.querySelector('#about-title')?.textContent).toMatch(PSEUDO_RE);
    expect(about.container.querySelector('.about-tagline')?.textContent).toMatch(PSEUDO_RE);
    about.unmount();

    const report = render(ReportDialog, {
      reportDiagnostics: '{}',
      reportLoading: false,
      reportMessage: '',
      reviewedCrash: null,
      reportIncludeDiagnostics: true,
      reportHappened: '',
      onClose: vi.fn(),
      onOpenReport: vi.fn(),
    });
    expect(report.container.querySelector('#report-title')?.textContent).toMatch(PSEUDO_RE);
    report.unmount();

    const crash = render(CrashNotice, {
      onClose: vi.fn(),
      onDiscard: vi.fn(),
      onReview: vi.fn(),
    });
    expect(crash.container.querySelector('#crash-title')?.textContent).toMatch(PSEUDO_RE);
    crash.unmount();

    const stop = render(StopPrompt, {
      stopPrompt: { scope: 'media', mediaId: 'm1', jobId: 'j1', fileName: 'clip.mp4' },
      stopPromptBody: '[body]',
      stopDontAskAgain: false,
      onClose: vi.fn(),
      onConfirm: vi.fn(),
    });
    expect(stop.container.querySelector('#stop-modal-title')?.textContent).toMatch(PSEUDO_RE);
    stop.unmount();
  });

  it('pseudo-localizes SetupScreen, FFmpegNotice, WelcomeNotice, ArmNotice, GpuDownloadNotice, and LinuxMenuNotice', () => {
    const setup = render(SetupScreen);
    expect(setup.container.querySelector('#setup-title')?.textContent).toMatch(PSEUDO_RE);
    expect(setup.container.querySelector('.setup-intro')?.textContent?.trim()).toMatch(PSEUDO_RE);
    setup.unmount();

    const ffmpeg = render(FFmpegNotice, {
      props: {
        context: 'open',
        mediaNames: ['sample.mov'],
        onSelected: vi.fn(),
        onClose: vi.fn(),
      },
    });
    expect(ffmpeg.container.querySelector('#ffmpeg-notice-title')?.textContent).toMatch(PSEUDO_RE);
    ffmpeg.unmount();

    const welcome = render(WelcomeNotice);
    expect(welcome.container.querySelector('#welcome-title')?.textContent).toMatch(/\[.+\]/);
    welcome.unmount();

    const snap = demoSnapshot();
    const arm = render(ArmNotice, {
      build: { arch: 'arm64', labs: true, emulated: false },
      capabilities: snap.capabilities,
      appVersion: '0.8.0-beta',
      onOpenHardware: vi.fn(),
      onOpenDownloadPage: vi.fn(),
    });
    expect(arm.container.querySelector('.arm-notice .text > span')?.textContent).toMatch(PSEUDO_RE);
    arm.unmount();

    const gpu = render(GpuDownloadNotice, {
      message: '[gpu notice]',
      onOpenDownloadPage: vi.fn(),
      onDismiss: vi.fn(),
    });
    expect(gpu.container.querySelector('.buttons button')?.textContent).toMatch(PSEUDO_RE);
    gpu.unmount();

    const linux = render(LinuxMenuNotice, {
      onAdd: vi.fn(),
      onDismiss: vi.fn(),
    });
    expect(linux.container.querySelector('.text span')?.textContent).toMatch(PSEUDO_RE);
    linux.unmount();
  });

  it('pseudo-localizes EngineManagerDialog, EngineRecommendationCard, UpdatePanel, UpdateNotice, OpenerFeedback, InlineMessage, and helpers', () => {
    const snap = demoSnapshot();
    const engines = snap.engines!;
    const manager = render(EngineManagerDialog, {
      engines,
      onClose: vi.fn(),
      onRefreshCatalog: vi.fn(),
      onDownload: vi.fn(),
      onCancelDownload: vi.fn(),
      onUse: vi.fn(),
      onRemove: vi.fn(),
      onImport: vi.fn(),
    });
    expect(manager.container.querySelector('#engine-dialog-title')?.textContent).toMatch(PSEUDO_RE);
    manager.unmount();

    const offer = recommendedEngineOffer(
      {
        ...engines,
        installed: [],
        recommendation: {
          backend: 'cuda',
          adapter_name: 'RTX 4090',
          cuda_unavailable_reason: null,
        },
        catalog: [
          {
            backend: 'cuda',
            engine_id: 'cuda',
            version: '0.8.0',
            size: 1_500_000_000,
            manifest_url: '',
            parts_count: 1,
            installed: false,
            active: false,
          },
        ],
      },
      snap.settings,
    );
    expect(offer?.message).toMatch(PSEUDO_RE);

    const card = render(EngineRecommendationCard, {
      offer: offer!,
      download: engines.download,
      onDownload: vi.fn(),
      onCancel: vi.fn(),
      onDismiss: vi.fn(),
    });
    expect(card.container.querySelector('.buttons button')?.textContent).toMatch(PSEUDO_RE);
    card.unmount();

    const unreachable = engineErrorActions({
      code: 'unreachable',
      hosts: ['github.com', 'release-assets.githubusercontent.com'],
      portable_url: 'https://example.com',
    });
    expect(unreachable?.headline).toMatch(PSEUDO_RE);
    expect(unreachable?.detail).toMatch(PSEUDO_RE);
    expect(unreachable?.portableTitle).toMatch(PSEUDO_RE);

    const opener = parseOpenerError(
      { code: 'no_handler', path_or_url: 'https://example.com' },
      'link',
    );
    expect(opener.message).toMatch(PSEUDO_RE);
    expect(opener.copyLabel).toMatch(PSEUDO_RE);

    const openerView = render(OpenerFeedback, {
      error: { code: 'no_handler', path_or_url: 'https://example.com' },
      kind: 'link',
    });
    expect(openerView.container.textContent).toMatch(/\[.+\]/);
    openerView.unmount();

    const inline = render(InlineMessage, {
      raw: 'something went wrong',
      onTryAgain: vi.fn(),
      onTryAgainOnCpu: vi.fn(),
    });
    const inlineButtons = [...inline.container.querySelectorAll('button')].map(
      (b) => b.textContent,
    );
    expect(inlineButtons.every((text) => PSEUDO_RE.test(text ?? ''))).toBe(true);
    inline.unmount();

    updateState.set({
      configured: true,
      managed_by_store: false,
      managed_by_package_manager: false,
      channel: 'beta',
      target: 'macos-aarch64',
      stage: 'available',
      version: '0.9.0',
      notes: 'Fixes',
      size: 12 * 1024 ** 2,
      downloaded: 0,
      message: '',
      settings_recovery: false,
    });
    updateDialogOpen.set(false);
    const notice = render(UpdateNotice, { processing: false });
    expect(notice.container.querySelector('.update-notice b')?.textContent).toMatch(PSEUDO_RE);
    notice.unmount();

    updateDialogOpen.set(true);
    const panel = render(UpdatePanel, { processing: false });
    expect(panel.container.querySelector('#update-title')?.textContent).toMatch(PSEUDO_RE);
    panel.unmount();
  });
});
