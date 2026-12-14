/// <reference types="vite/client" />

interface ImportMetaEnv {
  readonly VITE_LOCALSR_DEVDIAG?: string;
}

interface ImportMeta {
  readonly env: ImportMetaEnv;
}
