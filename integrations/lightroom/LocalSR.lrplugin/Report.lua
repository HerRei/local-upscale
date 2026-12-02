-- The progress file LocalSR keeps while it works (docs/design/adobe-plugins.md, "Result file").

local Json = require 'Json'
local Hmac = require 'Hmac'

local Report = {}

Report.MAX_BYTES = Json.MAX_BYTES
Report.MAX_ITEMS = 1000

local STATES = { waiting = true, running = true, finished = true }
local ITEM_STATUSES = {
  waiting = true, queued = true, running = true, completed = true,
  failed = true, cancelled = true, interrupted = true,
}
local ENDED = { completed = true, failed = true, cancelled = true, interrupted = true }

local function progressBasisPoints(value)
  local num = 0
  if type(value) == 'number' and value == value and value < math.huge and value > -math.huge then
    num = value
  end
  if num < 0 then
    num = 0
  elseif num > 100 then
    num = 100
  end
  return math.floor(num * 100 + 0.5)
end

--- Canonical length-prefixed payload authenticated by LocalSR's `Report.auth`.
function Report.canonicalPayload(report)
  local function field(value)
    local text = type(value) == 'string' and value or ''
    return tostring(#text) .. ':' .. text
  end
  local lines = {
    'localsr-report-v1',
    'version=' .. tostring(report.version),
    'session_id=' .. field(report.session_id or ''),
    'state=' .. field(report.state),
    'items=' .. tostring(#report.items),
  }
  for _, item in ipairs(report.items) do
    lines[#lines + 1] = field(item.source)
      .. '|' .. field(item.status)
      .. '|' .. tostring(progressBasisPoints(item.progress))
      .. '|' .. field(item.output or '')
      .. '|' .. field(item.error or '')
      .. '|' .. (item.partial and '1' or '0')
      .. '|' .. field(item.output_sha256 or '')
  end
  return table.concat(lines, '\n') .. '\n'
end

function Report.sign(token, report)
  return Hmac.hmacSha256Hex(token, Report.canonicalPayload(report))
end

function Report.signVersion(token, version, sessionId)
  local sid = type(sessionId) == 'string' and sessionId or ''
  return Hmac.hmacSha256Hex(
    token,
    'localsr-report-version\n' .. tostring(version) .. '\n' .. tostring(#sid) .. ':' .. sid
  )
end

function Report.verifyAuth(report, token)
  if type(report.auth) ~= 'string' or report.auth == '' then
    return false
  end
  return Hmac.constantTimeEqual(report.auth, Report.sign(token, report))
end

function Report.verifyVersionAuth(version, sessionId, versionAuth, token)
  if type(versionAuth) ~= 'string' or versionAuth == '' then
    return false
  end
  return Hmac.constantTimeEqual(versionAuth, Report.signVersion(token, version, sessionId))
end

--- Returns the report, or nil, message, unsupported, sessionId, versionAuth, version.
--- A half-written file reads as "not yet".
function Report.parse(text)
  local report, message = Json.decode(text)
  if type(report) ~= 'table' then
    return nil, message or 'The result file is empty.'
  end
  if type(report.version) ~= 'number' or report.version < 1 or report.version ~= math.floor(report.version) then
    return nil, 'The result file has an unexpected shape.'
  end
  if report.version ~= 1 then
    local sessionId = type(report.session_id) == 'string' and report.session_id or nil
    local versionAuth = type(report.version_auth) == 'string' and report.version_auth or nil
    return nil,
      'The result file has version ' .. tostring(report.version) .. '; this plug-in reads version 1.',
      true,
      sessionId,
      versionAuth,
      report.version
  end
  if not STATES[report.state] or type(report.items) ~= 'table' or #report.items > Report.MAX_ITEMS then
    return nil, 'The result file has an unexpected shape.'
  end
  if report.session_id ~= nil and type(report.session_id) ~= 'string' then
    return nil, 'The result file has an unexpected shape.'
  end
  if report.auth ~= nil and type(report.auth) ~= 'string' then
    return nil, 'The result file has an unexpected shape.'
  end
  for _, item in ipairs(report.items) do
    if type(item) ~= 'table' or type(item.source) ~= 'string' or not ITEM_STATUSES[item.status] then
      return nil, 'The result file has an unexpected shape.'
    end
    if item.progress ~= nil and (type(item.progress) ~= 'number' or item.progress ~= item.progress) then
      return nil, 'The result file has an unexpected shape.'
    end
    if item.output_sha256 ~= nil and type(item.output_sha256) ~= 'string' then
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
      local report, message, unsupported, unsupportedSessionId, unsupportedVersionAuth, unsupportedVersion = Report.parse(text)
      if report then
        local sessionMatches = not options.expectedSessionId or report.session_id == options.expectedSessionId
        local authMatches = not options.expectedToken or Report.verifyAuth(report, options.expectedToken)
        if sessionMatches and authMatches then
          last = report
          if deps.onUpdate then
            deps.onUpdate(report)
          end
          if report.state == 'finished' then
            return 'finished', report
          end
        end
      elseif unsupported then
        local sessionMatches = not options.expectedSessionId or unsupportedSessionId == options.expectedSessionId
        local authMatches = not options.expectedToken
          or Report.verifyVersionAuth(unsupportedVersion, unsupportedSessionId or '', unsupportedVersionAuth, options.expectedToken)
        if sessionMatches and authMatches then
          return 'unsupported', nil, message
        end
      end
    end
    if last == nil and deps.now() - started >= ackTimeout then
      return 'no-answer', nil
    end
    deps.sleep(poll)
  end
end

return Report
