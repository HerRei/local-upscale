-- Path and command-line helpers. Pure Lua; the platform is passed in ('mac' or 'win') so
-- both can be tested on one computer.

local Paths = {}

function Paths.isWindowsPath(path)
  return path:match('^%a:[\\/]') ~= nil or path:sub(1, 2) == '\\\\'
end

function Paths.isAbsolute(path)
  return type(path) == 'string' and (path:sub(1, 1) == '/' or Paths.isWindowsPath(path))
end

--- `name` inside `folder`, in the separator style of the folder.
function Paths.join(folder, name)
  local separator = Paths.isWindowsPath(folder) and '\\' or '/'
  local trimmed = folder:gsub('[\\/]+$', '')
  return trimmed .. separator .. name
end

function Paths.folderOf(path)
  local folder = path:match('^(.*)[\\/][^\\/]*$')
  return folder
end

function Paths.leafName(path)
  return path:match('([^\\/]*)$')
end

function Paths.extension(path)
  local extension = Paths.leafName(path):match('%.([%w]+)$')
  return extension and extension:lower() or ''
end

--- A Windows path in its plain form: LocalSR may report the extended form `\\?\C:\...`
--- (or `\\?\UNC\server\share\...`), which Lightroom does not take.
function Paths.plain(path)
  if path:sub(1, 8):upper() == '\\\\?\\UNC\\' then
    return '\\\\' .. path:sub(9)
  elseif path:sub(1, 4) == '\\\\?\\' and path:sub(5):match('^%a:\\') then
    return path:sub(5)
  end
  return path
end

--- A Windows device name (CON, NUL, COM1, LPT1, ...), also with an extension: LocalSR
--- refuses it.
local function isReservedName(name)
  local stem = (name:match('^[^%.]*') or ''):gsub(' +$', ''):upper()
  if stem == 'CON' or stem == 'PRN' or stem == 'AUX' or stem == 'NUL' or stem == 'CONIN$' or stem == 'CONOUT$' then
    return true
  end
  local prefix, number = stem:match('^(%u%u%u)(.+)$')
  if prefix == 'COM' or prefix == 'LPT' then
    return number:match('^%d$') ~= nil or number == '\194\185' or number == '\194\178' or number == '\194\179'
  end
  return false
end

--- Why LocalSR would refuse `path` in a request, from its text alone (the host's
--- `launch::plain_path`), or nil: a network or device path, a drive-relative path, a ':' after
--- the drive, a name ending in a dot or a space, or a reserved Windows device name.
function Paths.requestPathProblem(path)
  if type(path) ~= 'string' or path == '' or path:find('%z') then
    return 'The path is empty.'
  end
  local rest = path:gsub('/', '\\')
  if rest:sub(1, 4) == '\\\\?\\' and rest:sub(5):match('^%a:\\') then
    rest = rest:sub(5)
  elseif rest:sub(1, 2) == '\\\\' then
    return 'LocalSR does not take files from a network share or a device.'
  end
  if rest:match('^%a:') then
    if not rest:match('^%a:\\') then
      return 'The path is relative to a drive.'
    end
    rest = rest:sub(3)
  end
  for name in rest:gmatch('[^\\]+') do
    if name == '.' or name == '..' then
      return 'LocalSR does not take "' .. name .. '" path traversal segments.'
    end
    if name:find(':', 1, true) or name:match('[%. ]$') or isReservedName(name) then
      return 'LocalSR does not take the name "' .. name .. '" (a reserved Windows name, a ":", or a name ending in a dot or a space). Rename it and try again.'
    end
  end
  return nil
end

local WIN_SYSTEM_FOLDERS = {
  boot = true, ['config.msi'] = true, ['documents and settings'] = true,
  efi = true, perflogs = true, ['program files'] = true,
  ['program files (x86)'] = true, programdata = true, recovery = true,
  ['system volume information'] = true, windows = true,
}

local UNIX_SYSTEM_FOLDERS = {
  applications = true, bin = true, boot = true, cores = true, dev = true,
  etc = true, lib = true, lib32 = true, lib64 = true, libx32 = true,
  library = true, nix = true, opt = true, proc = true, root = true,
  run = true, sbin = true, snap = true, srv = true, sys = true,
  system = true, usr = true,
}

local function isTempLocation(isWin, lowerSlashed)
  if isWin then
    return lowerSlashed:find('/appdata/local/temp/', 1, true) ~= nil
      or lowerSlashed:match('/appdata/local/temp$') ~= nil
  end
  return lowerSlashed == '/tmp' or lowerSlashed:sub(1, 5) == '/tmp/'
    or lowerSlashed == '/private/tmp' or lowerSlashed:sub(1, 13) == '/private/tmp/'
    or lowerSlashed:sub(1, 13) == '/var/folders/'
    or lowerSlashed:sub(1, 21) == '/private/var/folders/'
end

--- Why LocalSR's `launch::usable_output_folder` would refuse `path` as an output folder, or nil.
function Paths.outputFolderProblem(path)
  if not Paths.isAbsolute(path) then
    return 'The output folder must be an absolute path.'
  end
  local problem = Paths.requestPathProblem(path)
  if problem then
    return problem
  end
  local plain = Paths.plain(path)
  local isWin = Paths.isWindowsPath(plain)
  local slashed = plain:gsub('\\', '/'):gsub('/+', '/')
  if #slashed > 1 and not slashed:match('^%a:/$') then
    slashed = slashed:gsub('/+$', '')
  end
  local rest = isWin and slashed:sub(3) or slashed
  local segments = {}
  for segment in rest:gmatch('[^/]+') do
    segments[#segments + 1] = segment
  end
  if #segments == 0 then
    return 'LocalSR does not write directly into a filesystem or drive root.'
  end
  local firstLower = segments[1]:lower()
  if (firstLower == 'users' or (not isWin and firstLower == 'home')) and #segments <= 2 then
    return 'Choose a subfolder inside your home folder rather than the home folder itself.'
  end
  if isTempLocation(isWin, slashed:lower()) then
    return nil
  end
  for _, segment in ipairs(segments) do
    local lead = segment:sub(1, 1)
    if lead == '.' or lead == '$' then
      return 'LocalSR does not write into hidden folders.'
    end
  end
  if isWin then
    if WIN_SYSTEM_FOLDERS[firstLower] then
      return 'LocalSR does not write into system folders.'
    end
  elseif UNIX_SYSTEM_FOLDERS[firstLower] or firstLower == 'var' or firstLower == 'private' then
    return 'LocalSR does not write into system folders.'
  end
  return nil
end

local function normaliseMacRootAlias(slashed)
  if slashed == '/var' or slashed:sub(1, 5) == '/var/' then
    return '/private' .. slashed
  elseif slashed == '/tmp' or slashed:sub(1, 5) == '/tmp/' then
    return '/private' .. slashed
  elseif slashed == '/etc' or slashed:sub(1, 5) == '/etc/' then
    return '/private' .. slashed
  end
  return slashed
end

--- Compare two paths with exact case on all directory and file components (preserving Windows
--- case-sensitive NTFS siblings), normalizing only the `\\?\` extended prefix, macOS SIP root
--- aliases (`/var`, `/tmp`, `/etc` -> `/private/...`), separator style, repeated/trailing slashes,
--- and the Windows drive letter.
function Paths.same(a, b)
  local function normalise(path)
    path = Paths.plain(path)
    local slashed = path:gsub('\\', '/'):gsub('/+', '/')
    if #slashed > 1 and not slashed:match('^%a:/$') then
      slashed = slashed:gsub('/+$', '')
    end
    local drive = slashed:match('^(%a):')
    if drive then
      slashed = drive:upper() .. slashed:sub(2)
    else
      slashed = normaliseMacRootAlias(slashed)
    end
    return slashed
  end
  return normalise(a) == normalise(b)
end

--- True when `filePath` is a direct plain child (single filename, no `..`, no subfolder) of `folder`.
function Paths.isDirectChild(folder, filePath)
  if not Paths.isAbsolute(folder) or not Paths.isAbsolute(filePath) then
    return false
  end
  if Paths.requestPathProblem(filePath) ~= nil then
    return false
  end
  local plain = Paths.plain(filePath):gsub('\\', '/')
  if plain:sub(-1) == '/' then
    return false
  end
  for segment in plain:gmatch('[^/]+') do
    if segment == '.' or segment == '..' then
      return false
    end
  end
  local parent = Paths.folderOf(plain)
  local leaf = Paths.leafName(plain)
  if not parent or parent == '' or not leaf or leaf == '' then
    return false
  end
  return Paths.same(parent, folder)
end

--- A name that is safe on both systems.
function Paths.safeFileName(name)
  local cleaned = tostring(name or ''):gsub('%.[%w]+$', '')
  cleaned = cleaned:gsub('[\\/:*?"<>|%c]', '_')
  cleaned = cleaned:gsub('^[%s%.]+', ''):gsub('[%s%.]+$', '')
  if #cleaned > 120 then
    cleaned = cleaned:sub(1, 120)
  end
  if cleaned == '' then
    return 'photo'
  end
  if isReservedName(cleaned) then
    return cleaned .. '_'
  end
  return cleaned
end

--- A path as one shell word. macOS: in single quotes, a single quote inside written as
--- '\''. Windows: in double quotes; a path with a double quote cannot occur, and one with a
--- percent sign is refused because cmd.exe would expand it even inside quotes.
--- Returns the quoted word, or nil and a message.
function Paths.quote(path, platform)
  if type(path) ~= 'string' or path == '' then
    return nil, 'The path is empty.'
  end
  if path:find('%z') or path:find('[\r\n]') then
    return nil, 'The path contains a control character.'
  end
  if platform == 'win' then
    if path:find('"', 1, true) then
      return nil, 'The path contains a double quote.'
    end
    if path:find('%', 1, true) then
      return nil, 'The path contains a percent sign, which Windows would expand.'
    end
    if path:find('!', 1, true) then
      return nil, 'The path contains an exclamation mark, which Windows would expand.'
    end
    return '"' .. path .. '"'
  end
  return "'" .. path:gsub("'", "'\\''") .. "'"
end

return Paths
