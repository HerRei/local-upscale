import { get } from 'svelte/store';
import { expandRun } from './expandStore';
import { formatList, formatNumber, translate, type MessageKey, type Translator } from './i18n';
import type { OutputFallbackNote } from './types';
import { keptTilesText, keptVideoText } from './unfinished';

// Host snapshots and older engines retain English wire messages for logs and compatibility.
// Recognize their finite status vocabulary at the presentation boundary.
export const backendTitleKeys: Readonly<Record<string, MessageKey>> = {
  'No compatible engine installed': 'backend.title.noCompatibleEngine',
  'No engine yet': 'backend.title.noEngineYet',
  Noise: 'benchmark.role.noise',
  Blur: 'benchmark.role.blur',
  Colour: 'benchmark.role.colour',
  Compression: 'modelCatalog.step.compression',
  Reflections: 'modelCatalog.step.dereflect',
  'Dust & scratches': 'modelCatalog.step.repair',
  Background: 'modelCatalog.step.background',
  'Low light': 'modelCatalog.step.lowlight',
  'Film grain': 'modelCatalog.step.grain',
  Text: 'modelCatalog.step.text',
  'Audio noise': 'modelCatalog.step.audioNoise',
  'De-flicker': 'modelCatalog.step.deflicker',
  Fix: 'recipes.plan.fix',
  Edit: 'statusBar.action.edit',
  Editing: 'native.tray.action.editing',
  Queued: 'backend.title.queued',
  Starting: 'backend.title.starting',
  'Moving models': 'backend.title.movingModels',
  'Switched to bundled engine': 'backend.title.bundledEngine',
  'Checking the inference engine': 'backend.title.checkingInference',
  'Engine unavailable': 'native.tray.engineUnavailable',
  'Engine stopped': 'backend.title.engineStopped',
  'GPU failed': 'backend.title.gpuFailed',
  'No engine for this version': 'backend.title.noEngine',
  "Waiting for the engine's file list": 'backend.title.waitingFileList',
  'Download failed': 'download.failure.failedTitle',
  'Downloading model': 'backend.title.downloadingModel',
  'Checking model files': 'workerStage.verifyingModel',
  'Converting the source with your FFmpeg': 'workerStage.externalDecode',
  'Encoding with your FFmpeg': 'workerStage.externalEncode',
  'Loading audio model': 'workerStage.loadingAudioDenoise',
  'Audio cleanup': 'workerStage.audioDenoise',
  'Loading video model': 'workerStage.loadingModel',
  'De-flickering': 'workerStage.deflickering',
  'Reading video frames': 'workerStage.readingFrames',
  'Preparing clip': 'workerStage.preparingClip',
  'Encoding clip': 'workerStage.encoding',
  'Enhancing clip': 'workerStage.enhancing',
  'Decoding enhanced clip': 'workerStage.decoding',
  'Finishing clip': 'workerStage.finishing',
  'Saving video': 'workerStage.saving',
  'Processing video': 'workerStage.processingVideo',
  'Adding colour': 'backend.stage.colourPreparing',
  'Saving the finished part': 'backend.stage.partialFinalizing',
  'Loading frame interpolation': 'backend.stage.loadingInterpolation',
  'Removing JPEG artifacts': 'backend.stage.deblock',
  Restoring: 'backend.stage.restore',
  Upscaling: 'backend.stage.upscale',
  'Preparing edit': 'backend.stage.edit',
  'Restoring faces': 'backend.stage.face',
  Deinterlacing: 'backend.stage.deinterlace',
  Stabilising: 'backend.stage.stabilise',
  'Cleaning RAW noise': 'backend.stage.rawDenoise',
  'Removing objects': 'backend.stage.remove',
  'Repairing marks': 'backend.stage.repair',
  'Removing reflections': 'backend.stage.dereflect',
  Brightening: 'backend.stage.lowlight',
  'Removing background': 'backend.stage.background',
  'Removing halos': 'backend.stage.dehalo',
  Sharpening: 'backend.stage.sharpen',
  'Denoising over time': 'backend.stage.temporalDenoise',
  'Restoring text': 'backend.stage.text',
  'Adding grain': 'backend.stage.grain',
  'Converting to HDR': 'backend.stage.hdr',
  'Filling large marks': 'backend.stage.fill',
  Faces: 'backend.stage.faces',
};

const detailKeys: Readonly<Record<string, MessageKey>> = {
  'Use Fix.': 'backend.detail.useFix',
  'Close GPU apps or use Per frame.': 'backend.detail.closeGpuAppsOrPerFrame',
  'Use Faithful.': 'backend.detail.useFaithful',
  'Choose a smaller scale or Kandinsky ImageSR 2.0 Q8, which works in tiles.':
    'backend.detail.flashSmallerOrTiles',
  'Choose Kandinsky ImageSR 2.0 Q8, which works in tiles.': 'backend.detail.flashTiles',
  'Use Per frame.': 'backend.detail.usePerFrame',
  'Pick it under Change…, then retry.': 'backend.detail.pickEditAlternative',
  'Choose a smaller model or Per frame.': 'backend.detail.smallerModelOrPerFrame',

  'Download it, or import its files under Settings › Performance › Engine.':
    'backend.detail.engineDownloadOrImport',
  "Running this version's installer again with its engine parts beside it installs it too.":
    'backend.detail.engineInstallerAgain',
  "Running this version's installer again with its engine parts beside it installs the engine too.":
    'backend.detail.engineInstallAgain',
  'The selected engine failed verification and is not used.':
    'backend.detail.engineVerificationFailed',
  "Offline, import this version's engine package with its .engine-files.json under Settings › Performance › Engine.":
    'backend.detail.engineListOffline',
  'Choose Check for Updates… while online.': 'backend.detail.engineListOnline',
  'LocalSR checks the engine this update installed against its signed file list before it starts it.':
    'backend.detail.engineListWait',
  'One or more items could not be saved.': 'statusBar.status.batchSomeNotSaved',
  'GPU failed.': 'backend.detail.gpuFailedSentence',
  'ran out of memory, try Safe memory or a smaller tile': 'backend.detail.memoryRetry',
  'Try CPU or a smaller tile.': 'backend.detail.gpuRetry',
  'Restarting…': 'backend.detail.engineRestart',
  'Cancelled by the user.': 'backend.detail.cancelledUser',
  'Stopped because there was not enough free disk space.': 'backend.detail.stoppedDisk',
  'Stopping the inference engine and releasing memory…': 'backend.detail.engineStopping',
  'The queue stopped.': 'backend.detail.queueStopped',
  'This engine cannot preview a part of a photo. Update LocalSR.':
    'backend.detail.patchEngineUnsupported',
  'the picture no longer exists': 'backend.detail.patchPictureMissing',
  'the preview patch needs a photo or video that is ready': 'backend.detail.patchNeedsReadyMedia',
  'The preview patch is turned off in Settings.': 'backend.detail.patchTurnedOff',
  'The suggested plan is previewed in slot B, on its own.': 'backend.detail.patchPlanSlotB',
  'that photo is no longer in the queue': 'backend.detail.photoNotQueued',
  'The file of found marks cannot be read.': 'backend.detail.marksMissing',
  'Text can be searched when the queue is done.': 'backend.detail.textBusy',
  'Date stamps and text can be searched when the queue is done.': 'backend.detail.stampsBusy',
  'Marks can be changed when the queue is done.': 'backend.detail.marksBusy',
  'CPU engine (slower than a graphics card)': 'backend.detail.gpuCpuEngine',
  'ROCm engine': 'backend.detail.gpuRocmEngine',
  'DirectML engine': 'backend.detail.gpuDirectmlEngine',
  'NVIDIA CUDA 12 engine': 'backend.detail.gpuCuda12Engine',
  "; LocalSR's CUDA 12 (Legacy) AppImage runs it": 'backend.detail.gpuLegacyAppImageOne',
  "; LocalSR's CUDA 12 (Legacy) AppImage runs them": 'backend.detail.gpuLegacyAppImageMany',
  ', and DirectML cannot run (it needs Direct3D 12)': 'backend.detail.gpuDriverNoDirectml',
  ', and cannot run DirectML (it needs Direct3D 12)': 'backend.detail.gpuOldNoDirectml',
  'Disk full.': 'backend.detail.diskFull',
  'Loading VOSR 2.0': 'backend.detail.loadingVosr',
  'Recover is a Labs experiment. Turn it on in Settings › Labs, or choose another model.':
    'modelLibrary.photoBundle.unavail.recoverLabsOff',
  'Kandinsky ImageSR 2.0 Flash is a Labs experiment. Turn it on in Settings › Labs, or choose another model.':
    'modelLibrary.photoBundle.unavail.flashLabsOff',
  'Recover has no preview patch: it loads its model for each photo. Start the job to see it.':
    'backend.detail.recoverNoPatch',
  'The LZW TIFF was read at 8 bits.': 'backend.detail.lzwTiffRead8Bit',
  'Not started: the edit failed.': 'backend.detail.jobFailedChain',
  Cancelled: 'backend.detail.cancelledRun',
  'The engine reported a result the app did not ask for.': 'backend.detail.resultNotAsked',
  'File already exists.': 'backend.detail.fileExists',
  'Could not make a playback copy.': 'backend.detail.playbackCopy',
  "Hardware video decoding could not preserve the video's timing. Turn off hardware video decoding under Settings › Labs and run again.":
    'backend.detail.hardwareDecodeTiming',
  "Hardware video decoding could not preserve the video's timing. Turn off hardware video decoding under Settings > Labs and run again.":
    'backend.detail.hardwareDecodeTiming',

  'HEVC export failed on Windows; the video was written as AV1 instead.':
    'backend.detail.windowsHevcFallback',

  'Windows has no usable HEVC encoder. Install the HEVC Video Extensions from the Microsoft Store, or choose H.264 or AV1.':
    'backend.detail.windowsHevc',
  'Windows has no usable H.264 encoder. Install the Media Feature Pack or choose AV1.':
    'backend.detail.windowsH264',
  'Windows needs a HEVC Main 10 encoder for 10-bit export. Install the HEVC Video Extensions or choose AV1.':
    'backend.detail.windowsMain10',
  'Apple ProRes is not provided by Windows system codecs. Choose HEVC, H.264 or AV1.':
    'backend.detail.windowsProres',
  'Windows system codecs write H.264 and HEVC into MP4. Choose MP4, or select an FFmpeg you installed for MKV or MOV.':
    'backend.detail.windowsContainer',
  'Windows could not decode this video. For HEVC videos, install the HEVC Video Extensions from the Microsoft Store, or select an FFmpeg you installed.':
    'backend.detail.windowsDecode',

  'This video uses a patent-licensed format (for example H.264, HEVC, WMV or MPEG-4 Part 2) that LocalSR does not include.':
    'backend.detail.undecodableVideo',
  'The source audio stays unchanged.': 'backend.detail.audioUnchanged',
  'Trying another video encoder because the hardware encoder is unavailable.':
    'backend.detail.hardwareEncoderFallback',
  'Install FFmpeg on this computer and select it under Settings › Storage › External FFmpeg, or convert the video to AV1, VP9 or FFV1 first.':
    'backend.detail.ffmpegHint',
  'An additional audio track uses a format LocalSR does not include and will be omitted.':
    'backend.detail.extraAudio',
  "This video's audio uses a format LocalSR does not include, so the enhanced video will have no sound.":
    'backend.detail.noAudio',
  'No space was left on the disk to finish writing.': 'backend.detail.diskFullWriting',
  'Editing cancelled.': 'backend.detail.editCancelled',
  'Text encoder and VAE ran on the CPU.': 'backend.detail.editBothCpu',
  'VAE ran on the GPU; text encoder ran on the CPU.': 'backend.detail.editVaeGpu',
  'Text encoder ran on the GPU; VAE ran on the CPU.': 'backend.detail.editTextGpu',
  'Text encoder and VAE ran on the GPU.': 'backend.detail.editBothGpu',
  'Diffusion model, text encoder, and VAE ran on the CPU.': 'backend.detail.editAllCpu',
  'Running on the standard path: the faster one was not ready in time for this model earlier.':
    'backend.detail.coremlEarlier',
  'Running on the standard path: the faster one was not ready in time.':
    'backend.detail.coremlTimeout',
  'Running on the standard path: the faster one is still being prepared for an earlier model.':
    'backend.detail.coremlBusy',
  'Running on the standard path: the faster one is being prepared in the background for the next photos.':
    'backend.detail.coremlBackground',
  'Install the CPU edition of LocalSR for this computer.': 'backend.detail.cpuEdition',
  'Install the DirectML edition of LocalSR to use this card.': 'backend.detail.directmlEdition',
  'Download or import an engine under Settings › Performance › Engine.': 'backend.detail.engineGet',
  'LocalSR downloads the signed file list of the installed engine and checks it once.':
    'backend.detail.engineFileCheck',
  'Preparing the selected model.': 'worker.detail.preparingSelected',
  'Finishing the other photos of this batch.': 'worker.detail.batchFinishingOthers',
  'Temporary output was cleaned up.': 'worker.detail.cancelledCleanup',
  'ETA: measuring first tile…': 'worker.detail.measuringFirstTile',
  'ETA: measuring first clip…': 'worker.detail.measuringFirstClip',
  'Finishing frame': 'worker.detail.finishingFrame',
  'Saving the result…': 'workerStage.savingResult',
  'Saving the finished part…': 'workerStage.savingFinishedPart',
  'Cleaning speech audio': 'workerStage.cleaningSpeechAudio',
  'Can’t check memory. Use Fix.': 'modelLibrary.edit.cantCheckMemory',
  'A job is already running.': 'errors.worker.jobAlreadyRunning',
  'The inference worker is already busy.': 'errors.worker.busy',
  'The photo batch request is invalid.': 'errors.worker.invalidPhotoBatch',
  'Cancelled.': 'statusBar.status.cancelledDetail',
  'Opening the isolated inference engine.': 'backend.detail.openingEngine',
  'The inference process is loading.': 'backend.detail.loadingEngine',
  'Negotiating a compatible inference protocol.': 'backend.detail.negotiating',
  'Sending the next item to the inference engine.': 'backend.detail.sendingNext',
  'Reloading engine for the new model folder…': 'backend.detail.reloadEngine',
  'The installed engine failed to start; using the bundled engine instead.':
    'backend.detail.bundledStart',
  'The installed engine failed verification; using the bundled engine instead.':
    'backend.detail.bundledVerification',
  'Stopping at the next model step. A stalled engine will restart automatically.':
    'backend.detail.stopping',
  "Stopping this image's run at the next model step. Other images stay queued.":
    'backend.detail.stoppingImage',
  'Subtitles could not be encoded by the selected video encoder and were omitted.':
    'backend.detail.subtitlesEncoderOmitted',
  'Subtitles could not be carried on this system-codec export route and were omitted.':
    'backend.detail.subtitlesSystemOmitted',
  'Work stopped; temporary output removed. Restarting engine…': 'backend.detail.stoppedRestart',
  'Downloaded and checked.': 'backend.detail.downloaded',
  'What was downloaded is kept. The next download continues from there.':
    'backend.detail.downloadStopped',
  'Downloads are pinned and verified before installation.': 'backend.detail.downloadVerified',
  'Checking the model files': 'backend.detail.editChecking',
  'Loading the model': 'backend.detail.editLoading',
  'Reading the photo': 'backend.detail.editReadingPhoto',
  'Reading your instruction': 'backend.detail.editReadingPrompt',
  'Finishing the image': 'backend.detail.editFinishing',
  Saving: 'backend.detail.editSaving',
  'Warming up': 'backend.detail.warming',
  'Preparing for this Mac (once)': 'backend.detail.preparingMac',
  'Loading model': 'backend.detail.loadingModel',
  'No faces were found.': 'backend.detail.noFaces',
  'Slow motion · saved without sound': 'backend.detail.slowMotion',
  'JPEG cannot store transparency: the transparent parts were saved on white.':
    'backend.detail.jpegTransparency',
  'The grey colour profile of the source cannot describe a colour picture, so the 16-bit output has none.':
    'backend.detail.greyProfile',
  'FITS WCS coordinates were omitted because the image size changed.': 'backend.detail.fitsSize',
  'FITS WCS coordinates were omitted because the image axis layout changed.':
    'backend.detail.fitsAxes',
  'Ran in FP16 on the Apple GPU (verified for this model).': 'backend.detail.fp16Mac',
  'Ran in FP16 on the GPU (verified for this model on this backend).': 'backend.detail.fp16Gpu',
  'The GPU device was lost; restarting the engine to recover it.': 'backend.detail.gpuLost',
  'FPS override changes playback speed; source audio and subtitles are omitted.':
    'backend.detail.fpsOverride',
  'Lightning editing isn’t available with this runtime. Turn Lightning off.':
    'backend.detail.editQuick',
  'Editing isn’t available in this build. Use Fix.': 'backend.detail.editUnavailable',
  'This model needs an Apple or NVIDIA/AMD GPU.': 'backend.detail.editGpu',
  'Memory pressure is high. Close other apps and check again, or use Fix.':
    'backend.detail.editPressure',
  'Leave part of the photo unpainted: Remove objects fills the painted area from the rest of the photo.':
    'backend.detail.removeWholePhoto',
  // Engines before 0.8.0 RC3 sent this, with the stage in front, for the same mask.
  'Classic fill needs some unmasked pixels in the window.': 'backend.detail.removeWholePhoto',
  'Too little VRAM is free. Close GPU apps and check again.': 'backend.detail.editGpuMemory',
  'Low-memory editing supports 512 px only.': 'backend.detail.editStagedSize',
  'This staged plan supports 512 px.': 'backend.detail.editStagedSize',
  'Not enough disk space to finish downloading.': 'backend.detail.notEnoughDisk',
  'The model folder cannot be written to; check its permissions or choose another folder.':
    'backend.detail.folderUnwritable',
  'The model folder is unavailable; reconnect the drive, choose another folder, or reset to the default.':
    'backend.detail.folderUnavailable',
  'Wait for the model folder move to finish before downloading.': 'backend.detail.folderMoving',
  'The model folder is unavailable.': 'backend.detail.folderShort',
  'The preview could not be decoded. The saved file is unchanged.': 'backend.detail.previewDecode',
  'The engine stopped before it answered.': 'backend.detail.engineStopped',
  'The inference engine is being replaced. Try again when it has started.':
    'backend.detail.engineReplaced',
  'No marks painted on this photo.': 'backend.detail.noMarks',
  'could not run': 'backend.detail.couldNotRun',
  'Frame interpolation runs on the CPU with this hardware choice.':
    'backend.detail.frameInterpolationCpu',
  'App and inference engine updates are provided together through Microsoft Store.':
    'backend.detail.updateStore',
  'Updates are not published for this preview yet. This build needs a signed update feed and a matching backend package.':
    'backend.detail.updatePreview',
  'Updates are not published for this preview yet.': 'backend.detail.updatePreviewShort',
  'A compatible signed update is available.': 'backend.detail.updateAvailable',
  'No newer compatible release is available in this channel.': 'backend.detail.updateCurrent',
  "A newer LocalSR is out, but the build for this edition isn't ready yet.":
    'backend.detail.updateEditionNotReady',
  'Signature verified. Install when your queue has finished.': 'backend.detail.updateVerified',
  'Signature verified.': 'backend.detail.updateVerifiedShort',
  'Backing up data and preparing the verified update…': 'backend.detail.updateInstalling',
  'This copy of LocalSR was installed as a .deb package. Download the new .deb from the download page and install it with apt.':
    'backend.detail.updateDeb',
  'An administrator must install this update from the download page.':
    'backend.detail.updateAdminRequired',
  'Update download cancelled': 'backend.detail.updateCancelled',
  // Updater errors (updates.rs) that UpdatePanel and UpdateNotice show (bug hunt F4).
  'Not enough free disk space to download and install this update': 'backend.detail.updateNoSpace',
  'Update size or checksum verification failed': 'backend.detail.updateChecksum',
  'Update exceeded its declared download size': 'backend.detail.updateTooLarge',
  'Finish processing, cancellation and model downloads before installing':
    'backend.detail.updateBusy',
  'Finish or cancel processing before opening Store updates': 'backend.detail.updateStoreBusy',
  'Discard the downloaded update before changing channels': 'backend.detail.updateDiscardFirst',
  'This release does not match the installed backend, channel or worker protocol':
    'backend.detail.updateMismatch',
  'This release is not newer than the installed version': 'backend.detail.updateNotNewer',
  'An update operation is already running': 'backend.detail.updateRunning',
  'An engine installation is already running': 'backend.detail.engineInstallRunning',
  'The signed release statement does not match this update or this build':
    'backend.detail.updateStatementMismatch',
  'This release has no valid signed release statement': 'backend.detail.updateNoStatement',
  'Update recovery is pending; restart LocalSR before changing or discarding updates':
    'backend.detail.updateRecoveryPending',
  'The staged update belongs to a different release; download the update again':
    'backend.detail.updateStagedOther',
  'Check for updates first': 'backend.detail.updateCheckFirst',
  'Download and verify the update first': 'backend.detail.updateDownloadFirst',
  'No available update to skip': 'backend.detail.updateNothingToSkip',
  'Automatic update checks are disabled': 'backend.detail.updateChecksOff',
  'Choose update privacy settings first': 'backend.detail.updatePrivacyFirst',
  'Signed updates have not been configured for this build': 'backend.detail.updateNotConfigured',
  'The inference worker did not stop; update was not installed':
    'backend.detail.updateWorkerDidNotStop',
};

const decimal = (value: string): string =>
  formatNumber(Number(value), {
    minimumFractionDigits: value.includes('.') ? value.split('.')[1].length : 0,
    maximumFractionDigits: value.includes('.') ? value.split('.')[1].length : 0,
  });

function lookup(keys: Readonly<Record<string, MessageKey>>, raw: string, tr: Translator) {
  return Object.hasOwn(keys, raw) ? tr(keys[raw]) : undefined;
}

export function backendStageName(name: string, tr: Translator = translate): string {
  const scale = /^Upscale (\d+)×$/.exec(name);
  if (scale) return tr('recipes.plan.upscaleScale', { scale: decimal(scale[1]) });
  const px = /^Upscale to (\d+) px$/.exec(name);
  if (px) return tr('recipes.plan.upscaleToPx', { px: decimal(px[1]) });
  return lookup(backendTitleKeys, name, tr) ?? name;
}

export function stoppedKeptText(part: string, tr: Translator = translate): string {
  const tiles = /^(\d+) of (\d+) tiles$/.exec(part);
  const frames = /^(\d+) frames?$/.exec(part);
  const kept =
    part === 'the finished part'
      ? tr('worker.detail.theFinishedPart')
      : tiles
        ? keptTilesText(Number(tiles[1]), Number(tiles[2]), tr)
        : frames
          ? keptVideoText({ frames: Number(frames[1]) }, 0, tr)
          : part;
  return tr('statusBar.status.stoppedKept', { part: kept });
}

export function backendTitle(title: string | null | undefined, tr: Translator = translate): string {
  if (!title) return '';
  const stopped = /^Stopped, kept (.+)$/.exec(title);
  if (stopped) return stoppedKeptText(stopped[1], tr);
  const direct = lookup(backendTitleKeys, title, tr);
  if (direct) return direct;
  const stage = /^(.+) · stage (\d+)\/(\d+)$/.exec(title);
  // "stage 1/1" says nothing: a run of one stage shows the stage alone (R1-05).
  if (stage && stage[2] === '1' && stage[3] === '1') return backendStageName(stage[1], tr);
  if (stage) {
    return tr('backend.format.stageTitle', {
      name: backendStageName(stage[1], tr),
      step: decimal(stage[2]),
      total: decimal(stage[3]),
    });
  }
  const step = /^Step (\d+) of (\d+) · (.+)$/.exec(title);
  if (step) {
    return tr('worker.detail.stepTitle', {
      step: decimal(step[1]),
      total: decimal(step[2]),
      name: backendStageName(step[3], tr),
    });
  }
  const downloads = /^Downloading (\d+) models$/.exec(title);
  if (downloads) return tr('backend.format.downloadingModels', { count: decimal(downloads[1]) });
  return title;
}

interface DetailPattern {
  pattern: RegExp;
  key: MessageKey;
  params: (match: RegExpExecArray, tr: Translator) => Record<string, string>;
}

const patterns: readonly DetailPattern[] = [
  {
    pattern: /^HEVC export failed on Windows; retrying with AV1\. (.+)$/s,
    key: 'backend.format.windowsHevcRetry',
    params: (m) => ({ detail: m[1] }),
  },

  {
    pattern:
      /^(Windows|macOS) cannot encode (H264|HEVC) at (\d+)x(\d+)\. Choose AV1 or select an FFmpeg you installed\.$/,
    key: 'backend.format.systemEncodeSize',
    params: (m) => ({
      platform: m[1],
      codec: m[2] === 'H264' ? 'H.264' : m[2],
      width: decimal(m[3]),
      height: decimal(m[4]),
    }),
  },
  {
    pattern: /^macOS cannot encode (H264|HEVC) with these settings\. Choose AV1\.$/,
    key: 'backend.format.macEncodeSettings',
    params: (m) => ({ codec: m[1] === 'H264' ? 'H.264' : m[1] }),
  },
  {
    pattern:
      /^Windows cannot encode the video's (\d+) Hz audio as AAC\. Choose AV1 under Output › Video format\.$/,
    key: 'backend.format.windowsAac',
    params: (m) => ({ rate: decimal(m[1]) }),
  },

  {
    pattern:
      /^This portable copy carries no engine: the (.+) engine is (?:larger than one download may be|too large for a single download)\. Download it, or import its files under Settings › Performance › Engine\.$/,
    key: 'backend.format.engineNoPortable',
    params: (m) => ({ name: m[1] }),
  },
  {
    pattern: /^LocalSR has no (.+) engine of this version that it can start\.$/,
    key: 'backend.format.engineNoVersion',
    params: (m) => ({ name: m[1] }),
  },
  {
    pattern: /^(.+) is damaged or is not a video format LocalSR can read\.$/,
    key: 'errors.probe.damagedVideo',
    params: (m) => ({ name: m[1] }),
  },
  {
    pattern:
      /^Source video ended early after (.+?) of (.+?) \((\d+) of (\d+) frames\); the file may be damaged\.$/,
    key: 'backend.format.sourceEndedEarly',
    params: (m) => ({ actual: m[1], expected: m[2], done: decimal(m[3]), total: decimal(m[4]) }),
  },
  {
    pattern: /^Source video ended early after (\d+) of (\d+) frames; the file may be damaged\.$/,
    key: 'backend.format.sourceEndedEarlyFrames',
    params: (m) => ({ done: decimal(m[1]), total: decimal(m[2]) }),
  },
  {
    pattern: /^Upscaled (\d+)×, then resized to (\d+) × (\d+)\.$/,
    key: 'backend.format.upscaledResized',
    params: (m) => ({ scale: decimal(m[1]), width: decimal(m[2]), height: decimal(m[3]) }),
  },
  {
    pattern: /^(.+) was not finished\.$/,
    key: 'backend.format.stepNotFinished',
    params: (m, tr) => ({ step: backendStageName(m[1], tr) }),
  },
  {
    pattern: /^(.+) was not applied\.$/,
    key: 'backend.format.stepNotApplied',
    params: (m, tr) => ({ step: backendStageName(m[1], tr) }),
  },
  {
    pattern: /^(.+) were not applied\.$/,
    key: 'backend.format.stepsNotApplied',
    params: (m, tr) => ({
      steps: formatList(m[1].split(/, | and /).map((name) => backendStageName(name, tr))),
    }),
  },
  {
    pattern: /^(.+) ran on the CPU: the graphics memory was not enough for it\.$/,
    key: 'backend.format.stepRanCpu',
    params: (m, tr) => ({ step: backendStageName(m[1], tr) }),
  },
  {
    pattern: /^Finishing the image · part (\d+) of (\d+)$/,
    key: 'backend.format.editPart',
    params: (m) => ({ done: decimal(m[1]), total: decimal(m[2]) }),
  },
  {
    pattern: /^Lightning: (\d+) steps\.$/,
    key: 'backend.format.editLightning',
    params: (m) => ({ count: decimal(m[1]) }),
  },
  {
    pattern: /^Use (.+) at (\d+) px\.$/,
    key: 'backend.format.editUseModel',
    params: (m) => ({ model: m[1], size: decimal(m[2]) }),
  },
  {
    pattern: /^Preparing for this Mac \(once\) · (\d+)%$/,
    key: 'backend.format.prepareMacPercent',
    params: (m) => ({
      percent: formatNumber(Number(m[1]) / 100, { style: 'percent', maximumFractionDigits: 0 }),
    }),
  },
  {
    pattern: /^Preparing to move (\d+) model file\(s\)…$/,
    key: 'backend.format.movingModels',
    params: (m) => ({ count: decimal(m[1]) }),
  },
  {
    pattern: /^Your (.+) can run LocalSR much faster with the (CUDA|DirectML) edition\.$/,
    key: 'backend.format.gpuDownload',
    params: (m) => ({ device: m[1], edition: m[2] }),
  },
  {
    pattern:
      /^For (.+) output, audio that the container cannot carry unchanged is converted to (.+)\.$/,
    key: 'backend.format.audioConvert',
    params: (m) => ({ format: m[1], target: m[2] }),
  },
  {
    pattern: /^Audio in a format LocalSR does not include is converted by (.+)\.$/,
    key: 'backend.format.audioConvertExternal',
    params: (m) => ({ program: m[1] }),
  },
  {
    pattern: /^The (\d+)-channel audio was mixed down to stereo on this export route\.$/,
    key: 'backend.format.audioDownmixedStereo',
    params: (m) => ({ channels: decimal(m[1]) }),
  },
  {
    pattern: /^The (\d+)-channel audio was mixed down to (.+) on this export route\.$/,
    key: 'backend.format.audioDownmixed',
    params: (m) => ({ channels: decimal(m[1]), layout: m[2] }),
  },
  {
    pattern: /^Subtitles incompatible with (.+) were omitted\.$/,
    key: 'backend.format.subtitlesOmitted',
    params: (m) => ({ format: m[1] }),
  },
  {
    pattern: /^Bitmap subtitles cannot be stored in (.+) and were omitted\.$/,
    key: 'backend.format.bitmapSubtitlesOmitted',
    params: (m) => ({ format: m[1] }),
  },
  {
    pattern:
      /^The disk ran out of room while the sound and captions were added, so the video was saved without them\. Adding them needs about (.+) more free space\.$/,
    key: 'backend.format.muxDiskFull',
    params: (m) => ({ size: m[1] }),
  },
  {
    pattern: /^No space was left on the disk to write in "(.+)" \((.+) free\)\.$/,
    key: 'backend.format.diskFullIn',
    params: (m) => ({ folder: m[1], free: m[2] }),
  },
  {
    pattern: /^No space was left on the disk to write in "(.+)"\.$/,
    key: 'backend.format.diskFullInFolder',
    params: (m) => ({ folder: m[1] }),
  },
  {
    pattern:
      /^Not enough free disk space in "(.+)": about (.+) is needed, but only (.+) is free, and (.+) must stay free so the computer keeps working\.$/,
    key: 'backend.format.diskRefusal',
    params: (m) => ({ folder: m[1], needed: m[2], free: m[3], reserve: m[4] }),
  },
  {
    pattern: /^(.+) does not run on the Neural Engine, so it runs on the Apple GPU\.$/,
    key: 'backend.format.routeCoremlGpu',
    params: (m) => ({ model: m[1] }),
  },
  {
    pattern: /^(.+) runs on the GPU, not the Neural Engine\.$/,
    key: 'backend.format.routeGpuNoNeural',
    params: (m) => ({ model: m[1] }),
  },
  {
    pattern:
      /^Not enough free disk space to prepare (.+) for (\d+)(?:x| × )(\d+) px frames \(([\d.]+) GB needed, ([\d.]+) GB free\)\. Using smaller tiles instead\.$/,
    key: 'backend.format.routeCoremlSpace',
    params: (m) => ({
      model: m[1],
      width: decimal(m[2]),
      height: decimal(m[3]),
      needed: decimal(m[4]),
      available: decimal(m[5]),
    }),
  },
  {
    pattern: /^Update failed; previous version restored\. (.+)$/,
    key: 'backend.format.updateRestore',
    params: (m) => ({ error: m[1] }),
  },
  {
    pattern:
      /^Update was interrupted during bundle swap; restart LocalSR to finish recovery\. (.+)$/,
    key: 'backend.format.updateRecover',
    params: (m) => ({ error: m[1] }),
  },
  {
    pattern: /^(\d+) of (\d+) tiles$/,
    key: 'worker.detail.tilesProgress',
    params: (m) => ({ done: decimal(m[1]), total: decimal(m[2]) }),
  },
  {
    pattern: /^(\d+) of (\d+) steps$/,
    key: 'worker.detail.stepsProgress',
    params: (m) => ({ done: decimal(m[1]), total: decimal(m[2]) }),
  },
  {
    pattern: /^Frame (\d+) of (\d+|\?)$/,
    key: 'worker.detail.frameOf',
    params: (m) => ({ frame: decimal(m[1]), total: m[2] === '?' ? '?' : decimal(m[2]) }),
  },
  {
    pattern: /^From frame (\d+) of (\d+)$/,
    key: 'worker.detail.fromFrameOf',
    params: (m) => ({ frame: decimal(m[1]), total: decimal(m[2]) }),
  },
  {
    pattern: /^Tile (\d+) \/ (\d+)$/,
    key: 'worker.detail.tileOf',
    params: (m) => ({ done: decimal(m[1]), total: decimal(m[2]) }),
  },
  {
    pattern: /^Chunk (\d+) of (\d+)$/,
    key: 'worker.detail.chunkOf',
    params: (m) => ({ done: decimal(m[1]), total: decimal(m[2]) }),
  },
  {
    pattern:
      /^(Filling large marks|Removing objects|Brightening|Restoring text|Faces|Cleaning RAW noise): (\d+) of (\d+)$/,
    key: 'backend.format.countedPhase',
    params: (m, tr) => ({
      phase: backendStageName(m[1], tr),
      done: decimal(m[2]),
      total: decimal(m[3]),
    }),
  },
  {
    pattern: /^Preparing (.+)\.$/,
    key: 'worker.detail.preparingModel',
    params: (m, tr) => ({ model: backendStageName(m[1], tr) }),
  },
  {
    pattern: /^(.+) stage complete\.$/,
    key: 'backend.format.stageComplete',
    params: (m, tr) => ({ name: backendStageName(m[1], tr) }),
  },
  {
    pattern: /^(.+) (?:done)\.$/,
    key: 'worker.detail.stageDone',
    params: (m, tr) => ({ name: backendStageName(m[1], tr) }),
  },
  {
    pattern: /^(.+) skipped\.$/,
    key: 'backend.format.stageSkipped',
    params: (m, tr) => ({ name: backendStageName(m[1], tr) }),
  },
  {
    pattern: /^Tile size reduced from (\d+) to (\d+) after running out of memory\.$/,
    key: 'backend.format.tileReduced',
    params: (m) => ({ from: decimal(m[1]), to: decimal(m[2]) }),
  },
  {
    pattern: /^Writing a ([\d,]+) × ([\d,]+) (\w+) \(([\d.]+) MP\)\.$/,
    key: 'backend.format.writing',
    // Sizes without separators, as the panel, the rows and the compare label write them (R1-06).
    params: (m) => ({
      width: m[1].replaceAll(',', ''),
      height: m[2].replaceAll(',', ''),
      format: m[3],
      mp: decimal(m[4]),
    }),
  },
  {
    // A hand-picked GPU gave a different result for this model, so it ran on the CPU.
    pattern: /^(.+?) runs on the CPU because (.+) gives different results\.$/,
    key: 'worker.detail.automaticCpuParity',
    params: (m) => ({ model: m[1], device: m[2] }),
  },
  {
    pattern: /^Resized to (.+); no model ran\.$/,
    key: 'backend.format.resized',
    params: (m) => ({ size: m[1] }),
  },
  {
    pattern: /^(.+) has (\d+) frames or pages; only the first one was used\.$/,
    key: 'backend.format.firstPage',
    params: (m) => ({ name: m[1], count: decimal(m[2]) }),
  },
  {
    pattern:
      /^This is a portable copy of LocalSR\. Download the new zip from the download page and move the folder (.+) into it\.$/,
    key: 'backend.format.portableUpdate',
    params: (m) => ({ folder: m[1] }),
  },
  {
    pattern:
      /^not enough disk space: the download needs about (\d+) MB free, but only (\d+) MB is available\.?$/i,
    key: 'backend.format.downloadSpace',
    params: (m) => ({
      needed: formatNumber(Number(m[1]), { useGrouping: false }),
      available: formatNumber(Number(m[2]), { useGrouping: false }),
    }),
  },
  {
    // A disk that filled up mid-download: the raw OS error (ENOSPC, Windows ERROR_DISK_FULL).
    pattern:
      /^(?:I\/O error: )?(?:No space left on device|There is not enough space on the disk\.?) \(os error (?:28|112)\)\.?$/i,
    key: 'backend.detail.notEnoughDisk',
    params: () => ({}),
  },
  {
    pattern: /^(.+) would fit at (\d+) px\.$/,
    key: 'backend.format.editAlternativeFits',
    params: (m) => ({ model: m[1], size: decimal(m[2]) }),
  },
  {
    pattern: /^(.+) needs (?:about )?([\d.]+) GB of free GPU memory\.$/,
    key: 'backend.format.modelFreeGpuNeed',
    params: (m) => ({ model: m[1], gb: decimal(m[2]) }),
  },
  {
    pattern: /^(.+) needs (?:about )?([\d.]+) GB of free memory on this Mac\.$/,
    key: 'backend.format.modelFreeMacNeed',
    params: (m) => ({ model: m[1], gb: decimal(m[2]) }),
  },
  {
    pattern: /^Edit needs ([\d.]+) GB of memory on this Mac\.$/,
    key: 'backend.format.editMacNeeds',
    params: (m) => ({ gb: decimal(m[1]) }),
  },
  {
    pattern:
      /^remove stage \([^)]*\) failed: Classic fill needs some unmasked pixels in the window\.$/,
    key: 'backend.detail.removeWholePhoto',
    params: () => ({}),
  },
  {
    pattern: /^Needs ([\d.]+) GB GPU\.$/,
    key: 'backend.format.editGpuNeeds',
    params: (m) => ({ gb: decimal(m[1]) }),
  },
  {
    pattern: /^(\d+) px needs more memory on this Mac\.$/,
    key: 'backend.format.editSizeNeeds',
    params: (m) => ({ size: decimal(m[1]) }),
  },
  {
    pattern: /^Needs ([\d.]+) GB free GPU memory\.$/,
    key: 'backend.format.editFreeGpu',
    params: (m) => ({ gb: decimal(m[1]) }),
  },
  {
    pattern: /^About ([\d.]+) GB is free now\.$/,
    key: 'backend.format.editFreeNow',
    params: (m) => ({ gb: decimal(m[1]) }),
  },
  {
    pattern: /^(Edit|Mage-Flow|FLUX\.2 klein 4B) needs about ([\d.]+) GB of free RAM\.$/,
    key: 'backend.format.editHostMemory',
    params: (m, tr) => ({
      name: m[1] === 'Edit' ? tr('statusBar.action.edit') : m[1],
      gb: decimal(m[2]),
    }),
  },
  {
    pattern: /^(Edit|Mage-Flow) needs about ([\d.]+) GB free on this Mac\.$/,
    key: 'backend.format.editMacMemory',
    params: (m, tr) => ({
      name: m[1] === 'Edit' ? tr('statusBar.action.edit') : m[1],
      gb: decimal(m[2]),
    }),
  },
  {
    pattern: /^(.+) needs (?:about )?([\d.]+) GB of free RAM\.$/,
    key: 'backend.format.modelFreeRamNeed',
    params: (m) => ({ model: m[1], gb: decimal(m[2]) }),
  },
  {
    pattern: /^Verified download · ([\d.]+)%$/,
    key: 'backend.format.verifiedDownload',
    params: (m) => ({
      percent: formatNumber(Number(m[1]) / 100, {
        style: 'percent',
        minimumFractionDigits: 1,
        maximumFractionDigits: 1,
      }),
    }),
  },
  {
    pattern: /^(\d+) active · (\d+) waiting$/,
    key: 'backend.format.waitingDownloads',
    params: (m) => ({ active: decimal(m[1]), waiting: decimal(m[2]) }),
  },
  {
    pattern: /^(\d+) active · pinned and verified before installation$/,
    key: 'backend.format.pinnedDownloads',
    params: (m) => ({ active: decimal(m[1]) }),
  },
  {
    pattern:
      /^(.+) runs on (.+), but slower than on the CPU here \((\d+) ms against (\d+) ms per tile\)\.$/,
    key: 'backend.format.routeSlower',
    params: (m) => ({ model: m[1], device: m[2], gpu: decimal(m[3]), cpu: decimal(m[4]) }),
  },
  {
    pattern: /^(.+) does not run on (.+), so it runs on the CPU\.$/,
    key: 'backend.format.routeCpu',
    params: (m) => ({ model: m[1], device: m[2] }),
  },
  {
    pattern:
      /^Part of (.+) runs on the CPU on (.+) \((\d+) of (\d+) operations\), which costs speed but not accuracy\.$/,
    key: 'backend.format.routePartCpu',
    params: (m) => ({ model: m[1], device: m[2], done: decimal(m[3]), total: decimal(m[4]) }),
  },
  {
    pattern:
      /^Testing (.+) in a separate process before its first use \(once per graphics driver\)\.$/,
    key: 'backend.format.routeTesting',
    params: (m) => ({ device: m[1] }),
  },
  // The engine reads a model file before its step. Its own sentence names the file and the
  // time limit from the first second; it reads as plain progress until it is slow (A2-08).
  {
    pattern: /^Reading (?:.+)\. (\d|1[0-4]) s so far; the job stops in \d+ s if it is not ready\.$/,
    key: 'backend.format.readingModel',
    params: () => ({}),
  },
  {
    pattern: /^Reading (?:.+)\. (\d+) s so far; the job stops in (\d+) s if it is not ready\.$/,
    key: 'backend.format.readingModelSlow',
    params: (m) => ({ elapsed: decimal(m[1]), left: decimal(m[2]) }),
  },
  {
    pattern: /^(\d+) s so far; the job stops in (\d+) s if the test is not finished\.$/,
    key: 'backend.format.routeTestingTime',
    params: (m) => ({ elapsed: decimal(m[1]), left: decimal(m[2]) }),
  },
  {
    pattern:
      /^(\d+) s so far; LocalSR continues on the CPU in (\d+) s if the test is not finished\.$/,
    key: 'backend.format.routeTestingTimeCpu',
    params: (m) => ({ elapsed: decimal(m[1]), left: decimal(m[2]) }),
  },
  {
    pattern:
      /^Checking that (.+) gives the same result as the CPU \(once per model and tile size\)\.$/,
    key: 'backend.format.routeChecking',
    params: (m) => ({ device: m[1] }),
  },
];

const OLD_GPU_REASON =
  /^Your (.+) (is|are) below compute capability ([\d.]+), which LocalSR's CUDA engine needs \(Turing, including the RTX 20 series, or newer\)(.*?)\. Use the (.+) on this computer\.$/;

const OLD_DRIVER_REASON =
  /^Your NVIDIA driver \(([^)]+)\) is older than (\d+), which LocalSR's CUDA engine needs for your (.+?)(, and DirectML cannot run \(it needs Direct3D 12\))?\. Update your NVIDIA driver, or use the (.+) on this computer\.$/;

const DIRECTML_UNAVAILABLE_REASON =
  /^Your (.+) cannot run DirectML \(it needs Direct3D 12\)\. Use the CPU engine \(slower than a graphics card\) on this computer\.$/;

function formatCudaUnavailableReason(
  raw: string,
  recommendedActive: boolean,
  tr: Translator,
): string | undefined {
  const oldGpu = OLD_GPU_REASON.exec(raw);
  if (oldGpu) {
    const key =
      oldGpu[2] === 'is'
        ? recommendedActive
          ? 'backend.format.gpuOldOneActive'
          : 'backend.format.gpuOldOne'
        : recommendedActive
          ? 'backend.format.gpuOldManyActive'
          : 'backend.format.gpuOldMany';
    return tr(key, {
      device: oldGpu[1],
      capability: oldGpu[3],
      clause: lookup(detailKeys, oldGpu[4], tr) ?? oldGpu[4],
      engine: lookup(detailKeys, oldGpu[5], tr) ?? oldGpu[5],
    });
  }
  const oldDriver = OLD_DRIVER_REASON.exec(raw);
  if (oldDriver) {
    return tr(recommendedActive ? 'backend.format.gpuDriverActive' : 'backend.format.gpuDriver', {
      driver: oldDriver[1],
      minimum: oldDriver[2],
      device: oldDriver[3],
      clause: lookup(detailKeys, oldDriver[4] ?? '', tr) ?? oldDriver[4] ?? '',
      engine: lookup(detailKeys, oldDriver[5], tr) ?? oldDriver[5],
    });
  }
  const noDirectml = DIRECTML_UNAVAILABLE_REASON.exec(raw);
  if (noDirectml) {
    return tr(
      recommendedActive
        ? 'backend.format.directmlUnavailableActive'
        : 'backend.format.directmlUnavailable',
      { device: noDirectml[1] },
    );
  }
  return undefined;
}

/**
 * "Editing · step 2 of 4", with the pass of a two-pass edit; an Expand job names its new size
 * instead ("Expand to 5,333 × 3,000 · pass 1 of 2 · step 3 of 4").
 */
function editStepText(
  step: { done: number; total: number; pass?: number; passes?: number },
  tr: Translator,
): string {
  const counts = { done: formatNumber(step.done), total: formatNumber(step.total) };
  const passes =
    step.pass !== undefined && step.passes !== undefined
      ? { pass: formatNumber(step.pass), passes: formatNumber(step.passes) }
      : null;
  const run = get(expandRun);
  if (run) {
    const size = { width: formatNumber(run.width), height: formatNumber(run.height) };
    return passes
      ? tr('backend.format.expandStepPass', { ...size, ...passes, ...counts })
      : tr('backend.format.expandStep', { ...size, ...counts });
  }
  return passes
    ? tr('backend.format.editStepPass', { ...passes, ...counts })
    : tr('backend.format.editStep', counts);
}

const EDIT_STEP_RE = /^Editing · (?:pass (\d+) of (\d+) · )?step (\d+) of (\d+)$/;

function backendDetailPart(raw: string, tr: Translator): string | undefined {
  const cudaReason = formatCudaUnavailableReason(raw, false, tr);
  if (cudaReason !== undefined) return cudaReason;
  const stopped = /^Stopped, kept (.+?)(\.)?$/.exec(raw);
  if (stopped) return stoppedKeptText(stopped[1], tr) + (stopped[2] ?? '');
  const direct = lookup(detailKeys, raw, tr) ?? lookup(backendTitleKeys, raw, tr);
  if (direct !== undefined) return direct;
  const edit = EDIT_STEP_RE.exec(raw);
  if (edit) {
    return editStepText(
      {
        done: Number(edit[3]),
        total: Number(edit[4]),
        ...(edit[1] ? { pass: Number(edit[1]), passes: Number(edit[2]) } : {}),
      },
      tr,
    );
  }
  for (const entry of patterns) {
    const match = entry.pattern.exec(raw);
    if (match) return tr(entry.key, entry.params(match, tr));
  }
  return undefined;
}

export function cudaUnavailableText(
  raw: string | null | undefined,
  recommendedActive: boolean,
  tr: Translator = translate,
): string {
  if (!raw) return '';
  return formatCudaUnavailableReason(raw, recommendedActive, tr) ?? backendDetail(raw, tr);
}

function sentenceForm(text: string): string {
  const capitalized = text[0].toUpperCase() + text.slice(1);
  return /[.!?…]$/.test(capitalized) ? capitalized : `${capitalized}.`;
}

/**
 * A model download error from the host starts with the model's name (`with_model_name` in
 * downloads.rs: "HAT-S ×4: not enough disk space to finish downloading"), so the exact
 * sentence never matches. Splits off that name when the rest is a known sentence, and returns
 * the rest translated; `undefined` when it is not such an error (bug hunt F3).
 */
export function splitModelNamePrefix(
  raw: string | null | undefined,
  tr: Translator = translate,
): { name: string; detail: string } | undefined {
  const match = /^([^:\n]{1,160}): (\S.*)$/s.exec(raw?.trim() ?? '');
  if (!match) return undefined;
  const rest = match[2].trim();
  const detail = backendDetailPart(rest, tr) ?? backendDetailPart(sentenceForm(rest), tr);
  return detail === undefined ? undefined : { name: match[1].trim(), detail };
}

export function backendDetail(raw: string | null | undefined, tr: Translator = translate): string {
  if (!raw) return '';
  const direct = backendDetailPart(raw, tr);
  if (direct !== undefined) return direct;
  // Progress lines compose independent details. Completed jobs may contain several
  // notes joined by spaces. Match the individual messages without changing paths.
  const sentences = raw.split(/(?<=\.) (?=[A-Z])/);
  if (sentences.length > 1) {
    return sentences.map((part) => backendDetail(part, tr)).join(' ');
  }
  if (raw.includes(' · ')) {
    return raw
      .split(' · ')
      .map((part) => backendDetail(part, tr))
      .join(' · ');
  }
  return raw;
}

export function outputFallbackText(note: OutputFallbackNote, tr: Translator = translate): string {
  const params = { count: note.count, number: formatNumber(note.count), folder: note.folder };
  switch (note.kind) {
    case 'photo':
      return tr('backend.format.outputPhoto', params);
    case 'video':
      return tr('backend.format.outputVideo', params);
    case 'file':
      return tr('backend.format.outputFile', params);
  }
}

export function editProgressDetail(
  data: Record<string, unknown>,
  tr: Translator = translate,
): string {
  const done = Number(data.detail_completed ?? 0);
  const total = Number(data.detail_total ?? 0);
  const counts = { done: formatNumber(done), total: formatNumber(total) };
  switch (data.detail_phase) {
    case 'checking_files':
      return tr('backend.detail.editChecking');
    case 'loading_model':
      return tr('backend.detail.editLoading');
    case 'reading_photo':
      return tr('backend.detail.editReadingPhoto');
    case 'reading_instruction':
      return tr('backend.detail.editReadingPrompt');
    case 'editing': {
      if (total <= 0) return tr('native.tray.action.editing');
      const pass = /(?:^| · )pass (\d+) of (\d+)(?: · |$)/.exec(String(data.detail ?? ''));
      return editStepText(
        {
          done,
          total,
          ...(pass ? { pass: Number(pass[1]), passes: Number(pass[2]) } : {}),
        },
        tr,
      );
    }
    case 'finishing_image':
      return total > 0 ? tr('backend.format.editPart', counts) : tr('backend.detail.editFinishing');
    case 'saving':
      return tr('backend.detail.editSaving');
    default:
      return data.detail ? backendDetail(String(data.detail), tr) : '';
  }
}
