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
  elseif path:sub(1, 4) == '\\\\?\\' then
    return path:sub(5)
  end
  return path
end

--- Windows paths compare without regard to case or slash style; others compare exactly
--- (apart from doubled slashes).
function Paths.same(a, b)
  local function normalise(path)
    path = Paths.plain(path)
    local slashed = path:gsub('\\', '/'):gsub('/+', '/')
    if Paths.isWindowsPath(path) then
      return slashed:lower()
    end
    return slashed
  end
  return normalise(a) == normalise(b)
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
    return '"' .. path .. '"'
  end
  return "'" .. path:gsub("'", "'\\''") .. "'"
end

return Paths
