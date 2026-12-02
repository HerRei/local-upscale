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

/** A Windows device name (CON, NUL, COM1, LPT1, …), also with an extension: LocalSR refuses it. */
function isReservedName(name) {
  const stem = name.split('.')[0].replace(/ +$/, '').toUpperCase();
  return /^(CON|PRN|AUX|NUL|CONIN\$|CONOUT\$)$/.test(stem) || /^(COM|LPT)[0-9¹²³]$/.test(stem);
}

/** A name that is safe on both systems: no separators, no reserved characters, not empty. */
function safeFileName(name, fallback = 'photo') {
  const cleaned = String(name ?? '')
    .replace(/\.[A-Za-z0-9]{1,5}$/, '')
    .replace(/[\\/:*?"<>|\u0000-\u001f]/g, '_')
    .replace(/^[\s.]+|[\s.]+$/g, '')
    .slice(0, 120);
  if (!cleaned) return fallback;
  return isReservedName(cleaned) ? `${cleaned}_` : cleaned;
}

/**
 * Why LocalSR would refuse `path` in a request, from its text alone (the host's
 * `launch::plain_path`), or null: a network or device path, a drive-relative path, a `:` after
 * the drive, a name ending in a dot or a space, or a reserved Windows device name.
 */
function requestPathProblem(path) {
  if (typeof path !== 'string' || !path || path.includes('\u0000')) return 'The path is empty.';
  const slashed = path.replace(/\//g, '\\');
  let rest = slashed;
  if (/^\\\\\?\\[A-Za-z]:\\/.test(slashed)) rest = slashed.slice(4);
  else if (slashed.startsWith('\\\\')) return 'LocalSR does not take files from a network share or a device.';
  if (/^[A-Za-z]:/.test(rest)) {
    if (!/^[A-Za-z]:\\/.test(rest)) return 'The path is relative to a drive.';
    rest = rest.slice(2);
  }
  for (const name of rest.split('\\')) {
    if (!name || name === '.' || name === '..') continue;
    if (name.includes(':') || /[. ]$/.test(name) || isReservedName(name)) {
      return `LocalSR does not take the name “${name}” (a reserved Windows name, a “:”, or a name ending in a dot or a space). Rename it and try again.`;
    }
  }
  return null;
}

/**
 * A Windows path in its plain form: LocalSR may report the extended form `\\?\C:\...` (or
 * `\\?\UNC\server\share\...`), which UXP's file URLs cannot carry.
 */
function plainPath(path) {
  if (/^\\\\\?\\UNC\\/i.test(path)) return `\\\\${path.slice(8)}`;
  if (/^\\\\\?\\[A-Za-z]:\\/.test(path)) return path.slice(4);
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

const ALLOWED_OUTPUT_EXTENSIONS = new Set([
  '.png',
  '.jpg',
  '.jpeg',
  '.tif',
  '.tiff',
  '.webp',
  '.bmp',
  '.exr',
  '.avif',
  '.heic',
  '.heif',
]);

/**
 * Compare two paths with exact case on all directory and file components (preserving Windows
 * case-sensitive NTFS siblings), normalizing only the `\\?\` extended prefix, separator style,
 * repeated/trailing slashes, and the Windows drive letter.
 */
function samePath(a, b) {
  const normalise = (original) => {
    const path = plainPath(original);
    let slashed = path.replace(/\\/g, '/').replace(/\/+/g, '/');
    if (slashed.length > 1 && !/^[A-Za-z]:\/$/.test(slashed)) {
      slashed = slashed.replace(/\/+$/, '');
    }
    if (/^[a-z]:/.test(slashed)) {
      slashed = slashed[0].toUpperCase() + slashed.slice(1);
    }
    return slashed || '/';
  };
  return normalise(a) === normalise(b);
}

/** True when `filePath` is a direct plain child (single filename, no `..`, no subfolder) of `parentFolder`. */
function isDirectChild(parentFolder, filePath) {
  if (!isAbsolutePath(parentFolder) || !isAbsolutePath(filePath)) return false;
  if (requestPathProblem(filePath) !== null) return false;
  const plainFile = plainPath(filePath);
  const slashed = plainFile.replace(/\\/g, '/');
  if (slashed.endsWith('/')) return false;
  const parts = slashed.split('/');
  if (parts.some((part) => part === '..' || part === '.')) return false;
  const slash = slashed.lastIndexOf('/');
  if (slash <= 0) return false;
  const leaf = slashed.slice(slash + 1);
  if (!leaf) return false;
  const parent = slashed.slice(0, slash);
  return samePath(parent, parentFolder);
}

/** True when `filePath` ends with an image extension LocalSR can produce for Photoshop. */
function isAllowedOutputImage(filePath) {
  if (typeof filePath !== 'string') return false;
  const match = /\.[A-Za-z0-9]+$/.exec(filePath);
  return match !== null && ALLOWED_OUTPUT_EXTENSIONS.has(match[0].toLowerCase());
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
  requestPathProblem,
  isDirectChild,
  isAllowedOutputImage,
};
