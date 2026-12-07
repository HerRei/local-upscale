local H = require 'harness'
local Json = require 'Json'
local RunFile = require 'RunFile'
local test, eq = H.test, H.eq

local TOKEN = string.rep('0123456789abcdef', 4)

local function options(extra)
  local base = {
    token = TOKEN,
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
    version = 1, plugin_token = TOKEN, auto_start = true, preset = 'best',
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

test('the request carries LocalSR\'s token, and is not made without it', function()
  H.throws(function() RunFile.build(options({ token = false })) end, 'token')
  H.throws(function() RunFile.build(options({ token = 'abc' })) end, 'token')
  eq(RunFile.parseToken(TOKEN .. '\n'), TOKEN)
  eq(RunFile.parseToken('  ' .. TOKEN .. '\r\n'), TOKEN)
  for _, wrong in ipairs({ '', TOKEN:sub(2), TOKEN .. '0', TOKEN:upper(), 'x' .. TOKEN:sub(2), TOKEN .. ' x' }) do
    eq(RunFile.parseToken(wrong), nil, wrong)
  end
  eq(RunFile.parseToken(nil), nil)
end)

test('at most 1000 files and 100 output folders, as LocalSR takes them', function()
  local files = {}
  for index = 1, 1001 do files[index] = { path = '/p/' .. index .. '.tif' } end
  H.throws(function() RunFile.build(options({ files = files, outputDir = false })) end, '1000')
  files[1001] = nil
  eq(#RunFile.build(options({ files = files, outputDir = false })).files, 1000)
  local spread = {}
  for index = 1, 101 do spread[index] = { path = '/p/' .. index .. '.tif', outputDir = '/Users/me/' .. index } end
  H.throws(function() RunFile.build(options({ files = spread, outputDir = false })) end, '100 folders')
  spread[101] = nil
  eq(#RunFile.build(options({ files = spread, outputDir = false })).files, 100)
  H.throws(function() RunFile.build(options({ files = spread })) end, '100 folders')
end)

test('an original LocalSR would refuse by its name is refused here, with its name', function()
  H.throws(function() RunFile.build(options({ files = { { path = '/Users/me/AUX.tif' } }, outputDir = false })) end, 'AUX%.tif')
  H.throws(function() RunFile.build(options({ outputDir = '/Users/me/out.' })) end, 'output folder')
end)

test('RunFile accepts 60 non-ASCII characters and rejects host-refused output folders or traversal', function()
  local umlaut60 = string.rep('\195\188', 60)
  local umlaut61 = string.rep('\195\188', 61)
  eq(RunFile.build(options({ choice = { kind = 'recipe', value = umlaut60 } })).recipe, umlaut60)
  H.throws(function() RunFile.build(options({ choice = { kind = 'recipe', value = umlaut61 } })) end, '60')
  H.throws(function() RunFile.build(options({ outputDir = '/Users/me' })) end, 'output folder')
  H.throws(function() RunFile.build(options({ outputDir = '/' })) end, 'output folder')
  H.throws(function() RunFile.build(options({ outputDir = 'C:\\Windows\\out' })) end, 'output folder')
  H.throws(function() RunFile.build(options({ files = { { path = '/Users/me/../a.tif' } }, outputDir = false })) end, '%.%.')
end)
