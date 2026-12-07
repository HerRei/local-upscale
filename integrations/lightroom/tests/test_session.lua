local H = require 'harness'
local Json = require 'Json'
local Report = require 'Report'
local Session = require 'Session'
local test, eq = H.test, H.eq

local SESSION_ID = '11111111111111111111111111111111'
local REQUEST_ID = '22222222222222222222222222222222'

-- A stand-in for Lightroom, the file system and LocalSR, with a log of what was asked.
local function world(options)
  options = options or {}
  local files, privateRequests, log, time = {}, {}, {}, 0
  local w = { files = files, privateRequests = privateRequests, log = log, imported = {} }
  local host_step = 0
  local hexCalls = 0
  local deps = {
    platform = options.platform or 'mac',
    randomHex = function()
      hexCalls = hexCalls + 1
      return hexCalls == 1 and SESSION_ID or REQUEST_ID
    end,
    createSessionFolder = function() log[#log + 1] = 'folder'; return '/tmp/LocalSR-1' end,
    prepareInputs = function(photos, source, folder)
      log[#log + 1] = 'prepare ' .. source
      local inputs = {}
      for _, photo in ipairs(photos) do
        local path = source == 'original' and photo.path or (folder .. '/' .. photo.name .. '.tif')
        files[path] = 'tiff'
        inputs[#inputs + 1] = { photo = photo, path = path, originalFolder = photo.folder, temporary = source ~= 'original' }
      end
      return inputs, options.prepareProblems
    end,
    writePrivateRequest = function(requestId, text)
      log[#log + 1] = 'write-private ' .. requestId
      privateRequests[requestId] = text
      return true
    end,
    deletePrivateRequest = function(requestId)
      log[#log + 1] = 'delete-private ' .. requestId
      privateRequests[requestId] = nil
      return true
    end,
    verifyOutputFile = function()
      return options.verifyOutput ~= false
    end,
    writeText = function(path, text) log[#log + 1] = 'write ' .. path; files[path] = text; return true end,
    readText = function(path) return files[path] end,
    deleteFile = function(path)
      log[#log + 1] = 'delete ' .. path
      if options.deleteFails and options.deleteFails > 0 then
        options.deleteFails = options.deleteFails - 1
        return false
      end
      files[path] = nil
      return true
    end,
    removeStaleRequests = function(seconds) log[#log + 1] = 'stale ' .. seconds end,
    execute = function(command)
      log[#log + 1] = 'execute ' .. command
      if options.exit ~= nil then return options.exit end
      if options.host ~= 'silent' then
        for path, text in pairs(files) do
          if path:find('%.localsr%-run$') then
            w.stub = Json.decode(text)
            local raw = w.stub and w.stub.request_ref and privateRequests[w.stub.request_ref] or text
            w.request = Json.decode(raw)
          end
        end
      end
      return 0
    end,
    importResult = function(photo, path, stack)
      log[#log + 1] = 'import ' .. path .. (stack and ' stacked' or '')
      if options.importFails then return false, 'Lightroom said no' end
      w.imported[#w.imported + 1] = { photo = photo, path = path, stack = stack }
      return true
    end,
    sleep = function(seconds)
      time = time + seconds
      if not w.request then return end
      host_step = host_step + 1
      if options.reportOverride then
        files[w.request.result_file] = Json.encode(options.reportOverride(host_step, w.request))
        return
      end
      local function entries(final)
        local items = {}
        for index, file in ipairs(w.request.files) do
          local source = type(file) == 'table' and file.path or file
          local dir = type(file) == 'table' and file.output_dir or w.request.output_dir
          local name = source:match('([^/\\]*)%.%w+$')
          if final then
            if options.failSecond and index == 2 then
              items[#items + 1] = { source = source, status = 'failed', progress = 0, output = '', error = 'Out of memory', partial = false }
            else
              local output = dir .. '/' .. name .. '_upscaled_4x.' .. (options.extension or 'png')
              if options.verbatim then output = '\\\\?\\C:\\Photos\\' .. name .. '_upscaled_4x.png' end
              items[#items + 1] = { source = source, status = 'completed', progress = 100, output = output, output_sha256 = string.rep('b', 64), error = '', partial = false }
            end
          else
            items[#items + 1] = { source = source, status = host_step == 1 and 'waiting' or 'running', progress = 50, output = '', error = '', partial = false }
          end
        end
        return items
      end
      local state = host_step == 1 and 'waiting' or (host_step == 2 and 'running' or 'finished')
      local body = { version = 1, session_id = w.request.session_id, state = state, items = entries(host_step >= 3) }
      if w.request.plugin_token then
        body.auth = Report.sign(w.request.plugin_token, body)
      end
      files[w.request.result_file] = Json.encode(body)
    end,
    now = function() return time end,
    progress = {
      setCaption = function(text) log[#log + 1] = 'caption ' .. text end,
      setPortion = function(done, total) log[#log + 1] = 'portion ' .. done .. '/' .. total end,
      isCanceled = function()
        w.polls = (w.polls or 0) + 1
        return options.cancelAfter ~= nil and w.polls > options.cancelAfter
      end,
    },
  }
  w.deps = deps
  return w
end

local photos = {
  { name = 'IMG_0001', path = '/Users/me/2026/IMG_0001.dng', folder = '/Users/me/2026' },
  { name = 'IMG_0002', path = '/Users/me/2027/IMG_0002.dng', folder = '/Users/me/2027' },
}

local function run(w, extra)
  local options = { photos = photos, source = 'edits', placement = 'beside', stack = true, choice = { kind = 'preset', value = 'best' }, appPath = '', poll = 1, ackTimeout = 5, token = string.rep('ab', 32) }
  for key, value in pairs(extra or {}) do options[key] = value end
  return Session.run(w.deps, options)
end

local function deletes(log)
  local found = {}
  for _, line in ipairs(log) do if line:sub(1, 7) == 'delete ' then found[#found + 1] = line end end
  return found
end

local function has(log, prefix)
  for _, line in ipairs(log) do if line:sub(1, #prefix) == prefix then return true end end
  return false
end

test('each result is saved in the folder of its original, imported and stacked, and our copies go', function()
  local w = world()
  local result = run(w)
  eq(result.outcome, 'finished')
  eq(result.imported, 2)
  eq(result.message, '2 of 2 photos enhanced.')
  eq(result.problems, {})
  eq(w.request.files, {
    { path = '/tmp/LocalSR-1/IMG_0001.tif', output_dir = '/Users/me/2026' },
    { path = '/tmp/LocalSR-1/IMG_0002.tif', output_dir = '/Users/me/2027' },
  })
  eq(w.request.preset, 'best')
  eq(w.request.plugin_token, string.rep('ab', 32))
  eq(w.request.result_file, '/tmp/LocalSR-1/progress.localsr-result.json')
  eq(w.imported[1].path, '/Users/me/2026/IMG_0001_upscaled_4x.png')
  eq(w.imported[1].photo, photos[1])
  eq(w.imported[1].stack, true)
  eq(w.imported[2].photo, photos[2])
  eq(w.files['/tmp/LocalSR-1/IMG_0001.tif'], nil)
  eq(w.files['/tmp/LocalSR-1/request.localsr-run'], nil)
  eq(w.files['/tmp/LocalSR-1/progress.localsr-result.json'], nil)
  H.truthy(has(w.log, "execute open -a 'LocalSR' '/tmp/LocalSR-1/request.localsr-run'"))
end)

test('originals are never deleted, and a results folder turns stacking off', function()
  local w = world()
  local result = run(w, { source = 'original', placement = 'folder', resultsFolder = '/Users/me/Pictures/LocalSR Results' })
  eq(result.imported, 2)
  eq(w.request.files[1], { path = '/Users/me/2026/IMG_0001.dng', output_dir = '/Users/me/Pictures/LocalSR Results' })
  eq(w.imported[1].stack, false)
  eq(w.imported[1].path, '/Users/me/Pictures/LocalSR Results/IMG_0001_upscaled_4x.png')
  for _, line in ipairs(w.log) do
    H.truthy(not line:find('delete /Users/me/2026'), line)
  end
end)

test('on Windows the command goes through start', function()
  local w = world({ platform = 'win' })
  run(w)
  H.truthy(has(w.log, 'execute "start "" "/tmp/LocalSR-1/request.localsr-run""'))
end)

test('a failed photo is explained and the others still come in', function()
  local w = world({ failSecond = true })
  local result = run(w)
  eq(result.imported, 1)
  eq(result.message, '1 of 2 photos enhanced.')
  eq(result.problems, { { source = '/tmp/LocalSR-1/IMG_0002.tif', message = 'Out of memory' } })
end)

test('a result in a format Lightroom cannot take is explained, not imported', function()
  local w = world({ extension = 'webp' })
  local result = run(w)
  eq(result.imported, 0)
  eq(#result.problems, 2)
  H.truthy(result.problems[1].message:find('cannot import'))
  eq(#w.imported, 0)
end)

test('an import that fails is reported against its photo', function()
  local w = world({ importFails = true })
  local result = run(w)
  eq(result.imported, 0)
  eq(result.problems[1].message, 'Lightroom said no')
end)

test('two virtual copies of one original are one file for LocalSR', function()
  local w = world()
  local copy = { name = 'IMG_0001', path = '/Users/me/2026/IMG_0001.dng', folder = '/Users/me/2026' }
  local result = run(w, { photos = { photos[1], copy }, source = 'original' })
  eq(#w.request.files, 1)
  eq(result.imported, 1)
end)

test('photos that cannot be prepared are listed, and if none can be nothing is launched', function()
  local w = world({ prepareProblems = { { source = '/v.mov', message = 'Videos are not sent to LocalSR from Lightroom.' } } })
  local result = run(w, { photos = {} })
  eq(result.outcome, 'nothing')
  eq(result.problems[1].source, '/v.mov')
  H.truthy(not has(w.log, 'execute'))
end)

test('if LocalSR cannot be opened nothing is waited for and only the request is deleted', function()
  local w = world({ exit = 1 })
  local result = run(w)
  eq(result.outcome, 'launch-failed')
  H.truthy(result.message:find('could not be started'))
  eq(deletes(w.log), { 'delete /tmp/LocalSR-1/request.localsr-run' })
end)

test('a LocalSR that never answers keeps the request, which it may still read, and says so', function()
  local w = world({ host = 'silent' })
  local result = run(w)
  eq(result.outcome, 'no-answer')
  H.truthy(result.message:find('did not confirm'), result.message)
  eq(deletes(w.log), {})
end)

test('stopping the wait before LocalSR answered keeps the request and says receipt is not confirmed', function()
  local stopped = world({ host = 'silent', cancelAfter = 0 })
  local result = run(stopped)
  eq(result.outcome, 'cancelled')
  H.truthy(result.message:find('not confirmed'), result.message)
  eq(deletes(stopped.log), {})
end)

test('stopping the wait after LocalSR answered deletes only the request', function()
  local stopped = world({ cancelAfter = 2 })
  local second = run(stopped)
  eq(second.outcome, 'cancelled')
  eq(deletes(stopped.log), { 'delete /tmp/LocalSR-1/request.localsr-run' })
end)

test('a deletion that fails is tried once more', function()
  local w = world({ deleteFails = 1 })
  run(w)
  local requestDeletes = 0
  for _, line in ipairs(w.log) do
    if line == 'delete /tmp/LocalSR-1/request.localsr-run' then requestDeletes = requestDeletes + 1 end
  end
  eq(requestDeletes, 2)
end)

test('an error while waiting still deletes a request LocalSR has answered, then reaches the caller', function()
  local w = world()
  w.deps.importResult = function() error('Lightroom fell over', 0) end
  H.throws(function() run(w) end, 'fell over')
  eq(deletes(w.log)[1], 'delete /tmp/LocalSR-1/request.localsr-run')
end)

test('requests left from earlier runs are cleaned up when older than ten minutes', function()
  local w = world()
  run(w)
  eq(w.log[1], 'stale 600')
end)

test('a session folder that cannot be made private ends the run before anything is written', function()
  local w = world()
  w.deps.createSessionFolder = function() return nil, 'The folder could not be made private.' end
  local result = run(w)
  eq(result.outcome, 'invalid')
  H.truthy(result.message:find('private'))
  H.truthy(not has(w.log, 'write '))
end)

test('the user is told the path is the problem when it cannot be quoted', function()
  local w = world({ platform = 'win' })
  w.deps.createSessionFolder = function() return 'C:\\100%\\run' end
  local result = run(w)
  eq(result.outcome, 'launch-failed')
  H.truthy(result.message:find('percent'))
end)

test('without LocalSR\'s token nothing is prepared or launched, and the user is told why', function()
  local w = world()
  local result = Session.run(w.deps, { photos = photos, source = 'edits', placement = 'beside', choice = { kind = 'app' }, poll = 1, ackTimeout = 5 })
  eq(result.outcome, 'no-token')
  H.truthy(result.message:find('Open LocalSR once'))
  eq(w.log, {})
end)

test('more photos than LocalSR takes at once are refused before anything is launched', function()
  local w = world()
  local many = {}
  for index = 1, 1001 do many[index] = { name = 'P' .. index, path = '/Users/me/2026/P' .. index .. '.dng', folder = '/Users/me/2026' } end
  local result = run(w, { photos = many, source = 'original' })
  eq(result.outcome, 'invalid')
  H.truthy(result.message:find('1000'))
  H.truthy(not has(w.log, 'execute'))
end)

test('the request, which carries the token, is deleted as soon as LocalSR has answered', function()
  local w = world()
  run(w)
  local deleted, firstImport
  for index, line in ipairs(w.log) do
    if line == 'delete /tmp/LocalSR-1/request.localsr-run' and not deleted then deleted = index end
    if line:sub(1, 7) == 'import ' and not firstImport then firstImport = index end
  end
  H.truthy(deleted and firstImport and deleted < firstImport, 'deleted before the first import')
end)

test('a result in the extended Windows form is imported by its plain path', function()
  local winPhotos = {
    { name = 'IMG_0001', path = 'C:\\Photos\\IMG_0001.dng', folder = 'C:\\Photos' },
    { name = 'IMG_0002', path = 'C:\\Photos\\IMG_0002.dng', folder = 'C:\\Photos' },
  }
  local w = world({ verbatim = true })
  local result = run(w, { photos = winPhotos })
  eq(result.imported, 2)
  eq(w.imported[1].path, 'C:\\Photos\\IMG_0001_upscaled_4x.png')
end)

test('associated run file carries only request_ref (never plugin_token) and substituted reports are refused', function()
  -- 1. Associated .localsr-run contains ONLY request_ref; private request deleted on answer.
  local okWorld = world()
  local okRes = run(okWorld)
  eq(okRes.outcome, 'finished')
  eq(okWorld.stub, { version = 1, request_ref = REQUEST_ID })
  eq(okWorld.stub.plugin_token, nil)
  eq(okWorld.privateRequests[REQUEST_ID], nil)

  -- 2. Wrong session_id is ignored (times out without importing).
  local wrongSess = world({
    reportOverride = function(_, req)
      return {
        version = 1,
        session_id = 'ffffffffffffffffffffffffffffffff',
        state = 'finished',
        items = { { source = req.files[1].path, status = 'completed', progress = 100, output = '/Users/me/2026/IMG_0001_upscaled_4x.png', error = '', partial = false } },
      }
    end,
  })
  local resWrong = run(wrongSess)
  eq(resWrong.outcome, 'no-answer')
  eq(#wrongSess.imported, 0)

  -- 3. Output outside approved output folder or failing verifyOutputFile is refused even with valid auth.
  local escaped = world({
    reportOverride = function(_, req)
      local body = {
        version = 1,
        session_id = req.session_id,
        state = 'finished',
        items = {
          { source = req.files[1].path, status = 'completed', progress = 100, output = '/Users/victim/secret.png', error = '', partial = false },
          { source = req.files[2].path, status = 'completed', progress = 100, output = '/Users/me/2027/sub/IMG_0002.png', error = '', partial = false },
        },
      }
      body.auth = Report.sign(req.plugin_token, body)
      return body
    end,
  })
  local resEscaped = run(escaped)
  eq(resEscaped.imported, 0)
  eq(#escaped.imported, 0)

  -- 3b. Reusing the genuine session_id WITHOUT valid HMAC auth is ignored (never acknowledged).
  local copiedSess = world({
    reportOverride = function(_, req)
      return {
        version = 1,
        session_id = req.session_id,
        state = 'finished',
        items = {
          { source = req.files[1].path, status = 'completed', progress = 100, output = '/Users/me/2026/IMG_0001_upscaled_4x.png', error = '', partial = false },
        },
      }
    end,
  })
  local resCopied = run(copiedSess)
  eq(resCopied.outcome, 'no-answer')
  eq(#copiedSess.imported, 0)

  local badFile = world({ verifyOutput = false })
  local resBad = run(badFile)
  eq(resBad.imported, 0)
  eq(#badFile.imported, 0)

  -- 4. Signed report omitting output_sha256 is refused so replacement content cannot bypass integrity checks.
  local missingHash = world({
    reportOverride = function(_, req)
      local body = {
        version = 1,
        session_id = req.session_id,
        state = 'finished',
        items = {
          { source = req.files[1].path, status = 'completed', progress = 100, output = '/Users/me/2026/IMG_0001_upscaled_4x.png', error = '', partial = false },
        },
      }
      body.auth = Report.sign(req.plugin_token, body)
      return body
    end,
  })
  local resMissingHash = run(missingHash)
  eq(resMissingHash.imported, 0)
  eq(#missingHash.imported, 0)
end)

test('a day-old TIFF copy in one of our session folders may go; nothing else does', function()
  local ours = 'LocalSR-' .. string.rep('ab', 16)
  local day = Session.STALE_COPY_SECONDS
  eq(day, 86400)
  eq(Session.isStaleCopy(ours, 'Holiday.tif', day + 1), true)
  eq(Session.isStaleCopy(ours, 'Holiday.TIFF', day + 1), true)
  -- A slow LocalSR may still open a copy younger than a day.
  eq(Session.isStaleCopy(ours, 'Holiday.tif', day - 1), false)
  eq(Session.isStaleCopy(ours, 'Holiday.tif', 11 * 60), false)
  -- Only TIFF copies: no request, result or other file.
  eq(Session.isStaleCopy(ours, 'request.localsr-run', day + 1), false)
  eq(Session.isStaleCopy(ours, 'Holiday_LocalSR.png', day + 1), false)
  eq(Session.isStaleCopy(ours, 'tif', day + 1), false)
  -- Only in our own folders: `LocalSR-` and 32 hex digits.
  eq(Session.isStaleCopy('LocalSR-Exports', 'Holiday.tif', day + 1), false)
  eq(Session.isStaleCopy('LocalSR-' .. string.rep('ab', 15), 'Holiday.tif', day + 1), false)
  eq(Session.isStaleCopy('LocalSR-' .. string.rep('zz', 16), 'Holiday.tif', day + 1), false)
  eq(Session.isStaleCopy('localsr-' .. string.rep('ab', 16), 'Holiday.tif', day + 1), false)
  eq(Session.isStaleCopy(nil, 'Holiday.tif', day + 1), false)
  eq(Session.isStaleCopy(ours, nil, day + 1), false)
  eq(Session.isStaleCopy(ours, 'Holiday.tif', nil), false)
end)

test('an empty session folder goes only once it is a day old', function()
  local ours = 'LocalSR-' .. string.rep('0f', 16)
  eq(Session.isStaleFolder(ours, Session.STALE_COPY_SECONDS + 1), true)
  -- A run that just made its folder and is still exporting keeps it.
  eq(Session.isStaleFolder(ours, 5), false)
  eq(Session.isStaleFolder('LocalSR-Exports', Session.STALE_COPY_SECONDS + 1), false)
  eq(Session.isStaleFolder(ours, nil), false)
end)
