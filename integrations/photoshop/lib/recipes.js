'use strict';
// The recipes LocalSR has saved, read from its settings file, and the picker's entries.

const { MAX_RECIPE_NAME } = require('./runfile');

/**
 * LocalSR's profile folder: the one an installed copy uses. A portable copy keeps its own
 * beside itself, which the plugin cannot find. On Windows `localAppData` (the LOCALAPPDATA
 * folder, when the runtime tells it) wins over the default under the home folder.
 */
function profileFolder(platform, home, localAppData) {
  if (platform === 'win32') {
    const base = localAppData || `${home.replace(/[\\/]+$/, '')}\\AppData\\Local`;
    return `${base.replace(/[\\/]+$/, '')}\\LocalSR\\next`;
  }
  if (platform === 'darwin') return `${home.replace(/\/+$/, '')}/Library/Application Support/LocalSR/next`;
  return null;
}

function inProfile(platform, home, localAppData, name) {
  const folder = profileFolder(platform, home, localAppData);
  if (!folder) return null;
  return `${folder}${platform === 'win32' ? '\\' : '/'}${name}`;
}

/** Where LocalSR keeps its settings. */
function settingsPath(platform, home, localAppData) {
  return inProfile(platform, home, localAppData, 'settings.json');
}

/**
 * Where LocalSR keeps the token that the plugin copies into its private requests (LocalSR makes it
 * the first time it starts; docs/design/adobe-plugins.md, "Security").
 */
function tokenPath(platform, home, localAppData) {
  return inProfile(platform, home, localAppData, 'plugin-token');
}

/** Private directory in LocalSR's profile holding one-use authenticated plugin requests. */
function requestsDir(platform, home, localAppData) {
  return inProfile(platform, home, localAppData, 'plugin-requests');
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
    // LocalSR reads a requested name up to 60 Unicode scalar values; a longer one cannot be matched.
    if (name && Array.from(name).length <= MAX_RECIPE_NAME && !names.includes(name)) names.push(name);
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

module.exports = { profileFolder, settingsPath, tokenPath, requestsDir, recipeNames, choiceList };
