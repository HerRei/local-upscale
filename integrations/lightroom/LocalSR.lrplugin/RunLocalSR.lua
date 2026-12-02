-- The menu command "Edit in LocalSR…": asks what to do, then runs one round trip
-- (Session.lua) with the real Lightroom services. The decisions are made in the other
-- modules; this file only connects them to Lightroom.

local LrApplication = import 'LrApplication'
local LrBinding = import 'LrBinding'
local LrDate = import 'LrDate'
local LrDialogs = import 'LrDialogs'
local LrExportSession = import 'LrExportSession'
local LrFileUtils = import 'LrFileUtils'
local LrFunctionContext = import 'LrFunctionContext'
local LrPathUtils = import 'LrPathUtils'
local LrPrefs = import 'LrPrefs'
local LrProgressScope = import 'LrProgressScope'
local LrTasks = import 'LrTasks'
local LrUUID = import 'LrUUID'
local LrView = import 'LrView'

local Paths = require 'Paths'
local Recipes = require 'Recipes'
local RunFile = require 'RunFile'
local Session = require 'Session'

local platform = WIN_ENV and 'win' or 'mac'
local bind = LrView.bind

local function readText(path, maxBytes)
  if not LrFileUtils.exists(path) then
    return nil
  end
  if maxBytes ~= nil then
    local attributes = LrFileUtils.fileAttributes(path)
    if attributes and attributes.fileSize and attributes.fileSize > maxBytes then
      return nil
    end
  end
  local handle = io.open(path, 'rb')
  if handle then
    local text = maxBytes ~= nil and handle:read(maxBytes + 1) or handle:read('*a')
    handle:close()
    if text == nil or (maxBytes ~= nil and #text > maxBytes) then
      return nil
    end
    return text
  end
  if LrFileUtils.readFile then
    local text = LrFileUtils.readFile(path)
    if text == nil or (maxBytes ~= nil and #text > maxBytes) then
      return nil
    end
    return text
  end
  return nil
end

local function writeText(path, text)
  local handle, message = io.open(path, 'wb')
  if not handle then
    return false, message
  end
  handle:write(text)
  handle:close()
  return true
end

-- CSPRNG lowercase hex identifier: /dev/urandom on macOS, LrUUID on Windows.
local function randomHex(length)
  if not WIN_ENV then
    local handle = io.open('/dev/urandom', 'rb')
    if handle then
      local raw = handle:read(math.ceil(length / 2))
      handle:close()
      if raw and #raw >= math.ceil(length / 2) then
        local out = {}
        for index = 1, #raw do
          out[index] = string.format('%02x', raw:byte(index))
        end
        return table.concat(out):sub(1, length)
      end
    end
  end
  local pieces = {}
  local total = 0
  while total < length do
    local chunk = tostring(LrUUID.generateUUID()):gsub('%-', ''):lower()
    pieces[#pieces + 1] = chunk
    total = total + #chunk
  end
  return table.concat(pieces):sub(1, length)
end

-- Windows names the Local AppData folder in the environment; it may not be under the home.
-- Read only where Lightroom's Lua offers the call (its SDK does not promise getenv).
local getenv = rawget(os, 'getenv')
local localAppData = WIN_ENV and type(getenv) == 'function' and getenv('LOCALAPPDATA') or nil

local function savedRecipeNames()
  local home = LrPathUtils.getStandardFilePath('home')
  local path = Recipes.settingsPath(platform, home, localAppData)
  local text = path and readText(path, 4 * 1024 * 1024)
  return text and Recipes.names(text) or {}
end

-- The token LocalSR keeps in its profile; run files without it only add their files.
local function pluginToken()
  local home = LrPathUtils.getStandardFilePath('home')
  local path = Recipes.tokenPath(platform, home, localAppData)
  local text = path and readText(path, 1024)
  return text and RunFile.parseToken(text) or nil
end

local function newSessionFolder()
  local temp = LrPathUtils.getStandardFilePath('temp')
  for _ = 1, 8 do
    local name = 'LocalSR-' .. randomHex(32)
    local folder = LrPathUtils.child(temp, name)
    if not WIN_ENV then
      local quoted = Paths.quote(folder, 'mac')
      if quoted and LrTasks.execute('mkdir -m 700 ' .. quoted) == 0 then
        return folder
      end
    else
      local quoted = Paths.quote(folder, 'win')
      if quoted and LrTasks.execute('cmd /V:OFF /C "mkdir ' .. quoted .. '"') == 0 then
        return folder
      end
    end
  end
  return nil, 'LocalSR\'s session folder could not be created exclusively.'
end

-- Deletes a file; true when it is gone.
local function deleteFile(path)
  if LrFileUtils.exists(path) then
    LrFileUtils.delete(path)
  end
  return not LrFileUtils.exists(path)
end

local function privateRequestPath(requestId)
  local home = LrPathUtils.getStandardFilePath('home')
  local dir = Recipes.requestsDir(platform, home, localAppData)
  if not dir then
    return nil, nil
  end
  return dir, Paths.join(dir, requestId .. '.json')
end

local function writePrivateRequest(requestId, text)
  if not RunFile.isValidId(requestId) then
    return false, 'Invalid request reference identifier.'
  end
  local dir, path = privateRequestPath(requestId)
  if not dir or not path then
    return false, 'LocalSR\'s profile folder could not be resolved.'
  end
  if not WIN_ENV then
    local quotedDir = Paths.quote(dir, 'mac')
    if not quotedDir or LrTasks.execute('mkdir -p -m 700 ' .. quotedDir .. ' && chmod 700 ' .. quotedDir) ~= 0 then
      return false, 'LocalSR\'s private request directory could not be prepared.'
    end
  else
    LrFileUtils.createAllDirectories(dir)
  end
  if LrFileUtils.exists(path) then
    return false, 'A private request with this identifier already exists.'
  end
  local ok, message = writeText(path, text)
  if not ok then
    return false, message
  end
  if not WIN_ENV then
    local quotedPath = Paths.quote(path, 'mac')
    if not quotedPath or LrTasks.execute('chmod 600 ' .. quotedPath) ~= 0 then
      deleteFile(path)
      return false, 'LocalSR\'s private request file could not be made private.'
    end
  end
  return true
end

local function deletePrivateRequest(requestId)
  if not RunFile.isValidId(requestId) then
    return true
  end
  local _, path = privateRequestPath(requestId)
  if not path then
    return true
  end
  return deleteFile(path)
end

local function verifyOutputFile(path, expectedDir)
  if not Paths.isDirectChild(expectedDir, path) then
    return false
  end
  if LrFileUtils.exists(path) ~= 'file' then
    return false
  end
  if not WIN_ENV then
    local quoted = Paths.quote(path, 'mac')
    return quoted ~= nil and LrTasks.execute('test ! -L ' .. quoted .. ' && test -f ' .. quoted) == 0
  end
  local quoted = Paths.quote(path, 'win')
  if not quoted then
    return false
  end
  local isReparse = LrTasks.execute('cmd /V:OFF /C "dir /A:L ' .. quoted .. ' >NUL 2>&1"') == 0
  return not isReparse
end

-- Requests that earlier runs had to leave in private storage or session folders, once old.
local function removeStaleRequests(seconds)
  local home = LrPathUtils.getStandardFilePath('home')
  local requestsDir = Recipes.requestsDir(platform, home, localAppData)
  if requestsDir and LrFileUtils.exists(requestsDir) == 'directory' then
    for entry in LrFileUtils.directoryEntries(requestsDir) do
      local leaf = LrPathUtils.leafName(entry)
      if leaf:match('^[0-9a-f]+%.json$') and #leaf == 37 then
        local attributes = LrFileUtils.fileAttributes(entry)
        local modified = attributes and attributes.fileModificationDate
        if modified and LrDate.currentTime() - modified > seconds then
          deleteFile(entry)
        end
      end
    end
  end
  local temp = LrPathUtils.getStandardFilePath('temp')
  for folder in LrFileUtils.directoryEntries(temp) do
    if LrPathUtils.leafName(folder):sub(1, 8) == 'LocalSR-' then
      local request = LrPathUtils.child(folder, 'request.localsr-run')
      local attributes = LrFileUtils.exists(request) and LrFileUtils.fileAttributes(request)
      local modified = attributes and attributes.fileModificationDate
      if modified and LrDate.currentTime() - modified > seconds then
        deleteFile(request)
      end
    end
  end
end

-- Lightroom renders the photos with their edits, as 16-bit TIFF files in the session folder.
local function renderCopies(photos, folder)
  local inputs, problems = {}, {}
  local session = LrExportSession {
    photosToExport = photos,
    exportSettings = {
      LR_format = 'TIFF',
      LR_export_bitDepth = 16,
      LR_export_colorSpace = 'sRGB',
      LR_export_destinationType = 'specificFolder',
      LR_export_destinationPathPrefix = folder,
      LR_export_useSubfolder = false,
      LR_collisionHandling = 'rename',
      LR_reimportExportedPhoto = false,
      LR_renamingTokensOn = false,
      LR_size_doConstrain = false,
      LR_outputSharpeningOn = false,
      LR_includeVideoFiles = false,
    },
  }
  for _, rendition in session:renditions { stopIfCanceled = true } do
    local ok, pathOrMessage = rendition:waitForRender()
    local original = rendition.photo:getRawMetadata('path')
    if ok then
      inputs[#inputs + 1] = {
        photo = rendition.photo, path = pathOrMessage,
        originalFolder = LrPathUtils.parent(original), temporary = true,
      }
    else
      problems[#problems + 1] = { source = original, message = tostring(pathOrMessage) }
    end
  end
  return inputs, problems
end

local function useOriginals(photos)
  local inputs, problems = {}, {}
  for _, photo in ipairs(photos) do
    local path = photo:getRawMetadata('path')
    if path and LrFileUtils.exists(path) then
      inputs[#inputs + 1] = { photo = photo, path = path, originalFolder = LrPathUtils.parent(path), temporary = false }
    else
      problems[#problems + 1] = { source = tostring(path), message = 'The original file is not available.' }
    end
  end
  return inputs, problems
end

local function prepareInputs(photos, source, folder)
  local usable, problems = {}, {}
  for _, photo in ipairs(photos) do
    if photo:getRawMetadata('isVideo') then
      problems[#problems + 1] = { source = photo:getRawMetadata('path') or '', message = 'Videos are not sent to LocalSR from Lightroom.' }
    else
      usable[#usable + 1] = photo
    end
  end
  local inputs, more
  if source == 'original' then
    inputs, more = useOriginals(usable)
  else
    inputs, more = renderCopies(usable, folder)
  end
  for _, problem in ipairs(more) do
    problems[#problems + 1] = problem
  end
  return inputs, problems
end

local function importResult(catalog, photo, path, stack)
  local ok, message = LrTasks.pcall(function()
    catalog:withWriteAccessDo('Add LocalSR result', function()
      if stack then
        catalog:addPhoto(path, photo, 'above')
      else
        catalog:addPhoto(path)
      end
    end)
  end)
  if not ok then
    return false, tostring(message)
  end
  return true
end

local function askWhatToDo(context, prefs)
  local names = savedRecipeNames()
  local choices = Recipes.choices(names)
  local items = {}
  for _, choice in ipairs(choices) do
    items[#items + 1] = { title = choice.title, value = choice.id }
  end

  local props = LrBinding.makePropertyTable(context)
  props.choiceId = prefs.choiceId or 'app'
  props.source = prefs.source or 'edits'
  props.placement = prefs.placement or 'beside'
  props.stack = prefs.stack ~= false

  local f = LrView.osFactory()
  local contents = f:column {
    bind_to_object = props,
    spacing = f:control_spacing(),
    f:row {
      f:static_text { title = 'Settings:', width = LrView.share 'localsr_label' },
      f:popup_menu { value = bind 'choiceId', items = items, width_in_chars = 28 },
    },
    f:row {
      f:static_text { title = 'Send:', width = LrView.share 'localsr_label' },
      f:column {
        f:radio_button { title = 'My photos with their Lightroom edits (16-bit TIFF copies)', value = bind 'source', checked_value = 'edits' },
        f:radio_button { title = 'The original files', value = bind 'source', checked_value = 'original' },
      },
    },
    f:row {
      f:static_text { title = 'Save results:', width = LrView.share 'localsr_label' },
      f:column {
        f:radio_button { title = 'Beside the originals', value = bind 'placement', checked_value = 'beside' },
        f:radio_button { title = 'In the results folder from the Plug-in Manager', value = bind 'placement', checked_value = 'folder' },
      },
    },
    f:row {
      f:spacer { width = LrView.share 'localsr_label' },
      f:checkbox { title = 'Stack each result with its original (only beside the originals)', value = bind 'stack' },
    },
  }
  local answer = LrDialogs.presentModalDialog {
    title = 'Edit in LocalSR', contents = contents, actionVerb = 'Enhance',
  }
  if answer ~= 'ok' then
    return nil
  end
  prefs.choiceId, prefs.source, prefs.placement, prefs.stack = props.choiceId, props.source, props.placement, props.stack
  local choice
  for _, candidate in ipairs(choices) do
    if candidate.id == props.choiceId then
      choice = candidate
    end
  end
  return { choice = choice, source = props.source, placement = props.placement, stack = props.stack }
end

local function describe(result)
  local lines = { result.message }
  for index, problem in ipairs(result.problems) do
    if index > 6 then
      lines[#lines + 1] = '\226\128\166 and ' .. (#result.problems - 6) .. ' more.'
      break
    end
    lines[#lines + 1] = Paths.leafName(problem.source) .. ': ' .. problem.message
  end
  return table.concat(lines, '\n')
end

LrTasks.startAsyncTask(function()
  LrFunctionContext.callWithContext('LocalSR', function(context)
    local catalog = LrApplication.activeCatalog()
    local photos = catalog:getTargetPhotos()
    if #photos == 0 then
      LrDialogs.message('LocalSR', 'Select one or more photos first.', 'info')
      return
    end
    local prefs = LrPrefs.prefsForPlugin()
    local wanted = askWhatToDo(context, prefs)
    if not wanted then
      return
    end

    local resultsFolder = prefs.resultsFolder
    if resultsFolder == nil or resultsFolder == '' then
      resultsFolder = LrPathUtils.child(LrPathUtils.getStandardFilePath('pictures'), 'LocalSR Results')
    end

    local scope = LrProgressScope { title = 'LocalSR', functionContext = context }
    scope:setCancelable(true)
    local result = Session.run({
      platform = platform,
      randomHex = randomHex,
      createSessionFolder = newSessionFolder,
      prepareInputs = prepareInputs,
      writePrivateRequest = writePrivateRequest,
      deletePrivateRequest = deletePrivateRequest,
      verifyOutputFile = verifyOutputFile,
      writeText = writeText,
      readText = readText,
      deleteFile = deleteFile,
      removeStaleRequests = function(seconds) pcall(removeStaleRequests, seconds) end,
      execute = LrTasks.execute,
      importResult = function(photo, path, stack) return importResult(catalog, photo, path, stack) end,
      sleep = LrTasks.sleep,
      now = LrDate.currentTime,
      progress = {
        setCaption = function(text) scope:setCaption(text) end,
        setPortion = function(done, total) scope:setPortionComplete(done, total) end,
        isCanceled = function() return scope:isCanceled() end,
      },
    }, {
      photos = photos,
      source = wanted.source,
      placement = wanted.placement,
      resultsFolder = resultsFolder,
      stack = wanted.stack,
      choice = wanted.choice,
      appPath = prefs.appPath,
      token = pluginToken(),
    })
    scope:done()
    local failed = result.imported == 0 or #result.problems > 0
    LrDialogs.message('LocalSR', describe(result), failed and 'warning' or 'info')
  end)
end)
