'use strict';
// The request file LocalSR reads (docs/design/adobe-plugins.md, "Run file").

const { RESULT_FILE_SUFFIX, isAbsolutePath, requestPathProblem } = require('./paths');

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
    if (name.length > MAX_RECIPE_NAME) {
      throw new Error(`LocalSR only reads recipe names of up to ${MAX_RECIPE_NAME} characters.`);
    }
    return { preset: null, recipe: name };
  }
  throw new Error(`Unknown choice: ${choice.kind}`);
}

/**
 * The JSON object of a run file (version 1). `token` is LocalSR's plugin token. Throws on
 * anything LocalSR would drop.
 */
function buildRunRequest({ token, files, choice, resultFile, outputDir, autoStart = true }) {
  if (parseToken(token) === null) throw new Error('LocalSR’s plugin token is missing.');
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
  if (outputDir !== undefined && !isAbsolutePath(outputDir)) {
    throw new Error('The output folder must be an absolute path.');
  }
  if (outputDir !== undefined && requestPathProblem(outputDir)) {
    throw new Error(`LocalSR would refuse the output folder ${outputDir}: ${requestPathProblem(outputDir)}`);
  }
  if (requestPathProblem(resultFile)) throw new Error(`The result file: ${requestPathProblem(resultFile)}`);
  const { preset, recipe } = selectionFor(choice);
  const request = { version: 1, plugin_token: token, files: [...files], auto_start: Boolean(autoStart) };
  if (preset) request.preset = preset;
  if (recipe) request.recipe = recipe;
  request.result_file = resultFile;
  if (outputDir !== undefined) request.output_dir = outputDir;
  return request;
}

function serializeRunFile(request) {
  return `${JSON.stringify(request, null, 2)}\n`;
}

module.exports = { buildRunRequest, serializeRunFile, selectionFor, parseToken, MAX_RECIPE_NAME, MAX_FILES };
