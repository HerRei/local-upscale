-- The recipes LocalSR has saved, read from its settings file, and the picker's entries.

local Json = require 'Json'
local RunFile = require 'RunFile'

local Recipes = {}

--- LocalSR's profile folder: the one an installed copy uses. A portable copy keeps its own
--- beside itself, which the plug-in cannot find. `home` is the user's home folder.
function Recipes.profileFolder(platform, home)
  if platform == 'win' then
    return (home:gsub('[\\/]+$', '')) .. '\\AppData\\Local\\LocalSR\\next'
  elseif platform == 'mac' then
    return (home:gsub('/+$', '')) .. '/Library/Application Support/LocalSR/next'
  end
  return nil
end

local function inProfile(platform, home, name)
  local folder = Recipes.profileFolder(platform, home)
  if folder == nil then
    return nil
  end
  return folder .. (platform == 'win' and '\\' or '/') .. name
end

--- Where LocalSR keeps its settings.
function Recipes.settingsPath(platform, home)
  return inProfile(platform, home, 'settings.json')
end

--- Where LocalSR keeps the token that the plug-in copies into its run files (LocalSR makes
--- it the first time it starts; docs/design/adobe-plugins.md, "Security").
function Recipes.tokenPath(platform, home)
  return inProfile(platform, home, 'plugin-token')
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
    if name ~= '' and #name <= RunFile.MAX_RECIPE_NAME and not seen[name] then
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
