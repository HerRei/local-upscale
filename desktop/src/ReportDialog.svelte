<script lang="ts">
  import type { StoredCrashReport } from './lib/api';
  import { t } from './lib/i18n';
  import { modal } from './lib/modal';

  export let reportDiagnostics: string;
  export let reportLoading: boolean;
  export let reportMessage: string;
  export let reviewedCrash: StoredCrashReport | null;
  export let reportIncludeDiagnostics: boolean;
  export let reportHappened: string;
  export let onClose: () => void;
  export let onOpenReport: () => Promise<void> | void;
</script>

<div class="modal-backdrop" role="presentation">
  <div
    class="modal"
    role="dialog"
    aria-modal="true"
    aria-labelledby="report-title"
    tabindex="-1"
    use:modal={onClose}
  >
    <h2 id="report-title">{$t('report.title')}</h2>
    <p>{$t('report.intro')}</p>
    <label
      >{$t('report.whatHappened')}<textarea maxlength="400" bind:value={reportHappened}
      ></textarea></label
    >
    <p>
      <label
        ><input type="checkbox" bind:checked={reportIncludeDiagnostics} />
        {$t('report.includeDiagnostics')}</label
      >
    </p>
    {#if reportIncludeDiagnostics}<details open={!!reviewedCrash}>
        <summary>{$t('report.previewDiagnostics')}</summary><textarea
          readonly
          value={reportDiagnostics}></textarea>
      </details>{/if}
    {#if reportMessage}<p role="status">{reportMessage}</p>{/if}
    <div class="modal-actions">
      <button class="button" on:click={onClose}>{$t('statusBar.action.cancel')}</button><button
        class="button"
        disabled={reportLoading}
        on:click={onOpenReport}>{$t('report.openGitHubIssue')}</button
      >
    </div>
  </div>
</div>
