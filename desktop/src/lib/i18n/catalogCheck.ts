// Typed bridge to the single-source Node catalog checker used by `npm run i18n:check`.
import { checkI18nCatalogs as rawCheck } from '../../../scripts/i18n-check.mjs';

export interface CatalogCheckResult {
  errors: string[];
  locales: string[];
  keyCount: number;
}

export function checkI18nCatalogs(desktopRoot: string): CatalogCheckResult {
  return rawCheck(desktopRoot) as CatalogCheckResult;
}
