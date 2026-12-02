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
    local text = maxBytes ~= nil and handle:read(maxBytes + 1) or handle:read('*a')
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

-- Runs a Windows PowerShell command encoded as Base64 UTF-16LE (immune to cmd.exe escaping).
local function runPowerShell(script)
  local b64chars = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/'
  local bytes = {}
  for index = 1, #script do
    bytes[#bytes + 1] = script:byte(index)
    bytes[#bytes + 1] = 0
  end
  local out = {}
  for i = 1, #bytes, 3 do
    local b1 = bytes[i] or 0
    local b2 = bytes[i + 1] or 0
    local b3 = bytes[i + 2] or 0
    local n = b1 * 65536 + b2 * 256 + b3
    local c1 = math.floor(n / 262144) % 64 + 1
    local c2 = math.floor(n / 4096) % 64 + 1
    local c3 = math.floor(n / 64) % 64 + 1
    local c4 = n % 64 + 1
    out[#out + 1] = b64chars:sub(c1, c1)
    out[#out + 1] = b64chars:sub(c2, c2)
    out[#out + 1] = (i + 1 <= #bytes) and b64chars:sub(c3, c3) or '='
    out[#out + 1] = (i + 2 <= #bytes) and b64chars:sub(c4, c4) or '='
  end
  local encoded = table.concat(out)
  return LrTasks.execute('powershell.exe -NoProfile -NonInteractive -WindowStyle Hidden -EncodedCommand ' .. encoded)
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
    local script = table.concat({
      "$ErrorActionPreference='Stop';",
      "$p=[Text.Encoding]::UTF8.GetString([byte[]](('" .. toHex(scratch) .. "' -split '(..)' | Where-Object { $_ } | ForEach-Object { [Convert]::ToByte($_,16) })));",
      "$b=New-Object byte[] 64;",
      "$rng=[Security.Cryptography.RandomNumberGenerator]::Create();",
      "$rng.GetBytes($b);",
      "$rng.Dispose();",
      "$hex=($b | ForEach-Object { $_.ToString('x2') }) -join '';",
      "$fs=[IO.File]::Open($p,[IO.FileMode]::CreateNew,[IO.FileAccess]::Write,[IO.FileShare]::None);",
      "try { $w=New-Object IO.StreamWriter($fs,[Text.UTF8Encoding]::new($false)); $w.Write($hex); $w.Flush(); } finally { $fs.Dispose(); }",
    }, ' ')
    local exitCode = runPowerShell(script)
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
      local quoted = Paths.quote(folder, 'win')
      if quoted and LrTasks.execute('cmd /V:OFF /C "mkdir ' .. quoted .. '"') == 0 then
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

local WIN_HANDLE_CS = [[
using System;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;
public static class LocalSrFs {
  [StructLayout(LayoutKind.Sequential)]
  public struct FILETIME { public uint Low; public uint High; }
  [StructLayout(LayoutKind.Sequential)]
  public struct BY_HANDLE_FILE_INFORMATION {
    public uint FileAttributes;
    public FILETIME CreationTime;
    public FILETIME LastAccessTime;
    public FILETIME LastWriteTime;
    public uint VolumeSerialNumber;
    public uint FileSizeHigh;
    public uint FileSizeLow;
    public uint NumberOfLinks;
    public uint FileIndexHigh;
    public uint FileIndexLow;
  }
  [DllImport("kernel32.dll", CharSet=CharSet.Unicode, SetLastError=true)]
  private static extern IntPtr CreateFileW(string name, uint access, uint share, IntPtr sec, uint disp, uint flags, IntPtr tmpl);
  [DllImport("kernel32.dll", SetLastError=true)]
  private static extern bool GetFileInformationByHandle(IntPtr h, out BY_HANDLE_FILE_INFORMATION info);
  [DllImport("kernel32.dll", CharSet=CharSet.Unicode, SetLastError=true)]
  private static extern uint GetFinalPathNameByHandleW(IntPtr h, StringBuilder buf, uint count, uint flags);
  [DllImport("kernel32.dll", SetLastError=true)]
  private static extern bool CloseHandle(IntPtr h);
  private const uint FILE_FLAG_BACKUP_SEMANTICS = 0x02000000;
  private const uint FILE_FLAG_OPEN_REPARSE_POINT = 0x00200000;
  private const uint FILE_ATTRIBUTE_DIRECTORY = 0x10;
  private const uint FILE_ATTRIBUTE_REPARSE_POINT = 0x400;
  private const uint SHARE_ALL = 7;
  private const uint OPEN_EXISTING = 3;

  public static bool StatNoFollow(string path, out BY_HANDLE_FILE_INFORMATION info, out string finalPath) {
    info = new BY_HANDLE_FILE_INFORMATION();
    finalPath = "";
    IntPtr h = CreateFileW(path, 0, SHARE_ALL, IntPtr.Zero, OPEN_EXISTING, FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OPEN_REPARSE_POINT, IntPtr.Zero);
    if (h == new IntPtr(-1) || h == IntPtr.Zero) return false;
    try {
      if (!GetFileInformationByHandle(h, out info)) return false;
      StringBuilder sb = new StringBuilder(1024);
      uint n = GetFinalPathNameByHandleW(h, sb, (uint)sb.Capacity, 0);
      if (n > 0 && n < sb.Capacity) finalPath = sb.ToString();
      return true;
    } finally { CloseHandle(h); }
  }
  public static string IdOf(BY_HANDLE_FILE_INFORMATION info) {
    return info.VolumeSerialNumber + ":" + info.FileIndexHigh + ":" + info.FileIndexLow;
  }
  public static bool IsDirNoReparse(string path, out string id, out string finalPath) {
    id = "";
    finalPath = "";
    BY_HANDLE_FILE_INFORMATION info;
    if (!StatNoFollow(path, out info, out finalPath)) return false;
    if ((info.FileAttributes & FILE_ATTRIBUTE_REPARSE_POINT) != 0) return false;
    if ((info.FileAttributes & FILE_ATTRIBUTE_DIRECTORY) == 0) return false;
    id = IdOf(info);
    return true;
  }
  public static bool VerifyCleanChain(string dirPath, out string leafId, out string leafFinal) {
    leafId = "";
    leafFinal = "";
    string norm = dirPath.Replace('/', '\\').TrimEnd('\\');
    if (norm.Length == 2 && norm[1] == ':') norm += "\\";
    string root = Path.GetPathRoot(norm);
    if (string.IsNullOrEmpty(root)) return false;
    string cur = root;
    string id, fin;
    if (!IsDirNoReparse(cur, out id, out fin)) return false;
    string rest = norm.Substring(root.Length);
    if (rest.Length > 0) {
      foreach (string seg in rest.Split(new char[] { '\\' }, StringSplitOptions.RemoveEmptyEntries)) {
        cur = Path.Combine(cur, seg);
        if (!IsDirNoReparse(cur, out id, out fin)) return false;
      }
    }
    leafId = id;
    leafFinal = fin;
    return true;
  }
  public static bool IsPlainSingleLinkFile(string path, out string id, out string finalPath) {
    id = "";
    finalPath = "";
    BY_HANDLE_FILE_INFORMATION info;
    if (!StatNoFollow(path, out info, out finalPath)) return false;
    if ((info.FileAttributes & FILE_ATTRIBUTE_REPARSE_POINT) != 0) return false;
    if ((info.FileAttributes & FILE_ATTRIBUTE_DIRECTORY) != 0) return false;
    if (info.NumberOfLinks != 1) return false;
    id = IdOf(info);
    return true;
  }
}
]]

local function psDecodeHexExpr(hex)
  return "[Text.Encoding]::UTF8.GetString([byte[]](('" .. hex .. "' -split '(..)' | Where-Object { $_ } | ForEach-Object { [Convert]::ToByte($_,16) })))"
end

local function writePrivateRequest(requestId, text)
  if not RunFile.isValidId(requestId) then
    return false, 'Invalid request reference identifier.'
  end
  local dir, path = privateRequestPath(requestId)
  if not dir or not path then
    return false, 'LocalSR\'s profile folder could not be resolved.'
  end
  if not WIN_ENV then
    local quotedDir = Paths.quote(dir, 'mac')
    local quotedPath = Paths.quote(path, 'mac')
    if not quotedDir or not quotedPath then
      return false, 'LocalSR\'s private request path could not be quoted.'
    end
    -- LocalSR creates `plugin-requests` as `0700` on startup; never create it with default umask.
    local dirCheck = 'sh -c \'set -e; test ! -L "$1"; test -d "$1"; [ "$(stat -f %Lp "$1")" = "700" ]; [ "$(stat -f %u "$1")" = "$(id -u)" ]\' _ ' .. quotedDir
    if LrTasks.execute(dirCheck) ~= 0 then
      return false, 'LocalSR\'s private request folder is missing or not private. Open LocalSR once, then try again.'
    end
    -- Atomically create exclusively with mode 0600 from birth (zero check-then-create race or 0644 window).
    local createExclusive = 'sh -c \'umask 077; set -C; : > "$1"\' _ ' .. quotedPath
    if LrTasks.execute(createExclusive) ~= 0 then
      return false, 'A private request with this identifier could not be created exclusively.'
    end
    local handle, message = io.open(path, 'r+b')
    if not handle then
      deleteFile(path)
      return false, message or 'The private request file could not be opened for writing.'
    end
    handle:write(text)
    handle:close()
    local fileCheck = 'sh -c \'set -e; test ! -L "$1"; test -f "$1"; [ "$(stat -f %l "$1")" = "1" ]; [ "$(stat -f %Lp "$1")" = "600" ]; [ "$(stat -f %u "$1")" = "$(id -u)" ]\' _ ' .. quotedPath
    if LrTasks.execute(fileCheck) ~= 0 then
      deleteFile(path)
      return false, 'LocalSR\'s private request file failed ownership or permission verification.'
    end
    return true
  end

  -- Windows: verify `plugin-requests` is a real non-reparse directory, create `path` with CreateNew, then write.
  LrFileUtils.createAllDirectories(dir)
  local script = table.concat({
    "$ErrorActionPreference='Stop';",
    "Add-Type -TypeDefinition @'\n" .. WIN_HANDLE_CS .. "\n'@;",
    "$dir=" .. psDecodeHexExpr(toHex(dir)) .. ";",
    "$file=" .. psDecodeHexExpr(toHex(path)) .. ";",
    "$id=''; $fin='';",
    "if (-not [LocalSrFs]::VerifyCleanChain($dir, [ref]$id, [ref]$fin)) { exit 2 }",
    "$fs=[IO.File]::Open($file,[IO.FileMode]::CreateNew,[IO.FileAccess]::Write,[IO.FileShare]::None);",
    "$fs.Dispose();",
  }, ' ')
  if runPowerShell(script) ~= 0 then
    return false, 'LocalSR\'s private request file could not be created exclusively.'
  end
  local handle, message = io.open(path, 'r+b')
  if not handle then
    deleteFile(path)
    return false, message or 'The private request file could not be opened for writing.'
  end
  handle:write(text)
  handle:close()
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
      'target="$1"; out="$2"; existing=1;',
      'while [ ! -e "$target" ]; do existing=0; parent=$(dirname "$target"); [ "$parent" = "$target" ] && exit 2; target="$parent"; done;',
      'test ! -L "$target"; test -d "$target";',
      'real=$(cd -P -- "$target" && pwd -P);',
      'cur=""; oldifs="$IFS"; IFS="/"; for seg in $real; do [ -z "$seg" ] && continue; cur="$cur/$seg"; test ! -L "$cur"; test -d "$cur"; done; IFS="$oldifs";',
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

  local script = table.concat({
    "$ErrorActionPreference='Stop';",
    "Add-Type -TypeDefinition @'\n" .. WIN_HANDLE_CS .. "\n'@;",
    "$target=" .. psDecodeHexExpr(toHex(dirPath)) .. ";",
    "$out=" .. psDecodeHexExpr(toHex(outFile)) .. ";",
    "$existing='1';",
    "while (-not [IO.Directory]::Exists($target)) { $existing='0'; $p=[IO.Path]::GetDirectoryName($target); if ([string]::IsNullOrEmpty($p) -or $p -eq $target) { exit 2 }; $target=$p }",
    "$id=''; $fin='';",
    "if (-not [LocalSrFs]::VerifyCleanChain($target, [ref]$id, [ref]$fin)) { exit 3 }",
    "$payload=\"$existing`n$target`n$fin`n$id`n\";",
    "$fs=[IO.File]::Open($out,[IO.FileMode]::CreateNew,[IO.FileAccess]::Write,[IO.FileShare]::None);",
    "try { $w=New-Object IO.StreamWriter($fs,[Text.UTF8Encoding]::new($false)); $w.Write($payload); $w.Flush(); } finally { $fs.Dispose(); }",
  }, ' ')
  local exitCode = runPowerShell(script)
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

local function verifyOutputFile(path, expectedDir, expectedDirIdentity)
  if not Paths.isDirectChild(expectedDir, path) then
    return false
  end
  if LrFileUtils.exists(path) ~= 'file' then
    return false
  end
  if type(expectedDirIdentity) ~= 'table' or not expectedDirIdentity.id then
    return false
  end
  if not WIN_ENV then
    local qDir = Paths.quote(expectedDir, 'mac')
    local qPath = Paths.quote(path, 'mac')
    local qExisting = Paths.quote(expectedDirIdentity.existing and '1' or '0', 'mac')
    local qTarget = Paths.quote(expectedDirIdentity.targetPath or '', 'mac')
    local qReal = Paths.quote(expectedDirIdentity.realPath or '', 'mac')
    local qId = Paths.quote(expectedDirIdentity.id or '', 'mac')
    if not (qDir and qPath and qExisting and qTarget and qReal and qId) then
      return false
    end
    local script = table.concat({
      'set -e; set -f;',
      'dir="$1"; file="$2"; existing="$3"; anc="$4"; ancReal="$5"; ancId="$6";',
      'test ! -L "$dir"; test -d "$dir";',
      'liveReal=$(cd -P -- "$dir" && pwd -P);',
      'cur=""; oldifs="$IFS"; IFS="/"; for seg in $liveReal; do [ -z "$seg" ] && continue; cur="$cur/$seg"; test ! -L "$cur"; test -d "$cur"; done; IFS="$oldifs";',
      'liveDirId=$(stat -f "%d:%i" "$liveReal");',
      'if [ "$existing" = "1" ]; then',
      '  [ "$liveReal" = "$ancReal" ]; [ "$liveDirId" = "$ancId" ];',
      'else',
      '  test ! -L "$anc"; test -d "$anc";',
      '  liveAncReal=$(cd -P -- "$anc" && pwd -P);',
      '  [ "$liveAncReal" = "$ancReal" ];',
      '  [ "$(stat -f "%d:%i" "$liveAncReal")" = "$ancId" ];',
      '  case "$liveReal" in "$ancReal"/*) ;; *) exit 7 ;; esac;',
      'fi;',
      'test ! -L "$file"; test -f "$file";',
      '[ "$(stat -f "%l" "$file")" = "1" ];',
      '[ "$(stat -f "%u" "$file")" = "$(id -u)" ];',
      'parentDir=$(dirname "$file");',
      '[ "$(stat -f "%d:%i" "$parentDir")" = "$liveDirId" ]',
    }, ' ')
    local cmd = 'sh -c ' .. Paths.quote(script, 'mac') .. ' _ '
      .. qDir .. ' ' .. qPath .. ' ' .. qExisting .. ' ' .. qTarget .. ' ' .. qReal .. ' ' .. qId
    return LrTasks.execute(cmd) == 0
  end

  local script = table.concat({
    "$ErrorActionPreference='Stop';",
    "Add-Type -TypeDefinition @'\n" .. WIN_HANDLE_CS .. "\n'@;",
    "$dir=" .. psDecodeHexExpr(toHex(expectedDir)) .. ";",
    "$file=" .. psDecodeHexExpr(toHex(path)) .. ";",
    "$existing='" .. (expectedDirIdentity.existing and '1' or '0') .. "';",
    "$anc=" .. psDecodeHexExpr(toHex(expectedDirIdentity.targetPath or '')) .. ";",
    "$ancReal=" .. psDecodeHexExpr(toHex(expectedDirIdentity.realPath or '')) .. ";",
    "$ancId=" .. psDecodeHexExpr(toHex(expectedDirIdentity.id or '')) .. ";",
    "$liveDirId=''; $liveDirFin='';",
    "if (-not [LocalSrFs]::VerifyCleanChain($dir, [ref]$liveDirId, [ref]$liveDirFin)) { exit 2 }",
    "if ($existing -eq '1') {",
    "  if ($liveDirId -ne $ancId -or $liveDirFin -cne $ancReal) { exit 3 }",
    "} else {",
    "  $liveAncId=''; $liveAncFin='';",
    "  if (-not [LocalSrFs]::VerifyCleanChain($anc, [ref]$liveAncId, [ref]$liveAncFin)) { exit 4 }",
    "  if ($liveAncId -ne $ancId -or $liveAncFin -cne $ancReal) { exit 5 }",
    "  $ancPrefix = if ($ancReal.EndsWith('\\')) { $ancReal } else { $ancReal + '\\' };",
    "  if (-not $liveDirFin.StartsWith($ancPrefix, [StringComparison]::Ordinal)) { exit 10 }",
    "}",
    "$fileId=''; $fileFin='';",
    "if (-not [LocalSrFs]::IsPlainSingleLinkFile($file, [ref]$fileId, [ref]$fileFin)) { exit 6 }",
    "$parent=[IO.Path]::GetDirectoryName($file);",
    "$parentId=''; $parentFin='';",
    "if (-not [LocalSrFs]::VerifyCleanChain($parent, [ref]$parentId, [ref]$parentFin)) { exit 7 }",
    "if ($parentId -ne $liveDirId -or $parentFin -cne $liveDirFin) { exit 8 }",
    "$leaf=[IO.Path]::GetFileName($file);",
    "$expectedFileFin=[IO.Path]::Combine($liveDirFin, $leaf);",
    "if ($fileFin -cne $expectedFileFin) { exit 9 }",
  }, ' ')
  return runPowerShell(script) == 0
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
    if LrPathUtils.leafName(folder):sub(1, 8) == 'LocalSR-' then
      local request = LrPathUtils.child(folder, 'request.localsr-run')
      local attributes = LrFileUtils.exists(request) and LrFileUtils.fileAttributes(request)
      local modified = attributes and attributes.fileModificationDate
      if modified and LrDate.currentTime() - modified > seconds then
        deleteFile(request)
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

local function importResult(catalog, photo, path, stack)
  local ok, message = LrTasks.pcall(function()
    catalog:withWriteAccessDo('Add LocalSR result', function()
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
  props.choiceId = prefs.choiceId or 'app'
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

    local resultsFolder = prefs.resultsFolder
    if resultsFolder == nil or resultsFolder == '' then
      resultsFolder = LrPathUtils.child(LrPathUtils.getStandardFilePath('pictures'), 'LocalSR Results')
    end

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
      importResult = function(photo, path, stack) return importResult(catalog, photo, path, stack) end,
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
      appPath = prefs.appPath,
      token = pluginToken(),
    })
    scope:done()
    local failed = result.imported == 0 or #result.problems > 0
    LrDialogs.message('LocalSR', describe(result), failed and 'warning' or 'info')
  end)
end)
