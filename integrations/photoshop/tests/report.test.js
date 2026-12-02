'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const { parseReport, summarize, usableResults, problems, watchReport } = require('../lib/report');

const item = (over) => ({ source: '/a.tif', status: 'waiting', progress: 0, output: '', error: '', partial: false, ...over });
const report = (state, items) => ({ version: 1, state, items });

test('a complete report parses and a half-written one is "not yet"', () => {
  const text = JSON.stringify(report('running', [item({ status: 'running', progress: 40 })]));
  assert.equal(parseReport(text).ok, true);
  assert.equal(parseReport(text.slice(0, 20)).ok, false);
  assert.equal(parseReport('').ok, false);
});

test('another version or shape is refused, and only another version is final', () => {
  const newer = parseReport(JSON.stringify({ version: 2, state: 'finished', items: [] }));
  assert.equal(newer.ok, false);
  assert.equal(newer.unsupported, true);
  const odd = parseReport(JSON.stringify({ version: 1, state: 'dancing', items: [] }));
  assert.equal(odd.ok, false);
  assert.equal(odd.unsupported, undefined);
  assert.equal(parseReport(JSON.stringify(report('running', [{ source: 1 }]))).ok, false);
});

test('summary counts and averages progress, finished items counting in full', () => {
  const summary = summarize(report('running', [item({ status: 'completed' }), item({ status: 'running', progress: 50 }), item({ status: 'waiting' }), item({ status: 'failed' })]));
  assert.deepEqual(summary, { total: 4, ended: 2, completed: 1, failed: 1, cancelled: 0, running: 1, percent: 63 });
  assert.equal(summarize(report('finished', [])).percent, 100);
});

test('only a whole completed result is usable; everything else is explained', () => {
  const r = report('finished', [
    item({ source: '/ok', status: 'completed', output: '/o/ok.png' }),
    item({ source: '/part', status: 'completed', output: '/o/part_partial.png', partial: true }),
    item({ source: '/bad', status: 'failed', error: 'Out of memory' }),
    item({ source: '/stop', status: 'cancelled' }),
    item({ source: '/int', status: 'interrupted' }),
  ]);
  assert.deepEqual(usableResults(r).map((x) => x.output), ['/o/ok.png']);
  const messages = problems(r).map((x) => [x.source, x.message]);
  assert.deepEqual(messages[0], ['/part', 'LocalSR stopped before it finished this file; only a part was saved.']);
  assert.deepEqual(messages[1], ['/bad', 'Out of memory']);
  assert.deepEqual(messages[2], ['/stop', 'Cancelled in LocalSR.']);
  assert.match(messages[3][1], /interrupted/);
});

function clock() {
  let time = 0;
  return { now: () => time, sleep: async (ms) => { time += ms; } };
}

test('the watcher follows the file until it says finished and reports each update', async () => {
  const { now, sleep } = clock();
  const steps = [null, 'garbage{', JSON.stringify(report('waiting', [item()])), JSON.stringify(report('running', [item({ status: 'running', progress: 30 })])), JSON.stringify(report('finished', [item({ status: 'completed', output: '/o/a.png' })]))];
  let read = 0;
  const seen = [];
  const result = await watchReport({
    readReport: async () => steps[Math.min(read++, steps.length - 1)],
    sleep, now, isCancelled: () => false, onUpdate: (r) => seen.push(r.state),
  });
  assert.equal(result.outcome, 'finished');
  assert.deepEqual(seen, ['waiting', 'running', 'finished']);
  assert.equal(result.report.items[0].output, '/o/a.png');
});

test('no file within the answer time means LocalSR did not take the request', async () => {
  const { now, sleep } = clock();
  const result = await watchReport({ readReport: async () => null, sleep, now, isCancelled: () => false, ackTimeoutMs: 5000, pollMs: 1000 });
  assert.equal(result.outcome, 'no-answer');
});

test('once the file exists there is no answer deadline: long work is allowed', async () => {
  const { now, sleep } = clock();
  let reads = 0;
  const result = await watchReport({
    readReport: async () => (++reads < 500 ? JSON.stringify(report('running', [item({ status: 'running' })])) : JSON.stringify(report('finished', [item({ status: 'completed', output: '/o' })]))),
    sleep, now, isCancelled: () => false, ackTimeoutMs: 5000, pollMs: 1000,
  });
  assert.equal(result.outcome, 'finished');
  assert.ok(now() > 400000);
});

test('the user can stop waiting, and a newer file version ends the wait', async () => {
  const { now, sleep } = clock();
  let polls = 0;
  const stopped = await watchReport({ readReport: async () => null, sleep, now, isCancelled: () => ++polls > 3 });
  assert.equal(stopped.outcome, 'cancelled');
  const newer = await watchReport({ readReport: async () => JSON.stringify({ version: 9, state: 'running', items: [] }), sleep, now, isCancelled: () => false });
  assert.equal(newer.outcome, 'unsupported');
});

test('oversized, deeply nested, or >1000-item reports are rejected cleanly', () => {
  const { parseReport, MAX_REPORT_BYTES, MAX_REPORT_DEPTH, MAX_REPORT_ITEMS } = require('../lib/report');
  const deep = `${'['.repeat(MAX_REPORT_DEPTH + 2)}${']'.repeat(MAX_REPORT_DEPTH + 2)}`;
  assert.equal(parseReport(deep).ok, false);
  const big = ' '.repeat(MAX_REPORT_BYTES + 10);
  assert.equal(parseReport(big).ok, false);
  const tooMany = JSON.stringify({
    version: 1,
    state: 'running',
    items: Array.from({ length: MAX_REPORT_ITEMS + 1 }, () => ({ source: '/a.tif', status: 'waiting' })),
  });
  assert.equal(parseReport(tooMany).ok, false);
});

test('HMAC-SHA256 report authentication matches the Rust reference vector and blocks forged reports & unsupported versions', async () => {
  const { signReport, signReportVersion, verifyReportAuth } = require('../lib/report');
  const token = '0123456789abcdef'.repeat(4);
  const sessionId = '11111111111111111111111111111111';
  const ref = {
    version: 1,
    session_id: sessionId,
    state: 'finished',
    items: [
      {
        source: '/tmp/s/Holiday.tif',
        status: 'completed',
        progress: 100,
        output: '/tmp/s/results/Holiday_upscaled_4x.png',
        output_sha256: 'b'.repeat(64),
        error: '',
        partial: false,
      },
    ],
  };
  const mac = signReport(token, ref);
  // Must match Rust `run_report::tests::compose_signed_attaches_deterministic_hmac_sha256_auth`.
  assert.equal(mac, 'e4dabad6f3e833191aed69833bbdf5af52f011a80bf11bcc331345c3b0b50299');
  assert.equal(verifyReportAuth({ ...ref, auth: mac }, token), true);
  assert.equal(verifyReportAuth({ ...ref, auth: '0'.repeat(64) }, token), false);
  // Tampering with output_sha256 or progress invalidates the HMAC.
  assert.equal(
    verifyReportAuth({ ...ref, items: [{ ...ref.items[0], output_sha256: 'c'.repeat(64) }], auth: mac }, token),
    false,
  );
  // Tampering with progress invalidates the HMAC.
  const tamperedProgress = {
    ...ref,
    items: [{ ...ref.items[0], progress: 50 }],
    auth: mac,
  };
  assert.equal(verifyReportAuth(tamperedProgress, token), false);

  // Non-integer or object `version` returns a plain shape error without throwing or terminating the watcher.
  const badVersion = parseReport('{"version":{"toString":null},"state":"running","items":[]}');
  assert.equal(badVersion.ok, false);
  assert.equal(badVersion.unsupported, undefined);

  // Forged report reusing genuine session_id without valid auth is ignored until timeout.
  const { now, sleep } = clock();
  const forged = await watchReport({
    readReport: async () => JSON.stringify({ ...ref, auth: 'f'.repeat(64) }),
    sleep,
    now,
    isCancelled: () => false,
    expectedSessionId: sessionId,
    expectedToken: token,
    ackTimeoutMs: 2000,
    pollMs: 1000,
  });
  assert.equal(forged.outcome, 'no-answer');

  // Foreign/unauthenticated unsupported version cannot terminate the watcher.
  const clock2 = clock();
  const spoofedUnsupported = await watchReport({
    readReport: async () => JSON.stringify({ version: 9, session_id: sessionId, state: 'finished', items: [] }),
    sleep: clock2.sleep,
    now: clock2.now,
    isCancelled: () => false,
    expectedSessionId: sessionId,
    expectedToken: token,
    ackTimeoutMs: 2000,
    pollMs: 1000,
  });
  assert.equal(spoofedUnsupported.outcome, 'no-answer');

  // Authenticated unsupported version for THIS session ends the wait cleanly.
  const clock3 = clock();
  const genuineUnsupported = await watchReport({
    readReport: async () =>
      JSON.stringify({
        version: 9,
        session_id: sessionId,
        version_auth: signReportVersion(token, 9, sessionId),
        state: 'running',
        items: [],
      }),
    sleep: clock3.sleep,
    now: clock3.now,
    isCancelled: () => false,
    expectedSessionId: sessionId,
    expectedToken: token,
    ackTimeoutMs: 2000,
    pollMs: 1000,
  });
  assert.equal(genuineUnsupported.outcome, 'unsupported');
});
