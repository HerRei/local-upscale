'use strict';
// The progress file LocalSR keeps while it works (docs/design/adobe-plugins.md, "Result file").

const { utf8Bytes, hmacSha256Hex, constantTimeEqual } = require('./hmac');

const STATES = ['waiting', 'running', 'finished'];
const ITEM_STATUSES = ['waiting', 'queued', 'running', 'completed', 'failed', 'cancelled', 'interrupted'];
const MAX_REPORT_BYTES = 4 * 1024 * 1024;
const MAX_REPORT_ITEMS = 1000;
const MAX_REPORT_DEPTH = 32;

/** Fast pre-parse nesting scan so deeply nested JSON never overflows the parser stack. */
function exceedsJsonDepth(text, maxDepth) {
  let depth = 0;
  let inString = false;
  let escaped = false;
  for (let index = 0; index < text.length; index += 1) {
    const ch = text.charCodeAt(index);
    if (inString) {
      if (escaped) {
        escaped = false;
      } else if (ch === 92 /* \ */) {
        escaped = true;
      } else if (ch === 34 /* " */) {
        inString = false;
      }
      continue;
    }
    if (ch === 34 /* " */) {
      inString = true;
    } else if (ch === 123 /* { */ || ch === 91 /* [ */) {
      depth += 1;
      if (depth > maxDepth) return true;
    } else if (ch === 125 /* } */ || ch === 93 /* ] */) {
      if (depth > 0) depth -= 1;
    }
  }
  return false;
}

function progressBasisPoints(value) {
  const num = typeof value === 'number' && Number.isFinite(value) ? value : 0;
  return Math.round(Math.max(0, Math.min(100, num)) * 100);
}

/** Canonical length-prefixed payload authenticated by LocalSR's `Report.auth`. */
function canonicalReportPayload(report) {
  const field = (value) => {
    const text = typeof value === 'string' ? value : '';
    return `${utf8Bytes(text).length}:${text}`;
  };
  const lines = [
    'localsr-report-v1',
    `version=${report.version}`,
    `session_id=${field(report.session_id || '')}`,
    `state=${field(report.state)}`,
    `items=${report.items.length}`,
  ];
  for (const item of report.items) {
    lines.push(
      `${field(item.source)}|${field(item.status)}|${progressBasisPoints(item.progress)}|${field(item.output || '')}|${field(item.error || '')}|${item.partial ? '1' : '0'}|${field(item.output_sha256 || '')}`,
    );
  }
  return `${lines.join('\n')}\n`;
}

function signReport(token, report) {
  return hmacSha256Hex(token, canonicalReportPayload(report));
}

function signReportVersion(token, version, sessionId) {
  const sid = typeof sessionId === 'string' ? sessionId : '';
  return hmacSha256Hex(token, `localsr-report-version\n${version}\n${utf8Bytes(sid).length}:${sid}`);
}

function verifyReportAuth(report, token) {
  if (typeof report.auth !== 'string' || !report.auth) return false;
  return constantTimeEqual(report.auth, signReport(token, report));
}

function verifyReportVersionAuth(version, sessionId, versionAuth, token) {
  if (typeof versionAuth !== 'string' || !versionAuth) return false;
  return constantTimeEqual(versionAuth, signReportVersion(token, version, sessionId));
}

/** `{ok: true, report}` or `{ok: false, error}`; an unfinished or oversized write reads as not ok. */
function parseReport(text) {
  if (typeof text !== 'string') return { ok: false, error: 'The result file is empty.' };
  const byteLength =
    typeof Buffer !== 'undefined' && typeof Buffer.byteLength === 'function'
      ? Buffer.byteLength(text, 'utf8')
      : utf8Bytes(text).length;
  if (byteLength > MAX_REPORT_BYTES) {
    return { ok: false, error: 'The result file is too large.' };
  }
  if (exceedsJsonDepth(text, MAX_REPORT_DEPTH)) {
    return { ok: false, error: 'The result file is nested too deeply.' };
  }
  let report;
  try {
    report = JSON.parse(text);
  } catch {
    return { ok: false, error: 'The result file is not complete JSON yet.' };
  }
  if (!report || typeof report !== 'object' || Array.isArray(report)) {
    return { ok: false, error: 'The result file is empty.' };
  }
  if (typeof report.version !== 'number' || !Number.isInteger(report.version) || report.version < 1) {
    return { ok: false, error: 'The result file has an unexpected shape.' };
  }
  if (report.version !== 1) {
    return {
      ok: false,
      error: `The result file has version ${report.version}; this plugin reads version 1.`,
      unsupported: true,
      version: report.version,
      sessionId: typeof report.session_id === 'string' ? report.session_id : null,
      versionAuth: typeof report.version_auth === 'string' ? report.version_auth : null,
    };
  }
  if (report.session_id !== undefined && typeof report.session_id !== 'string') {
    return { ok: false, error: 'The result file has an unexpected shape.' };
  }
  if (report.auth !== undefined && typeof report.auth !== 'string') {
    return { ok: false, error: 'The result file has an unexpected shape.' };
  }
  if (!STATES.includes(report.state) || !Array.isArray(report.items) || report.items.length > MAX_REPORT_ITEMS) {
    return { ok: false, error: 'The result file has an unexpected shape.' };
  }
  for (const item of report.items) {
    if (
      !item ||
      typeof item !== 'object' ||
      typeof item.source !== 'string' ||
      !ITEM_STATUSES.includes(item.status) ||
      (item.progress !== undefined && (typeof item.progress !== 'number' || !Number.isFinite(item.progress))) ||
      (item.output_sha256 !== undefined && typeof item.output_sha256 !== 'string')
    ) {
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
async function watchReport({
  readReport,
  sleep,
  now,
  isCancelled,
  onUpdate,
  expectedSessionId,
  expectedToken,
  ackTimeoutMs = 180000,
  pollMs = 1000,
}) {
  const started = now();
  let last = null;
  for (;;) {
    if (isCancelled()) return { outcome: 'cancelled', report: last };
    const text = await readReport();
    if (text !== null && text !== undefined) {
      const parsed = parseReport(text);
      if (parsed.ok) {
        const sessionMatches = !expectedSessionId || parsed.report.session_id === expectedSessionId;
        const authMatches = !expectedToken || verifyReportAuth(parsed.report, expectedToken);
        if (sessionMatches && authMatches) {
          last = parsed.report;
          if (onUpdate) onUpdate(parsed.report);
          if (parsed.report.state === 'finished') return { outcome: 'finished', report: parsed.report };
        }
      } else if (parsed.unsupported) {
        const sessionMatches = !expectedSessionId || parsed.sessionId === expectedSessionId;
        const authMatches =
          !expectedToken ||
          verifyReportVersionAuth(parsed.version, parsed.sessionId || '', parsed.versionAuth, expectedToken);
        if (sessionMatches && authMatches) {
          return { outcome: 'unsupported', report: null, error: parsed.error };
        }
      }
    }
    if (last === null && now() - started >= ackTimeoutMs) return { outcome: 'no-answer', report: null };
    await sleep(pollMs);
  }
}

module.exports = {
  canonicalReportPayload,
  signReport,
  signReportVersion,
  verifyReportAuth,
  verifyReportVersionAuth,
  parseReport,
  summarize,
  usableResults,
  problems,
  watchReport,
  MAX_REPORT_BYTES,
  MAX_REPORT_ITEMS,
  MAX_REPORT_DEPTH,
};
