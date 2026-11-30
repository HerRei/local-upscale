'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const { enhanceDocument } = require('../lib/session');

/** A stand-in for Photoshop, the file system and LocalSR, with a log of what was asked. */
const TOKEN = '0123456789abcdef'.repeat(4);

function world({ launch = { ok: true }, host = 'works', token = TOKEN } = {}) {
  const files = new Map();
  const log = [];
  let time = 0;
  let hostStep = 0;
  const deps = {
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
    async writeText(path, text) {
      log.push(`write ${path}`);
      files.set(path, text);
    },
    async readText(path) {
      return files.has(path) ? files.get(path) : null;
    },
    async launch(path) {
      log.push(`launch ${path}`);
      if (launch.ok && host !== 'silent') {
        // LocalSR reads the run file and answers in the result file.
        const request = JSON.parse(files.get(path));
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
      log.push(`cleanup ${paths.length}`);
      for (const path of paths) files.delete(path);
    },
    async sleep(ms) {
      time += ms;
      // The fake host moves one step per second of waiting.
      if (!deps.request) return;
      hostStep += 1;
      const item = (status, extra = {}) => ({ source: deps.request.files[0], status, progress: 0, output: '', error: '', partial: false, ...extra });
      const write = (state, items) => files.set(deps.request.result_file, JSON.stringify({ version: 1, state, items }));
      if (hostStep === 1) write('waiting', [item('waiting')]);
      if (hostStep === 2) write('running', [item('running', { progress: 50 })]);
      if (hostStep === 3) {
        if (host === 'fails') write('finished', [item('failed', { error: 'Out of memory' })]);
        else write('finished', [item('completed', { output: `${deps.request.output_dir}/Holiday_upscaled_4x.png` })]);
      }
    },
    now: () => time,
  };
  return { deps, files, log };
}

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
    files: ['/tmp/session/Holiday.tif'],
    auto_start: true,
    preset: 'best',
    result_file: '/tmp/session/progress.localsr-result.json',
    output_dir: '/tmp/session/results',
  });
  assert.equal(log.at(-2), 'open /tmp/session/results/Holiday_upscaled_4x.png');
  assert.equal(log.at(-1), 'cleanup 3');
  assert.equal(files.has('/tmp/session/Holiday.tif'), false);
  assert.ok(statuses.some((text) => text.includes('50%')));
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

test('if LocalSR cannot be opened nothing is waited for', async () => {
  const { deps, log } = world({ launch: { ok: false, message: 'No application' } });
  const result = await enhanceDocument(deps, { choice: { kind: 'app' }, placement: 'document' });
  assert.equal(result.outcome, 'launch-failed');
  assert.equal(result.message, 'No application');
  assert.ok(!log.some((line) => line.startsWith('cleanup')));
});

test('a LocalSR that never answers ends the wait and leaves the files alone', async () => {
  const { deps, log } = world({ host: 'silent' });
  const result = await enhanceDocument(deps, { choice: { kind: 'app' }, placement: 'document', ackTimeoutMs: 3000, pollMs: 1000 });
  assert.equal(result.outcome, 'no-answer');
  assert.ok(!log.some((line) => line.startsWith('cleanup')));
});

test('stopping the wait keeps the files, because LocalSR may still be reading them', async () => {
  const { deps, log } = world();
  let polls = 0;
  const result = await enhanceDocument(deps, { choice: { kind: 'app' }, placement: 'document', isCancelled: () => ++polls > 1 });
  assert.equal(result.outcome, 'cancelled');
  assert.ok(!log.some((line) => line.startsWith('cleanup') || line.startsWith('open ')));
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
