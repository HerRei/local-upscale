'use strict';
// The recipes LocalSR has saved, read from its settings file, and the picker's entries.

const { MAX_RECIPE_NAME } = require('./runfile');

/** Where LocalSR keeps its settings (an installed copy; a portable copy keeps them beside itself). */
function settingsPath(platform, home) {
  if (platform === 'win32') return `${home.replace(/[\\/]+$/, '')}\\AppData\\Local\\LocalSR\\next\\settings.json`;
  if (platform === 'darwin') return `${home.replace(/\/+$/, '')}/Library/Application Support/LocalSR/next/settings.json`;
  return null;
}

/** The names of the saved recipes, in LocalSR's order. Anything unreadable gives none. */
function recipeNames(text) {
  let document;
  try {
    document = JSON.parse(text);
  } catch {
    return [];
  }
  const recipes = document && Array.isArray(document.recipes) ? document.recipes : [];
  const names = [];
  for (const recipe of recipes) {
    const name = recipe && typeof recipe.name === 'string' ? recipe.name.trim() : '';
    // LocalSR reads a requested name up to 60 characters; a longer one cannot be matched.
    if (name && name.length <= MAX_RECIPE_NAME && !names.includes(name)) names.push(name);
  }
  return names;
}

/** The entries of the picker: LocalSR's own settings, the two presets, then the recipes. */
function choiceList(names) {
  return [
    { id: 'app', label: 'As LocalSR is set now', kind: 'app' },
    { id: 'preset:quick', label: 'Quick preset (fast)', kind: 'preset', value: 'quick' },
    { id: 'preset:best', label: 'Best quality preset', kind: 'preset', value: 'best' },
    ...names.map((name) => ({ id: `recipe:${name}`, label: name, kind: 'recipe', value: name })),
  ];
}

module.exports = { settingsPath, recipeNames, choiceList };
