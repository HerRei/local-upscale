'use strict';
// One round trip for the open document: export it, ask LocalSR to enhance it, wait, bring
// the result back. Everything that touches Photoshop or the file system is in `deps`, so
// the sequence can be tested without Photoshop (tests/session.test.js).

const {
  RESULT_FILE_SUFFIX,
  joinPath,
  samePath,
  isDirectChild,
  isAllowedOutputImage,
} = require('./paths');
const { buildRunRequest, buildReferenceStub, serializeRunFile } = require('./runfile');

/** A request LocalSR never confirmed is removed by a later run once it is this old. */
const STALE_REQUEST_MS = 10 * 60 * 1000;

const NO_TOKEN_MESSAGE =
  'LocalSR’s plugin token was not found. Open LocalSR once, then try again. (The plugin works with an installed LocalSR, not with a portable copy.)';
const {
  watchReport,
  summarize,
  usableResults,
  problems,
  MAX_REPORT_BYTES,
} = require('./report');

function defaultRandomHex(length) {
  if (typeof globalThis === 'undefined' || !globalThis.crypto || typeof globalThis.crypto.getRandomValues !== 'function') {
    throw new Error('Secure random number generation is not available in this runtime.');
  }
  const bytes = new Uint8Array(Math.ceil(length / 2));
  globalThis.crypto.getRandomValues(bytes);
  return Array.from(bytes, (value) => value.toString(16).padStart(2, '0'))
    .join('')
    .slice(0, length);
}

/**
 * deps:
 *   readToken() -> token | null              LocalSR's plugin token (lib/recipes.js tokenPath)
 *   createSessionFolder() -> {path}          a new empty folder for this run
 *   exportDocument(folderPath) -> {path, width, height}   the open document as a flat TIFF
 *   writeText(path, text), readText(path, maxBytes?) -> text | null
 *   writePrivateRequest(requestId, text)     stores authenticated request in private profile storage
 *   removePrivateRequest(requestId) -> bool  deletes the private request
 *   verifyOutputFile(path, expectedDir) -> bool   verifies regular non-symlink image inside expectedDir
 *   launch(runFilePath) -> {ok, message}
 *   openResult(path), placeResult(path)
 *   cleanup(paths)                           best effort
 *   removeRequest(path) -> boolean           deletes the stub run file
 *   removeStaleRequests(olderThanMs)         requests earlier runs had to leave behind
 *   randomHex?(length) -> string             CSPRNG hex generator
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

  const randomHex = deps.randomHex || defaultRandomHex;
  const sessionId = randomHex(32);
  const requestId = randomHex(32);
  const outputDir = folder.outputDir || joinPath(folder.path, 'results');
  const resultFile = joinPath(folder.path, `progress${RESULT_FILE_SUFFIX}`);
  const runFile = joinPath(folder.path, 'request.localsr-run');
  const request = buildRunRequest({
    token,
    sessionId,
    files: [exported.path],
    choice: options.choice,
    resultFile,
    outputDir,
  });
  const stub = buildReferenceStub(requestId);

  // The authenticated request (with `plugin_token`) stays exclusively in private storage under
  // LocalSR's profile (`plugin-requests/<requestId>.json`). The `.localsr-run` file passed to the
  // OS file association holds ONLY `request_ref`. Both are removed once LocalSR answers or on
  // failure, and stale leftovers are swept by `removeStaleRequests`.
  let deletion = null;
  const deleteRequest = () => {
    deletion ??= (async () => {
      const privateDone = deps.removePrivateRequest
        ? (await deps.removePrivateRequest(requestId)) || (await deps.removePrivateRequest(requestId))
        : true;
      const stubDone = (await deps.removeRequest(runFile)) || (await deps.removeRequest(runFile));
      return Boolean(privateDone && stubDone);
    })();
    return deletion;
  };
  let answered = false;
  try {
    await deps.writePrivateRequest(requestId, serializeRunFile(request));
    await deps.writeText(runFile, serializeRunFile(stub));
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
      readReport: () => deps.readText(resultFile, MAX_REPORT_BYTES),
      sleep: deps.sleep,
      now: deps.now,
      isCancelled,
      expectedSessionId: sessionId,
      expectedToken: token,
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
    const failed = [...problems(watched.report)];
    let handledSource = false;
    for (const item of usableResults(watched.report)) {
      if (!samePath(item.source, exported.path)) {
        failed.push({
          source: item.source,
          message: 'LocalSR reported a file that was not sent by this session.',
        });
        continue;
      }
      if (handledSource) {
        continue;
      }
      if (!isDirectChild(outputDir, item.output)) {
        failed.push({
          source: item.source,
          message: 'LocalSR reported a result outside this session’s approved output folder.',
        });
        continue;
      }
      if (!isAllowedOutputImage(item.output)) {
        failed.push({
          source: item.source,
          message: 'LocalSR saved a format that the Photoshop plugin cannot open directly.',
        });
        continue;
      }
      if (deps.verifyOutputFile) {
        const expectedSha256 =
          typeof item.output_sha256 === 'string' && /^[0-9a-f]{64}$/.test(item.output_sha256)
            ? item.output_sha256
            : null;
        if (!expectedSha256 || !(await deps.verifyOutputFile(item.output, outputDir, expectedSha256))) {
          failed.push({
            source: item.source,
            message: 'LocalSR reported a result that failed integrity verification inside the output folder.',
          });
          continue;
        }
      }
      handledSource = true;
      status('Bringing the result back…', 100);
      if (options.placement === 'layer') await deps.placeResult(item.output);
      else await deps.openResult(item.output);
      opened.push(item.output);
    }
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
