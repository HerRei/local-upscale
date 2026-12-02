'use strict';
// The part that speaks to Photoshop and UXP. Kept thin: every decision is made in the
// other modules. `modules` are the objects that UXP's require('photoshop'), require('uxp')
// and require('os') return, so tests can pass stubs.

const { safeFileName, toFileUrl, isDirectChild, isAllowedOutputImage, joinPath } = require('./paths');
const { launchRunFile } = require('./launch');
const { fitPercent, placeDescriptor } = require('./placement');
const { profileFolder, settingsPath, tokenPath, requestsDir } = require('./recipes');
const { parseToken, isValidId } = require('./runfile');

// The environment, where the runtime offers one: on Windows it names the Local AppData folder.
const runtimeEnv = typeof process !== 'undefined' && process && process.env ? process.env : {};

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

function createAdapter({ photoshop, uxp, os, env = runtimeEnv }) {
  const localAppData = env.LOCALAPPDATA || '';
  const { app, core, action } = photoshop;
  const fs = uxp.storage.localFileSystem;

  const entryAt = (path) => fs.getEntryWithUrl(toFileUrl(path));
  const modal = (commandName, work) => core.executeAsModal(work, { commandName });

  async function ensurePrivateRequestsDir() {
    const dirPath = requestsDir(os.platform(), os.homedir(), localAppData);
    if (!dirPath) throw new Error('LocalSR’s profile folder is not available on this platform.');
    try {
      const existing = await entryAt(dirPath);
      if (existing && existing.isFolder) return existing;
    } catch {
      // Create beneath LocalSR's existing profile folder.
    }
    const profilePath = profileFolder(os.platform(), os.homedir(), localAppData);
    const profile = await entryAt(profilePath);
    return profile.createFolder('plugin-requests');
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
      const temporary = await fs.getTemporaryFolder();
      const folder = await temporary.createFolder(`localsr-${randomHex(24)}`);
      return { path: folder.nativePath };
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

    /** Stores an authenticated one-use request inside LocalSR's private profile storage. */
    async writePrivateRequest(requestId, text) {
      if (!isValidId(requestId)) throw new Error('The request reference identifier is invalid.');
      const dir = await ensurePrivateRequestsDir();
      const file = await dir.createFile(`${requestId}.json`, { overwrite: false });
      await file.write(text);
    },

    /** Deletes a private one-use request; true when it is gone. */
    async removePrivateRequest(requestId) {
      if (!isValidId(requestId)) return true;
      const dirPath = requestsDir(os.platform(), os.homedir(), localAppData);
      if (!dirPath) return true;
      const path = joinPath(dirPath, `${requestId}.json`);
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

    /** The text of a file LocalSR writes, or null while it is not there or exceeds `maxBytes`. */
    async readText(path, maxBytes) {
      try {
        const entry = await entryAt(path);
        if (maxBytes !== undefined && typeof entry.getMetadata === 'function') {
          const meta = await entry.getMetadata();
          if (meta && typeof meta.size === 'number' && meta.size > maxBytes) return null;
        }
        const text = await entry.read();
        if (maxBytes !== undefined && typeof text === 'string' && text.length > maxBytes) return null;
        return text;
      } catch {
        return null;
      }
    },

    /** Verifies `path` is a plain regular non-symlink image directly inside `expectedDir`. */
    async verifyOutputFile(path, expectedDir) {
      if (!isDirectChild(expectedDir, path) || !isAllowedOutputImage(path)) return false;
      try {
        const entry = await entryAt(path);
        if (!entry || !entry.isFile || entry.isFolder || entry.isSymbolicLink === true) return false;
        if (typeof entry.nativePath === 'string' && !isDirectChild(expectedDir, entry.nativePath)) {
          return false;
        }
        return true;
      } catch {
        return false;
      }
    },

    launch: (runFilePath) => launchRunFile(uxp.shell, runFilePath),

    async openResult(path) {
      const entry = await entryAt(path);
      await modal('Open the LocalSR result', async () => {
        await app.open(entry);
      });
    },

    /** The result as a smart-object layer in the active document, scaled to fit its canvas. */
    async placeResult(path) {
      const entry = await entryAt(path);
      const doc = app.activeDocument;
      await modal('Place the LocalSR result', async () => {
        const token = fs.createSessionToken(entry);
        await action.batchPlay([placeDescriptor(token)], {});
        const layer = doc.activeLayers[0];
        const bounds = layer.bounds;
        const percent = fitPercent(
          { width: Number(doc.width), height: Number(doc.height) },
          { width: Number(bounds.right) - Number(bounds.left), height: Number(bounds.bottom) - Number(bounds.top) },
        );
        if (Math.abs(percent - 100) > 0.01) await layer.scale(percent, percent);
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
        const temporary = await fs.getTemporaryFolder();
        for (const folder of await temporary.getEntries()) {
          if (!folder.isFolder || !folder.name.startsWith('localsr-')) continue;
          for (const entry of await folder.getEntries()) {
            if (entry.isFolder || entry.name !== 'request.localsr-run') continue;
            const { dateModified } = await entry.getMetadata();
            if (Date.now() - new Date(dateModified).getTime() > olderThanMs) await entry.delete();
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

module.exports = { createAdapter };
