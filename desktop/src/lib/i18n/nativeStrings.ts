import { backendTitleKeys } from '../backendText';
import { translate, translateTemplate, type ActiveLocale, type MessageKey } from './index';

const PLAIN_NATIVE_KEYS: readonly MessageKey[] = [
  // Shared keys reused in native menus, dialogs, and About panel.
  'about.defaultLicenceLine',
  'about.title',
  'whatsNew.title',
  'settings.privacy.softwareUpdate.checkButton',
  'statusBar.action.cancel',
  'statusBar.action.edit',
  'statusBar.action.restore',
  'statusBar.status.enhancingVideo',
  'statusBar.status.benchmarkRunning',
  'benchmark.running.preparing',
  'backend.detail.noFaces',
  'backend.detail.noMarks',
  'backend.detail.couldNotRun',
  'backend.detail.updateAdminRequired',
  // Native About panel portable note.
  'native.about.portableLine',
  // Native menu bar submenus and items.
  'native.menu.actualPixels',
  'native.menu.addFolder',
  'native.menu.addMedia',
  'native.menu.addToQueue',
  'native.menu.browseRecipes',
  'native.menu.cancelQueue',
  'native.menu.clearQueue',
  'native.menu.closeWindow',
  'native.menu.compare',
  'native.menu.copy',
  'native.menu.cut',
  'native.menu.edit',
  'native.menu.file',
  'native.menu.fitToWindow',
  'native.menu.github',
  'native.menu.help',
  'native.menu.maximize',
  'native.menu.minimize',
  'native.menu.models',
  'native.menu.nextResult',
  'native.menu.openOutput',
  'native.menu.openSequenceFolder',
  'native.menu.openSequenceFrame',
  'native.menu.paste',
  'native.menu.performanceDiagnostics',
  'native.menu.presetBest',
  'native.menu.presetQuick',
  'native.menu.presets',
  'native.menu.previousResult',
  'native.menu.quit',
  'native.menu.redo',
  'native.menu.refreshHardware',
  'native.menu.reportProblem',
  'native.menu.saveResultAs',
  'native.menu.selectAll',
  'native.menu.settings',
  'native.menu.showEnhanced',
  'native.menu.showOriginal',
  'native.menu.showReference',
  'native.menu.showShowingResult',
  'native.menu.showSplit',
  'native.menu.startProcessing',
  'native.menu.undo',
  'native.menu.userGuide',
  'native.menu.view',
  'native.menu.window',
  'native.menu.services',
  'native.menu.hide',
  'native.menu.hideOthers',
  'native.menu.showAll',
  // System tray / menu bar status and items.
  'native.tray.action.cancelling',
  'native.tray.action.editing',
  'native.tray.action.enhancing',
  'native.tray.action.processing',
  'native.tray.action.restoring',
  'native.tray.action.upscaling',
  'native.tray.engineUnavailable',
  'native.tray.idle',
  'native.tray.pauseQueue',
  'native.tray.queuePaused',
  'native.tray.quit',
  'native.tray.resumeQueue',
  'native.tray.revealLast',
  'native.tray.revealLastMac',
  'native.tray.showApp',
  'native.tray.startingEngine',
  'native.tray.startingNextJob',
  'native.tray.waitingForEngine',
  'native.tray.waitingZero',
  // Desktop notifications (plain strings).
  'native.notification.defaultSubject',
  'native.notification.failedBody',
  'native.notification.failedTitle',
  'native.notification.finishedTitle',
  'native.notification.mediaReady',
  // Native file, folder, and quit confirmation dialogs.
  'native.dialog.addLorasTitle',
  'native.dialog.addMediaFilter',
  'native.dialog.addMediaFolderTitle',
  'native.dialog.addMediaTitle',
  'native.dialog.addReferenceImagesTitle',
  'native.dialog.checkpointsFilter',
  'native.dialog.chooseCheckpointTitle',
  'native.dialog.chooseDiffusionModelTitle',
  'native.dialog.chooseEditRuntimeTitle',
  'native.dialog.chooseEngineManifestTitle',
  'native.dialog.chooseFfmpegTitle',
  'native.dialog.chooseModelFolderTitle',
  'native.dialog.chooseOutputFolderTitle',
  'native.dialog.chooseSaveFolderTitle',
  'native.dialog.chooseTextEncoderTitle',
  'native.dialog.chooseVaeTitle',
  'native.dialog.chooseVisionProjectorTitle',
  'native.dialog.editWeightsFilter',
  'native.dialog.engineManifestFilter',
  'native.dialog.exportBenchmarkTitle',
  'native.dialog.keepRunning',
  'native.dialog.keepSaving',
  'native.dialog.loraWeightsFilter',
  'native.dialog.photosFilter',
  'native.dialog.pngOrTiffFilter',
  'native.dialog.quitAnyway',
  'native.dialog.quitRunningMessage',
  'native.dialog.quitSavingMessage',
  'native.dialog.quitTitle',
  'native.dialog.saveCopyTitle',
  'native.dialog.sequenceFirstFrameTitle',
  'native.dialog.sequenceFolderTitle',
  // The window's web content process crashed (webview_recovery.rs); gaveUp is Linux's,
  // gaveUpReopen macOS's and Windows's, browserExited Windows's (WebView2).
  'native.webviewCrash.browserExited',
  'native.webviewCrash.gaveUp',
  'native.webviewCrash.gaveUpReopen',
  'native.webviewCrash.reloaded',
];

const TEMPLATE_NATIVE_KEYS: readonly MessageKey[] = [
  'worker.detail.stepTitle',
  'native.notification.doneSkippedMany',
  'native.notification.doneSkippedOne',
  'native.notification.fileReady',
];

/** Build the localized native-chrome string table sent to the Rust host via `set_native_strings`. */
export function buildNativeStrings(locale?: ActiveLocale): Record<string, string> {
  const out: Record<string, string> = {};
  for (const key of [...PLAIN_NATIVE_KEYS, ...Object.values(backendTitleKeys)]) {
    out[key] = translate(key, undefined, locale);
  }
  for (const key of TEMPLATE_NATIVE_KEYS) {
    out[key] = translateTemplate(key, undefined, locale);
  }
  out['native.tray.waiting_one'] = translateTemplate('native.tray.waiting', 1, locale);
  out['native.tray.waiting_21'] = translateTemplate('native.tray.waiting', 21, locale);
  out['native.tray.waiting_few'] = translateTemplate('native.tray.waiting', 2, locale);
  out['native.tray.waiting_many'] = translateTemplate('native.tray.waiting', 5, locale);
  out['native.tray.waiting_other'] = translateTemplate('native.tray.waiting', 1.5, locale);
  return out;
}
