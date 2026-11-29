import type { CatalogModel, CatalogManifest } from './types';

/**
 * A stand-in face checkpoint for tests. The bundled catalog lists none until a face model
 * with clear rights ships, but the plan and the start input still handle a Faces stage.
 */
export const FACE_TEST_MODEL_ID = 'test_face_x4';

export function faceTestModel(base: CatalogModel): CatalogModel {
  return {
    ...structuredClone(base),
    model_id: FACE_TEST_MODEL_ID,
    name: 'Test face ×4',
    display_name: 'Test face ×4',
    filename: 'test_face_x4.pth',
    role: 'Face companion for tests',
    stage: 'face_restore',
    purposes: ['face', 'photo'],
    content: ['face', 'photo'],
    pair_with: base.model_id,
    automated_download_allowed: false,
    installed: false,
    installed_path: undefined,
  };
}

/** The demo catalog plus the stand-in face model, paired with its first upscaler. */
export function withFaceTestModel<T extends { catalog: CatalogManifest }>(snapshot: T): T {
  const base = snapshot.catalog.models.find((model) => model.model_id === 'span_photo_x4')!;
  snapshot.catalog.models.push(faceTestModel(base));
  return snapshot;
}
