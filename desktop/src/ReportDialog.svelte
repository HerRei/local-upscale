<script lang="ts">
  import type { StoredCrashReport } from './lib/api';
  import { t } from './lib/i18n';
  import Dialog from './Dialog.svelte';

  export let reportDiagnostics: string;
  export let reportLoading: boolean;
  export let reportMessage: string;
  export let reviewedCrash: StoredCrashReport | null;
  export let reportIncludeDiagnostics: boolean;
  export let reportHappened: string;
  export let onClose: () => void;
  export let onOpenReport: () => Promise<void> | void;
</script>

<Dialog titleId="report-title" {onClose}>
  <h2 id="report-title">{$t('report.title')}</h2>
  <p>{$t('report.intro')}</p>
  <label>
    {$t('report.whatHappened')}<textarea maxlength="400" bind:value={reportHappened}></textarea>
  </label>
  <p>
    <label>
      <input type="checkbox" bind:checked={reportIncludeDiagnostics} />
      {$t('report.includeDiagnostics')}
    </label>
  </p>
  {#if reportIncludeDiagnostics}<details open={!!reviewedCrash}>
      <summary id="report-diagnostics-summary">{$t('report.previewDiagnostics')}</summary><textarea
        readonly
        aria-labelledby="report-diagnostics-summary"
        value={reportDiagnostics}></textarea>
    </details>{/if}
  {#if reportMessage}<p role="status">{reportMessage}</p>{/if}
  <div class="modal-actions">
    <button class="button" type="button" on:click={onClose}>
      {$t('statusBar.action.cancel')}
    </button><button
      class="button"
      type="button"
      disabled={reportLoading}
      title={reportLoading ? $t('report.preparingDiagnostics') : undefined}
      on:click={onOpenReport}
    >
      {$t('report.openGitHubIssue')}
    </button>
  </div>
</Dialog>
