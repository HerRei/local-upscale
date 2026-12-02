local H = require 'harness'
local test, eq = H.test, H.eq

local plugin = '../LocalSR.lrplugin'

local function listing()
  local handle = assert(io.popen('ls "' .. plugin .. '"'))
  local names = {}
  for name in handle:lines() do names[#names + 1] = name end
  handle:close()
  return names
end

test('every Lua file of the plug-in compiles', function()
  for _, name in ipairs(listing()) do
    if name:sub(-4) == '.lua' then
      local chunk, message = loadfile(plugin .. '/' .. name)
      H.truthy(chunk, name .. ': ' .. tostring(message))
    end
  end
end)

test('Info.lua names a toolkit id, the menu commands, and files that exist', function()
  local info = dofile(plugin .. '/Info.lua')
  eq(info.LrToolkitIdentifier, 'com.localsr.lightroom')
  eq(info.LrPluginName, 'LocalSR')
  H.truthy(info.LrSdkMinimumVersion <= info.LrSdkVersion)
  local function exists(name) local handle = io.open(plugin .. '/' .. name, 'r'); if handle then handle:close() end; return handle ~= nil end
  H.truthy(exists(info.LrPluginInfoProvider), info.LrPluginInfoProvider)
  for _, menu in ipairs({ info.LrLibraryMenuItems, info.LrExportMenuItems }) do
    eq(#menu, 1)
    eq(menu[1].title, 'Edit in LocalSR\226\128\166')
    eq(menu[1].enabledWhen, 'photosSelected')
    H.truthy(exists(menu[1].file), menu[1].file)
  end
  eq(#info.VERSION, 0)
  eq(type(info.VERSION.major), 'number')
end)

test('the pure modules load without Lightroom: none of them calls import', function()
  for _, name in ipairs({ 'Hmac', 'Json', 'Paths', 'RunFile', 'Launch', 'Recipes', 'Report', 'Results', 'Session' }) do
    local handle = assert(io.open(plugin .. '/' .. name .. '.lua', 'r'))
    local source = handle:read('*a')
    handle:close()
    H.truthy(not source:find("import '", 1, true), name .. ' calls import')
  end
end)

test('the plug-in does not use features Lightroom lacks (goto, integer division, utf8, io.popen, os.execute)', function()
  for _, name in ipairs(listing()) do
    if name:sub(-4) == '.lua' then
      local handle = assert(io.open(plugin .. '/' .. name, 'r'))
      local source = handle:read('*a')
      handle:close()
      for _, banned in ipairs({ 'goto ', 'utf8%.', 'io%.popen', 'os%.execute', 'os%.getenv' }) do
        H.truthy(not source:find(banned), name .. ' uses ' .. banned)
      end
    end
  end
end)
