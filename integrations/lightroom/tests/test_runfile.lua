local H = require 'harness'
local Json = require 'Json'
local RunFile = require 'RunFile'
local test, eq = H.test, H.eq

local function options(extra)
  local base = {
    files = { { path = '/Users/me/Pictures/2026/IMG_0001.tif' }, { path = '/tmp/LocalSR-1/IMG_0002.tif', outputDir = '/Users/me/Pictures/2026' } },
    choice = { kind = 'preset', value = 'best' },
    resultFile = '/tmp/LocalSR-1/progress.localsr-result.json',
    outputDir = '/Users/me/Pictures/LocalSR Results',
  }
  for key, value in pairs(extra or {}) do base[key] = value end
  return base
end

test('builds the request as the host documents it', function()
  local request = RunFile.build(options())
  eq(request, {
    version = 1, auto_start = true, preset = 'best',
    files = { '/Users/me/Pictures/2026/IMG_0001.tif', { path = '/tmp/LocalSR-1/IMG_0002.tif', output_dir = '/Users/me/Pictures/2026' } },
    result_file = '/tmp/LocalSR-1/progress.localsr-result.json',
    output_dir = '/Users/me/Pictures/LocalSR Results',
  })
end)

test('is the file the host reads in its own tests (integrations/contract)', function()
  local handle = assert(io.open('../../contract/example.localsr-run', 'rb'))
  local fixture = Json.decode(handle:read('*a'))
  handle:close()
  eq(Json.decode(RunFile.serialize(RunFile.build(options()))), fixture)
end)

test('presets, recipes and the app choice', function()
  eq(RunFile.build(options({ choice = { kind = 'app' } })).preset, nil)
  local request = RunFile.build(options({ choice = { kind = 'recipe', value = '  Portraits ' } }))
  eq(request.recipe, 'Portraits')
  eq(request.preset, nil)
  H.throws(function() RunFile.build(options({ choice = { kind = 'preset', value = 'fast' } })) end, 'Unknown preset')
  H.throws(function() RunFile.build(options({ choice = { kind = 'recipe', value = '  ' } })) end, 'empty')
  H.throws(function() RunFile.build(options({ choice = { kind = 'recipe', value = string.rep('x', 61) } })) end, '60')
end)

test('refuses what the host would drop', function()
  H.throws(function() RunFile.build(options({ files = {} })) end, 'nothing')
  H.throws(function() RunFile.build(options({ files = { { path = 'a.tif' } } })) end, 'absolute')
  H.throws(function() RunFile.build(options({ resultFile = '/tmp/x/progress.json' })) end, 'localsr%-result%.json')
  H.throws(function() RunFile.build(options({ outputDir = 'results' })) end, 'absolute')
  H.throws(function() RunFile.build(options({ files = { { path = '/a.tif', outputDir = 'rel' } } })) end, 'absolute')
end)

test('Windows paths and non-ASCII names survive serialisation', function()
  local request = RunFile.build(options({
    files = { { path = 'C:\\Users\\M\195\188ller\\Temp\\a b.tif', outputDir = 'D:\\Photos\\2026' } },
    resultFile = 'C:\\Users\\M\195\188ller\\Temp\\progress.localsr-result.json',
    outputDir = false,
  }))
  local text = RunFile.serialize(request)
  eq(text:sub(-1), '\n')
  eq(Json.decode(text).files[1], { path = 'C:\\Users\\M\195\188ller\\Temp\\a b.tif', output_dir = 'D:\\Photos\\2026' })
  H.truthy(text:find('C:\\\\Users\\\\M\195\188ller', 1, true))
end)
