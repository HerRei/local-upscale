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

local Hmac = require 'Hmac'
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
    local text
    if maxBytes ~= nil then
      text = handle:read(maxBytes + 1)
    else
      text = handle:read('*a')
    end
    handle:close()
    if text == nil or (maxBytes ~= nil and #text > maxBytes) then
      return nil
    end
    return text
  end
  if maxBytes == nil and LrFileUtils.readFile then
    return LrFileUtils.readFile(path)
  end
  return nil
end

local function toHex(text)
  local out = {}
  for index = 1, #text do
    out[index] = string.format('%02x', text:byte(index))
  end
  return table.concat(out)
end

-- Deletes a file; true when it is gone.
local function deleteFile(path)
  if LrFileUtils.exists(path) then
    LrFileUtils.delete(path)
  end
  return not LrFileUtils.exists(path)
end

-- Runs the static `WinFsHelper.ps1` bundled inside `LocalSR.lrplugin` with short hex-encoded
-- arguments so Windows commands stay far below cmd.exe's 8,191-character limit.
local function winHelperPath()
  local pluginPath = type(_PLUGIN) == 'table' and _PLUGIN.path or nil
  if type(pluginPath) ~= 'string' or pluginPath == '' then
    return nil
  end
  return LrPathUtils.child(pluginPath, 'WinFsHelper.ps1')
end

local function runWinHelper(action, ...)
  local helper = winHelperPath()
  local quotedHelper = helper and Paths.quote(helper, 'win') or nil
  if not quotedHelper then
    return 1
  end
  local parts = {
    'powershell.exe -NoProfile -NonInteractive -WindowStyle Hidden -ExecutionPolicy Bypass -File',
    quotedHelper,
    action,
  }
  local args = { ... }
  for index = 1, #args do
    parts[#parts + 1] = tostring(args[index])
  end
  return LrTasks.execute(table.concat(parts, ' '))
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

local winRngPool = ''

-- CSPRNG lowercase hex identifier: /dev/urandom on macOS, .NET BCryptGenRandom on Windows.
-- Fails closed if the OS CSPRNG cannot be read (never falls back to LrUUID for secrets/nonces).
local function randomHex(length)
  if not WIN_ENV then
    local needBytes = math.ceil(length / 2)
    local handle = io.open('/dev/urandom', 'rb')
    if not handle then
      error('Could not open /dev/urandom for secure random generation.', 0)
    end
    local raw = handle:read(needBytes)
    handle:close()
    if not raw or #raw < needBytes then
      error('Short read from /dev/urandom.', 0)
    end
    local out = {}
    for index = 1, #raw do
      out[index] = string.format('%02x', raw:byte(index))
    end
    return table.concat(out):sub(1, length)
  end

  while #winRngPool < length do
    local temp = LrPathUtils.getStandardFilePath('temp')
    local scratch = LrPathUtils.child(temp, 'localsr-rng-' .. tostring(LrUUID.generateUUID()) .. '.tmp')
    local exitCode = runWinHelper('rng', toHex(scratch))
    local chunk = exitCode == 0 and readText(scratch, 256) or nil
    deleteFile(scratch)
    if not chunk or #chunk < 128 or not chunk:match('^[0-9a-f]+$') then
      error('Could not read secure random bytes from the Windows cryptographic RNG.', 0)
    end
    winRngPool = winRngPool .. chunk
  end
  local result = winRngPool:sub(1, length)
  winRngPool = winRngPool:sub(length + 1)
  return result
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
      if runWinHelper('mkdir-exclusive', toHex(folder)) == 0 then
        return folder
      end
    end
  end
  return nil, 'LocalSR\'s session folder could not be created exclusively.'
end

local function privateRequestPath(requestId)
  local home = LrPathUtils.getStandardFilePath('home')
  local dir = Recipes.requestsDir(platform, home, localAppData)
  if not dir then
    return nil, nil
  end
  return dir, Paths.join(dir, requestId .. '.json')
end

-- POSIX shell helper that walks every ancestor of the ORIGINAL path (normalizing only
-- macOS SIP-protected root links `/var`, `/tmp`, `/etc` -> `/private/...`) BEFORE any `cd -P`.
local MAC_CHECK_CLEAN_CHAIN = table.concat({
  'check_clean_chain() {',
  '  p="$1";',
  '  case "$p" in /var|/var/*) p="/private$p" ;; /tmp|/tmp/*) p="/private$p" ;; /etc|/etc/*) p="/private$p" ;; esac;',
  '  case "$p" in /*) ;; *) return 1 ;; esac;',
  '  cur=""; oldifs="$IFS"; IFS="/";',
  '  for seg in $p; do',
  '    [ -z "$seg" ] && continue;',
  '    [ "$seg" = "." ] || [ "$seg" = ".." ] && { IFS="$oldifs"; return 1; };',
  '    cur="$cur/$seg";',
  '    test ! -L "$cur" || { IFS="$oldifs"; return 1; };',
  '    test -d "$cur" || { IFS="$oldifs"; return 1; };',
  '  done;',
  '  IFS="$oldifs";',
  '  [ -n "$cur" ];',
  '};',
}, ' ')

local function writePrivateRequest(requestId, text)
  if not RunFile.isValidId(requestId) then
    return false, 'Invalid request reference identifier.'
  end
  local dir, path = privateRequestPath(requestId)
  if not dir or not path then
    return false, 'LocalSR\'s profile folder could not be resolved.'
  end
  local home = LrPathUtils.getStandardFilePath('home')
  local tokenPath = Recipes.tokenPath(platform, home, localAppData)
  if not tokenPath then
    return false, 'LocalSR\'s plug-in token path could not be resolved.'
  end
  local token = text:match('"plugin_token":"([0-9a-f]+)"')
  if not token or #token ~= 64 then
    return false, 'LocalSR\'s private request is missing a valid plug-in token.'
  end
  local sanitized, replaced = text:gsub('"plugin_token":"' .. token .. '"', '"plugin_token":"__LOCALSR_TOKEN__"', 1)
  if replaced ~= 1 then
    return false, 'LocalSR\'s private request could not separate the plug-in token.'
  end
  local bodySha = Hmac.sha256Hex(sanitized)
  local temp = LrPathUtils.getStandardFilePath('temp')
  local bodyFile = LrPathUtils.child(temp, 'localsr-reqbody-' .. randomHex(24) .. '.tmp')
  local okBody, errBody = writeText(bodyFile, sanitized)
  if not okBody then
    return false, errBody or 'The temporary request body could not be written.'
  end

  if not WIN_ENV then
    local quotedDir = Paths.quote(dir, 'mac')
    local quotedPath = Paths.quote(path, 'mac')
    local quotedTokenPath = Paths.quote(tokenPath, 'mac')
    local quotedBodyFile = Paths.quote(bodyFile, 'mac')
    local quotedBodySha = Paths.quote(bodySha, 'mac')
    if not (quotedDir and quotedPath and quotedTokenPath and quotedBodyFile and quotedBodySha) then
      deleteFile(bodyFile)
      return false, 'LocalSR\'s private request paths could not be quoted.'
    end
    -- Never pass `plugin_token` on any command line: read it directly inside the shell from
    -- LocalSR's verified `0600` token file, verify `bodyFile`'s SHA-256, substitute in shell
    -- memory (builtin parameter expansion + builtin `printf`), and write `path` in one exclusive
    -- `umask 077; set -C` open without reopening by pathname.
    local writeScript = table.concat({
      'set -e; set -f;',
      MAC_CHECK_CLEAN_CHAIN,
      'check_clean_chain "$1";',
      '[ "$(stat -f %Lp "$1")" = "700" ];',
      '[ "$(stat -f %u "$1")" = "$(id -u)" ];',
      'tokDir=$(dirname "$3"); check_clean_chain "$tokDir";',
      'test ! -L "$3"; test -f "$3";',
      '[ "$(stat -f %l "$3")" = "1" ];',
      '[ "$(stat -f %Lp "$3")" = "600" ];',
      '[ "$(stat -f %u "$3")" = "$(id -u)" ];',
      'tok=$(tr -d "\\r\\n " < "$3");',
      'case "$tok" in *[!0-9a-f]*) exit 11 ;; esac;',
      '[ "${#tok}" -eq 64 ];',
      'test ! -L "$4"; test -f "$4";',
      '[ "$(stat -f %l "$4")" = "1" ];',
      '[ "$(stat -f %u "$4")" = "$(id -u)" ];',
      '[ "$(/usr/bin/shasum -a 256 "$4" | awk \'{print $1}\')" = "$5" ];',
      'body=$(cat "$4");',
      'prefix=${body%%__LOCALSR_TOKEN__*};',
      'suffix=${body#*__LOCALSR_TOKEN__};',
      '[ "$prefix" != "$body" ];',
      'umask 077; set -C; printf "%s%s%s" "$prefix" "$tok" "$suffix" > "$2";',
      'test ! -L "$2"; test -f "$2";',
      '[ "$(stat -f %l "$2")" = "1" ];',
      '[ "$(stat -f %Lp "$2")" = "600" ];',
      '[ "$(stat -f %u "$2")" = "$(id -u)" ]',
    }, ' ')
    local rc = LrTasks.execute(
      'sh -c ' .. Paths.quote(writeScript, 'mac') .. ' _ '
      .. quotedDir .. ' ' .. quotedPath .. ' ' .. quotedTokenPath .. ' ' .. quotedBodyFile .. ' ' .. quotedBodySha
    )
    deleteFile(bodyFile)
    if rc ~= 0 then
      deleteFile(path)
      return false, 'LocalSR\'s private request folder is missing or not private, or the request file could not be written exclusively.'
    end
    return true
  end

  -- Windows: pass only the paths and the body's SHA-256 (never `plugin_token`) to
  -- `WinFsHelper.ps1 write-private`, which reads `plugin_token` directly from LocalSR's verified
  -- token file, verifies `bodyFile`'s SHA-256 on its open handle, and writes the combined JSON
  -- directly to a single `CREATE_NEW` handle without ever reopening `path` by pathname.
  LrFileUtils.createAllDirectories(dir)
  local writeRc = runWinHelper('write-private', toHex(dir), toHex(path), toHex(tokenPath), toHex(bodyFile), bodySha)
  deleteFile(bodyFile)
  if writeRc ~= 0 then
    deleteFile(path)
    return false, 'LocalSR\'s private request file could not be written exclusively.'
  end
  if runWinHelper('verify-private', toHex(dir), toHex(path)) ~= 0 then
    deleteFile(path)
    return false, 'LocalSR\'s private request file failed verification.'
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

-- Capture the live directory identity (or deepest existing ancestor when the folder will be created)
-- before launch so `verifyOutputFile` rejects any replaced or symlinked ancestor before import.
local function captureDirIdentity(dirPath)
  local temp = LrPathUtils.getStandardFilePath('temp')
  local outFile = LrPathUtils.child(temp, 'localsr-dirid-' .. randomHex(24) .. '.tmp')
  if not WIN_ENV then
    local quotedDir = Paths.quote(dirPath, 'mac')
    local quotedOut = Paths.quote(outFile, 'mac')
    if not quotedDir or not quotedOut then
      return nil, 'The output folder path could not be quoted.'
    end
    local script = table.concat({
      'set -e; set -f;',
      MAC_CHECK_CLEAN_CHAIN,
      'target="$1"; out="$2"; existing=1;',
      'while [ ! -e "$target" ]; do existing=0; parent=$(dirname "$target"); [ "$parent" = "$target" ] && exit 2; target="$parent"; done;',
      'check_clean_chain "$target";',
      'real=$(cd -P -- "$target" && pwd -P);',
      'id=$(stat -f "%d:%i" "$real");',
      'umask 077; set -C; printf "%s\\n%s\\n%s\\n%s\\n" "$existing" "$target" "$real" "$id" > "$out"',
    }, ' ')
    local exitCode = LrTasks.execute('sh -c ' .. Paths.quote(script, 'mac') .. ' _ ' .. quotedDir .. ' ' .. quotedOut)
    local content = exitCode == 0 and readText(outFile, 16384) or nil
    deleteFile(outFile)
    if not content then
      return nil, 'The output folder is not a plain local directory.'
    end
    local lines = {}
    for line in (content .. '\n'):gmatch('(.-)\n') do
      lines[#lines + 1] = line
    end
    if #lines < 4 or (lines[1] ~= '0' and lines[1] ~= '1') or lines[4] == '' then
      return nil, 'The output folder identity could not be read.'
    end
    return { existing = lines[1] == '1', targetPath = lines[2], realPath = lines[3], id = lines[4] }
  end

  local exitCode = runWinHelper('capture-dir', toHex(dirPath), toHex(outFile))
  local content = exitCode == 0 and readText(outFile, 16384) or nil
  deleteFile(outFile)
  if not content then
    return nil, 'The output folder is not a plain local directory.'
  end
  local lines = {}
  for line in (content .. '\n'):gmatch('(.-)\n') do
    lines[#lines + 1] = line
  end
  if #lines < 4 or (lines[1] ~= '0' and lines[1] ~= '1') or lines[4] == '' then
    return nil, 'The output folder identity could not be read.'
  end
  return { existing = lines[1] == '1', targetPath = lines[2], realPath = lines[3], id = lines[4] }
end

local function verifyOutputFile(path, expectedDir, expectedDirIdentity, expectedSha256)
  if not Paths.isDirectChild(expectedDir, path) then
    return false
  end
  if LrFileUtils.exists(path) ~= 'file' then
    return false
  end
  if type(expectedDirIdentity) ~= 'table' or not expectedDirIdentity.id then
    return false
  end
  if expectedSha256 ~= nil and (type(expectedSha256) ~= 'string' or #expectedSha256 ~= 64 or expectedSha256:match('^[0-9a-f]+$') == nil) then
    return false
  end
  local shaArg = expectedSha256 or ''
  if not WIN_ENV then
    local qDir = Paths.quote(expectedDir, 'mac')
    local qPath = Paths.quote(path, 'mac')
    local qExisting = Paths.quote(expectedDirIdentity.existing and '1' or '0', 'mac')
    local qTarget = Paths.quote(expectedDirIdentity.targetPath or '', 'mac')
    local qReal = Paths.quote(expectedDirIdentity.realPath or '', 'mac')
    local qId = Paths.quote(expectedDirIdentity.id or '', 'mac')
    local qSha = shaArg ~= '' and Paths.quote(shaArg, 'mac') or "''"
    if not (qDir and qPath and qExisting and qTarget and qReal and qId and qSha) then
      return false
    end
    local script = table.concat({
      'set -e; set -f;',
      MAC_CHECK_CLEAN_CHAIN,
      'dir="$1"; file="$2"; existing="$3"; anc="$4"; ancReal="$5"; ancId="$6"; wantSha="$7";',
      'check_clean_chain "$dir";',
      'liveReal=$(cd -P -- "$dir" && pwd -P);',
      'liveDirId=$(stat -f "%d:%i" "$liveReal");',
      'if [ "$existing" = "1" ]; then',
      '  [ "$liveReal" = "$ancReal" ]; [ "$liveDirId" = "$ancId" ];',
      'else',
      '  check_clean_chain "$anc";',
      '  liveAncReal=$(cd -P -- "$anc" && pwd -P);',
      '  [ "$liveAncReal" = "$ancReal" ];',
      '  [ "$(stat -f "%d:%i" "$liveAncReal")" = "$ancId" ];',
      '  case "$liveReal" in "$ancReal"/*) ;; *) exit 7 ;; esac;',
      'fi;',
      'parentDir=$(dirname "$file");',
      'check_clean_chain "$parentDir";',
      'test ! -L "$file"; test -f "$file";',
      '[ "$(stat -f "%l" "$file")" = "1" ];',
      '[ "$(stat -f "%u" "$file")" = "$(id -u)" ];',
      '[ "$(stat -f "%d:%i" "$parentDir")" = "$liveDirId" ];',
      'if [ -n "$wantSha" ]; then',
      '  gotSha=$(/usr/bin/shasum -a 256 "$file" | awk \'{print $1}\');',
      '  [ "$gotSha" = "$wantSha" ];',
      'fi',
    }, ' ')
    local cmd = 'sh -c ' .. Paths.quote(script, 'mac') .. ' _ '
      .. qDir .. ' ' .. qPath .. ' ' .. qExisting .. ' ' .. qTarget .. ' ' .. qReal .. ' ' .. qId .. ' ' .. qSha
    return LrTasks.execute(cmd) == 0
  end

  return runWinHelper(
    'verify-output',
    toHex(expectedDir),
    toHex(path),
    expectedDirIdentity.existing and '1' or '0',
    toHex(expectedDirIdentity.targetPath or ''),
    toHex(expectedDirIdentity.realPath or ''),
    toHex(expectedDirIdentity.id or ''),
    shaArg ~= '' and shaArg or 'none'
  ) == 0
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
    local folderName = LrPathUtils.leafName(folder)
    if folderName:sub(1, 8) == 'LocalSR-' then
      local request = LrPathUtils.child(folder, 'request.localsr-run')
      local attributes = LrFileUtils.exists(request) and LrFileUtils.fileAttributes(request)
      local modified = attributes and attributes.fileModificationDate
      if modified and LrDate.currentTime() - modified > seconds then
        deleteFile(request)
      end
      -- Day-old TIFF copies of a run LocalSR never answered, then the folder once it is empty.
      local left = 0
      for entry in LrFileUtils.directoryEntries(folder) do
        local entryAttributes = LrFileUtils.exists(entry) == 'file' and LrFileUtils.fileAttributes(entry)
        local entryModified = entryAttributes and entryAttributes.fileModificationDate
        local stale = entryModified
          and Session.isStaleCopy(folderName, LrPathUtils.leafName(entry), LrDate.currentTime() - entryModified)
        if not (stale and deleteFile(entry)) then
          left = left + 1
        end
      end
      local folderAttributes = LrFileUtils.fileAttributes(folder)
      local folderModified = folderAttributes and folderAttributes.fileModificationDate
      if left == 0 and folderModified
        and Session.isStaleFolder(folderName, LrDate.currentTime() - folderModified) then
        LrFileUtils.delete(folder)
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

local function importResult(catalog, photo, path, stack, expectedDir, expectedDirIdentity, expectedSha256)
  local ok, message = LrTasks.pcall(function()
    catalog:withWriteAccessDo('Add LocalSR result', function()
      if expectedDir and expectedDirIdentity and not verifyOutputFile(path, expectedDir, expectedDirIdentity, expectedSha256) then
        error('The LocalSR output file changed or failed verification before import.', 0)
      end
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
  local savedChoiceId = prefs.choiceId or 'app'
  local knownChoice = false
  for _, candidate in ipairs(choices) do
    if candidate.id == savedChoiceId then
      knownChoice = true
      break
    end
  end
  props.choiceId = knownChoice and savedChoiceId or 'app'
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

    local resultsFolder = type(prefs.resultsFolder) == 'string' and prefs.resultsFolder:gsub('^%s+', ''):gsub('%s+$', '') or ''
    if resultsFolder == '' then
      resultsFolder = LrPathUtils.child(LrPathUtils.getStandardFilePath('pictures'), 'LocalSR Results')
    end
    local appPath = type(prefs.appPath) == 'string' and prefs.appPath:gsub('^%s+', ''):gsub('%s+$', '') or ''

    local scope = LrProgressScope { title = 'LocalSR', functionContext = context }
    scope:setCancelable(true)
    local result = Session.run({
      platform = platform,
      randomHex = randomHex,
      createSessionFolder = newSessionFolder,
      prepareInputs = prepareInputs,
      writePrivateRequest = writePrivateRequest,
      deletePrivateRequest = deletePrivateRequest,
      captureDirIdentity = captureDirIdentity,
      verifyOutputFile = verifyOutputFile,
      writeText = writeText,
      readText = readText,
      deleteFile = deleteFile,
      removeStaleRequests = function(seconds) pcall(removeStaleRequests, seconds) end,
      execute = LrTasks.execute,
      importResult = function(photo, path, stack, expectedDir, expectedDirIdentity, expectedSha256)
        return importResult(catalog, photo, path, stack, expectedDir, expectedDirIdentity, expectedSha256)
      end,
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
      appPath = appPath,
      token = pluginToken(),
    })
    scope:done()
    local failed = result.imported == 0 or #result.problems > 0
    LrDialogs.message('LocalSR', describe(result), failed and 'warning' or 'info')
  end)
end)
