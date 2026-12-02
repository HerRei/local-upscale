local H = require 'harness'
local Json = require 'Json'
local Report = require 'Report'
local test, eq = H.test, H.eq

local function item(extra)
  local base = { source = '/a.tif', status = 'waiting', progress = 0, output = '', error = '', partial = false }
  for key, value in pairs(extra or {}) do base[key] = value end
  return base
end
local function report(state, items) return { version = 1, state = state, items = items } end
local function text(value) return Json.encode(value) end

test('parses a complete report; a half-written one is "not yet"', function()
  local full = text(report('running', { item({ status = 'running', progress = 40 }) }))
  H.truthy(Report.parse(full))
  eq((Report.parse(full:sub(1, 20))), nil)
  eq((Report.parse('')), nil)
end)

test('another version is refused and marked unsupported; another shape is not', function()
  local value, _, unsupported = Report.parse('{"version":2,"state":"finished","items":[]}')
  eq(value, nil)
  eq(unsupported, true)
  local odd, _, flag = Report.parse('{"version":1,"state":"dancing","items":[]}')
  eq(odd, nil)
  eq(flag, nil)
  eq((Report.parse(text(report('running', { { source = 1 } })))), nil)
end)

test('reads the example the host is tested against (integrations/contract)', function()
  local handle = assert(io.open('../../contract/example-finished.localsr-result.json', 'rb'))
  local parsed = assert(Report.parse(handle:read('*a')))
  handle:close()
  eq(parsed.state, 'finished')
  eq(#Report.usableResults(parsed), 1)
  eq(Report.usableResults(parsed)[1].output, '/Users/me/Pictures/LocalSR Results/IMG_0001_upscaled_4x.png')
  eq(Report.problems(parsed)[1], { source = '/tmp/LocalSR-1/IMG_0002.tif', message = 'Out of memory' })
end)

test('summary: finished items count in full, running ones by their progress', function()
  local summary = Report.summarize(report('running', {
    item({ status = 'completed' }), item({ status = 'running', progress = 50 }), item(), item({ status = 'failed' }),
  }))
  eq(summary, { total = 4, ended = 2, completed = 1, failed = 1, cancelled = 0, running = 1, percent = 63 })
  eq(Report.summarize(report('finished', {})).percent, 100)
end)

test('only a whole completed result is usable; the rest is explained', function()
  local r = report('finished', {
    item({ source = '/ok', status = 'completed', output = '/o/ok.png' }),
    item({ source = '/part', status = 'completed', output = '/o/part_partial.png', partial = true }),
    item({ source = '/bad', status = 'failed', error = 'Out of memory' }),
    item({ source = '/stop', status = 'cancelled' }),
    item({ source = '/int', status = 'interrupted' }),
  })
  eq(#Report.usableResults(r), 1)
  local problems = Report.problems(r)
  eq(problems[1].message, 'LocalSR stopped before it finished this file; only a part was saved.')
  eq(problems[2].message, 'Out of memory')
  eq(problems[3].message, 'Cancelled in LocalSR.')
  H.truthy(problems[4].message:find('interrupted'))
end)

local function clock()
  local time = 0
  return function() return time end, function(seconds) time = time + seconds end
end

test('watch follows the file until it says finished and reports each update', function()
  local now, sleep = clock()
  local steps = { nil, 'garbage{', text(report('waiting', { item() })),
    text(report('running', { item({ status = 'running', progress = 30 }) })),
    text(report('finished', { item({ status = 'completed', output = '/o/a.png' }) })) }
  local reads, seen = 0, {}
  local outcome, last = Report.watch({
    readReport = function() reads = reads + 1; return steps[math.min(reads, #steps)] end,
    sleep = sleep, now = now, isCancelled = function() return false end,
    onUpdate = function(r) seen[#seen + 1] = r.state end,
  })
  eq(outcome, 'finished')
  eq(seen, { 'waiting', 'running', 'finished' })
  eq(last.items[1].output, '/o/a.png')
end)

test('no file within the answer time means LocalSR did not take the request', function()
  local now, sleep = clock()
  local outcome = Report.watch({ readReport = function() return nil end, sleep = sleep, now = now,
    isCancelled = function() return false end }, { ackTimeout = 5, poll = 1 })
  eq(outcome, 'no-answer')
end)

test('once the file exists there is no deadline: long work is allowed', function()
  local now, sleep = clock()
  local reads = 0
  local outcome = Report.watch({
    readReport = function()
      reads = reads + 1
      if reads < 500 then return text(report('running', { item({ status = 'running' }) })) end
      return text(report('finished', { item({ status = 'completed', output = '/o' }) }))
    end,
    sleep = sleep, now = now, isCancelled = function() return false end,
  }, { ackTimeout = 5, poll = 1 })
  eq(outcome, 'finished')
  H.truthy(now() > 400)
end)

test('the user can stop waiting, and a newer version ends the wait', function()
  local now, sleep = clock()
  local polls = 0
  eq((Report.watch({ readReport = function() return nil end, sleep = sleep, now = now,
    isCancelled = function() polls = polls + 1; return polls > 3 end })), 'cancelled')
  local outcome, _, message = Report.watch({ readReport = function() return '{"version":9,"state":"running","items":[]}' end,
    sleep = sleep, now = now, isCancelled = function() return false end })
  eq(outcome, 'unsupported')
  H.truthy(message:find('version 9'))
end)

test('HMAC-SHA256 report auth matches Rust reference vector and blocks forged reports & unsupported versions', function()
  local token = string.rep('0123456789abcdef', 4)
  local sessionId = '11111111111111111111111111111111'
  local ref = {
    version = 1,
    session_id = sessionId,
    state = 'finished',
    items = {
      {
        source = '/tmp/s/Holiday.tif',
        status = 'completed',
        progress = 100,
        output = '/tmp/s/results/Holiday_upscaled_4x.png',
        output_sha256 = string.rep('b', 64),
        error = '',
        partial = false,
      },
    },
  }
  local mac = Report.sign(token, ref)
  -- Must match Rust `run_report::tests::compose_signed_attaches_deterministic_hmac_sha256_auth` and Photoshop JS.
  eq(mac, 'e4dabad6f3e833191aed69833bbdf5af52f011a80bf11bcc331345c3b0b50299')
  ref.auth = mac
  eq(Report.verifyAuth(ref, token), true)
  -- Tampering with output_sha256 or progress invalidates the HMAC.
  ref.items[1].output_sha256 = string.rep('c', 64)
  eq(Report.verifyAuth(ref, token), false)
  ref.items[1].output_sha256 = string.rep('b', 64)
  -- Tampering with progress invalidates the HMAC.
  ref.items[1].progress = 50
  eq(Report.verifyAuth(ref, token), false)
  ref.items[1].progress = 100
  ref.auth = string.rep('0', 64)
  eq(Report.verifyAuth(ref, token), false)
  -- Non-integer or object version is rejected as shape error, not unsupported.
  local badVer, _, badFlag = Report.parse('{"version":{},"state":"running","items":[]}')
  eq(badVer, nil)
  eq(badFlag, nil)

  -- Forged report reusing genuine session_id without valid auth is ignored until ackTimeout.
  local now, sleep = clock()
  local outcome1 = Report.watch({
    readReport = function() return text(ref) end,
    sleep = sleep, now = now, isCancelled = function() return false end,
  }, { ackTimeout = 2, poll = 1, expectedSessionId = sessionId, expectedToken = token })
  eq(outcome1, 'no-answer')

  -- Unauthenticated unsupported version with copied session_id cannot terminate watching.
  local now2, sleep2 = clock()
  local outcome2 = Report.watch({
    readReport = function() return '{"version":9,"session_id":"' .. sessionId .. '","state":"finished","items":[]}' end,
    sleep = sleep2, now = now2, isCancelled = function() return false end,
  }, { ackTimeout = 2, poll = 1, expectedSessionId = sessionId, expectedToken = token })
  eq(outcome2, 'no-answer')

  -- Authenticated unsupported version for THIS session ends the wait cleanly.
  local now3, sleep3 = clock()
  local vauth = Report.signVersion(token, 9, sessionId)
  local outcome3 = Report.watch({
    readReport = function()
      return '{"version":9,"session_id":"' .. sessionId .. '","version_auth":"' .. vauth .. '","state":"running","items":[]}'
    end,
    sleep = sleep3, now = now3, isCancelled = function() return false end,
  }, { ackTimeout = 2, poll = 1, expectedSessionId = sessionId, expectedToken = token })
  eq(outcome3, 'unsupported')
end)
