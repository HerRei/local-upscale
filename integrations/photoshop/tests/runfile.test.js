'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const { buildRunRequest, serializeRunFile, selectionFor, parseToken, MAX_FILES } = require('../lib/runfile');

const TOKEN = '0123456789abcdef'.repeat(4);

const base = {
  token: TOKEN,
  files: ['/tmp/run/a.tif'],
  resultFile: '/tmp/run/progress.localsr-result.json',
  outputDir: '/tmp/run/results',
};

test('the app choice sends neither preset nor recipe', () => {
  const request = buildRunRequest({ ...base, choice: { kind: 'app' } });
  assert.deepEqual(request, {
    version: 1,
    plugin_token: TOKEN,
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
  const request = buildRunRequest({ token: TOKEN, files: base.files, resultFile: base.resultFile, choice: { kind: 'app' } });
  assert.equal('output_dir' in request, false);
});

test('Windows paths survive the JSON round trip', () => {
  const request = buildRunRequest({
    token: TOKEN,
    files: ['C:\\Users\\me\\AppData\\Local\\Temp\\a b.tif'],
    resultFile: 'C:\\Users\\me\\Temp\\progress.localsr-result.json',
    choice: { kind: 'app' },
  });
  const text = serializeRunFile(request);
  assert.ok(text.endsWith('\n'));
  assert.deepEqual(JSON.parse(text), request);
  assert.ok(text.includes('C:\\\\Users\\\\me'));
});

test('the request carries LocalSR\'s token, and is not made without it', () => {
  assert.throws(() => buildRunRequest({ ...base, token: undefined, choice: { kind: 'app' } }), /token/);
  assert.throws(() => buildRunRequest({ ...base, token: 'abc', choice: { kind: 'app' } }), /token/);
  assert.equal(parseToken(`${TOKEN}\r\n`), TOKEN);
  for (const wrong of ['', TOKEN.slice(1), `${TOKEN}0`, TOKEN.toUpperCase(), `x${TOKEN.slice(1)}`, null, 7]) {
    assert.equal(parseToken(wrong), null, String(wrong));
  }
});

test('at most 1000 files, as LocalSR takes them', () => {
  const files = Array.from({ length: MAX_FILES + 1 }, (_, index) => `/tmp/run/${index}.tif`);
  assert.throws(() => buildRunRequest({ ...base, files, choice: { kind: 'app' } }), /1000/);
  assert.equal(buildRunRequest({ ...base, files: files.slice(1), choice: { kind: 'app' } }).files.length, MAX_FILES);
});

test('a file name LocalSR would refuse is refused before LocalSR is asked, with a reason', () => {
  assert.throws(() => buildRunRequest({ ...base, files: ['/tmp/run/AUX.tif'], choice: { kind: 'app' } }), /AUX\.tif/);
  assert.throws(() => buildRunRequest({ ...base, outputDir: '/tmp/run/out.', choice: { kind: 'app' } }), /output folder/);
});

test('accepts 60 astral Unicode scalar values in recipe names and rejects host-refused output folders or traversal', () => {
  const astral60 = '\u{1F4F7}'.repeat(60);
  const astral61 = '\u{1F4F7}'.repeat(61);
  assert.equal(selectionFor({ kind: 'recipe', value: astral60 }).recipe, astral60);
  assert.throws(() => selectionFor({ kind: 'recipe', value: astral61 }), /60/);
  assert.throws(() => buildRunRequest({ ...base, outputDir: '/Users/me', choice: { kind: 'app' } }), /output folder/);
  assert.throws(() => buildRunRequest({ ...base, outputDir: '/', choice: { kind: 'app' } }), /output folder/);
  assert.throws(() => buildRunRequest({ ...base, outputDir: 'C:\\Windows\\out', choice: { kind: 'app' } }), /output folder/);
  assert.throws(() => buildRunRequest({ ...base, files: ['/tmp/run/../etc/a.tif'], choice: { kind: 'app' } }), /\.\./);
});
