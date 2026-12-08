-- A tiny test harness: no dependencies, runs under LuaJIT (Lua 5.1, which is what
-- Lightroom Classic embeds). `test(name, function)`; `eq`, `truthy`, `throws`.

local Harness = { passed = 0, failed = 0, failures = {} }

local function show(value)
  if type(value) == 'table' then
    local keys = {}
    for key in pairs(value) do keys[#keys + 1] = key end
    table.sort(keys, function(a, b) return tostring(a) < tostring(b) end)
    local parts = {}
    for _, key in ipairs(keys) do parts[#parts + 1] = tostring(key) .. '=' .. show(value[key]) end
    return '{' .. table.concat(parts, ', ') .. '}'
  end
  return type(value) == 'string' and string.format('%q', value) or tostring(value)
end

local function equal(a, b)
  if type(a) ~= type(b) then return false end
  if type(a) ~= 'table' then return a == b end
  for key, value in pairs(a) do
    if not equal(value, b[key]) then return false end
  end
  for key in pairs(b) do
    if a[key] == nil then return false end
  end
  return true
end

function Harness.eq(actual, expected, label)
  if not equal(actual, expected) then
    error((label and (label .. ': ') or '') .. 'expected ' .. show(expected) .. ' but got ' .. show(actual), 2)
  end
end

function Harness.truthy(value, label)
  if not value then error((label or 'expected a true value') .. ' (got ' .. show(value) .. ')', 2) end
end

function Harness.throws(func, pattern)
  local ok, message = pcall(func)
  if ok then error('expected an error', 2) end
  if pattern and not tostring(message):find(pattern) then
    error('error ' .. show(message) .. ' does not match ' .. pattern, 2)
  end
end

function Harness.test(name, func)
  local ok, message = pcall(func)
  if ok then
    Harness.passed = Harness.passed + 1
  else
    Harness.failed = Harness.failed + 1
    Harness.failures[#Harness.failures + 1] = name .. '\n    ' .. tostring(message)
  end
end

function Harness.finish()
  for _, failure in ipairs(Harness.failures) do print('FAIL ' .. failure) end
  print(string.format('%d passed, %d failed', Harness.passed, Harness.failed))
  os.exit(Harness.failed == 0 and 0 or 1)
end

return Harness
