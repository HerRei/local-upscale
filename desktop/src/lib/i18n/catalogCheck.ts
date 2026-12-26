// Typed bridge to the single-source Node catalog checker used by `npm run i18n:check`.
import {
  checkI18nCatalogs as rawCheck,
  syncModelCatalogCopy as rawSync,
} from '../../../scripts/i18n-check.mjs';

export interface CatalogCheckResult {
  errors: string[];
  locales: string[];
  keyCount: number;
}

export interface CatalogSyncResult {
  updated: number;
  removed: number;
  totalKeys: number;
}

export function checkI18nCatalogs(desktopRoot: string): CatalogCheckResult {
  return rawCheck(desktopRoot) as CatalogCheckResult;
}

export function syncModelCatalogCopy(desktopRoot: string): CatalogSyncResult {
  return rawSync(desktopRoot) as CatalogSyncResult;
}
