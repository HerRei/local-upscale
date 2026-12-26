import type { CatalogModel } from './types';

export interface BenchmarkDownloadView {
  missing: CatalogModel[];
  installed: CatalogModel[];
  added: CatalogModel[];
  downloading: string;
  progress: number;
  removalBusy: boolean;
  removalMessage: string;
  onShortRun: () => void;
  onCancelDownload: () => void;
  onRemove: () => void;
  onKeep: () => void;
}
