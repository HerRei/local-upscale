'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const { enhanceDocument } = require('../lib/session');
const { signReport } = require('../lib/report');

/** A stand-in for Photoshop, the file system and LocalSR, with a log of what was asked. */
const TOKEN = '0123456789abcdef'.repeat(4);
const SESSION_ID = '11111111111111111111111111111111';
const REQUEST_ID = '22222222222222222222222222222222';

function world({
  launch = { ok: true },
  host = 'works',
  token = TOKEN,
  removeFails = 0,
  writeFails = false,
  reportOverride = null,
  verifyOutput = true,
} = {}) {
  const files = new Map();
  const privateRequests = new Map();
  const log = [];
  let time = 0;
  let hostStep = 0;
  let hexCalls = 0;
  const deps = {
    randomHex() {
      hexCalls += 1;
      return hexCalls === 1 ? SESSION_ID : REQUEST_ID;
    },
    async readToken() {
      log.push('token');
      return token;
    },
    async createSessionFolder() {
      log.push('folder');
      return { path: '/tmp/session' };
    },
    async exportDocument(folder) {
      log.push(`export ${folder}`);
      const path = `${folder}/Holiday.tif`;
      files.set(path, 'tiff');
      return { path, width: 100, height: 50 };
    },
    async writePrivateRequest(requestId, text) {
      log.push(`write-private ${requestId}`);
      privateRequests.set(requestId, text);
    },
    async removePrivateRequest(requestId) {
      log.push(`remove-private ${requestId}`);
      privateRequests.delete(requestId);
      return true;
    },
    async verifyOutputFile() {
      return verifyOutput;
    },
    async writeText(path, text) {
      log.push(`write ${path}`);
      files.set(path, text);
      if (writeFails) throw new Error('The disk is full.');
    },
    async readText(path) {
      return files.has(path) ? files.get(path) : null;
    },
    async launch(path) {
      log.push(`launch ${path}`);
      if (launch.ok && host !== 'silent') {
        const stub = JSON.parse(files.get(path));
        deps.stub = stub;
        // LocalSR reads the private request by one-use request_ref and answers in the result file.
        const raw = stub.request_ref ? privateRequests.get(stub.request_ref) : files.get(path);
        const request = JSON.parse(raw);
        deps.request = request;
        deps.hostRequest = request;
      }
      return launch;
    },
    async openResult(path) {
      log.push(`open ${path}`);
    },
    async placeResult(path) {
      log.push(`place ${path}`);
    },
    async cleanup(paths) {
      log.push(`cleanup ${paths.join(' ')}`);
      for (const path of paths) files.delete(path);
    },
    async removeRequest(path) {
      log.push(`remove ${path}`);
      await new Promise((resolve) => setTimeout(resolve, 5));
      if (removeFails > 0) {
        removeFails -= 1;
        return false;
      }
      files.delete(path);
      deps.removed = true;
      return true;
    },
    async removeStaleRequests(olderThanMs) {
      log.push(`stale ${olderThanMs}`);
    },
    async sleep(ms) {
      time += ms;
      // The fake host moves one step per second of waiting.
      if (!deps.request) return;
      hostStep += 1;
      const item = (status, extra = {}) => ({ source: deps.request.files[0], status, progress: 0, output: '', error: '', partial: false, ...extra });
      const write = (state, items, sessionId = deps.request.session_id) => {
        const body = { version: 1, session_id: sessionId, state, items };
        if (token) body.auth = signReport(token, body);
        files.set(deps.request.result_file, JSON.stringify(body));
      };
      if (reportOverride) {
        const override = reportOverride(hostStep, deps.request);
        files.set(deps.request.result_file, JSON.stringify(override));
        return;
      }
      if (hostStep === 1) write('waiting', [item('waiting')]);
      if (hostStep === 2) write('running', [item('running', { progress: 50 })]);
      if (hostStep === 3) {
        if (host === 'fails') write('finished', [item('failed', { error: 'Out of memory' })]);
        else write('finished', [item('completed', { output: `${deps.request.output_dir}/Holiday_upscaled_4x.png`, output_sha256: 'b'.repeat(64) })]);
      }
    },
    now: () => time,
  };
  return { deps, files, privateRequests, log };
}

const REQUEST = 'remove /tmp/session/request.localsr-run';
const cleanups = (log) => log.filter((line) => line.startsWith('remove '));

test('the associated run file carries only a one-use reference (never plugin_token) and private request is removed on answer', async () => {
  const { deps, log, privateRequests } = world();
  await enhanceDocument(deps, { choice: { kind: 'app' }, placement: 'document' });
  assert.deepEqual(deps.stub, { version: 1, request_ref: REQUEST_ID });
  assert.equal('plugin_token' in deps.stub, false);
  assert.equal(privateRequests.size, 0);
  const deleted = log.indexOf(REQUEST);
  assert.ok(deleted > -1 && deleted < log.findIndex((line) => line.startsWith('open ')));
});

test('the open document goes out, comes back as a new document, and the temporary files go', async () => {
  const { deps, log, files } = world();
  const statuses = [];
  const result = await enhanceDocument(deps, { choice: { kind: 'preset', value: 'best' }, placement: 'document', status: (text) => statuses.push(text) });
  assert.equal(result.outcome, 'finished');
  assert.deepEqual(result.opened, ['/tmp/session/results/Holiday_upscaled_4x.png']);
  assert.equal(result.message, 'Done.');
  assert.deepEqual(deps.request, {
    version: 1,
    plugin_token: TOKEN,
    session_id: SESSION_ID,
    files: ['/tmp/session/Holiday.tif'],
    auto_start: true,
    preset: 'best',
    result_file: '/tmp/session/progress.localsr-result.json',
    output_dir: '/tmp/session/results',
  });
  assert.equal(log.at(-2), 'open /tmp/session/results/Holiday_upscaled_4x.png');
  assert.equal(log.at(-1), 'cleanup /tmp/session/Holiday.tif /tmp/session/progress.localsr-result.json');
  assert.equal(files.has('/tmp/session/Holiday.tif'), false);
  assert.ok(statuses.some((text) => text.includes('50%')));
});

test('substituted reports with wrong session_id, unknown source, or output outside the approved folder are rejected', async () => {
  // 1. Wrong session_id is ignored until ack timeout (never opened or acknowledged).
  const forgedSession = world({
    reportOverride: (_step, req) => ({
      version: 1,
      session_id: 'ffffffffffffffffffffffffffffffff',
      state: 'finished',
      items: [{ source: req.files[0], status: 'completed', progress: 100, output: `${req.output_dir}/Holiday_upscaled_4x.png`, error: '', partial: false }],
    }),
  });
  const res1 = await enhanceDocument(forgedSession.deps, {
    choice: { kind: 'app' },
    placement: 'document',
    ackTimeoutMs: 3000,
    pollMs: 1000,
  });
  assert.equal(res1.outcome, 'no-answer');
  assert.equal(forgedSession.log.some((line) => line.startsWith('open ')), false);

  // 2. Output outside approved output_dir or unrelated source is refused even with valid auth.
  const forgedOutput = world({
    reportOverride: (_step, req) => {
      const body = {
        version: 1,
        session_id: req.session_id,
        state: 'finished',
        items: [
          { source: '/etc/passwd', status: 'completed', progress: 100, output: `${req.output_dir}/evil.png`, error: '', partial: false },
          { source: req.files[0], status: 'completed', progress: 100, output: '/Users/victim/secret.png', error: '', partial: false },
        ],
      };
      body.auth = signReport(TOKEN, body);
      return body;
    },
  });
  const res2 = await enhanceDocument(forgedOutput.deps, { choice: { kind: 'app' }, placement: 'document' });
  assert.equal(res2.outcome, 'finished');
  assert.deepEqual(res2.opened, []);
  assert.equal(res2.problems.length, 2);
  assert.equal(forgedOutput.log.some((line) => line.startsWith('open ')), false);

  // 2b. Reusing the genuine session_id WITHOUT valid HMAC auth is ignored (never acknowledged).
  const copiedSession = world({
    reportOverride: (_step, req) => ({
      version: 1,
      session_id: req.session_id,
      state: 'finished',
      items: [{ source: req.files[0], status: 'completed', progress: 100, output: `${req.output_dir}/Holiday_upscaled_4x.png`, error: '', partial: false }],
    }),
  });
  const res2b = await enhanceDocument(copiedSession.deps, {
    choice: { kind: 'app' },
    placement: 'document',
    ackTimeoutMs: 3000,
    pollMs: 1000,
  });
  assert.equal(res2b.outcome, 'no-answer');
  assert.equal(copiedSession.log.some((line) => line.startsWith('open ')), false);

  // 3. Output failing verifyOutputFile (e.g. symlink or SHA-256 mismatch) is refused.
  const badFile = world({ verifyOutput: false });
  const res3 = await enhanceDocument(badFile.deps, { choice: { kind: 'app' }, placement: 'document' });
  assert.deepEqual(res3.opened, []);
  assert.equal(badFile.log.some((line) => line.startsWith('open ')), false);

  // 4. Signed report omitting output_sha256 is refused so replacement content cannot bypass integrity checks.
  const missingHash = world({
    reportOverride: (_step, req) => {
      const body = {
        version: 1,
        session_id: req.session_id,
        state: 'finished',
        items: [{ source: req.files[0], status: 'completed', progress: 100, output: `${req.output_dir}/Holiday_upscaled_4x.png`, error: '', partial: false }],
      };
      body.auth = signReport(TOKEN, body);
      return body;
    },
  });
  const res4 = await enhanceDocument(missingHash.deps, { choice: { kind: 'app' }, placement: 'document' });
  assert.deepEqual(res4.opened, []);
  assert.equal(missingHash.log.some((line) => line.startsWith('open ')), false);
});

test('placement as a layer asks for a layer, not a document', async () => {
  const { deps, log } = world();
  await enhanceDocument(deps, { choice: { kind: 'app' }, placement: 'layer' });
  assert.ok(log.some((line) => line.startsWith('place ')));
  assert.ok(!log.some((line) => line.startsWith('open ')));
});

test('a failed run tells why and keeps nothing open', async () => {
  const { deps, log } = world({ host: 'fails' });
  const result = await enhanceDocument(deps, { choice: { kind: 'app' }, placement: 'document' });
  assert.equal(result.outcome, 'finished');
  assert.deepEqual(result.opened, []);
  assert.equal(result.message, 'Out of memory');
  assert.ok(!log.some((line) => line.startsWith('open ')));
});

test('if LocalSR cannot be opened nothing is waited for and only the request is deleted', async () => {
  const { deps, log } = world({ launch: { ok: false, message: 'No application' } });
  const result = await enhanceDocument(deps, { choice: { kind: 'app' }, placement: 'document' });
  assert.equal(result.outcome, 'launch-failed');
  assert.equal(result.message, 'No application');
  assert.deepEqual(cleanups(log), [REQUEST]);
});

test('a LocalSR that never answers keeps the request, which it may still read, and says so', async () => {
  const { deps, log, files } = world({ host: 'silent' });
  const result = await enhanceDocument(deps, { choice: { kind: 'app' }, placement: 'document', ackTimeoutMs: 3000, pollMs: 1000 });
  assert.equal(result.outcome, 'no-answer');
  assert.match(result.message, /did not confirm/);
  assert.deepEqual(cleanups(log), []);
  assert.ok(files.has('/tmp/session/request.localsr-run'));
});

test('stopping the wait before LocalSR answered keeps the request and says receipt is not confirmed', async () => {
  const { deps, log } = world({ host: 'silent' });
  const result = await enhanceDocument(deps, { choice: { kind: 'app' }, placement: 'document', isCancelled: () => true });
  assert.equal(result.outcome, 'cancelled');
  assert.match(result.message, /not confirmed/);
  assert.deepEqual(cleanups(log), []);
});

test('stopping the wait after LocalSR answered deletes the request and keeps the exported copy', async () => {
  const { deps, log } = world();
  let polls = 0;
  const result = await enhanceDocument(deps, { choice: { kind: 'app' }, placement: 'document', isCancelled: () => ++polls > 2 });
  assert.equal(result.outcome, 'cancelled');
  assert.ok(!log.some((line) => line.startsWith('open ')));
  assert.deepEqual(cleanups(log), [REQUEST]);
  assert.ok(!log.some((line) => line.startsWith('cleanup ')));
});

test('a request whose write failed is removed, and the error still reaches the caller', async () => {
  const { deps, log } = world({ writeFails: true });
  await assert.rejects(() => enhanceDocument(deps, { choice: { kind: 'app' }, placement: 'document' }), /disk is full/);
  assert.deepEqual(cleanups(log), [REQUEST]);
  assert.ok(!log.some((line) => line.startsWith('launch')));
});

test('a removal that fails is tried once more, and the run ends only when it is done', async () => {
  const { deps, log } = world({ removeFails: 1 });
  await enhanceDocument(deps, { choice: { kind: 'app' }, placement: 'document' });
  assert.deepEqual(cleanups(log), [REQUEST, REQUEST]);
  assert.equal(deps.removed, true);
});

test('requests left from earlier runs are cleaned up when older than ten minutes', async () => {
  const { deps, log } = world();
  await enhanceDocument(deps, { choice: { kind: 'app' }, placement: 'document' });
  assert.equal(log[1], 'stale 600000');
});

test('an error in Photoshop reaches the caller before LocalSR is involved', async () => {
  const { deps, log } = world();
  deps.exportDocument = async () => {
    throw new Error('The document could not be saved.');
  };
  await assert.rejects(() => enhanceDocument(deps, { choice: { kind: 'app' }, placement: 'document' }), /could not be saved/);
  assert.ok(!log.some((line) => line.startsWith('launch')));
});

test('without LocalSR\'s token nothing is exported or launched, and the user is told why', async () => {
  const { deps, log } = world({ token: null });
  const result = await enhanceDocument(deps, { choice: { kind: 'app' }, placement: 'document' });
  assert.equal(result.outcome, 'no-token');
  assert.match(result.message, /Open LocalSR once/);
  assert.deepEqual(log, ['token']);
});

test('an unsupported output image format inside the approved folder is reported as a format error rather than outside-folder', async () => {
  const unsupported = world({
    reportOverride: (_step, req) => {
      const body = {
        version: 1,
        session_id: req.session_id,
        state: 'finished',
        items: [
          {
            source: req.files[0],
            status: 'completed',
            progress: 100,
            output: `${req.output_dir}/Holiday_upscaled_4x.dng`,
            output_sha256: 'a'.repeat(64),
            error: '',
            partial: false,
          },
        ],
      };
      body.auth = signReport(TOKEN, body);
      return body;
    },
  });
  const result = await enhanceDocument(unsupported.deps, { choice: { kind: 'app' }, placement: 'document' });
  assert.equal(result.outcome, 'finished');
  assert.deepEqual(result.opened, []);
  assert.doesNotMatch(result.message, /outside this session/);
  assert.match(result.message, /format|DNG/i);
});
