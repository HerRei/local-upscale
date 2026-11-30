'use strict';
// One round trip for the open document: export it, ask LocalSR to enhance it, wait, bring
// the result back. Everything that touches Photoshop or the file system is in `deps`, so
// the sequence can be tested without Photoshop (tests/session.test.js).

const { RESULT_FILE_SUFFIX, joinPath } = require('./paths');
const { buildRunRequest, serializeRunFile } = require('./runfile');

/** A request LocalSR never confirmed is removed by a later run once it is this old. */
const STALE_REQUEST_MS = 10 * 60 * 1000;

const NO_TOKEN_MESSAGE =
  'LocalSR’s plugin token was not found. Open LocalSR once, then try again. (The plugin works with an installed LocalSR, not with a portable copy.)';
const { watchReport, summarize, usableResults, problems } = require('./report');

/**
 * deps:
 *   readToken() -> token | null              LocalSR's plugin token (lib/recipes.js tokenPath)
 *   createSessionFolder() -> {path}          a new empty folder for this run
 *   exportDocument(folderPath) -> {path, width, height}   the open document as a flat TIFF
 *   writeText(path, text), readText(path) -> text | null
 *   launch(runFilePath) -> {ok, message}
 *   openResult(path), placeResult(path)
 *   cleanup(paths)                           best effort
 *   removeRequest(path) -> boolean           deletes the request (it carries the token)
 *   removeStaleRequests(olderThanMs)         requests earlier runs had to leave behind
 *   sleep(ms), now() -> ms
 * options: { choice, placement: 'document' | 'layer', status(text, percent), isCancelled() }
 *
 * Resolves { outcome, opened, problems, message }. Rejects only for an error in Photoshop or
 * the file system (a document that cannot be exported, a folder that cannot be made).
 */
async function enhanceDocument(deps, options) {
  const { status = () => {}, isCancelled = () => false } = options;
  // Without the token LocalSR would only add the file and start nothing: say so now.
  const token = await deps.readToken();
  if (!token) return { outcome: 'no-token', opened: [], problems: [], message: NO_TOKEN_MESSAGE };
  await deps.removeStaleRequests(STALE_REQUEST_MS);
  status('Preparing the document…', 0);
  const folder = await deps.createSessionFolder();
  const exported = await deps.exportDocument(folder.path);

  const resultFile = joinPath(folder.path, `progress${RESULT_FILE_SUFFIX}`);
  const runFile = joinPath(folder.path, 'request.localsr-run');
  const request = buildRunRequest({
    token,
    files: [exported.path],
    choice: options.choice,
    resultFile,
    outputDir: joinPath(folder.path, 'results'),
  });

  // The request carries LocalSR's token. It is deleted once LocalSR has answered (its
  // progress file is there), when it was never delivered, and when writing it failed. One
  // LocalSR has not confirmed stays in this private folder, as LocalSR may still read it, and
  // a later run removes it (`removeStaleRequests`). A removal that fails is tried once more,
  // and every exit waits for the same removal.
  let deletion = null;
  const deleteRequest = () => {
    deletion ??= (async () => (await deps.removeRequest(runFile)) || deps.removeRequest(runFile))();
    return deletion;
  };
  let answered = false;
  try {
    await deps.writeText(runFile, serializeRunFile(request));
  } catch (error) {
    await deleteRequest();
    throw error;
  }

  status('Opening LocalSR…', 0);
  const launched = await deps.launch(runFile);
  if (!launched.ok) {
    await deleteRequest();
    return { outcome: 'launch-failed', opened: [], problems: [], message: launched.message };
  }
  try {
    return await waitAndBringBack();
  } finally {
    if (answered) await deleteRequest();
  }

  async function waitAndBringBack() {

  status('Waiting for LocalSR…', 0);
  const watched = await watchReport({
    readReport: () => deps.readText(resultFile),
    sleep: deps.sleep,
    now: deps.now,
    isCancelled,
    ackTimeoutMs: options.ackTimeoutMs,
    pollMs: options.pollMs,
    onUpdate: (report) => {
      answered = true;
      void deleteRequest();
      const summary = summarize(report);
      status(
        report.state === 'waiting'
          ? 'LocalSR has the request and will start soon…'
          : `LocalSR is working: ${summary.percent}%`,
        summary.percent,
      );
    },
  });
  if (watched.outcome === 'unsupported') answered = true;

  if (watched.outcome === 'cancelled') {
    return {
      outcome: 'cancelled',
      opened: [],
      problems: [],
      message: answered
        ? 'Stopped waiting. LocalSR keeps working on the image; its result is in the folder shown in LocalSR.'
        : 'Stopped waiting. LocalSR has not confirmed that it received the request; if it does, it works on the image and keeps the result in the folder shown in LocalSR.',
    };
  }
  if (watched.outcome === 'no-answer') {
    return { outcome: 'no-answer', opened: [], problems: [], message: 'LocalSR did not confirm that it received the request. Start LocalSR once yourself and try again.' };
  }
  if (watched.outcome === 'unsupported') {
    return { outcome: 'unsupported', opened: [], problems: [], message: `${watched.error} Update the plugin.` };
  }

  const opened = [];
  for (const item of usableResults(watched.report)) {
    status('Bringing the result back…', 100);
    if (options.placement === 'layer') await deps.placeResult(item.output);
    else await deps.openResult(item.output);
    opened.push(item.output);
  }
  const failed = problems(watched.report);
  // The exported copy and the progress file are no longer needed; the results stay.
  await deps.cleanup([exported.path, resultFile]);
  return {
    outcome: 'finished',
    opened,
    problems: failed,
    message: opened.length > 0 ? 'Done.' : failed.length > 0 ? failed[0].message : 'LocalSR finished without a result.',
  };
  }
}

module.exports = { enhanceDocument };
