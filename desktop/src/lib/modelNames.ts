import { editAddonName, editFamilyLabel, editVariantName } from './editing';
import { translate, type Translator } from './i18n';
import { displayName } from './plan';
import type { AppSnapshot, CatalogModel, CatalogVideoModel, EditModel } from './types';
import { videoModelShortName } from './videoEngines';

export function modelDisplayName(
  snapshot: Pick<AppSnapshot, 'catalog' | 'edit'>,
  modelId: string,
  withVariant = false,
  tr: Translator = translate,
): string {
  const image = [...snapshot.catalog.models, ...(snapshot.catalog.step_downloads ?? [])].find(
    (item) => item.model_id === modelId,
  );
  if (image) return displayName(image);

  const video = [...snapshot.catalog.video_models, ...(snapshot.catalog.photo_models ?? [])].find(
    (item) => item.model_id === modelId,
  );
  if (video) return videoModelShortName(video);

  const extra = [
    ...(snapshot.catalog.interpolation_models ?? []),
    ...(snapshot.catalog.audio_models ?? []),
  ].find((item) => item.model_id === modelId);
  if (extra) return extra.name.split(' — ')[0];

  const edit = snapshot.edit.models.find((item) => item.model_id === modelId);
  if (edit) {
    const family = editFamilyLabel(edit.family);
    return withVariant ? `${family} · ${editVariantName(edit, tr)}` : family;
  }

  const addon = snapshot.edit.addons?.find((item) => item.model_id === modelId);
  if (addon) return editAddonName(addon);

  // A size of a pipeline step's model keeps its catalog name: `WindowSeat · Q4`.
  const stepModel = snapshot.edit.step_models?.find((item) => item.model_id === modelId);
  if (stepModel) return stepModel.name;

  return tr('modelNames.fallback');
}

export function modelDownloadSize(
  snapshot: Pick<AppSnapshot, 'catalog' | 'edit'>,
  modelId: string,
): number {
  const image = [...snapshot.catalog.models, ...(snapshot.catalog.step_downloads ?? [])].find(
    (item) => item.model_id === modelId,
  );
  if (image) return image.size_bytes;

  const multi = [
    ...snapshot.catalog.video_models,
    ...(snapshot.catalog.photo_models ?? []),
    ...(snapshot.catalog.interpolation_models ?? []),
    ...(snapshot.catalog.audio_models ?? []),
    ...snapshot.edit.models,
    ...(snapshot.edit.addons ?? []),
    ...(snapshot.edit.step_models ?? []),
  ].find((item) => item.model_id === modelId);
  if (!multi) return 0;
  return 'missing_size_bytes' in multi && multi.missing_size_bytes !== undefined
    ? multi.missing_size_bytes
    : multi.total_size_bytes;
}

/** Find a downloadable model across catalog and edit lists in lookup order. */
export function findDownloadModel(
  snapshot: Pick<AppSnapshot, 'catalog' | 'edit'>,
  modelId: string,
): CatalogModel | CatalogVideoModel | EditModel | undefined {
  return (
    snapshot.catalog.models.find((item) => item.model_id === modelId) ??
    snapshot.catalog.video_models.find((item) => item.model_id === modelId) ??
    snapshot.catalog.photo_models?.find((item) => item.model_id === modelId) ??
    snapshot.catalog.interpolation_models?.find((item) => item.model_id === modelId) ??
    snapshot.catalog.audio_models?.find((item) => item.model_id === modelId) ??
    snapshot.edit.models.find((item) => item.model_id === modelId) ??
    snapshot.edit.addons?.find((item) => item.model_id === modelId) ??
    snapshot.edit.step_models?.find((item) => item.model_id === modelId)
  );
}
