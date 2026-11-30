'use strict';
// The progress file LocalSR keeps while it works (docs/design/adobe-plugins.md, "Result file").

const STATES = ['waiting', 'running', 'finished'];
const ITEM_STATUSES = ['waiting', 'queued', 'running', 'completed', 'failed', 'cancelled', 'interrupted'];

/** `{ok: true, report}` or `{ok: false, error}`; an unfinished write reads as not ok. */
function parseReport(text) {
  let report;
  try {
    report = JSON.parse(text);
  } catch {
    return { ok: false, error: 'The result file is not complete JSON yet.' };
  }
  if (!report || typeof report !== 'object') return { ok: false, error: 'The result file is empty.' };
  if (report.version !== 1) {
    return { ok: false, error: `The result file has version ${report.version}; this plugin reads version 1.`, unsupported: true };
  }
  if (!STATES.includes(report.state) || !Array.isArray(report.items)) {
    return { ok: false, error: 'The result file has an unexpected shape.' };
  }
  for (const item of report.items) {
    if (!item || typeof item.source !== 'string' || !ITEM_STATUSES.includes(item.status)) {
      return { ok: false, error: 'The result file has an unexpected shape.' };
    }
  }
  return { ok: true, report };
}

/** Counts and one percentage for a progress bar. */
function summarize(report) {
  const total = report.items.length;
  const count = (status) => report.items.filter((item) => item.status === status).length;
  const ended = report.items.filter((item) => ['completed', 'failed', 'cancelled', 'interrupted'].includes(item.status)).length;
  const running = report.items.filter((item) => item.status === 'running');
  const share = report.items.reduce((sum, item) => {
    if (['completed', 'failed', 'cancelled', 'interrupted'].includes(item.status)) return sum + 100;
    if (item.status === 'running') return sum + Math.max(0, Math.min(100, Number(item.progress) || 0));
    return sum;
  }, 0);
  return {
    total,
    ended,
    completed: count('completed'),
    failed: count('failed') + count('interrupted'),
    cancelled: count('cancelled'),
    running: running.length,
    percent: total === 0 ? 100 : Math.round(share / total),
  };
}

/** The items that left a whole result. A stopped job's partial output is not one. */
function usableResults(report) {
  return report.items.filter((item) => item.status === 'completed' && item.output && !item.partial);
}

/** What to tell the user about the items that did not produce a usable result. */
function problems(report) {
  return report.items
    .filter((item) => !(item.status === 'completed' && item.output && !item.partial))
    .map((item) => {
      if (item.status === 'completed') return { source: item.source, message: 'LocalSR stopped before it finished this file; only a part was saved.' };
      if (item.status === 'cancelled') return { source: item.source, message: 'Cancelled in LocalSR.' };
      return { source: item.source, message: item.error || `LocalSR reported: ${item.status}.` };
    });
}

/**
 * Read the file until LocalSR says it is finished. Nothing is assumed about the clock:
 * `now`, `sleep`, `readReport` and `isCancelled` are the caller's.
 *
 * Resolves `{outcome, report}`: `finished`; `cancelled` (the user stopped waiting; LocalSR
 * goes on); `no-answer` (no file within `ackTimeoutMs`: LocalSR did not start or did not
 * accept the request); `unsupported` (a newer file version).
 */
async function watchReport({ readReport, sleep, now, isCancelled, onUpdate, ackTimeoutMs = 180000, pollMs = 1000 }) {
  const started = now();
  let last = null;
  for (;;) {
    if (isCancelled()) return { outcome: 'cancelled', report: last };
    const text = await readReport();
    if (text !== null && text !== undefined) {
      const parsed = parseReport(text);
      if (parsed.ok) {
        last = parsed.report;
        if (onUpdate) onUpdate(parsed.report);
        if (parsed.report.state === 'finished') return { outcome: 'finished', report: parsed.report };
      } else if (parsed.unsupported) {
        return { outcome: 'unsupported', report: null, error: parsed.error };
      }
    }
    if (last === null && now() - started >= ackTimeoutMs) return { outcome: 'no-answer', report: null };
    await sleep(pollMs);
  }
}

module.exports = { parseReport, summarize, usableResults, problems, watchReport };
