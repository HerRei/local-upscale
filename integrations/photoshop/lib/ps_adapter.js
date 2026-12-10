'use strict';
// The part that speaks to Photoshop and UXP. Kept thin: every decision is made in the
// other modules. `modules` are the objects that UXP's require('photoshop'), require('uxp'),
// require('os') and require('fs') (UXP 7 / Photoshop 24.4+) return, so tests can pass stubs.

const {
  safeFileName,
  toFileUrl,
  samePath,
  plainPath,
  isDirectChild,
  isAllowedOutputImage,
  joinPath,
} = require('./paths');
const { utf8Bytes, decodeUtf8, sha256Hex, constantTimeEqual } = require('./hmac');
const { launchRunFile } = require('./launch');
const { fitPercent, placeDescriptor } = require('./placement');
const { profileFolder, settingsPath, tokenPath, requestsDir } = require('./recipes');
const { parseToken, isValidId } = require('./runfile');

// The environment, where the runtime offers one: on Windows it names the Local AppData folder.
const runtimeEnv = typeof process !== 'undefined' && process && process.env ? process.env : {};

const READ_CHUNK_BYTES = 64 * 1024;
/** A run's exported TIFF copy is removed by a later run once it is this old (one day). */
const STALE_COPY_MS = 24 * 60 * 60 * 1000;

function randomHex(length) {
  if (typeof globalThis === 'undefined' || !globalThis.crypto || typeof globalThis.crypto.getRandomValues !== 'function') {
    throw new Error('Secure random number generation is not available in this runtime.');
  }
  const bytes = new Uint8Array(Math.ceil(length / 2));
  globalThis.crypto.getRandomValues(bytes);
  return Array.from(bytes, (value) => value.toString(16).padStart(2, '0'))
    .join('')
    .slice(0, length);
}

/** Normalize a native path or `file:` URL back to a native path. */
function fromFileUrl(raw) {
  if (typeof raw !== 'string') return '';
  if (!raw.startsWith('file:')) return plainPath(raw);
  let rest = raw.slice('file:'.length);
  if (rest.startsWith('///')) rest = rest.slice(2);
  else if (rest.startsWith('//')) rest = rest.slice(2);
  try {
    rest = decodeURIComponent(rest);
  } catch {
    // Keep undecoded segments if a percent sequence is malformed.
  }
  if (/^\/[A-Za-z]:\//.test(rest)) rest = rest.slice(1);
  return plainPath(rest);
}

/**
 * On macOS, `/var`, `/tmp`, and `/etc` are SIP-protected root symlinks to `/private/...`.
 * Mapping only those OS-managed root aliases lets `verifyCleanDirChain` walk the ORIGINAL
 * path's ancestor chain with `fs.lstat` (no undocumented `fs.realpath`) and reject every
 * user-controlled symlink component.
 */
function normalizeOsRootAlias(path, platform) {
  const plain = plainPath(String(path || ''));
  if (platform !== 'darwin') return plain;
  for (const [alias, real] of [
    ['/var', '/private/var'],
    ['/tmp', '/private/tmp'],
    ['/etc', '/private/etc'],
  ]) {
    if (plain === alias || plain.startsWith(`${alias}/`)) {
      return `${real}${plain.slice(alias.length)}`;
    }
  }
  return plain;
}

/** Exact-case lookup key (normalizing `\\?\`, macOS SIP root aliases, NFC, separators, and drive letter). */
function dirKey(path) {
  let text = plainPath(String(path || '')).replace(/\\/g, '/').replace(/\/+/g, '/');
  if (text.length > 1 && !/^[A-Za-z]:\/$/.test(text)) {
    text = text.replace(/\/+$/, '');
  }
  if (/^[A-Za-z]:/.test(text)) {
    text = text[0].toUpperCase() + text.slice(1);
  } else {
    text = normalizeOsRootAlias(text, 'darwin');
  }
  return text.normalize('NFC');
}

function leafNameOf(path) {
  const slashed = plainPath(String(path || '')).replace(/\\/g, '/');
  const index = slashed.lastIndexOf('/');
  return index >= 0 ? slashed.slice(index + 1) : slashed;
}

/** Every ancestor prefix of an absolute path from its root down to the path itself. */
function ancestorPrefixes(targetPath) {
  const plain = plainPath(targetPath);
  const winDrive = /^([A-Za-z]:)[\\/](.*)$/.exec(plain);
  if (winDrive) {
    const root = `${winDrive[1]}\\`;
    const parts = winDrive[2].split(/[\\/]+/).filter(Boolean);
    const out = [root];
    let current = winDrive[1];
    for (const part of parts) {
      if (part === '.' || part === '..') {
        throw new Error(`Invalid path component rejected in ${plain}`);
      }
      current = `${current}\\${part}`;
      out.push(current);
    }
    return out;
  }
  if (plain.startsWith('/')) {
    const parts = plain.split('/').filter(Boolean);
    const out = ['/'];
    let current = '';
    for (const part of parts) {
      if (part === '.' || part === '..') {
        throw new Error(`Invalid path component rejected in ${plain}`);
      }
      current = `${current}/${part}`;
      out.push(current);
    }
    return out;
  }
  throw new Error(`Non-absolute path rejected: ${plain}`);
}

function isNonZeroIdentity(stat) {
  return Boolean(
    stat &&
      typeof stat.dev === 'number' &&
      typeof stat.ino === 'number' &&
      Number.isFinite(stat.dev) &&
      Number.isFinite(stat.ino) &&
      (stat.dev !== 0 || stat.ino !== 0),
  );
}

function createAdapter({ photoshop, uxp, os, fs: rawFs = null, env = runtimeEnv }) {
  const localAppData = env.LOCALAPPDATA || '';
  const { app, core, action } = photoshop;
  const localFs = uxp.storage.localFileSystem;
  const uxpFs = rawFs;

  // Captured directory identities for session output folders created by this adapter.
  const sessionOutputDirs = new Map();
  // Verified output files (keyed by exact normalized path) so open/place re-checks identity.
  const verifiedOutputs = new Map();

  const entryAt = (path) => localFs.getEntryWithUrl(toFileUrl(path));
  const modal = (commandName, work) => core.executeAsModal(work, { commandName });

  function requireUxpFs() {
    if (!uxpFs) {
      throw new Error('Photoshop UXP 7 file system APIs (Photoshop 24.4 or newer) are required.');
    }
    return uxpFs;
  }

  async function lstatPath(path) {
    const fsApi = requireUxpFs();
    return fsApi.lstat(toFileUrl(path));
  }

  /**
   * Walk every ancestor prefix of the ORIGINAL path (modulo macOS SIP root aliases) with
   * `fs.lstat`, rejecting any symlink/reparse point or non-directory component without relying on
   * undocumented `fs.realpath`.
   */
  async function verifyCleanDirChain(rawDirPath) {
    const normalizedPath = normalizeOsRootAlias(rawDirPath, os.platform());
    const prefixes = ancestorPrefixes(normalizedPath);
    let leafStat = null;
    for (let i = 0; i < prefixes.length; i += 1) {
      const prefix = prefixes[i];
      const stat = await lstatPath(prefix);
      if (!stat) throw new Error(`Missing directory stat for ${prefix}`);
      if (typeof stat.isSymbolicLink !== 'function' || stat.isSymbolicLink()) {
        throw new Error(`Symbolic link or reparse point rejected at ${prefix}`);
      }
      if (typeof stat.isDirectory !== 'function' || !stat.isDirectory()) {
        throw new Error(`Non-directory ancestor rejected at ${prefix}`);
      }
      leafStat = stat;
    }
    return { normalizedPath, stat: leafStat };
  }

  async function captureOutputDirIdentity(dirPath, folderEntry) {
    if (!uxpFs || typeof uxpFs.lstat !== 'function') {
      return null;
    }
    const { normalizedPath, stat } = await verifyCleanDirChain(dirPath);
    if (!isNonZeroIdentity(stat)) {
      throw new Error('Could not read a valid filesystem identity for the LocalSR output folder.');
    }
    const record = {
      normalizedPath,
      dev: stat.dev,
      ino: stat.ino,
      folderEntry,
    };
    sessionOutputDirs.set(dirKey(dirPath), record);
    sessionOutputDirs.set(dirKey(normalizedPath), record);
    return record;
  }

  /**
   * Verify LocalSR's private `plugin-requests` directory exists and is private.
   * On Unix we NEVER create it with UXP's default umask: LocalSR creates it as `0700` on first
   * launch, and we fail closed unless `typeof stat.mode === 'number' && (stat.mode & 0o077) === 0`.
   */
  async function ensurePrivateRequestsDir() {
    const dirPath = requestsDir(os.platform(), os.homedir(), localAppData);
    if (!dirPath) throw new Error('LocalSR’s profile folder is not available on this platform.');
    const isWin = os.platform() === 'win32';
    requireUxpFs();

    let stat = null;
    try {
      stat = await lstatPath(dirPath);
    } catch {
      stat = null;
    }
    if (!stat) {
      if (!isWin) {
        throw new Error(
          'LocalSR’s private request folder does not exist yet. Open LocalSR once, then try again.',
        );
      }
      const profilePath = profileFolder(os.platform(), os.homedir(), localAppData);
      const profile = await entryAt(profilePath);
      await profile.createFolder('plugin-requests');
      stat = await lstatPath(dirPath);
    }
    if (!stat || typeof stat.isSymbolicLink !== 'function' || stat.isSymbolicLink() || !stat.isDirectory()) {
      throw new Error('LocalSR’s private request folder is not a plain local directory.');
    }
    if (!isWin && (typeof stat.mode !== 'number' || (stat.mode & 0o077) !== 0)) {
      throw new Error('LocalSR’s private request folder is not private to your account.');
    }
    await verifyCleanDirChain(dirPath);
    return dirPath;
  }

  async function writeExclusivePrivateFile(filePath, text) {
    const fsApi = requireUxpFs();
    const bytes = utf8Bytes(text);
    const buffer = bytes.buffer.slice(bytes.byteOffset, bytes.byteOffset + bytes.byteLength);
    const url = toFileUrl(filePath);
    const fd = await fsApi.open(url, 'wx', 0o600);
    try {
      let written = 0;
      while (written < bytes.byteLength) {
        const result = await fsApi.write(fd, buffer, written, bytes.byteLength - written, -1);
        const step = typeof result === 'number' ? result : result && result.bytesWritten;
        if (!step || step <= 0) {
          throw new Error('Short write while saving private LocalSR request.');
        }
        written += step;
      }
    } catch (error) {
      try {
        await fsApi.close(fd);
      } catch {
        // Ignore close error on cleanup path.
      }
      try {
        if (typeof fsApi.unlink === 'function') await fsApi.unlink(url);
      } catch {
        // Best-effort cleanup of partial file.
      }
      throw error;
    }
    await fsApi.close(fd);
  }

  async function readBoundedText(path, maxBytes) {
    const fsApi = requireUxpFs();
    const url = toFileUrl(path);
    const stat = await fsApi.lstat(url);
    if (!stat || typeof stat.isSymbolicLink !== 'function' || stat.isSymbolicLink() || !stat.isFile()) {
      return null;
    }
    if (typeof stat.size === 'number' && stat.size > maxBytes) {
      return null;
    }
    const fd = await fsApi.open(url, 'r');
    try {
      const chunks = [];
      let total = 0;
      const limit = maxBytes + 1;
      while (total < limit) {
        const want = Math.min(READ_CHUNK_BYTES, limit - total);
        const chunkBuf = new ArrayBuffer(want);
        const res = await fsApi.read(fd, chunkBuf, 0, want, -1);
        const bytesRead = typeof res === 'number' ? res : res && res.bytesRead;
        if (!bytesRead || bytesRead <= 0) break;
        total += bytesRead;
        if (total > maxBytes) return null;
        chunks.push(new Uint8Array(chunkBuf, 0, bytesRead));
      }
      const combined = new Uint8Array(total);
      let offset = 0;
      for (const chunk of chunks) {
        combined.set(chunk, offset);
        offset += chunk.byteLength;
      }
      return decodeUtf8(combined);
    } finally {
      await fsApi.close(fd);
    }
  }

  async function readBinaryFileForHash(entry, candidatePath) {
    const binaryFormat = uxp && uxp.storage && uxp.storage.formats && uxp.storage.formats.binary;
    if (entry && typeof entry.read === 'function' && binaryFormat !== undefined) {
      const data = await entry.read({ format: binaryFormat });
      if (data instanceof Uint8Array) return data;
      if (data instanceof ArrayBuffer) return new Uint8Array(data);
      if (ArrayBuffer.isView(data)) {
        return new Uint8Array(data.buffer, data.byteOffset, data.byteLength);
      }
    }
    if (uxpFs && typeof uxpFs.open === 'function' && typeof uxpFs.read === 'function' && typeof uxpFs.close === 'function') {
      const fd = await uxpFs.open(toFileUrl(candidatePath), 'r');
      try {
        const chunks = [];
        let total = 0;
        for (;;) {
          const chunkBuf = new ArrayBuffer(READ_CHUNK_BYTES);
          const res = await uxpFs.read(fd, chunkBuf, 0, READ_CHUNK_BYTES, -1);
          const bytesRead = typeof res === 'number' ? res : res && res.bytesRead;
          if (!bytesRead || bytesRead <= 0) break;
          chunks.push(new Uint8Array(chunkBuf, 0, bytesRead));
          total += bytesRead;
        }
        const combined = new Uint8Array(total);
        let offset = 0;
        for (const chunk of chunks) {
          combined.set(chunk, offset);
          offset += chunk.byteLength;
        }
        return combined;
      } finally {
        await uxpFs.close(fd);
      }
    }
    return null;
  }

  async function verifyOutputEntry(path, expectedDir, expectedSha256 = null) {
    if (!isDirectChild(expectedDir, path) || !isAllowedOutputImage(path)) return null;
    if (!uxpFs || typeof uxpFs.lstat !== 'function') {
      return null;
    }
    if (expectedSha256 !== null && (typeof expectedSha256 !== 'string' || !/^[0-9a-f]{64}$/.test(expectedSha256))) {
      return null;
    }
    try {
      const captured = sessionOutputDirs.get(dirKey(expectedDir)) || null;
      const { normalizedPath: liveDirPath, stat: liveDirStat } = await verifyCleanDirChain(expectedDir);
      if (!isNonZeroIdentity(liveDirStat)) {
        return null;
      }
      if (captured) {
        if (!samePath(liveDirPath, captured.normalizedPath)) return null;
        if (liveDirStat.dev !== captured.dev || liveDirStat.ino !== captured.ino) {
          return null;
        }
      }
      const leaf = leafNameOf(path);
      const candidatePath = joinPath(liveDirPath, leaf);
      const fileStat = await lstatPath(candidatePath);
      if (
        !fileStat ||
        typeof fileStat.isSymbolicLink !== 'function' ||
        fileStat.isSymbolicLink() ||
        typeof fileStat.isFile !== 'function' ||
        !fileStat.isFile()
      ) {
        return null;
      }
      // Fail closed when identity or link-count metadata is absent, zero, or multi-linked.
      if (!isNonZeroIdentity(fileStat) || typeof fileStat.nlink !== 'number' || fileStat.nlink !== 1) {
        return null;
      }
      let entry;
      if (captured && captured.folderEntry && typeof captured.folderEntry.getEntry === 'function') {
        entry = await captured.folderEntry.getEntry(leaf);
      } else {
        entry = await entryAt(candidatePath);
      }
      if (!entry || !entry.isFile || entry.isFolder || entry.isSymbolicLink === true) return null;
      if (typeof entry.nativePath === 'string') {
        const entryNormalized = normalizeOsRootAlias(entry.nativePath, os.platform());
        if (!isDirectChild(liveDirPath, entryNormalized) || leafNameOf(entryNormalized) !== leaf) {
          return null;
        }
      }
      if (expectedSha256 !== null) {
        const bytes = await readBinaryFileForHash(entry, candidatePath);
        if (!bytes || !constantTimeEqual(sha256Hex(bytes), expectedSha256)) {
          return null;
        }
      }
      const verified = {
        entry,
        expectedDir,
        expectedSha256,
        dirDev: liveDirStat.dev,
        dirIno: liveDirStat.ino,
        dev: fileStat.dev,
        ino: fileStat.ino,
      };
      verifiedOutputs.set(dirKey(path), verified);
      return verified;
    } catch {
      return null;
    }
  }

  async function resolveResultForOpen(path) {
    const previous = verifiedOutputs.get(dirKey(path));
    if (!previous) {
      if (uxpFs && typeof uxpFs.lstat === 'function') {
        throw new Error('The LocalSR output file was not verified before opening.');
      }
      return entryAt(path);
    }
    const fresh = await verifyOutputEntry(path, previous.expectedDir, previous.expectedSha256);
    if (!fresh) {
      throw new Error('The LocalSR output file changed or failed verification before opening.');
    }
    if (
      fresh.dirDev !== previous.dirDev ||
      fresh.dirIno !== previous.dirIno ||
      fresh.dev !== previous.dev ||
      fresh.ino !== previous.ino
    ) {
      throw new Error('The LocalSR output file was replaced before opening.');
    }
    return fresh.entry;
  }

  return {
    platform: () => os.platform(),
    randomHex,

    /** The saved recipe names' source text, or null when the settings file is not there. */
    async readSettingsText() {
      const path = settingsPath(os.platform(), os.homedir(), localAppData);
      if (!path) return null;
      try {
        const entry = await entryAt(path);
        return await entry.read();
      } catch {
        return null;
      }
    },

    /** LocalSR's plugin token, or null when LocalSR has not made one (or it is unreadable). */
    async readToken() {
      const path = tokenPath(os.platform(), os.homedir(), localAppData);
      if (!path) return null;
      try {
        const entry = await entryAt(path);
        return parseToken(await entry.read());
      } catch {
        return null;
      }
    },

    hasDocument: () => Boolean(app.activeDocument),

    canvasSize() {
      const doc = app.activeDocument;
      return { width: Number(doc.width), height: Number(doc.height) };
    },

    async createSessionFolder() {
      const temporary = await localFs.getTemporaryFolder();
      const folder = await temporary.createFolder(`localsr-${randomHex(24)}`);
      const results = await folder.createFolder('results');
      await captureOutputDirIdentity(results.nativePath, results);
      return { path: folder.nativePath, outputDir: results.nativePath };
    },

    /** The active document as a flattened TIFF copy; the document itself is not changed. */
    async exportDocument(folderPath) {
      const doc = app.activeDocument;
      const folder = await entryAt(folderPath);
      const file = await folder.createFile(`${safeFileName(doc.name || doc.title)}.tif`, { overwrite: true });
      await modal('Export for LocalSR', async () => {
        await doc.saveAs.tiff(file, { embedColorProfile: true, layers: false }, true);
      });
      return { path: file.nativePath, width: Number(doc.width), height: Number(doc.height) };
    },

    async writeText(path, text) {
      const slash = Math.max(path.lastIndexOf('/'), path.lastIndexOf('\\'));
      const folder = await entryAt(path.slice(0, slash));
      const file = await folder.createFile(path.slice(slash + 1), { overwrite: true });
      await file.write(text);
    },

    /** Stores an authenticated one-use request exclusively (`0600`) in LocalSR's private storage. */
    async writePrivateRequest(requestId, text) {
      if (!isValidId(requestId)) throw new Error('The request reference identifier is invalid.');
      const dirPath = await ensurePrivateRequestsDir();
      const filePath = joinPath(dirPath, `${requestId}.json`);
      await writeExclusivePrivateFile(filePath, text);
    },

    /** Deletes a private one-use request; true when it is gone. */
    async removePrivateRequest(requestId) {
      if (!isValidId(requestId)) return true;
      const dirPath = requestsDir(os.platform(), os.homedir(), localAppData);
      if (!dirPath) return true;
      const path = joinPath(dirPath, `${requestId}.json`);
      if (uxpFs && typeof uxpFs.unlink === 'function') {
        try {
          await uxpFs.unlink(toFileUrl(path));
          return true;
        } catch (error) {
          if (error && error.code === 'ENOENT') return true;
        }
      }
      let entry;
      try {
        entry = await entryAt(path);
      } catch {
        return true;
      }
      try {
        await entry.delete();
        return true;
      } catch {
        return false;
      }
    },

    /** The text of a file LocalSR writes, bounded strictly to `maxBytes` during read, or null. */
    async readText(path, maxBytes) {
      try {
        if (maxBytes !== undefined) {
          return await readBoundedText(path, maxBytes);
        }
        const entry = await entryAt(path);
        return await entry.read();
      } catch {
        return null;
      }
    },

    /** Verifies `path` is a plain regular non-symlink, non-hardlinked image inside `expectedDir`
     * matching `expectedSha256` when supplied. */
    async verifyOutputFile(path, expectedDir, expectedSha256 = null) {
      return (await verifyOutputEntry(path, expectedDir, expectedSha256)) !== null;
    },

    launch: (runFilePath) => launchRunFile(uxp.shell, runFilePath),

    async openResult(path) {
      await modal('Open the LocalSR result', async () => {
        const entry = await resolveResultForOpen(path);
        await app.open(entry);
      });
    },

    /** The result as a smart-object layer in the active document, scaled to fit its canvas. */
    async placeResult(path) {
      const doc = app.activeDocument;
      await modal('Place the LocalSR result', async () => {
        const entry = await resolveResultForOpen(path);
        const token = localFs.createSessionToken(entry);
        await action.batchPlay([placeDescriptor(token)], {});
        const layer = doc.activeLayers && doc.activeLayers[0];
        if (layer && layer.bounds) {
          const bounds = layer.bounds;
          const percent = fitPercent(
            { width: Number(doc.width), height: Number(doc.height) },
            { width: Number(bounds.right) - Number(bounds.left), height: Number(bounds.bottom) - Number(bounds.top) },
          );
          if (Math.abs(percent - 100) > 0.01) await layer.scale(percent, percent);
        }
      });
    },

    async cleanup(paths) {
      for (const path of paths) {
        try {
          const entry = await entryAt(path);
          await entry.delete();
        } catch {
          // The file is already gone or still in use; either way nothing depends on it.
        }
      }
    },

    /** Deletes the request; false when it is still there. */
    async removeRequest(path) {
      let entry;
      try {
        entry = await entryAt(path);
      } catch {
        return true;
      }
      try {
        await entry.delete();
        return true;
      } catch {
        return false;
      }
    },

    /** Requests that earlier runs had to leave in private storage or session folders, once old. */
    async removeStaleRequests(olderThanMs) {
      try {
        const dirPath = requestsDir(os.platform(), os.homedir(), localAppData);
        if (dirPath) {
          const privateDir = await entryAt(dirPath);
          for (const entry of await privateDir.getEntries()) {
            if (entry.isFolder || !/^[0-9a-f]{32}\.json$/.test(entry.name)) continue;
            const { dateModified } = await entry.getMetadata();
            if (Date.now() - new Date(dateModified).getTime() > olderThanMs) await entry.delete();
          }
        }
      } catch {
        // Private requests folder may not exist yet.
      }
      try {
        const temporary = await localFs.getTemporaryFolder();
        for (const folder of await temporary.getEntries()) {
          if (!folder.isFolder || !folder.name.startsWith('localsr-')) continue;
          for (const entry of await folder.getEntries()) {
            // The exported copy stays after a run LocalSR never answered, in case a slow LocalSR
            // still opens it, and goes after a day. `results/` is never touched: after "Stopped
            // waiting" LocalSR may still write the only copy of a result there.
            const limit =
              entry.isFolder
                ? null
                : entry.name === 'request.localsr-run'
                  ? olderThanMs
                  : /\.tiff?$/i.test(entry.name)
                    ? STALE_COPY_MS
                    : null;
            if (limit === null) continue;
            const { dateModified } = await entry.getMetadata();
            if (Date.now() - new Date(dateModified).getTime() > limit) await entry.delete();
          }
        }
      } catch {
        // A folder that cannot be read is left as it is; the next run tries again.
      }
    },

    sleep: (ms) => new Promise((resolve) => setTimeout(resolve, ms)),
    now: () => Date.now(),
  };
}

module.exports = { createAdapter, fromFileUrl };
