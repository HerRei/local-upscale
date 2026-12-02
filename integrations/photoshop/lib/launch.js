'use strict';
// Starting LocalSR from UXP: the only supported way is to open a file with the operating
// system's default application (shell.openPath). UXP cannot pass arguments, so the file
// carries the request, and LocalSR is the application registered for its extension.

const REASON =
  'LocalSR needs to open to enhance this image. LocalSR will read a small request file that this plugin wrote.';

/**
 * Opens the run file. Resolves `{ok: true}` or `{ok: false, message}` with a message for
 * the person using the panel; never rejects.
 */
async function launchRunFile(shell, runFilePath) {
  let result;
  try {
    result = await shell.openPath(runFilePath, REASON);
  } catch (error) {
    return { ok: false, message: describeFailure(String((error && error.message) || error)) };
  }
  if (result === '' || result === undefined || result === null) return { ok: true };
  return { ok: false, message: describeFailure(String(result)) };
}

function describeFailure(raw) {
  const text = raw.toLowerCase();
  if (text.includes('denied') || text.includes('consent') || text.includes('permission') || text.includes('cancel')) {
    return 'Photoshop did not get permission to open LocalSR. Start again and allow it in the dialog.';
  }
  if (text.includes('no application') || text.includes('association') || text.includes('not found')) {
    return 'The system has no application for LocalSR request files. Install or start LocalSR 0.7.0 or newer once, from the Applications folder on a Mac or with its installer on Windows, then try again.';
  }
  return `Could not open LocalSR: ${raw}`;
}

module.exports = { launchRunFile, describeFailure, REASON };
