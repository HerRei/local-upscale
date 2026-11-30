-- The request file LocalSR reads (docs/design/adobe-plugins.md, "Run file").

local Json = require 'Json'
local Paths = require 'Paths'

local RunFile = {}

RunFile.EXTENSION = 'localsr-run'
RunFile.RESULT_SUFFIX = '.localsr-result.json'
RunFile.MAX_RECIPE_NAME = 60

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
    if #name > RunFile.MAX_RECIPE_NAME then
      error('LocalSR only reads recipe names of up to 60 characters.', 0)
    end
    return nil, name
  end
  error('Unknown choice: ' .. tostring(choice.kind), 0)
end

--- The table of a run file (version 1). `options`: files (list of {path=, outputDir=}),
--- choice, resultFile, outputDir (default for files without their own). Raises an error
--- for anything LocalSR would drop.
function RunFile.build(options)
  local files = options.files
  if type(files) ~= 'table' or #files == 0 then
    error('There is nothing to process.', 0)
  end
  local result = { version = 1, auto_start = options.autoStart ~= false, files = {} }
  for index, file in ipairs(files) do
    if not Paths.isAbsolute(file.path) then
      error('Not an absolute path: ' .. tostring(file.path), 0)
    end
    if file.outputDir then
      if not Paths.isAbsolute(file.outputDir) then
        error('The output folder must be an absolute path.', 0)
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
  result.result_file = resultFile
  if options.outputDir then
    if not Paths.isAbsolute(options.outputDir) then
      error('The output folder must be an absolute path.', 0)
    end
    result.output_dir = options.outputDir
  end
  local preset, recipe = RunFile.selection(options.choice)
  result.preset = preset
  result.recipe = recipe
  return result
end

function RunFile.serialize(request)
  return Json.encode(request) .. '\n'
end

return RunFile
