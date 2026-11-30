-- One round trip for the selected photos: get an input file for each, ask LocalSR to
-- enhance them, wait, bring each result back next to its original. Everything that touches
-- Lightroom or the file system is in `deps`, so the sequence is tested without Lightroom.

local Paths = require 'Paths'
local RunFile = require 'RunFile'
local Launch = require 'Launch'
local Report = require 'Report'
local Results = require 'Results'

local Session = {}

--- deps:
---   platform                                  'mac' or 'win'
---   createSessionFolder() -> path             a new empty folder for this run
---   prepareInputs(photos, source, folder) -> inputs, problems
---       inputs: list of {photo=, path=, originalFolder=, temporary=boolean}
---   writeText(path, text) -> ok, message
---   readText(path) -> text or nil
---   deleteFile(path)                          best effort
---   execute(command) -> exit code
---   importResult(photo, path, stack) -> ok, message
---   sleep(seconds), now() -> seconds
---   progress: { setCaption(text), setPortion(done, total), isCanceled() }
--- options: photos, source ('edits' or 'original'), placement ('beside' or 'folder'),
---   resultsFolder (for 'folder'), stack (boolean), choice, appPath, ackTimeout, poll,
---   token (LocalSR's plug-in token, nil when it could not be read).
---
--- Returns { outcome, imported = n, problems = {{source=, message=}}, message }.
Session.NO_TOKEN_MESSAGE = 'LocalSR\'s plug-in token was not found. Open LocalSR once, then try again. '
  .. '(The plug-in works with an installed LocalSR, not with a portable copy.)'

function Session.run(deps, options)
  local progress = deps.progress
  -- Without the token LocalSR would only add the files and start nothing: say so now.
  if options.token == nil then
    return { outcome = 'no-token', imported = 0, problems = {}, message = Session.NO_TOKEN_MESSAGE }
  end
  progress.setCaption('Preparing the photos\226\128\166')
  local folder = deps.createSessionFolder()
  local rawInputs, prepareProblems = deps.prepareInputs(options.photos, options.source, folder)
  local problems = {}
  for _, problem in ipairs(prepareProblems or {}) do
    problems[#problems + 1] = problem
  end

  -- One input per path: two virtual copies of one original are one file for LocalSR.
  local inputs, byPath = {}, {}
  for _, input in ipairs(rawInputs) do
    if not byPath[input.path] then
      byPath[input.path] = true
      inputs[#inputs + 1] = input
    end
  end
  if #inputs == 0 then
    return { outcome = 'nothing', imported = 0, problems = problems, message = 'None of the selected photos could be prepared.' }
  end

  local files = {}
  for index, input in ipairs(inputs) do
    local outputDir = options.placement == 'folder' and options.resultsFolder or input.originalFolder
    files[index] = { path = input.path, outputDir = outputDir }
  end
  local resultFile = Paths.join(folder, 'progress' .. RunFile.RESULT_SUFFIX)
  local runFile = Paths.join(folder, 'request.' .. RunFile.EXTENSION)

  local built, request = pcall(RunFile.build, {
    token = options.token, files = files, choice = options.choice, resultFile = resultFile,
  })
  if not built then
    return { outcome = 'invalid', imported = 0, problems = problems, message = tostring(request) }
  end
  local written, writeMessage = deps.writeText(runFile, RunFile.serialize(request))
  if not written then
    deps.deleteFile(runFile)
    return { outcome = 'invalid', imported = 0, problems = problems, message = writeMessage or 'The request file could not be written.' }
  end

  -- The request carries LocalSR's token: it is deleted as soon as LocalSR has answered, and
  -- on every way out that ends the wait.
  local requestDeleted = false
  local function deleteRequest()
    if not requestDeleted then
      requestDeleted = true
      deps.deleteFile(runFile)
    end
  end

  progress.setCaption('Opening LocalSR\226\128\166')
  local commands, commandMessage = Launch.commands(deps.platform, runFile, options.appPath)
  if not commands then
    deleteRequest()
    return { outcome = 'launch-failed', imported = 0, problems = problems, message = commandMessage }
  end
  local launched, launchMessage = Launch.run(deps.execute, commands)
  if not launched then
    deleteRequest()
    return { outcome = 'launch-failed', imported = 0, problems = problems, message = launchMessage }
  end

  local imported = {}
  local importedCount = 0
  local stack = options.stack and options.placement ~= 'folder'

  local function importUsable(report)
    for _, item in ipairs(Report.usableResults(report)) do
      if not imported[item.source] then
        imported[item.source] = true
        local input = Results.inputFor(inputs, item.source)
        if input == nil then
          problems[#problems + 1] = { source = item.source, message = 'LocalSR reported a file that was not sent.' }
        elseif not Results.isImportable(item.output) then
          problems[#problems + 1] = { source = item.source, message = Results.unsupportedMessage(item.output) }
        else
          local ok, message = deps.importResult(input.photo, Paths.plain(item.output), stack)
          if ok then
            importedCount = importedCount + 1
          else
            problems[#problems + 1] = { source = item.source, message = message or 'Lightroom could not import the result.' }
          end
        end
      end
    end
  end

  progress.setCaption('Waiting for LocalSR\226\128\166')
  local outcome, report, watchMessage = Report.watch({
    readReport = function() return deps.readText(resultFile) end,
    sleep = deps.sleep,
    now = deps.now,
    isCancelled = function() return progress.isCanceled() end,
    onUpdate = function(current)
      deleteRequest()
      local summary = Report.summarize(current)
      progress.setPortion(summary.ended, summary.total)
      if current.state == 'waiting' then
        progress.setCaption('LocalSR has the request and will start soon\226\128\166')
      else
        progress.setCaption('LocalSR is working: ' .. summary.ended .. ' of ' .. summary.total .. ' done')
      end
      importUsable(current)
    end,
  }, { ackTimeout = options.ackTimeout, poll = options.poll })
  deleteRequest()

  if outcome == 'cancelled' then
    return { outcome = outcome, imported = importedCount, problems = problems,
             message = 'Stopped waiting. LocalSR keeps working; results already imported stay in the catalog.' }
  elseif outcome == 'no-answer' then
    return { outcome = outcome, imported = 0, problems = problems,
             message = 'LocalSR did not answer. Start LocalSR once yourself and try again.' }
  elseif outcome == 'unsupported' then
    return { outcome = outcome, imported = importedCount, problems = problems,
             message = (watchMessage or 'The result file is of a newer version.') .. ' Update the plug-in.' }
  end

  for _, problem in ipairs(Report.problems(report)) do
    problems[#problems + 1] = problem
  end
  -- Our own copies and the request are no longer needed; originals and results stay.
  for _, input in ipairs(inputs) do
    if input.temporary then
      deps.deleteFile(input.path)
    end
  end
  deps.deleteFile(resultFile)

  local message = importedCount .. ' of ' .. #inputs .. ' photos enhanced.'
  return { outcome = 'finished', imported = importedCount, problems = problems, message = message }
end

return Session
