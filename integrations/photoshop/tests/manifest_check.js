'use strict';
// Checks a UXP manifest (version 5) against the rules in Adobe's manifest v5 guide
// (https://developer.adobe.com/photoshop/uxp/2022/guides/uxp-guide/uxp-misc/manifest-v5/).
// Returns a list of problems; an empty list means the manifest passes. This is a check of
// our own reading of the guide, not Adobe's validator: the UXP Developer Tool is.

const ALLOWED_PERMISSIONS = ['network', 'clipboard', 'localFileSystem', 'launchProcess', 'webview', 'ipc', 'enableUserInfo'];
const FILE_SYSTEM = ['request', 'plugin', 'fullAccess'];
const THEMES = ['darkest', 'dark', 'medium', 'light', 'lightest'];
const SPECIES = ['generic', 'pluginList', 'toolbar', 'chrome'];

function versionAtLeast(version, minimum) {
  const a = String(version).split('.').map(Number);
  const b = minimum.split('.').map(Number);
  for (let i = 0; i < 3; i += 1) {
    const x = a[i] || 0;
    const y = b[i] || 0;
    if (x !== y) return x > y;
  }
  return true;
}

function iconProblems(icon, fileExists) {
  const problems = [];
  if (!(icon.width > 0 && icon.height > 0)) problems.push(`icon ${icon.path}: needs a width and a height`);
  if (!fileExists(icon.path)) problems.push(`icon ${icon.path} does not exist`);
  for (const scale of icon.scale || []) {
    if (![1, 2].includes(scale)) problems.push(`icon ${icon.path}: scale ${scale} is not 1 or 2`);
    // A 2x icon is the file with "@2x" before the extension, next to the 1x file.
    if (scale === 2 && !fileExists(icon.path.replace(/(\.[A-Za-z]+)$/, '@2x$1'))) {
      problems.push(`icon ${icon.path}: the @2x file is missing`);
    }
  }
  for (const theme of icon.theme || []) if (!THEMES.includes(theme)) problems.push(`icon ${icon.path}: unknown theme ${theme}`);
  for (const species of icon.species || []) if (!SPECIES.includes(species)) problems.push(`icon ${icon.path}: unknown species ${species}`);
  return problems;
}

function validateManifest(manifest, { fileExists, openPathExtensions = [] }) {
  const problems = [];
  const need = (condition, text) => {
    if (!condition) problems.push(text);
  };

  need(manifest.manifestVersion === 5, 'manifestVersion must be 5');
  need(typeof manifest.id === 'string' && /^[A-Za-z0-9._-]+$/.test(manifest.id), 'id must be a plain identifier');
  need(typeof manifest.name === 'string' && manifest.name.length > 0 && manifest.name.length <= 45, 'name must be 1 to 45 characters');
  need(/^\d+\.\d+\.\d+$/.test(manifest.version || ''), 'version must be x.y.z');
  need(typeof manifest.main === 'string' && fileExists(manifest.main), 'main must name a file that exists');

  need(manifest.host && manifest.host.app === 'PS', 'host.app must be PS');
  need(manifest.host && versionAtLeast(manifest.host.minVersion, '24.4.0'), 'host.minVersion must be 24.4.0 or newer (manifest v5 + UXP 7)');

  const entrypoints = manifest.entrypoints;
  need(Array.isArray(entrypoints) && entrypoints.length > 0, 'at least one entrypoint');
  const ids = new Set();
  for (const entry of entrypoints || []) {
    need(['panel', 'command'].includes(entry.type), `entrypoint ${entry.id}: type must be panel or command`);
    need(typeof entry.id === 'string' && entry.id.length > 0 && !ids.has(entry.id), `entrypoint id ${entry.id} must be unique and not empty`);
    ids.add(entry.id);
    need(entry.label && typeof entry.label.default === 'string' && entry.label.default.length > 0, `entrypoint ${entry.id}: label.default is required`);
    if (entry.type === 'panel') {
      for (const key of ['minimumSize', 'maximumSize', 'preferredDockedSize', 'preferredFloatingSize']) {
        need(entry[key] && entry[key].width > 0 && entry[key].height > 0, `panel ${entry.id}: ${key} needs a width and a height`);
      }
      if (entry.minimumSize && entry.preferredDockedSize && entry.maximumSize) {
        need(
          entry.minimumSize.width <= entry.preferredDockedSize.width && entry.preferredDockedSize.width <= entry.maximumSize.width,
          `panel ${entry.id}: the docked width must lie between the minimum and the maximum`,
        );
      }
    }
    for (const icon of entry.icons || []) problems.push(...iconProblems(icon, fileExists));
  }
  for (const icon of manifest.icons || []) problems.push(...iconProblems(icon, fileExists));

  const permissions = manifest.requiredPermissions || {};
  for (const key of Object.keys(permissions)) need(ALLOWED_PERMISSIONS.includes(key), `unknown permission ${key}`);
  if (permissions.localFileSystem !== undefined) {
    need(FILE_SYSTEM.includes(permissions.localFileSystem), 'localFileSystem must be request, plugin or fullAccess');
  }
  if (permissions.launchProcess !== undefined) {
    const { schemes = [], extensions = [] } = permissions.launchProcess;
    need(Array.isArray(schemes) && Array.isArray(extensions), 'launchProcess.schemes and .extensions must be arrays');
    for (const extension of extensions) need(extension === '' || /^\.[A-Za-z0-9-]+$/.test(extension), `launchProcess extension ${extension} must start with a dot`);
  }
  const declared = (permissions.launchProcess && permissions.launchProcess.extensions) || [];
  for (const extension of openPathExtensions) need(declared.includes(extension), `openPath opens ${extension}, which launchProcess.extensions does not list`);
  return problems;
}

module.exports = { validateManifest };
