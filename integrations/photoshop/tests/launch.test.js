'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const { launchRunFile, REASON } = require('../lib/launch');

test('the run file is opened with the shell, with a reason the user will read', async () => {
  const calls = [];
  const shell = { openPath: async (...args) => (calls.push(args), '') };
  assert.deepEqual(await launchRunFile(shell, '/tmp/r/request.localsr-run'), { ok: true });
  assert.deepEqual(calls, [['/tmp/r/request.localsr-run', REASON]]);
});

test('a refusal, a missing application and a thrown error each get a plain message', async () => {
  const refuse = await launchRunFile({ openPath: async () => 'The user denied the request' }, '/x');
  assert.equal(refuse.ok, false);
  assert.match(refuse.message, /permission/);

  const none = await launchRunFile({ openPath: async () => 'No application is associated with the file' }, '/x');
  assert.match(none.message, /LocalSR 0\.7\.0/);

  const thrown = await launchRunFile({ openPath: async () => { throw new Error('boom'); } }, '/x');
  assert.equal(thrown.ok, false);
  assert.match(thrown.message, /boom/);
});
