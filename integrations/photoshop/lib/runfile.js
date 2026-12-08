'use strict';
// The request file LocalSR reads (docs/design/adobe-plugins.md, "Run file").

const { RESULT_FILE_SUFFIX, isAbsolutePath, requestPathProblem, outputFolderProblem } = require('./paths');

const PRESETS = ['quick', 'best'];
const MAX_RECIPE_NAME = 60;
const MAX_FILES = 1000;

/** The token in the text of LocalSR's token file, or null when it is not one. */
function parseToken(text) {
  if (typeof text !== 'string') return null;
  const token = text.trim();
  return /^[0-9a-f]{64}$/.test(token) ? token : null;
}

/**
 * What the picker's choice asks of LocalSR. kind: 'app' (as LocalSR is set), 'preset'
 * (value quick or best) or 'recipe' (value is a saved recipe's name).
 */
function selectionFor(choice) {
  if (!choice || choice.kind === 'app') return { preset: null, recipe: null };
  if (choice.kind === 'preset') {
    if (!PRESETS.includes(choice.value)) throw new Error(`Unknown preset: ${choice.value}`);
    return { preset: choice.value, recipe: null };
  }
  if (choice.kind === 'recipe') {
    const name = String(choice.value ?? '').trim();
    if (!name) throw new Error('The recipe name is empty.');
    if (Array.from(name).length > MAX_RECIPE_NAME) {
      throw new Error(`LocalSR only reads recipe names of up to ${MAX_RECIPE_NAME} characters.`);
    }
    return { preset: null, recipe: name };
  }
  throw new Error(`Unknown choice: ${choice.kind}`);
}

/** True for a 32-character lowercase hex identifier (session_id or request_ref). */
function isValidId(value) {
  return typeof value === 'string' && /^[0-9a-f]{32}$/.test(value);
}

/**
 * The JSON object of an authenticated request (version 1) stored privately under
 * `<profile>/plugin-requests/<request_ref>.json`. Throws on anything LocalSR would drop.
 */
function buildRunRequest({ token, sessionId, files, choice, resultFile, outputDir, autoStart = true }) {
  if (parseToken(token) === null) throw new Error('LocalSR’s plugin token is missing.');
  if (sessionId !== undefined && !isValidId(sessionId)) {
    throw new Error('The session identifier is invalid.');
  }
  if (!Array.isArray(files) || files.length === 0) throw new Error('There is nothing to process.');
  if (files.length > MAX_FILES) throw new Error(`LocalSR takes up to ${MAX_FILES} files at a time.`);
  for (const file of files) {
    if (!isAbsolutePath(file)) throw new Error(`Not an absolute path: ${file}`);
    const problem = requestPathProblem(file);
    if (problem) throw new Error(`${file}: ${problem}`);
  }
  if (!isAbsolutePath(resultFile) || !resultFile.toLowerCase().endsWith(RESULT_FILE_SUFFIX)) {
    throw new Error(`The result file must be an absolute path ending in ${RESULT_FILE_SUFFIX}.`);
  }
  if (outputDir !== undefined) {
    if (!isAbsolutePath(outputDir)) {
      throw new Error('The output folder must be an absolute path.');
    }
    const folderProblem = outputFolderProblem(outputDir);
    if (folderProblem) {
      throw new Error(`LocalSR would refuse the output folder ${outputDir}: ${folderProblem}`);
    }
  }
  if (requestPathProblem(resultFile)) throw new Error(`The result file: ${requestPathProblem(resultFile)}`);
  const { preset, recipe } = selectionFor(choice);
  const request = { version: 1, plugin_token: token, files: [...files], auto_start: Boolean(autoStart) };
  if (sessionId !== undefined) request.session_id = sessionId;
  if (preset) request.preset = preset;
  if (recipe) request.recipe = recipe;
  request.result_file = resultFile;
  if (outputDir !== undefined) request.output_dir = outputDir;
  return request;
}

/**
 * The JSON object written to the `.localsr-run` file handed to the OS file association.
 * Contains ONLY a one-use reference id — never `plugin_token`.
 */
function buildReferenceStub(requestId) {
  if (!isValidId(requestId)) throw new Error('The request reference identifier is invalid.');
  return { version: 1, request_ref: requestId };
}

function serializeRunFile(request) {
  return `${JSON.stringify(request, null, 2)}\n`;
}

module.exports = {
  buildRunRequest,
  buildReferenceStub,
  serializeRunFile,
  selectionFor,
  parseToken,
  isValidId,
  MAX_RECIPE_NAME,
  MAX_FILES,
};
