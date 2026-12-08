-- Starting LocalSR from Lightroom: the run file is opened by the operating system, with
-- the LocalSR app named when the user has told the plug-in where it is, or with whichever
-- application the system has registered for the file type.
--
-- LrTasks.execute waits until the command ends, so the command must return at once: `open`
-- does on macOS, and `start` does on Windows.

local Paths = require 'Paths'

local Launch = {}

--- cmd.exe drops the first and last double quote of a command line that holds several
--- quoted words; one more pair around the whole line keeps the ones that matter.
function Launch.wrapWindows(command)
  return '"' .. command .. '"'
end

--- The commands to try, in order, until one succeeds. `appPath` is optional: the .app on a
--- Mac, LocalSR.exe on Windows. Returns the list, or nil and a message.
function Launch.commands(platform, runFile, appPath)
  local run, message = Paths.quote(runFile, platform)
  if not run then
    return nil, message
  end
  local trimmedApp = type(appPath) == 'string' and appPath:gsub('^%s+', ''):gsub('%s+$', '') or ''
  local hasApp = trimmedApp ~= ''
  if platform == 'win' then
    if hasApp then
      local app, appMessage = Paths.quote(trimmedApp, platform)
      if not app then
        return nil, appMessage
      end
      return { Launch.wrapWindows('start "" ' .. app .. ' ' .. run) }
    end
    return { Launch.wrapWindows('start "" ' .. run) }
  end
  if hasApp then
    local app, appMessage = Paths.quote(trimmedApp, platform)
    if not app then
      return nil, appMessage
    end
    return { 'open -a ' .. app .. ' ' .. run }
  end
  -- By name first: it works before the system has learned the file type. Then by file type.
  return { "open -a 'LocalSR' " .. run, 'open ' .. run }
end

--- Runs the commands until one returns 0. `execute` is LrTasks.execute. Returns true, or
--- false and a message for the person using Lightroom.
function Launch.run(execute, commands)
  local last
  for _, command in ipairs(commands) do
    last = execute(command)
    if last == 0 then
      return true
    end
  end
  return false, 'LocalSR could not be started (the system answered ' .. tostring(last) ..
    '). Install LocalSR 0.7.0 or newer, start it once, or set its location in File > Plug-in Manager.'
end

return Launch
