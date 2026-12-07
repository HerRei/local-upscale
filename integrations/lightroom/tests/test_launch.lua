local H = require 'harness'
local Launch = require 'Launch'
local test, eq = H.test, H.eq

test('macOS: by name first, then by file type', function()
  eq(Launch.commands('mac', '/var/folders/x/LocalSR-1/request.localsr-run'), {
    "open -a 'LocalSR' '/var/folders/x/LocalSR-1/request.localsr-run'",
    "open '/var/folders/x/LocalSR-1/request.localsr-run'",
  })
end)

test('macOS: a path with a quote or a space is one word', function()
  local commands = Launch.commands('mac', "/Users/o'neil/My Temp/r.localsr-run", '/Applications/My LocalSR.app')
  eq(commands, { "open -a '/Applications/My LocalSR.app' '/Users/o'\\''neil/My Temp/r.localsr-run'" })
end)

test('Windows: start returns at once, and the whole line is wrapped in quotes', function()
  eq(Launch.commands('win', 'C:\\Users\\me\\AppData\\Local\\Temp\\LocalSR-1\\request.localsr-run'), {
    '"start "" "C:\\Users\\me\\AppData\\Local\\Temp\\LocalSR-1\\request.localsr-run""',
  })
  eq(Launch.commands('win', 'C:\\My Temp\\r.localsr-run', 'C:\\Program Files\\LocalSR\\LocalSR.exe'), {
    '"start "" "C:\\Program Files\\LocalSR\\LocalSR.exe" "C:\\My Temp\\r.localsr-run""',
  })
end)

test('a path that cannot be quoted is refused with the reason', function()
  local commands, message = Launch.commands('win', 'C:\\100%\\r.localsr-run')
  eq(commands, nil)
  H.truthy(message:find('percent'))
  eq((Launch.commands('mac', '')), nil)
  eq((Launch.commands('win', 'C:\\r.localsr-run', 'C:\\a"b.exe')), nil)
end)

test('run tries the commands until one returns 0 and stops there', function()
  local seen = {}
  local ok = Launch.run(function(command) seen[#seen + 1] = command; return #seen == 2 and 0 or 1 end, { 'a', 'b', 'c' })
  eq(ok, true)
  eq(seen, { 'a', 'b' })
end)

test('run reports a failure in words', function()
  local ok, message = Launch.run(function() return 1 end, { 'a' })
  eq(ok, false)
  H.truthy(message:find('LocalSR could not be started'))
  H.truthy(message:find('Plug%-in Manager'))
end)

test('Launch.commands trims whitespace around appPath', function()
  eq(Launch.commands('mac', '/tmp/r.localsr-run', '   '), {
    "open -a 'LocalSR' '/tmp/r.localsr-run'",
    "open '/tmp/r.localsr-run'",
  })
  eq(Launch.commands('mac', '/tmp/r.localsr-run', '  /Applications/LocalSR.app  '), {
    "open -a '/Applications/LocalSR.app' '/tmp/r.localsr-run'",
  })
end)
