-- The recipes LocalSR has saved, read from its settings file, and the picker's entries.

local Json = require 'Json'
local RunFile = require 'RunFile'

local Recipes = {}

--- LocalSR's profile folder: the one an installed copy uses. A portable copy keeps its own
--- beside itself, which the plug-in cannot find. `home` is the user's home folder;
--- `localAppData` the Local AppData folder the environment names on Windows (LOCALAPPDATA),
--- which wins over the default under the home folder.
function Recipes.profileFolder(platform, home, localAppData)
  if platform == 'win' then
    local base = (type(localAppData) == 'string' and localAppData ~= '') and localAppData
      or (home:gsub('[\\/]+$', '') .. '\\AppData\\Local')
    return (base:gsub('[\\/]+$', '')) .. '\\LocalSR\\next'
  elseif platform == 'mac' then
    return (home:gsub('/+$', '')) .. '/Library/Application Support/LocalSR/next'
  end
  return nil
end

local function inProfile(platform, home, localAppData, name)
  local folder = Recipes.profileFolder(platform, home, localAppData)
  if folder == nil then
    return nil
  end
  return folder .. (platform == 'win' and '\\' or '/') .. name
end

--- Where LocalSR keeps its settings.
function Recipes.settingsPath(platform, home, localAppData)
  return inProfile(platform, home, localAppData, 'settings.json')
end

--- Where LocalSR keeps the token that the plug-in copies into its private requests (LocalSR makes
--- it the first time it starts; docs/design/adobe-plugins.md, "Security").
function Recipes.tokenPath(platform, home, localAppData)
  return inProfile(platform, home, localAppData, 'plugin-token')
end

--- Private directory in LocalSR's profile holding one-use authenticated plug-in requests.
function Recipes.requestsDir(platform, home, localAppData)
  return inProfile(platform, home, localAppData, 'plugin-requests')
end

--- The names of the saved recipes, in LocalSR's order, once each; only names LocalSR can
--- match (up to 60 characters). Anything unreadable gives none.
function Recipes.names(text)
  local document = Json.decode(text)
  local names = {}
  if type(document) ~= 'table' or type(document.recipes) ~= 'table' then
    return names
  end
  local seen = {}
  for _, recipe in ipairs(document.recipes) do
    local name = type(recipe) == 'table' and type(recipe.name) == 'string' and recipe.name:gsub('^%s+', ''):gsub('%s+$', '') or ''
    if name ~= '' and RunFile.codePointCount(name) <= RunFile.MAX_RECIPE_NAME and not seen[name] then
      seen[name] = true
      names[#names + 1] = name
    end
  end
  return names
end

--- The picker: LocalSR's own settings, the two presets, then the recipes.
function Recipes.choices(names)
  local list = {
    { id = 'app', title = 'As LocalSR is set now', kind = 'app' },
    { id = 'preset:quick', title = 'Quick preset (fast)', kind = 'preset', value = 'quick' },
    { id = 'preset:best', title = 'Best quality preset', kind = 'preset', value = 'best' },
  }
  for _, name in ipairs(names) do
    list[#list + 1] = { id = 'recipe:' .. name, title = name, kind = 'recipe', value = name }
  end
  return list
end

return Recipes
