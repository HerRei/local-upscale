'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const { createAdapter } = require('../lib/ps_adapter');

function stubs() {
  const calls = [];
  const entries = new Map();
  const entry = (nativePath, content = '') => ({
    nativePath,
    read: async () => content,
    write: async (text) => calls.push(['write', nativePath, text]),
    delete: async () => calls.push(['delete', nativePath]),
    createFile: async (name) => entry(`${nativePath}/${name}`),
    createFolder: async (name) => entry(`${nativePath}/${name}`),
  });
  const doc = {
    name: 'Holiday: 1.psd',
    width: 4000,
    height: 3000,
    saveAs: { tiff: async (...args) => calls.push(['saveAs.tiff', args[0].nativePath, args[1], args[2]]) },
    activeLayers: [{ bounds: { left: 0, top: 0, right: 8000, bottom: 6000 }, scale: async (...args) => calls.push(['scale', ...args]) }],
  };
  const photoshop = {
    app: { activeDocument: doc, open: async (e) => calls.push(['open', e.nativePath]) },
    core: { executeAsModal: async (work, options) => (calls.push(['modal', options.commandName]), work()) },
    action: { batchPlay: async (descriptors) => calls.push(['batchPlay', descriptors[0]._obj]) },
  };
  const uxp = {
    shell: { openPath: async (...args) => (calls.push(['openPath', ...args]), '') },
    storage: {
      localFileSystem: {
        getTemporaryFolder: async () => entry('/tmp'),
        getEntryWithUrl: async (url) => (calls.push(['url', url]), entries.get(url) || entry(decodeURI(url.replace('file:', '')), 'text')),
        createSessionToken: (e) => `token:${e.nativePath}`,
      },
    },
  };
  const os = { platform: () => 'darwin', homedir: () => '/Users/me' };
  return { calls, entries, adapter: createAdapter({ photoshop, uxp, os }) };
}

test('the document is saved as a flat TIFF copy inside a modal scope, under a safe name', async () => {
  const { calls, adapter } = stubs();
  const exported = await adapter.exportDocument('/tmp/localsr-x');
  assert.equal(exported.path, '/tmp/localsr-x/Holiday_ 1.tif');
  assert.deepEqual(exported.width, 4000);
  const save = calls.find((call) => call[0] === 'saveAs.tiff');
  assert.deepEqual(save, ['saveAs.tiff', '/tmp/localsr-x/Holiday_ 1.tif', { embedColorProfile: true, layers: false }, true]);
  assert.ok(calls.findIndex((c) => c[0] === 'modal') < calls.findIndex((c) => c[0] === 'saveAs.tiff'));
});

test('a result opens as a document through its file URL', async () => {
  const { calls, adapter } = stubs();
  await adapter.openResult('/tmp/localsr-x/results/a b.png');
  assert.deepEqual(calls.find((c) => c[0] === 'url'), ['url', 'file:/tmp/localsr-x/results/a%20b.png']);
  assert.deepEqual(calls.find((c) => c[0] === 'open'), ['open', '/tmp/localsr-x/results/a b.png']);
});

test('a result placed as a layer is scaled to fit the canvas', async () => {
  const { calls, adapter } = stubs();
  await adapter.placeResult('/tmp/r/a.png');
  assert.ok(calls.some((c) => c[0] === 'batchPlay' && c[1] === 'placeEvent'));
  assert.deepEqual(calls.find((c) => c[0] === 'scale'), ['scale', 50, 50]);
});

test('a missing file reads as null and the recipes read as text', async () => {
  const { adapter } = stubs();
  assert.equal(await adapter.readSettingsText(), 'text');
  const broken = createAdapter({
    photoshop: stubs().adapter && { app: {}, core: {}, action: {} },
    uxp: { shell: {}, storage: { localFileSystem: { getEntryWithUrl: async () => { throw new Error('no such file'); } } } },
    os: { platform: () => 'win32', homedir: () => 'C:\\Users\\me' },
  });
  assert.equal(await broken.readText('C:\\x\\progress.localsr-result.json'), null);
  assert.equal(await broken.readSettingsText(), null);
});

test('the run file is opened through the shell', async () => {
  const { calls, adapter } = stubs();
  const result = await adapter.launch('/tmp/s/request.localsr-run');
  assert.equal(result.ok, true);
  assert.equal(calls.find((c) => c[0] === 'openPath')[1], '/tmp/s/request.localsr-run');
});

test('the plugin token is read from LocalSR\'s profile, and anything else is no token', async () => {
  const token = '0123456789abcdef'.repeat(4);
  const { calls, entries, adapter } = stubs();
  const url = 'file:/Users/me/Library/Application%20Support/LocalSR/next/plugin-token';
  entries.set(url, { read: async () => `${token}\n` });
  assert.equal(await adapter.readToken(), token);
  assert.ok(calls.some((call) => call[0] === 'url' && call[1] === url));
  entries.set(url, { read: async () => 'not a token' });
  assert.equal(await adapter.readToken(), null);
  const missing = createAdapter({
    photoshop: { app: {}, core: {}, action: {} },
    uxp: { shell: {}, storage: { localFileSystem: { getEntryWithUrl: async () => { throw new Error('no such file'); } } } },
    os: { platform: () => 'win32', homedir: () => 'C:\\Users\\me' },
  });
  assert.equal(await missing.readToken(), null);
});

test('the token is looked for in the Local AppData folder the environment names', async () => {
  const urls = [];
  const adapter = createAdapter({
    photoshop: { app: {}, core: {}, action: {} },
    uxp: { shell: {}, storage: { localFileSystem: { getEntryWithUrl: async (url) => { urls.push(url); throw new Error('none'); } } } },
    os: { platform: () => 'win32', homedir: () => 'C:\\Users\\me' },
    env: { LOCALAPPDATA: 'E:\\Local' },
  });
  assert.equal(await adapter.readToken(), null);
  assert.deepEqual(urls, ['file:/E:/Local/LocalSR/next/plugin-token']);
});

test('a request is removed, and a removal that fails says so', async () => {
  const { adapter, calls } = stubs();
  assert.equal(await adapter.removeRequest('/tmp/s/request.localsr-run'), true);
  assert.ok(calls.some((call) => call[0] === 'delete' && call[1] === '/tmp/s/request.localsr-run'));
  const failing = createAdapter({
    photoshop: { app: {}, core: {}, action: {} },
    uxp: { shell: {}, storage: { localFileSystem: { getEntryWithUrl: async () => ({ delete: async () => { throw new Error('busy'); } }) } } },
    os: { platform: () => 'darwin', homedir: () => '/Users/me' },
  });
  assert.equal(await failing.removeRequest('/tmp/s/request.localsr-run'), false);
  const gone = createAdapter({
    photoshop: { app: {}, core: {}, action: {} },
    uxp: { shell: {}, storage: { localFileSystem: { getEntryWithUrl: async () => { throw new Error('no such file'); } } } },
    os: { platform: () => 'darwin', homedir: () => '/Users/me' },
  });
  assert.equal(await gone.removeRequest('/tmp/s/request.localsr-run'), true);
});

test('old requests in earlier session folders are removed, new ones and other folders are left', async () => {
  const deleted = [];
  const file = (name, age) => ({ name, isFolder: false, getMetadata: async () => ({ dateModified: new Date(Date.now() - age) }), delete: async () => deleted.push(name) });
  const folder = (name, entries) => ({ name, isFolder: true, getEntries: async () => entries });
  const temp = folder('tmp', [
    folder('localsr-old', [file('request.localsr-run', 11 * 60000), file('Holiday.tif', 11 * 60000)]),
    folder('localsr-new', [file('request.localsr-run', 60000)]),
    folder('other', [file('request.localsr-run', 60 * 60000)]),
  ]);
  const adapter = createAdapter({
    photoshop: { app: {}, core: {}, action: {} },
    uxp: { shell: {}, storage: { localFileSystem: { getTemporaryFolder: async () => temp } } },
    os: { platform: () => 'darwin', homedir: () => '/Users/me' },
  });
  await adapter.removeStaleRequests(10 * 60000);
  assert.deepEqual(deleted, ['request.localsr-run']);
});

test('verifyOutputFile rejects symlinks, folders, non-images, and escaped native paths', async () => {
  const { entries, adapter } = stubs();
  entries.set('file:/tmp/out/good.png', { isFile: true, isFolder: false, nativePath: '/tmp/out/good.png' });
  entries.set('file:/tmp/out/link.png', { isFile: true, isFolder: false, isSymbolicLink: true, nativePath: '/tmp/out/link.png' });
  entries.set('file:/tmp/out/escaped.png', { isFile: true, isFolder: false, nativePath: '/etc/shadow' });
  entries.set('file:/tmp/out/dir.png', { isFile: false, isFolder: true, nativePath: '/tmp/out/dir.png' });
  assert.equal(await adapter.verifyOutputFile('/tmp/out/good.png', '/tmp/out'), true);
  assert.equal(await adapter.verifyOutputFile('/tmp/out/link.png', '/tmp/out'), false);
  assert.equal(await adapter.verifyOutputFile('/tmp/out/escaped.png', '/tmp/out'), false);
  assert.equal(await adapter.verifyOutputFile('/tmp/out/dir.png', '/tmp/out'), false);
  assert.equal(await adapter.verifyOutputFile('/tmp/out/script.sh', '/tmp/out'), false);
  assert.equal(await adapter.verifyOutputFile('/tmp/other/good.png', '/tmp/out'), false);
});
