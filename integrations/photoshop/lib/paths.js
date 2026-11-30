'use strict';
// Path helpers that do not depend on the host: the plugin runs on macOS and Windows and
// the tests run on whatever the developer uses.

const RUN_FILE_EXTENSION = '.localsr-run';
const RESULT_FILE_SUFFIX = '.localsr-result.json';

function isWindowsPath(path) {
  return /^[A-Za-z]:[\\/]/.test(path) || path.startsWith('\\\\');
}

function isAbsolutePath(path) {
  return typeof path === 'string' && (path.startsWith('/') || isWindowsPath(path));
}

/** `name` inside `folder`, with the separator of the folder's own style. */
function joinPath(folder, name) {
  const separator = isWindowsPath(folder) ? '\\' : '/';
  const trimmed = folder.replace(/[\\/]+$/, '');
  return `${trimmed}${separator}${name}`;
}

/** A name that is safe on both systems: no separators, no reserved characters, not empty. */
function safeFileName(name, fallback = 'photo') {
  const cleaned = String(name ?? '')
    .replace(/\.[A-Za-z0-9]{1,5}$/, '')
    .replace(/[\\/:*?"<>|\u0000-\u001f]/g, '_')
    .replace(/^[\s.]+|[\s.]+$/g, '')
    .slice(0, 120);
  return cleaned || fallback;
}

/**
 * A Windows path in its plain form: LocalSR may report the extended form `\\?\C:\...` (or
 * `\\?\UNC\server\share\...`), which UXP's file URLs cannot carry.
 */
function plainPath(path) {
  if (/^\\\\\?\\UNC\\/i.test(path)) return `\\\\${path.slice(8)}`;
  if (path.startsWith('\\\\?\\')) return path.slice(4);
  return path;
}

/** The `file:` URL that UXP's `getEntryWithUrl` takes for a native path. */
function toFileUrl(path) {
  const slashed = plainPath(path).replace(/\\/g, '/');
  const encoded = slashed
    .split('/')
    .map((part) => encodeURIComponent(part).replace(/%3A/gi, ':'))
    .join('/');
  return encoded.startsWith('/') ? `file:${encoded}` : `file:/${encoded}`;
}

/** The same path as the host writes it, compared the way the file system compares. */
function samePath(a, b) {
  const normalise = (original) => {
    const path = plainPath(original);
    const slashed = path.replace(/\\/g, '/').replace(/\/+/g, '/');
    return isWindowsPath(path) ? slashed.toLowerCase() : slashed;
  };
  return normalise(a) === normalise(b);
}

module.exports = {
  RUN_FILE_EXTENSION,
  RESULT_FILE_SUFFIX,
  isAbsolutePath,
  joinPath,
  safeFileName,
  toFileUrl,
  samePath,
  plainPath,
};
