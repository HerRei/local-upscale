-- The request file LocalSR reads (docs/design/adobe-plugins.md, "Run file").

local Json = require 'Json'
local Paths = require 'Paths'

local RunFile = {}

RunFile.EXTENSION = 'localsr-run'
RunFile.RESULT_SUFFIX = '.localsr-result.json'
RunFile.MAX_RECIPE_NAME = 60
RunFile.MAX_FILES = 1000
RunFile.MAX_FOLDERS = 100

--- Count Unicode scalar values in a valid multibyte string (ASCII + leading bytes).
function RunFile.codePointCount(text)
  local _, count = tostring(text or ''):gsub('[^\128-\191]', '')
  return count
end

--- True for a 32-character lowercase hex identifier (session_id or request_ref).
function RunFile.isValidId(value)
  if type(value) ~= 'string' or #value ~= 32 then
    return false
  end
  return value:match('^[0-9a-f]+$') ~= nil
end

--- The token in the text of LocalSR's token file, or nil when it is not one.
function RunFile.parseToken(text)
  if type(text) ~= 'string' then
    return nil
  end
  local token = text:match('^%s*(%x+)%s*$')
  if token == nil or #token ~= 64 or token:find('[A-F]') then
    return nil
  end
  return token
end

--- What a picker choice asks of LocalSR. choice.kind: 'app', 'preset' (value quick or best)
--- or 'recipe' (value is a saved recipe's name). Returns preset, recipe or nil, message.
function RunFile.selection(choice)
  if choice == nil or choice.kind == 'app' then
    return nil, nil
  elseif choice.kind == 'preset' then
    if choice.value ~= 'quick' and choice.value ~= 'best' then
      error('Unknown preset: ' .. tostring(choice.value), 0)
    end
    return choice.value, nil
  elseif choice.kind == 'recipe' then
    local name = tostring(choice.value or ''):gsub('^%s+', ''):gsub('%s+$', '')
    if name == '' then
      error('The recipe name is empty.', 0)
    end
    if RunFile.codePointCount(name) > RunFile.MAX_RECIPE_NAME then
      error('LocalSR only reads recipe names of up to 60 characters.', 0)
    end
    return nil, name
  end
  error('Unknown choice: ' .. tostring(choice.kind), 0)
end

--- The table of a run file (version 1). `options`: token (LocalSR's plug-in token), files
--- (list of {path=, outputDir=}), choice, resultFile, outputDir (default for files without
--- their own). Raises an error for anything LocalSR would drop.
function RunFile.build(options)
  if RunFile.parseToken(options.token) == nil then
    error('LocalSR\'s plug-in token is missing.', 0)
  end
  if options.sessionId ~= nil and not RunFile.isValidId(options.sessionId) then
    error('The session identifier is invalid.', 0)
  end
  local files = options.files
  if type(files) ~= 'table' or #files == 0 then
    error('There is nothing to process.', 0)
  end
  if #files > RunFile.MAX_FILES then
    error('LocalSR takes up to ' .. RunFile.MAX_FILES .. ' photos at a time.', 0)
  end
  local folders, folderCount = {}, 0
  local function countFolder(folder)
    if folder and not folders[folder] then
      folders[folder] = true
      folderCount = folderCount + 1
    end
  end
  countFolder(options.outputDir)
  for _, file in ipairs(files) do
    countFolder(file.outputDir)
  end
  if folderCount > RunFile.MAX_FOLDERS then
    error('LocalSR saves results in up to ' .. RunFile.MAX_FOLDERS .. ' folders at a time. Select photos from fewer folders.', 0)
  end
  local result = { version = 1, plugin_token = options.token, auto_start = options.autoStart ~= false, files = {} }
  if options.sessionId ~= nil then
    result.session_id = options.sessionId
  end
  for index, file in ipairs(files) do
    if not Paths.isAbsolute(file.path) then
      error('Not an absolute path: ' .. tostring(file.path), 0)
    end
    local problem = Paths.requestPathProblem(file.path)
    if problem then
      error(Paths.leafName(file.path) .. ': ' .. problem, 0)
    end
    if file.outputDir then
      if not Paths.isAbsolute(file.outputDir) then
        error('The output folder must be an absolute path.', 0)
      end
      local folderProblem = Paths.outputFolderProblem(file.outputDir)
      if folderProblem then
        error('LocalSR would refuse the output folder ' .. file.outputDir .. ': ' .. folderProblem, 0)
      end
      result.files[index] = { path = file.path, output_dir = file.outputDir }
    else
      result.files[index] = file.path
    end
  end
  local resultFile = options.resultFile
  if not Paths.isAbsolute(resultFile) or resultFile:lower():sub(-#RunFile.RESULT_SUFFIX) ~= RunFile.RESULT_SUFFIX then
    error('The result file must be an absolute path ending in ' .. RunFile.RESULT_SUFFIX .. '.', 0)
  end
  if Paths.requestPathProblem(resultFile) then
    error('The result file: ' .. Paths.requestPathProblem(resultFile), 0)
  end
  result.result_file = resultFile
  if options.outputDir then
    if not Paths.isAbsolute(options.outputDir) then
      error('The output folder must be an absolute path.', 0)
    end
    local folderProblem = Paths.outputFolderProblem(options.outputDir)
    if folderProblem then
      error('LocalSR would refuse the output folder ' .. options.outputDir .. ': ' .. folderProblem, 0)
    end
    result.output_dir = options.outputDir
  end
  local preset, recipe = RunFile.selection(options.choice)
  result.preset = preset
  result.recipe = recipe
  return result
end

--- The table of the `.localsr-run` file handed to the OS file association: carries ONLY a
--- one-use private reference id, never `plugin_token`.
function RunFile.buildReferenceStub(requestId)
  if not RunFile.isValidId(requestId) then
    error('The request reference identifier is invalid.', 0)
  end
  return { version = 1, request_ref = requestId }
end

function RunFile.serialize(request)
  return Json.encode(request) .. '\n'
end

return RunFile
