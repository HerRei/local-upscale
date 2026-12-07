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
--- A request LocalSR never confirmed is removed by a later run once it is this old (seconds).
Session.STALE_REQUEST_SECONDS = 600
--- The photos' TIFF copies stay after a run LocalSR never answered, in case a slow LocalSR still
--- opens them; a later run removes them once they are this old (seconds), so none pile up.
Session.STALE_COPY_SECONDS = 24 * 60 * 60

local function isSessionFolder(folderName)
  return type(folderName) == 'string' and #folderName == 40 and folderName:sub(1, 8) == 'LocalSR-'
    and folderName:sub(9):match('^%x+$') ~= nil
end

--- True for a TIFF copy of ours that a later run may remove: directly in one of our session
--- folders (`LocalSR-` and 32 hex digits) and older than `STALE_COPY_SECONDS`.
function Session.isStaleCopy(folderName, fileName, ageSeconds)
  if not isSessionFolder(folderName) or type(fileName) ~= 'string' or type(ageSeconds) ~= 'number' then
    return false
  end
  local extension = (fileName:match('%.([^.]+)$') or ''):lower()
  return (extension == 'tif' or extension == 'tiff') and ageSeconds > Session.STALE_COPY_SECONDS
end

--- True for one of our session folders that a later run may remove once it is empty: as old as a
--- stale copy, so the folder of a run still exporting its photos is never touched.
function Session.isStaleFolder(folderName, ageSeconds)
  return isSessionFolder(folderName) and type(ageSeconds) == 'number' and ageSeconds > Session.STALE_COPY_SECONDS
end

Session.NO_TOKEN_MESSAGE = 'LocalSR\'s plug-in token was not found. Open LocalSR once, then try again. '
  .. '(The plug-in works with an installed LocalSR, not with a portable copy.)'

function Session.run(deps, options)
  local progress = deps.progress
  -- Without the token LocalSR would only add the files and start nothing: say so now.
  if options.token == nil then
    return { outcome = 'no-token', imported = 0, problems = {}, message = Session.NO_TOKEN_MESSAGE }
  end
  deps.removeStaleRequests(Session.STALE_REQUEST_SECONDS)
  progress.setCaption('Preparing the photos\226\128\166')
  -- The folder must be the user's alone: the request written there carries the token.
  local folder, folderMessage = deps.createSessionFolder()
  if not folder then
    return { outcome = 'invalid', imported = 0, problems = {}, message = folderMessage or 'The session folder could not be made.' }
  end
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
  local capturedDirs = {}
  for index, input in ipairs(inputs) do
    local outputDir = options.placement == 'folder' and options.resultsFolder or input.originalFolder
    input.expectedOutputDir = outputDir
    if deps.captureDirIdentity then
      if capturedDirs[outputDir] == nil then
        local identity, idError = deps.captureDirIdentity(outputDir)
        if not identity then
          return {
            outcome = 'invalid',
            imported = 0,
            problems = problems,
            message = idError or ('The output folder "' .. tostring(outputDir) .. '" could not be verified.'),
          }
        end
        capturedDirs[outputDir] = identity
      end
      input.expectedOutputDirIdentity = capturedDirs[outputDir]
    end
    files[index] = { path = input.path, outputDir = outputDir }
  end
  local sessionId = deps.randomHex(32)
  local requestId = deps.randomHex(32)
  local resultFile = Paths.join(folder, 'progress' .. RunFile.RESULT_SUFFIX)
  local runFile = Paths.join(folder, 'request.' .. RunFile.EXTENSION)

  local built, request = pcall(RunFile.build, {
    token = options.token, sessionId = sessionId, files = files, choice = options.choice, resultFile = resultFile,
  })
  if not built then
    return { outcome = 'invalid', imported = 0, problems = problems, message = tostring(request) }
  end
  local stubOk, stub = pcall(RunFile.buildReferenceStub, requestId)
  if not stubOk then
    return { outcome = 'invalid', imported = 0, problems = problems, message = tostring(stub) }
  end
  -- The authenticated request (with `plugin_token`) stays exclusively in private storage under
  -- LocalSR's profile (`plugin-requests/<requestId>.json`). The `.localsr-run` file passed to the
  -- OS launcher / file association holds ONLY `request_ref`. Both are removed once LocalSR
  -- answers or on failure, and stale leftovers are swept by `deps.removeStaleRequests`.
  local requestDeleted = false
  local function deleteRequest()
    if not requestDeleted then
      local privateDone = true
      if deps.deletePrivateRequest then
        privateDone = deps.deletePrivateRequest(requestId) or deps.deletePrivateRequest(requestId) or false
      end
      local stubDone = deps.deleteFile(runFile) or deps.deleteFile(runFile) or false
      requestDeleted = privateDone and stubDone
    end
  end
  local answered = false

  local privOk, privMessage = deps.writePrivateRequest(requestId, RunFile.serialize(request))
  if not privOk then
    deleteRequest()
    return { outcome = 'invalid', imported = 0, problems = problems, message = privMessage or 'The private request file could not be written.' }
  end
  local written, writeMessage = deps.writeText(runFile, RunFile.serialize(stub))
  if not written then
    deleteRequest()
    return { outcome = 'invalid', imported = 0, problems = problems, message = writeMessage or 'The request file could not be written.' }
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
      local input = Results.inputFor(inputs, item.source)
      local dedupKey = input and Paths.plain(input.path) or item.source
      if not imported[dedupKey] then
        imported[dedupKey] = true
        if input == nil then
          problems[#problems + 1] = { source = item.source, message = 'LocalSR reported a file that was not sent.' }
        elseif not Results.isImportable(item.output) then
          problems[#problems + 1] = { source = item.source, message = Results.unsupportedMessage(item.output) }
        elseif not Paths.isDirectChild(input.expectedOutputDir, item.output) then
          problems[#problems + 1] = { source = item.source, message = 'LocalSR reported a result outside this photo\'s approved output folder.' }
        elseif deps.verifyOutputFile and (type(item.output_sha256) ~= 'string' or #item.output_sha256 ~= 64 or item.output_sha256:match('^[0-9a-f]+$') == nil) then
          problems[#problems + 1] = { source = item.source, message = 'LocalSR reported a result without an authenticated file digest.' }
        elseif deps.verifyOutputFile and not deps.verifyOutputFile(Paths.plain(item.output), input.expectedOutputDir, input.expectedOutputDirIdentity, item.output_sha256) then
          problems[#problems + 1] = { source = item.source, message = 'LocalSR reported a result that failed integrity verification inside the approved folder.' }
        else
          local ok, message = deps.importResult(
            input.photo,
            Paths.plain(item.output),
            stack,
            input.expectedOutputDir,
            input.expectedOutputDirIdentity,
            item.output_sha256
          )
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
  local waited, outcome, report, watchMessage = pcall(Report.watch, {
    readReport = function() return deps.readText(resultFile, Report.MAX_BYTES) end,
    sleep = deps.sleep,
    now = deps.now,
    isCancelled = function() return progress.isCanceled() end,
    onUpdate = function(current)
      answered = true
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
  }, {
    ackTimeout = options.ackTimeout,
    poll = options.poll,
    expectedSessionId = sessionId,
    expectedToken = options.token,
  })
  if not waited then
    if answered then
      deleteRequest()
    end
    error(outcome, 0)
  end
  if answered or outcome == 'unsupported' or outcome == 'finished' then
    deleteRequest()
  end

  if outcome == 'cancelled' then
    return { outcome = outcome, imported = importedCount, problems = problems,
             message = answered and 'Stopped waiting. LocalSR keeps working; results already imported stay in the catalog.'
               or 'Stopped waiting. LocalSR has not confirmed that it received the request; if it does, it works on the photos and keeps the results in the folders it was given.' }
  elseif outcome == 'no-answer' then
    return { outcome = outcome, imported = 0, problems = problems,
             message = 'LocalSR did not confirm that it received the request. Start LocalSR once yourself and try again.' }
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
