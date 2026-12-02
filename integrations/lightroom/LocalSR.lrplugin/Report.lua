-- The progress file LocalSR keeps while it works (docs/design/adobe-plugins.md, "Result file").

local Json = require 'Json'

local Report = {}

Report.MAX_BYTES = Json.MAX_BYTES
Report.MAX_ITEMS = 1000

local STATES = { waiting = true, running = true, finished = true }
local ITEM_STATUSES = {
  waiting = true, queued = true, running = true, completed = true,
  failed = true, cancelled = true, interrupted = true,
}
local ENDED = { completed = true, failed = true, cancelled = true, interrupted = true }

--- Returns the report, or nil, message, unsupported. A half-written file reads as "not yet".
function Report.parse(text)
  local report, message = Json.decode(text)
  if type(report) ~= 'table' then
    return nil, message or 'The result file is empty.'
  end
  if report.version ~= 1 then
    return nil, 'The result file has version ' .. tostring(report.version) .. '; this plug-in reads version 1.', true
  end
  if not STATES[report.state] or type(report.items) ~= 'table' or #report.items > Report.MAX_ITEMS then
    return nil, 'The result file has an unexpected shape.'
  end
  if report.session_id ~= nil and type(report.session_id) ~= 'string' then
    return nil, 'The result file has an unexpected shape.'
  end
  for _, item in ipairs(report.items) do
    if type(item) ~= 'table' or type(item.source) ~= 'string' or not ITEM_STATUSES[item.status] then
      return nil, 'The result file has an unexpected shape.'
    end
  end
  return report
end

--- Counts and one percentage for the progress bar.
function Report.summarize(report)
  local total, ended, completed, failed, cancelled, running, share = #report.items, 0, 0, 0, 0, 0, 0
  for _, item in ipairs(report.items) do
    if ENDED[item.status] then
      ended = ended + 1
      share = share + 100
    elseif item.status == 'running' then
      running = running + 1
      share = share + math.max(0, math.min(100, tonumber(item.progress) or 0))
    end
    if item.status == 'completed' then
      completed = completed + 1
    elseif item.status == 'failed' or item.status == 'interrupted' then
      failed = failed + 1
    elseif item.status == 'cancelled' then
      cancelled = cancelled + 1
    end
  end
  local percent = 100
  if total > 0 then
    percent = math.floor(share / total + 0.5)
  end
  return { total = total, ended = ended, completed = completed, failed = failed,
           cancelled = cancelled, running = running, percent = percent }
end

--- True for an item that holds a whole result (a stopped job's partial output does not).
function Report.isUsable(item)
  return item.status == 'completed' and type(item.output) == 'string' and item.output ~= '' and not item.partial
end

function Report.usableResults(report)
  local list = {}
  for _, item in ipairs(report.items) do
    if Report.isUsable(item) then
      list[#list + 1] = item
    end
  end
  return list
end

--- What to tell the person about the items that did not produce a usable result.
function Report.problems(report)
  local list = {}
  for _, item in ipairs(report.items) do
    if not Report.isUsable(item) then
      local message
      if item.status == 'completed' then
        message = 'LocalSR stopped before it finished this file; only a part was saved.'
      elseif item.status == 'cancelled' then
        message = 'Cancelled in LocalSR.'
      elseif item.error and item.error ~= '' then
        message = item.error
      else
        message = 'LocalSR reported: ' .. item.status .. '.'
      end
      list[#list + 1] = { source = item.source, message = message }
    end
  end
  return list
end

--- Reads the file until LocalSR says it is finished. `deps`: readReport() -> text or nil,
--- sleep(seconds), now() -> seconds, isCancelled(), onUpdate(report). `options`:
--- ackTimeout (seconds, default 180), poll (seconds, default 1).
--- Returns outcome ('finished', 'cancelled', 'no-answer' or 'unsupported'), report, message.
function Report.watch(deps, options)
  options = options or {}
  local ackTimeout = options.ackTimeout or 180
  local poll = options.poll or 1
  local started = deps.now()
  local last = nil
  while true do
    if deps.isCancelled() then
      return 'cancelled', last
    end
    local text = deps.readReport()
    if text ~= nil then
      local report, message, unsupported = Report.parse(text)
      if report then
        if not options.expectedSessionId or report.session_id == options.expectedSessionId then
          last = report
          if deps.onUpdate then
            deps.onUpdate(report)
          end
          if report.state == 'finished' then
            return 'finished', report
          end
        end
      elseif unsupported then
        return 'unsupported', nil, message
      end
    end
    if last == nil and deps.now() - started >= ackTimeout then
      return 'no-answer', nil
    end
    deps.sleep(poll)
  end
end

return Report
