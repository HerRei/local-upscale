import { describe, expect, it } from 'vitest';
import { demoSnapshot } from './demo';
import { findDownloadModel, modelDisplayName, modelDownloadSize } from './modelNames';

describe('modelDisplayName and modelDownloadSize', () => {
  const snapshot = demoSnapshot();

  it('names image, video, interpolation, audio, edit, and unknown models', () => {
    expect(modelDisplayName(snapshot, 'span_photo_x4')).toBe('SPAN ×4 NomosUni');
    expect(modelDisplayName(snapshot, 'seedvr2_3b_fp8')).toBe('SeedVR2-3B FP8');
    expect(modelDisplayName(snapshot, 'rife_4_26')).toBe('RIFE 4.26');
    expect(modelDisplayName(snapshot, 'deepfilternet3')).toBe('DeepFilterNet3');
    expect(modelDisplayName(snapshot, 'flux2_klein_4b_q4_0')).toBe('FLUX.2 klein 4B');
    expect(modelDisplayName(snapshot, 'flux2_klein_4b_q4_0', true)).toBe(
      'FLUX.2 klein 4B · Balanced',
    );
    expect(modelDisplayName(snapshot, 'kandinsky_imagesr_2_q8')).toBe('Kandinsky ImageSR 2.0 Q8');
    expect(modelDisplayName(snapshot, 'unknown_model_id')).toBe('a model');
  });

  it('returns the catalog download size across every model group', () => {
    expect(modelDownloadSize(snapshot, 'denoise_realplksr_1x')).toBe(29_559_554);
    expect(modelDownloadSize(snapshot, 'rife_4_26')).toBe(24_636_301);
    expect(modelDownloadSize(snapshot, 'flux2_klein_4b_q4_0')).toBeGreaterThan(0);
    expect(modelDownloadSize(snapshot, 'kandinsky_imagesr_2_q8')).toBe(4_243_504_000 + 167_666_902);
    expect(modelDownloadSize(snapshot, 'unknown_model_id')).toBe(0);
  });
});

describe('findDownloadModel', () => {
  it('finds models across catalog and edit lists in lookup order, excluding step_downloads', () => {
    const snapshot = demoSnapshot();
    const baseImage = snapshot.catalog.models[0];
    const baseVideo = snapshot.catalog.video_models[0];
    const basePhoto = snapshot.catalog.photo_models![0];
    const baseInterp = snapshot.catalog.interpolation_models![0];
    const baseAudio = snapshot.catalog.audio_models![0];
    const baseEdit = snapshot.edit.models[0];
    const baseAddon = snapshot.edit.addons![0];
    const baseStepModel = snapshot.edit.step_models![0];
    const stepDownload = snapshot.catalog.step_downloads?.[0];

    expect(findDownloadModel(snapshot, baseImage.model_id)).toBe(baseImage);
    expect(findDownloadModel(snapshot, baseVideo.model_id)).toBe(baseVideo);
    expect(findDownloadModel(snapshot, basePhoto.model_id)).toBe(basePhoto);
    expect(findDownloadModel(snapshot, baseInterp.model_id)).toBe(baseInterp);
    expect(findDownloadModel(snapshot, baseAudio.model_id)).toBe(baseAudio);
    expect(findDownloadModel(snapshot, baseEdit.model_id)).toBe(baseEdit);
    expect(findDownloadModel(snapshot, baseAddon.model_id)).toBe(baseAddon);
    expect(findDownloadModel(snapshot, baseStepModel.model_id)).toBe(baseStepModel);
    expect(findDownloadModel(snapshot, 'unknown_model_id')).toBeUndefined();

    // Preserves current behaviour-neutral exclusion of catalog.step_downloads (F6).
    if (stepDownload) {
      expect(findDownloadModel(snapshot, stepDownload.model_id)).toBeUndefined();
    }

    // Preserves catalog.models -> catalog.video_models -> ... -> edit.step_models priority.
    const shadow = {
      ...snapshot,
      catalog: {
        ...snapshot.catalog,
        video_models: [{ ...baseVideo, model_id: baseImage.model_id }],
      },
    };
    expect(findDownloadModel(shadow, baseImage.model_id)).toBe(baseImage);
  });
});
