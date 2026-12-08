-- Which results Lightroom can take, and which of our photos a result belongs to.

local Paths = require 'Paths'

local Results = {}

local IMPORTABLE = { jpg = true, jpeg = true, tif = true, tiff = true, png = true, psd = true, dng = true }

function Results.isImportable(path)
  return IMPORTABLE[Paths.extension(path)] == true
end

--- Why a result cannot be imported, for the person using Lightroom.
function Results.unsupportedMessage(path)
  return 'LocalSR saved ' .. Paths.leafName(path) .. ' as ' .. Paths.extension(path):upper() ..
    ', which Lightroom cannot import. Choose PNG, JPEG or TIFF as the output format in LocalSR.'
end

--- The input (a table with .path) that a result's source names, or nil.
function Results.inputFor(inputs, source)
  for _, input in ipairs(inputs) do
    if Paths.same(input.path, source) then
      return input
    end
  end
  return nil
end

return Results
