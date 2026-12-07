local H = require 'harness'
local Recipes = require 'Recipes'
local Results = require 'Results'
local test, eq = H.test, H.eq

test('where LocalSR keeps its settings', function()
  eq(Recipes.settingsPath('mac', '/Users/me'), '/Users/me/Library/Application Support/LocalSR/next/settings.json')
  eq(Recipes.settingsPath('win', 'C:\\Users\\me'), 'C:\\Users\\me\\AppData\\Local\\LocalSR\\next\\settings.json')
  eq(Recipes.settingsPath('linux', '/home/me'), nil)
end)

test('where LocalSR keeps the plug-in token: beside its settings', function()
  eq(Recipes.tokenPath('mac', '/Users/me/'), '/Users/me/Library/Application Support/LocalSR/next/plugin-token')
  eq(Recipes.tokenPath('win', 'C:\\Users\\me\\'), 'C:\\Users\\me\\AppData\\Local\\LocalSR\\next\\plugin-token')
  eq(Recipes.tokenPath('linux', '/home/me'), nil)
end)

test('on Windows the Local AppData folder from the environment wins over the default', function()
  eq(Recipes.tokenPath('win', 'C:\\Users\\me', 'E:\\Profiles\\me\\Local\\'), 'E:\\Profiles\\me\\Local\\LocalSR\\next\\plugin-token')
  eq(Recipes.settingsPath('win', 'C:\\Users\\me', 'E:\\L'), 'E:\\L\\LocalSR\\next\\settings.json')
  eq(Recipes.settingsPath('win', 'C:\\Users\\me', ''), 'C:\\Users\\me\\AppData\\Local\\LocalSR\\next\\settings.json')
  eq(Recipes.settingsPath('mac', '/Users/me', 'E:\\L'), '/Users/me/Library/Application Support/LocalSR/next/settings.json')
end)

test('recipe names: in order, once each, only those LocalSR can match', function()
  local text = '{"schema_version":2,"ui":{"output_directory":"/x"},"recipes":[{"name":"Portraits","id":"1"},{"name":" Scans "},{"name":"Portraits"},{"name":""},{"id":"no-name"},{"name":"' .. string.rep('y', 61) .. '"}, null, 4]}'
  eq(Recipes.names(text), { 'Portraits', 'Scans' })
end)

test('settings that cannot be read give no recipes', function()
  eq(Recipes.names('not json'), {})
  eq(Recipes.names('{}'), {})
  eq(Recipes.names('{"recipes": 4}'), {})
  eq(Recipes.names('null'), {})
end)

test('the picker starts with the app settings and the presets', function()
  local choices = Recipes.choices({ 'A', 'B' })
  local ids = {}
  for _, choice in ipairs(choices) do ids[#ids + 1] = choice.id end
  eq(ids, { 'app', 'preset:quick', 'preset:best', 'recipe:A', 'recipe:B' })
  eq(choices[4], { id = 'recipe:A', title = 'A', kind = 'recipe', value = 'A' })
end)

test('Lightroom takes JPEG, PNG, TIFF, PSD and DNG results, not WebP', function()
  for _, name in ipairs({ 'a.png', 'a.PNG', 'a.jpg', 'a.jpeg', 'a.tif', 'a.tiff', 'a.psd', 'a.dng' }) do
    eq(Results.isImportable('/o/' .. name), true, name)
  end
  for _, name in ipairs({ 'a.webp', 'a.avif', 'a.jp2', 'a' }) do
    eq(Results.isImportable('/o/' .. name), false, name)
  end
  H.truthy(Results.unsupportedMessage('/o/a.webp'):find('WEBP'))
end)

test('a result belongs to the input whose path it names with exact case on either platform', function()
  local inputs = { { path = 'C:\\Temp\\a.tif', id = 1 }, { path = '/tmp/b.tif', id = 2 } }
  eq(Results.inputFor(inputs, 'c:/Temp/a.tif').id, 1)
  eq(Results.inputFor(inputs, '\\\\?\\C:\\Temp\\a.tif').id, 1)
  eq(Results.inputFor(inputs, 'c:/temp/A.tif'), nil)
  eq(Results.inputFor(inputs, '/tmp/b.tif').id, 2)
  eq(Results.inputFor(inputs, '/tmp/B.tif'), nil)
end)

test('recipe 60-character limit counts Unicode code points rather than byte length', function()
  local umlaut60 = string.rep('\195\188', 60)
  local umlaut61 = string.rep('\195\188', 61)
  local cjk25 = string.rep('\231\133\167', 25)
  local text = '{"recipes":[{"name":"' .. umlaut60 .. '"},{"name":"' .. umlaut61 .. '"},{"name":"' .. cjk25 .. '"}]}'
  eq(Recipes.names(text), { umlaut60, cjk25 })
end)
