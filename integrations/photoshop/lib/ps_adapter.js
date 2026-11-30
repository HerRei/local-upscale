'use strict';
// The part that speaks to Photoshop and UXP. Kept thin: every decision is made in the
// other modules. `modules` are the objects that UXP's require('photoshop'), require('uxp')
// and require('os') return, so tests can pass stubs.

const { safeFileName, toFileUrl } = require('./paths');
const { launchRunFile } = require('./launch');
const { fitPercent, placeDescriptor } = require('./placement');
const { settingsPath, tokenPath } = require('./recipes');
const { parseToken } = require('./runfile');

// The environment, where the runtime offers one: on Windows it names the Local AppData folder.
const runtimeEnv = typeof process !== 'undefined' && process && process.env ? process.env : {};

function createAdapter({ photoshop, uxp, os, env = runtimeEnv }) {
  const localAppData = env.LOCALAPPDATA || '';
  const { app, core, action } = photoshop;
  const fs = uxp.storage.localFileSystem;

  const entryAt = (path) => fs.getEntryWithUrl(toFileUrl(path));
  const modal = (commandName, work) => core.executeAsModal(work, { commandName });

  return {
    platform: () => os.platform(),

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
      const folder = await temporary.createFolder(`localsr-${Date.now().toString(36)}`);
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

    /** The text of a file LocalSR writes, or null while it is not there. */
    async readText(path) {
      try {
        const entry = await entryAt(path);
        return await entry.read();
      } catch {
        return null;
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

    /** Requests that earlier runs had to leave in their session folders, once they are old. */
    async removeStaleRequests(olderThanMs) {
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
