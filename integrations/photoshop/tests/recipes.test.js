'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const { settingsPath, tokenPath, recipeNames, choiceList } = require('../lib/recipes');

test('where LocalSR keeps its settings', () => {
  assert.equal(settingsPath('darwin', '/Users/me'), '/Users/me/Library/Application Support/LocalSR/next/settings.json');
  assert.equal(settingsPath('win32', 'C:\\Users\\me'), 'C:\\Users\\me\\AppData\\Local\\LocalSR\\next\\settings.json');
  assert.equal(settingsPath('linux', '/home/me'), null);
});

test('where LocalSR keeps the plugin token: beside its settings', () => {
  assert.equal(tokenPath('darwin', '/Users/me/'), '/Users/me/Library/Application Support/LocalSR/next/plugin-token');
  assert.equal(tokenPath('win32', 'C:\\Users\\me\\'), 'C:\\Users\\me\\AppData\\Local\\LocalSR\\next\\plugin-token');
  assert.equal(tokenPath('linux', '/home/me'), null);
});

test('on Windows the Local AppData folder from the environment wins over the default', () => {
  assert.equal(tokenPath('win32', 'C:\\Users\\me', 'E:\\Profiles\\me\\Local\\'), 'E:\\Profiles\\me\\Local\\LocalSR\\next\\plugin-token');
  assert.equal(settingsPath('win32', 'C:\\Users\\me', ''), 'C:\\Users\\me\\AppData\\Local\\LocalSR\\next\\settings.json');
  assert.equal(settingsPath('darwin', '/Users/me', 'E:\\L'), '/Users/me/Library/Application Support/LocalSR/next/settings.json');
});

test('recipe names come out in order, once each, and only the ones LocalSR can match', () => {
  const text = JSON.stringify({
    schema_version: 2,
    ui: { output_directory: '/x' },
    recipes: [{ name: 'Portraits', id: '1' }, { name: ' Scans ' }, { name: 'Portraits' }, { name: '' }, { id: 'no-name' }, { name: 'y'.repeat(61) }, null],
  });
  assert.deepEqual(recipeNames(text), ['Portraits', 'Scans']);
});

test('settings that cannot be read give no recipes instead of an error', () => {
  assert.deepEqual(recipeNames('not json'), []);
  assert.deepEqual(recipeNames('{}'), []);
  assert.deepEqual(recipeNames('{"recipes": 4}'), []);
  assert.deepEqual(recipeNames('null'), []);
});

test('the picker starts with LocalSR settings and the presets, then the recipes', () => {
  const list = choiceList(['A', 'B']);
  assert.deepEqual(list.map((choice) => choice.id), ['app', 'preset:quick', 'preset:best', 'recipe:A', 'recipe:B']);
  assert.deepEqual(list[3], { id: 'recipe:A', label: 'A', kind: 'recipe', value: 'A' });
});

test('recipe 60-character limit counts Unicode scalar values rather than UTF-16 code units', () => {
  const astral60 = '\u{1F4F7}'.repeat(60);
  const astral61 = '\u{1F4F7}'.repeat(61);
  const text = JSON.stringify({ recipes: [{ name: astral60 }, { name: astral61 }] });
  assert.deepEqual(recipeNames(text), [astral60]);
});
