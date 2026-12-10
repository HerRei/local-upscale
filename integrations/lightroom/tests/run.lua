-- Runs every test file: `cd integrations/lightroom/tests && luajit run.lua`.
-- Lightroom embeds Lua 5.1; LuaJIT is the same language (brew install luajit).
package.path = '../LocalSR.lrplugin/?.lua;./?.lua;' .. package.path
local Harness = require 'harness'
for _, name in ipairs({
  'test_json', 'test_paths', 'test_runfile', 'test_launch', 'test_report',
  'test_recipes_results', 'test_session', 'test_plugin_files',
}) do
  require(name)
end
Harness.finish()
