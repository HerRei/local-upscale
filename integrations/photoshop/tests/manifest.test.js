'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { validateManifest } = require('./manifest_check');
const { RUN_FILE_EXTENSION } = require('../lib/paths');

const root = path.join(__dirname, '..');
const manifest = JSON.parse(fs.readFileSync(path.join(root, 'manifest.json'), 'utf8'));
const fileExists = (name) => fs.existsSync(path.join(root, name));

test('the shipped manifest passes the manifest v5 checks', () => {
  assert.deepEqual(validateManifest(manifest, { fileExists, openPathExtensions: [RUN_FILE_EXTENSION] }), []);
});

test('the permissions are exactly what the plugin uses', () => {
  assert.deepEqual(Object.keys(manifest.requiredPermissions).sort(), ['launchProcess', 'localFileSystem']);
  assert.deepEqual(manifest.requiredPermissions.launchProcess.schemes, []);
  assert.deepEqual(manifest.requiredPermissions.launchProcess.extensions, [RUN_FILE_EXTENSION]);
});

test('the panel entry the code and the page refer to exists', () => {
  assert.deepEqual(manifest.entrypoints.map((entry) => entry.id), ['localsrPanel']);
  assert.ok(fileExists(manifest.main));
  const html = fs.readFileSync(path.join(root, manifest.main), 'utf8');
  for (const id of ['choice', 'recipe-name', 'placement', 'start', 'stop', 'bar', 'status', 'problems']) {
    assert.ok(html.includes(`id="${id}"`), id);
  }
  const code = fs.readFileSync(path.join(root, 'index.js'), 'utf8');
  for (const [, id] of code.matchAll(/\$\('([a-z-]+)'\)/g)) assert.ok(html.includes(`id="${id}"`), `index.js uses #${id}`);
});

test('the checker catches the mistakes it is there for', () => {
  const bad = (change) => {
    const copy = JSON.parse(JSON.stringify(manifest));
    change(copy);
    return validateManifest(copy, { fileExists, openPathExtensions: [RUN_FILE_EXTENSION] });
  };
  assert.match(bad((m) => { m.manifestVersion = 4; }).join(), /manifestVersion/);
  assert.match(bad((m) => { m.host.minVersion = '22.0.0'; }).join(), /minVersion/);
  assert.match(bad((m) => { m.main = 'nothing.html'; }).join(), /main/);
  assert.match(bad((m) => { m.entrypoints.push({ ...m.entrypoints[0] }); }).join(), /unique/);
  assert.match(bad((m) => { m.requiredPermissions.launchProcess.extensions = []; }).join(), /openPath opens/);
  assert.match(bad((m) => { m.requiredPermissions.shell = true; }).join(), /unknown permission/);
  assert.match(bad((m) => { m.icons[0].path = 'icons/none.png'; }).join(), /does not exist/);
  const withoutRetina = validateManifest(manifest, { fileExists: (name) => fileExists(name) && !name.includes('@2x'), openPathExtensions: [RUN_FILE_EXTENSION] });
  assert.match(withoutRetina.join(), /@2x file is missing/);
});

test('every module the code requires is one UXP provides or one of ours', () => {
  const provided = new Set(['photoshop', 'uxp', 'os', 'fs']);
  const files = [path.join(root, 'index.js'), ...fs.readdirSync(path.join(root, 'lib')).map((name) => path.join(root, 'lib', name))];
  for (const file of files) {
    const source = fs.readFileSync(file, 'utf8');
    for (const [, name] of source.matchAll(/require\('([^']+)'\)/g)) {
      if (name.startsWith('.')) assert.ok(fs.existsSync(path.resolve(path.dirname(file), name.endsWith('.js') ? name : `${name}.js`)), `${file} requires ${name}`);
      else assert.ok(provided.has(name), `${file} requires ${name}`);
    }
  }
});
