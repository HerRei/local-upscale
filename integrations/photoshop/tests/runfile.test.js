'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const { buildRunRequest, serializeRunFile, selectionFor } = require('../lib/runfile');

const base = {
  files: ['/tmp/run/a.tif'],
  resultFile: '/tmp/run/progress.localsr-result.json',
  outputDir: '/tmp/run/results',
};

test('the app choice sends neither preset nor recipe', () => {
  const request = buildRunRequest({ ...base, choice: { kind: 'app' } });
  assert.deepEqual(request, {
    version: 1,
    files: ['/tmp/run/a.tif'],
    auto_start: true,
    result_file: '/tmp/run/progress.localsr-result.json',
    output_dir: '/tmp/run/results',
  });
});

test('a preset or a recipe is passed as LocalSR reads it', () => {
  assert.equal(buildRunRequest({ ...base, choice: { kind: 'preset', value: 'best' } }).preset, 'best');
  const request = buildRunRequest({ ...base, choice: { kind: 'recipe', value: '  Portraits ' } });
  assert.equal(request.recipe, 'Portraits');
  assert.equal('preset' in request, false);
});

test('choices LocalSR would drop are refused here, with a reason', () => {
  assert.throws(() => selectionFor({ kind: 'preset', value: 'fast' }), /Unknown preset/);
  assert.throws(() => selectionFor({ kind: 'recipe', value: '   ' }), /empty/);
  assert.throws(() => selectionFor({ kind: 'recipe', value: 'x'.repeat(61) }), /60/);
  assert.throws(() => selectionFor({ kind: 'weird' }), /Unknown choice/);
});

test('relative paths and a result file LocalSR would refuse are rejected', () => {
  assert.throws(() => buildRunRequest({ ...base, files: ['a.tif'], choice: { kind: 'app' } }), /absolute/);
  assert.throws(() => buildRunRequest({ ...base, files: [], choice: { kind: 'app' } }), /nothing/);
  assert.throws(() => buildRunRequest({ ...base, resultFile: '/tmp/run/progress.json', choice: { kind: 'app' } }), /localsr-result\.json/);
  assert.throws(() => buildRunRequest({ ...base, outputDir: 'results', choice: { kind: 'app' } }), /absolute/);
});

test('the output folder is optional', () => {
  const request = buildRunRequest({ files: base.files, resultFile: base.resultFile, choice: { kind: 'app' } });
  assert.equal('output_dir' in request, false);
});

test('Windows paths survive the JSON round trip', () => {
  const request = buildRunRequest({
    files: ['C:\\Users\\me\\AppData\\Local\\Temp\\a b.tif'],
    resultFile: 'C:\\Users\\me\\Temp\\progress.localsr-result.json',
    choice: { kind: 'app' },
  });
  const text = serializeRunFile(request);
  assert.ok(text.endsWith('\n'));
  assert.deepEqual(JSON.parse(text), request);
  assert.ok(text.includes('C:\\\\Users\\\\me'));
});
