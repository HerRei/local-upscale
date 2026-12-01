import type { CatalogModel, CatalogManifest } from './types';

/**
 * The face model the catalog lists (`localsr_faces_x1`, a pilot until the trained model is
 * hosted), for tests that need it installed, missing or heavier than a device. The bundled
 * catalog carries it, so the Faces row and plan can be tested against the real entry.
 */
export const FACE_TEST_MODEL_ID = 'localsr_faces_x1';

/** The face model of a catalog, with `patch` laid over it. */
export function facesModel(
  catalog: CatalogManifest,
  patch: Partial<CatalogModel> = {},
): CatalogModel {
  const model = catalog.models.find((entry) => entry.model_id === FACE_TEST_MODEL_ID);
  if (!model) throw new Error('the catalog lists no face model');
  Object.assign(model, patch);
  return model;
}
