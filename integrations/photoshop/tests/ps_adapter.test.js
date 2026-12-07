'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const nodeFs = require('node:fs');
const nodeOs = require('node:os');
const nodePath = require('node:path');
const { createAdapter, fromFileUrl } = require('../lib/ps_adapter');

/** UXP-7-compatible `require('fs')` shim backed by real Node `fs` on disk (no undocumented `realpath`). */
function realUxpFs() {
  return {
    lstat: async (url) => nodeFs.promises.lstat(fromFileUrl(url)),
    unlink: async (url) => nodeFs.promises.unlink(fromFileUrl(url)),
    open: async (url, flags, mode) =>
      new Promise((resolve, reject) => {
        nodeFs.open(fromFileUrl(url), flags, mode, (err, fd) => (err ? reject(err) : resolve(fd)));
      }),
    read: async (fd, arrayBuffer, offset, length, position) =>
      new Promise((resolve, reject) => {
        const view = new Uint8Array(arrayBuffer);
        nodeFs.read(fd, view, offset, length, position < 0 ? null : position, (err, bytesRead) =>
          err ? reject(err) : resolve({ bytesRead, buffer: arrayBuffer }),
        );
      }),
    write: async (fd, arrayBuffer, offset, length, position) =>
      new Promise((resolve, reject) => {
        const view = new Uint8Array(arrayBuffer);
        nodeFs.write(fd, view, offset, length, position < 0 ? null : position, (err, bytesWritten) =>
          err ? reject(err) : resolve({ bytesWritten, buffer: arrayBuffer }),
        );
      }),
    close: async (fd) =>
      new Promise((resolve, reject) => {
        nodeFs.close(fd, (err) => (err ? reject(err) : resolve(0)));
      }),
  };
}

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

test('old requests and day-old TIFF copies in earlier session folders are removed; results, new files and other folders are left', async () => {
  const deleted = [];
  const day = 24 * 60 * 60000;
  const file = (name, age, where = '') => ({ name, isFolder: false, getMetadata: async () => ({ dateModified: new Date(Date.now() - age) }), delete: async () => deleted.push(where + name) });
  const folder = (name, entries) => ({ name, isFolder: true, getEntries: async () => entries, delete: async () => deleted.push(name + '/') });
  const temp = folder('tmp', [
    folder('localsr-old', [file('request.localsr-run', 11 * 60000), file('Holiday.tif', 11 * 60000)]),
    folder('localsr-new', [file('request.localsr-run', 60000)]),
    folder('localsr-day', [
      file('Portrait.tif', day + 60000, 'day/'),
      file('Scan.TIFF', day + 60000, 'day/'),
      file('notes.txt', 2 * day, 'day/'),
      folder('results', [file('Portrait_LocalSR.tif', 2 * day, 'day/results/')]),
    ]),
    folder('other', [file('request.localsr-run', 60 * 60000), file('Mine.tif', 2 * day)]),
  ]);
  const adapter = createAdapter({
    photoshop: { app: {}, core: {}, action: {} },
    uxp: { shell: {}, storage: { localFileSystem: { getTemporaryFolder: async () => temp } } },
    os: { platform: () => 'darwin', homedir: () => '/Users/me' },
  });
  await adapter.removeStaleRequests(10 * 60000);
  // An 11-minute-old copy stays (a slow LocalSR may still open it); a day-old one goes. The
  // result in `results/`, other files and other folders are never touched.
  assert.deepEqual(deleted, ['request.localsr-run', 'day/Portrait.tif', 'day/Scan.TIFF']);
});

test('verifyOutputFile rejects symlinks (even without Entry.isSymbolicLink), hardlinks, replaced dirs, folders, and non-images', async () => {
  const root = nodeFs.realpathSync(nodeFs.mkdtempSync(nodePath.join(nodeOs.tmpdir(), 'localsr-ps-')));
  try {
    const outDir = nodePath.join(root, 'out');
    nodeFs.mkdirSync(outDir);
    const good = nodePath.join(outDir, 'good.png');
    nodeFs.writeFileSync(good, 'png');
    const outside = nodePath.join(root, 'secret.png');
    nodeFs.writeFileSync(outside, 'secret');
    const link = nodePath.join(outDir, 'link.png');
    nodeFs.symlinkSync(outside, link);
    const hardSrc = nodePath.join(root, 'hard.png');
    nodeFs.writeFileSync(hardSrc, 'hard');
    const hardLink = nodePath.join(outDir, 'hardlink.png');
    nodeFs.linkSync(hardSrc, hardLink);
    const subDir = nodePath.join(outDir, 'dir.png');
    nodeFs.mkdirSync(subDir);

    const makeEntry = (p) => {
      const st = nodeFs.statSync(p);
      // Intentionally omit `isSymbolicLink` (Adobe's Entry API does not document it).
      return {
        nativePath: p,
        isFile: st.isFile(),
        isFolder: st.isDirectory(),
        getEntry: async (leaf) => makeEntry(nodePath.join(p, leaf)),
        createFolder: async (name) => {
          const child = nodePath.join(p, name);
          nodeFs.mkdirSync(child);
          return makeEntry(child);
        },
      };
    };
    const photoshop = {
      app: { activeDocument: null, open: async () => {} },
      core: { executeAsModal: async (work) => work() },
      action: { batchPlay: async () => {} },
    };
    const uxp = {
      shell: { openPath: async () => '' },
      storage: {
        localFileSystem: {
          getTemporaryFolder: async () => makeEntry(root),
          getEntryWithUrl: async (url) => makeEntry(fromFileUrl(url)),
          createSessionToken: (e) => `token:${e.nativePath}`,
        },
      },
    };
    const adapter = createAdapter({
      photoshop,
      uxp,
      os: { platform: () => process.platform, homedir: () => root },
      fs: realUxpFs(),
    });

    const { sha256Hex } = require('../lib/hmac');
    const goodSha = sha256Hex(nodeFs.readFileSync(good));
    assert.equal(await adapter.verifyOutputFile(good, outDir, goodSha), true);
    assert.equal(await adapter.verifyOutputFile(good, outDir, '0'.repeat(64)), false);
    assert.equal(await adapter.verifyOutputFile(good, outDir), true);
    assert.equal(await adapter.verifyOutputFile(link, outDir), false);
    assert.equal(await adapter.verifyOutputFile(hardLink, outDir), false);
    assert.equal(await adapter.verifyOutputFile(subDir, outDir), false);
    assert.equal(await adapter.verifyOutputFile(nodePath.join(outDir, 'script.sh'), outDir), false);
    assert.equal(await adapter.verifyOutputFile(outside, outDir), false);

    // Symlinked ancestor in the ORIGINAL directory path is rejected (walking original components).
    const aliasDir = nodePath.join(root, 'alias-out');
    nodeFs.symlinkSync(outDir, aliasDir);
    assert.equal(await adapter.verifyOutputFile(nodePath.join(aliasDir, 'good.png'), aliasDir), false);

    // Directory replacement after `createSessionFolder()` is detected via captured directory identity.
    const session = await adapter.createSessionFolder();
    const resultInSession = nodePath.join(session.outputDir, 'ok.png');
    nodeFs.writeFileSync(resultInSession, 'ok');
    assert.equal(await adapter.verifyOutputFile(resultInSession, session.outputDir), true);

    const moved = `${session.outputDir}-old`;
    nodeFs.renameSync(session.outputDir, moved);
    nodeFs.mkdirSync(session.outputDir);
    nodeFs.writeFileSync(resultInSession, 'spoofed');
    assert.equal(await adapter.verifyOutputFile(resultInSession, session.outputDir), false);

    // openResult re-verifies INSIDE executeAsModal and rejects a file replaced right before modal entry.
    const session2 = await adapter.createSessionFolder();
    const result2 = nodePath.join(session2.outputDir, 'ok2.png');
    nodeFs.writeFileSync(result2, 'ok2');
    assert.equal(await adapter.verifyOutputFile(result2, session2.outputDir), true);
    let modalEntered = false;
    photoshop.core.executeAsModal = async (work) => {
      modalEntered = true;
      const alt = nodePath.join(session2.outputDir, 'alt.png');
      nodeFs.writeFileSync(alt, 'swapped-right-before-modal');
      nodeFs.renameSync(alt, result2);
      return work();
    };
    await assert.rejects(() => adapter.openResult(result2), /replaced|verification/);
    assert.equal(modalEntered, true);
  } finally {
    nodeFs.rmSync(root, { recursive: true, force: true });
  }
});

test('ps_adapter fails closed when lstat omits dev/ino, nlink, or Unix mode', async () => {
  const root = nodeFs.realpathSync(nodeFs.mkdtempSync(nodePath.join(nodeOs.tmpdir(), 'localsr-ps-meta-')));
  try {
    const outDir = nodePath.join(root, 'out');
    nodeFs.mkdirSync(outDir);
    const photo = nodePath.join(outDir, 'good.png');
    nodeFs.writeFileSync(photo, 'png');
    const makeEntry = (p) => ({ nativePath: p, isFile: true, isFolder: false });
    const base = {
      photoshop: { app: {}, core: { executeAsModal: async (w) => w() }, action: {} },
      uxp: { shell: {}, storage: { localFileSystem: { getEntryWithUrl: async (u) => makeEntry(fromFileUrl(u)) } } },
      os: { platform: () => 'darwin', homedir: () => root },
    };

    // Missing/zero dev+ino on output file -> rejected.
    const zeroIdAdapter = createAdapter({
      ...base,
      fs: {
        lstat: async (url) => {
          const st = await nodeFs.promises.lstat(fromFileUrl(url));
          if (fromFileUrl(url) === photo) {
            return { isSymbolicLink: () => false, isFile: () => true, isDirectory: () => false, dev: 0, ino: 0, nlink: 1 };
          }
          return st;
        },
      },
    });
    assert.equal(await zeroIdAdapter.verifyOutputFile(photo, outDir), false);

    // Missing nlink on output file -> rejected.
    const noNlinkAdapter = createAdapter({
      ...base,
      fs: {
        lstat: async (url) => {
          const st = await nodeFs.promises.lstat(fromFileUrl(url));
          if (fromFileUrl(url) === photo) {
            return { isSymbolicLink: () => false, isFile: () => true, isDirectory: () => false, dev: st.dev, ino: st.ino };
          }
          return st;
        },
      },
    });
    assert.equal(await noNlinkAdapter.verifyOutputFile(photo, outDir), false);

    // Missing Unix `mode` on plugin-requests dir -> rejected.
    const reqDir = nodePath.join(root, 'Library', 'Application Support', 'LocalSR', 'next', 'plugin-requests');
    nodeFs.mkdirSync(reqDir, { recursive: true, mode: 0o700 });
    const noModeAdapter = createAdapter({
      ...base,
      fs: {
        ...realUxpFs(),
        lstat: async (url) => {
          const st = await nodeFs.promises.lstat(fromFileUrl(url));
          if (fromFileUrl(url) === reqDir) {
            return { isSymbolicLink: () => false, isDirectory: () => true, isFile: () => false, dev: st.dev, ino: st.ino };
          }
          return st;
        },
      },
    });
    await assert.rejects(
      () => noModeAdapter.writePrivateRequest('0123456789abcdef0123456789abcdef', '{"version":1}'),
      /not private/,
    );
  } finally {
    nodeFs.rmSync(root, { recursive: true, force: true });
  }
});

test('readText enforces maxBytes during fd reads and writePrivateRequest requires 0700 dir and writes 0600 exclusively', async () => {
  const root = nodeFs.realpathSync(nodeFs.mkdtempSync(nodePath.join(nodeOs.tmpdir(), 'localsr-ps-priv-')));
  try {
    const adapter = createAdapter({
      photoshop: { app: {}, core: {}, action: {} },
      uxp: { shell: {}, storage: { localFileSystem: {} } },
      os: { platform: () => 'darwin', homedir: () => root },
      fs: realUxpFs(),
    });

    // 1. Bounded read rejects files > maxBytes and reads files <= maxBytes.
    const reportPath = nodePath.join(root, 'progress.localsr-result.json');
    nodeFs.writeFileSync(reportPath, 'a'.repeat(100));
    assert.equal(await adapter.readText(reportPath, 100), 'a'.repeat(100));
    assert.equal(await adapter.readText(reportPath, 99), null);

    // 2. Missing plugin-requests dir on Unix refuses (never creates with default umask).
    const reqId = '0123456789abcdef0123456789abcdef';
    await assert.rejects(() => adapter.writePrivateRequest(reqId, '{"version":1}'), /Open LocalSR once/);

    // 3. Group/world-readable plugin-requests dir on Unix refuses.
    const reqDir = nodePath.join(root, 'Library', 'Application Support', 'LocalSR', 'next', 'plugin-requests');
    nodeFs.mkdirSync(reqDir, { recursive: true, mode: 0o755 });
    nodeFs.chmodSync(reqDir, 0o755);
    await assert.rejects(() => adapter.writePrivateRequest(reqId, '{"version":1}'), /not private/);

    // 4. With 0700 dir, writePrivateRequest creates 0600 file exclusively and refuses reuse.
    nodeFs.chmodSync(reqDir, 0o700);
    await adapter.writePrivateRequest(reqId, '{"version":1}');
    const writtenPath = nodePath.join(reqDir, `${reqId}.json`);
    const st = nodeFs.lstatSync(writtenPath);
    assert.equal(st.mode & 0o777, 0o600);
    assert.equal(nodeFs.readFileSync(writtenPath, 'utf8'), '{"version":1}');
    await assert.rejects(() => adapter.writePrivateRequest(reqId, '{"version":1}'));
  } finally {
    nodeFs.rmSync(root, { recursive: true, force: true });
  }
});

test('verifyOutputFile and openResult accept macOS canonical /private/... output paths when session folder uses /var or /tmp', async () => {
  const uncanonBase = process.platform === 'darwin' ? '/tmp' : nodeOs.tmpdir();
  const uncanonRoot = nodeFs.mkdtempSync(nodePath.join(uncanonBase, 'localsr-ps-alias-'));
  const canonRoot = nodeFs.realpathSync(uncanonRoot);
  try {
    const makeEntry = (p) => {
      const st = nodeFs.statSync(p);
      return {
        nativePath: p,
        isFile: st.isFile(),
        isFolder: st.isDirectory(),
        getEntry: async (leaf) => makeEntry(nodePath.join(p, leaf)),
        createFolder: async (name) => {
          const child = nodePath.join(p, name);
          nodeFs.mkdirSync(child);
          return makeEntry(child);
        },
      };
    };
    const opened = [];
    const adapter = createAdapter({
      photoshop: {
        app: { activeDocument: null, open: async (e) => opened.push(e.nativePath) },
        core: { executeAsModal: async (w) => w() },
        action: { batchPlay: async () => {} },
      },
      uxp: {
        shell: { openPath: async () => '' },
        storage: {
          localFileSystem: {
            getTemporaryFolder: async () => makeEntry(uncanonRoot),
            getEntryWithUrl: async (url) => makeEntry(fromFileUrl(url)),
          },
        },
      },
      os: { platform: () => process.platform, homedir: () => canonRoot },
      fs: realUxpFs(),
    });
    const session = await adapter.createSessionFolder();
    const canonicalOutputDir = nodeFs.realpathSync(session.outputDir);
    const canonicalResult = nodePath.join(canonicalOutputDir, 'Holiday_localsr_4x.png');
    nodeFs.writeFileSync(canonicalResult, 'png-bytes');
    const { sha256Hex } = require('../lib/hmac');
    const sha = sha256Hex(nodeFs.readFileSync(canonicalResult));
    assert.equal(await adapter.verifyOutputFile(canonicalResult, session.outputDir, sha), true);
    await adapter.openResult(canonicalResult);
    assert.equal(opened.length, 1);
  } finally {
    nodeFs.rmSync(canonRoot, { recursive: true, force: true });
  }
});
