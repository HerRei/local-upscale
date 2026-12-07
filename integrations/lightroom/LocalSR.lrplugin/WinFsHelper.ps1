# Windows filesystem verification & CSPRNG helper for LocalSR's Lightroom Classic plug-in.
# Invoked via `powershell.exe -NoProfile -NonInteractive -WindowStyle Hidden -ExecutionPolicy Bypass -File <this> <action> <hexArgs...>`
# so command lines stay far below cmd.exe's 8,191-character limit while passing paths as hex.

param(
    [Parameter(Mandatory = $true)]
    [string]$Action,
    [Parameter(ValueFromRemainingArguments = $true)]
    [string[]]$HexArgs
)

$ErrorActionPreference = 'Stop'

function Decode-HexUtf8([string]$Hex) {
    if ([string]::IsNullOrEmpty($Hex) -or ($Hex.Length % 2) -ne 0 -or $Hex -notmatch '^[0-9a-fA-F]+$') {
        throw 'Invalid hex argument.'
    }
    $count = $Hex.Length / 2
    $bytes = New-Object byte[] $count
    for ($i = 0; $i -lt $count; $i++) {
        $bytes[$i] = [Convert]::ToByte($Hex.Substring($i * 2, 2), 16)
    }
    return [Text.Encoding]::UTF8.GetString($bytes)
}

function Write-ExclusiveUtf8([string]$FilePath, [string]$Text) {
    $fs = [IO.File]::Open($FilePath, [IO.FileMode]::CreateNew, [IO.FileAccess]::Write, [IO.FileShare]::None)
    try {
        $w = New-Object IO.StreamWriter($fs, [Text.UTF8Encoding]::new($false))
        $w.Write($Text)
        $w.Flush()
    } finally {
        $fs.Dispose()
    }
}

if ($Action -eq 'rng') {
    if (-not $HexArgs -or $HexArgs.Count -lt 1) { exit 2 }
    $outPath = Decode-HexUtf8 $HexArgs[0]
    $bytes = New-Object byte[] 64
    $rng = [Security.Cryptography.RandomNumberGenerator]::Create()
    try {
        $rng.GetBytes($bytes)
    } finally {
        $rng.Dispose()
    }
    $hex = ($bytes | ForEach-Object { $_.ToString('x2') }) -join ''
    Write-ExclusiveUtf8 $outPath $hex
    exit 0
}

Add-Type -TypeDefinition @'
using System;
using System.IO;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Text;
using Microsoft.Win32.SafeHandles;

public static class LocalSrFs {
    [StructLayout(LayoutKind.Sequential)]
    public struct FILETIME {
        public uint Low;
        public uint High;
    }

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

    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    private static extern IntPtr CreateFileW(
        string name, uint access, uint share, IntPtr sec, uint disp, uint flags, IntPtr tmpl);

    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern bool GetFileInformationByHandle(IntPtr h, out BY_HANDLE_FILE_INFORMATION info);

    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    private static extern uint GetFinalPathNameByHandleW(IntPtr h, StringBuilder buf, uint count, uint flags);

    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern bool CloseHandle(IntPtr h);

    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    private static extern bool CreateDirectoryW(string path, IntPtr sec);

    private const uint GENERIC_READ = 0x80000000;
    private const uint GENERIC_WRITE = 0x40000000;
    private const uint FILE_FLAG_BACKUP_SEMANTICS = 0x02000000;
    private const uint FILE_FLAG_OPEN_REPARSE_POINT = 0x00200000;
    private const uint FILE_ATTRIBUTE_DIRECTORY = 0x10;
    private const uint FILE_ATTRIBUTE_NORMAL = 0x80;
    private const uint FILE_ATTRIBUTE_REPARSE_POINT = 0x400;
    private const uint SHARE_ALL = 7;
    private const uint CREATE_NEW = 1;
    private const uint OPEN_EXISTING = 3;

    private static bool HasNonZeroIdentity(BY_HANDLE_FILE_INFORMATION info) {
        return info.VolumeSerialNumber != 0 || info.FileIndexHigh != 0 || info.FileIndexLow != 0;
    }

    public static bool StatNoFollow(string path, out BY_HANDLE_FILE_INFORMATION info, out string finalPath) {
        info = new BY_HANDLE_FILE_INFORMATION();
        finalPath = "";
        IntPtr h = CreateFileW(
            path, 0, SHARE_ALL, IntPtr.Zero, OPEN_EXISTING,
            FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OPEN_REPARSE_POINT, IntPtr.Zero);
        if (h == new IntPtr(-1) || h == IntPtr.Zero) return false;
        try {
            if (!GetFileInformationByHandle(h, out info)) return false;
            if (!HasNonZeroIdentity(info)) return false;
            StringBuilder sb = new StringBuilder(1024);
            uint n = GetFinalPathNameByHandleW(h, sb, (uint)sb.Capacity, 0);
            if (n == 0 || n >= sb.Capacity) return false;
            finalPath = sb.ToString();
            return true;
        } finally {
            CloseHandle(h);
        }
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
        if (string.IsNullOrEmpty(dirPath)) return false;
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
                if (seg == "." || seg == "..") return false;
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

    public static bool VerifyPlainSingleLinkFileAndSha256(string path, string expectedSha256, out string id, out string finalPath) {
        id = "";
        finalPath = "";
        IntPtr h = CreateFileW(
            path, GENERIC_READ, SHARE_ALL, IntPtr.Zero, OPEN_EXISTING,
            FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OPEN_REPARSE_POINT, IntPtr.Zero);
        if (h == new IntPtr(-1) || h == IntPtr.Zero) return false;
        using (SafeFileHandle sfh = new SafeFileHandle(h, true)) {
            BY_HANDLE_FILE_INFORMATION info;
            if (!GetFileInformationByHandle(h, out info)) return false;
            if (!HasNonZeroIdentity(info)) return false;
            if ((info.FileAttributes & FILE_ATTRIBUTE_REPARSE_POINT) != 0) return false;
            if ((info.FileAttributes & FILE_ATTRIBUTE_DIRECTORY) != 0) return false;
            if (info.NumberOfLinks != 1) return false;
            StringBuilder sb = new StringBuilder(1024);
            uint n = GetFinalPathNameByHandleW(h, sb, (uint)sb.Capacity, 0);
            if (n == 0 || n >= sb.Capacity) return false;
            id = IdOf(info);
            finalPath = sb.ToString();
            if (!string.IsNullOrEmpty(expectedSha256)) {
                using (FileStream fs = new FileStream(sfh, FileAccess.Read))
                using (SHA256 sha = SHA256.Create()) {
                    byte[] hash = sha.ComputeHash(fs);
                    StringBuilder hex = new StringBuilder(64);
                    foreach (byte b in hash) hex.Append(b.ToString("x2"));
                    if (!string.Equals(hex.ToString(), expectedSha256, StringComparison.Ordinal)) return false;
                }
            }
            return true;
        }
    }

    public static bool ReadVerifiedPlainFileUtf8(string path, string expectedSha256, int maxBytes, out string content) {
        content = "";
        string parent = Path.GetDirectoryName(path);
        string pid, pfin;
        if (!VerifyCleanChain(parent, out pid, out pfin)) return false;
        IntPtr h = CreateFileW(
            path, GENERIC_READ, SHARE_ALL, IntPtr.Zero, OPEN_EXISTING,
            FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OPEN_REPARSE_POINT, IntPtr.Zero);
        if (h == new IntPtr(-1) || h == IntPtr.Zero) return false;
        using (SafeFileHandle sfh = new SafeFileHandle(h, true)) {
            BY_HANDLE_FILE_INFORMATION info;
            if (!GetFileInformationByHandle(h, out info)) return false;
            if (!HasNonZeroIdentity(info)) return false;
            if ((info.FileAttributes & FILE_ATTRIBUTE_REPARSE_POINT) != 0) return false;
            if ((info.FileAttributes & FILE_ATTRIBUTE_DIRECTORY) != 0) return false;
            if (info.NumberOfLinks != 1) return false;
            ulong size = ((ulong)info.FileSizeHigh << 32) | info.FileSizeLow;
            if (size > (ulong)maxBytes) return false;
            using (FileStream fs = new FileStream(sfh, FileAccess.Read)) {
                byte[] buf = new byte[(int)size];
                int offset = 0;
                while (offset < buf.Length) {
                    int n = fs.Read(buf, offset, buf.Length - offset);
                    if (n <= 0) break;
                    offset += n;
                }
                if (offset != buf.Length) return false;
                if (!string.IsNullOrEmpty(expectedSha256)) {
                    using (SHA256 sha = SHA256.Create()) {
                        byte[] hash = sha.ComputeHash(buf);
                        StringBuilder hex = new StringBuilder(64);
                        foreach (byte b in hash) hex.Append(b.ToString("x2"));
                        if (!string.Equals(hex.ToString(), expectedSha256, StringComparison.Ordinal)) return false;
                    }
                }
                content = new UTF8Encoding(false, true).GetString(buf);
                return true;
            }
        }
    }

    public static bool WriteExclusivePlainFile(string filePath, string content) {
        IntPtr h = CreateFileW(
            filePath, GENERIC_WRITE, 0, IntPtr.Zero, CREATE_NEW,
            FILE_ATTRIBUTE_NORMAL | FILE_FLAG_OPEN_REPARSE_POINT, IntPtr.Zero);
        if (h == new IntPtr(-1) || h == IntPtr.Zero) return false;
        using (SafeFileHandle sfh = new SafeFileHandle(h, true)) {
            BY_HANDLE_FILE_INFORMATION info;
            if (!GetFileInformationByHandle(h, out info)) return false;
            if (!HasNonZeroIdentity(info)) return false;
            if ((info.FileAttributes & FILE_ATTRIBUTE_REPARSE_POINT) != 0) return false;
            if ((info.FileAttributes & FILE_ATTRIBUTE_DIRECTORY) != 0) return false;
            if (info.NumberOfLinks != 1) return false;
            using (FileStream fs = new FileStream(sfh, FileAccess.Write)) {
                byte[] payload = new UTF8Encoding(false).GetBytes(content);
                fs.Write(payload, 0, payload.Length);
                fs.Flush();
            }
            return true;
        }
    }

    public static bool CreateExclusiveDir(string dirPath) {
        if (string.IsNullOrEmpty(dirPath)) return false;
        string parent = Path.GetDirectoryName(dirPath);
        string pid, pfin;
        if (!VerifyCleanChain(parent, out pid, out pfin)) return false;
        if (!CreateDirectoryW(dirPath, IntPtr.Zero)) return false;
        string did, dfin;
        return IsDirNoReparse(dirPath, out did, out dfin);
    }
}
'@

switch ($Action) {
    'mkdir-exclusive' {
        if (-not $HexArgs -or $HexArgs.Count -lt 1) { exit 2 }
        $dir = Decode-HexUtf8 $HexArgs[0]
        if (-not [LocalSrFs]::CreateExclusiveDir($dir)) { exit 3 }
        exit 0
    }
    'write-private' {
        if (-not $HexArgs -or $HexArgs.Count -lt 5) { exit 2 }
        $dir = Decode-HexUtf8 $HexArgs[0]
        $file = Decode-HexUtf8 $HexArgs[1]
        $tokenPath = Decode-HexUtf8 $HexArgs[2]
        $bodyPath = Decode-HexUtf8 $HexArgs[3]
        $bodySha = $HexArgs[4]
        if ($bodySha -notmatch '^[0-9a-f]{64}$') { exit 2 }
        $rawToken = ''
        if (-not [LocalSrFs]::ReadVerifiedPlainFileUtf8($tokenPath, '', 1024, [ref]$rawToken)) { exit 5 }
        $token = $rawToken.Trim()
        if ($token -notmatch '^[0-9a-f]{64}$') { exit 5 }
        $body = ''
        if (-not [LocalSrFs]::ReadVerifiedPlainFileUtf8($bodyPath, $bodySha, 4194304, [ref]$body)) { exit 6 }
        if (-not $body.Contains('__LOCALSR_TOKEN__')) { exit 2 }
        $payload = $body.Replace('__LOCALSR_TOKEN__', $token)
        $id = ''; $fin = ''
        if (-not [LocalSrFs]::VerifyCleanChain($dir, [ref]$id, [ref]$fin)) { exit 3 }
        if (-not [LocalSrFs]::WriteExclusivePlainFile($file, $payload)) { exit 4 }
        exit 0
    }
    'verify-private' {
        if (-not $HexArgs -or $HexArgs.Count -lt 2) { exit 2 }
        $dir = Decode-HexUtf8 $HexArgs[0]
        $file = Decode-HexUtf8 $HexArgs[1]
        $dirId = ''; $dirFin = ''
        if (-not [LocalSrFs]::VerifyCleanChain($dir, [ref]$dirId, [ref]$dirFin)) { exit 3 }
        $fileId = ''; $fileFin = ''
        if (-not [LocalSrFs]::IsPlainSingleLinkFile($file, [ref]$fileId, [ref]$fileFin)) { exit 4 }
        $parent = [IO.Path]::GetDirectoryName($file)
        $parentId = ''; $parentFin = ''
        if (-not [LocalSrFs]::VerifyCleanChain($parent, [ref]$parentId, [ref]$parentFin)) { exit 5 }
        if ($parentId -ne $dirId -or $parentFin -cne $dirFin) { exit 6 }
        $expectedFileFin = [IO.Path]::Combine($dirFin, [IO.Path]::GetFileName($file))
        if ($fileFin -cne $expectedFileFin) { exit 7 }
        exit 0
    }
    'capture-dir' {
        if (-not $HexArgs -or $HexArgs.Count -lt 2) { exit 2 }
        $target = Decode-HexUtf8 $HexArgs[0]
        $outPath = Decode-HexUtf8 $HexArgs[1]
        $existing = '1'
        while (-not [IO.Directory]::Exists($target)) {
            $existing = '0'
            $p = [IO.Path]::GetDirectoryName($target)
            if ([string]::IsNullOrEmpty($p) -or $p -eq $target) { exit 3 }
            $target = $p
        }
        $id = ''; $fin = ''
        if (-not [LocalSrFs]::VerifyCleanChain($target, [ref]$id, [ref]$fin)) { exit 4 }
        Write-ExclusiveUtf8 $outPath "$existing`n$target`n$fin`n$id`n"
        exit 0
    }
    'verify-output' {
        if (-not $HexArgs -or $HexArgs.Count -lt 6) { exit 2 }
        $dir = Decode-HexUtf8 $HexArgs[0]
        $file = Decode-HexUtf8 $HexArgs[1]
        $existing = $HexArgs[2]
        $anc = Decode-HexUtf8 $HexArgs[3]
        $ancReal = Decode-HexUtf8 $HexArgs[4]
        $ancId = Decode-HexUtf8 $HexArgs[5]
        $liveDirId = ''; $liveDirFin = ''
        if (-not [LocalSrFs]::VerifyCleanChain($dir, [ref]$liveDirId, [ref]$liveDirFin)) { exit 3 }
        if ($existing -eq '1') {
            if ($liveDirId -ne $ancId -or $liveDirFin -cne $ancReal) { exit 4 }
        } else {
            $liveAncId = ''; $liveAncFin = ''
            if (-not [LocalSrFs]::VerifyCleanChain($anc, [ref]$liveAncId, [ref]$liveAncFin)) { exit 5 }
            if ($liveAncId -ne $ancId -or $liveAncFin -cne $ancReal) { exit 6 }
            $ancPrefix = if ($ancReal.EndsWith('\')) { $ancReal } else { $ancReal + '\' }
            if (-not $liveDirFin.StartsWith($ancPrefix, [StringComparison]::Ordinal)) { exit 7 }
        }
        $expectedSha = ''
        if ($HexArgs.Count -ge 7 -and $HexArgs[6] -ne 'none') {
            if ($HexArgs[6] -notmatch '^[0-9a-f]{64}$') { exit 2 }
            $expectedSha = $HexArgs[6]
        }
        $fileId = ''; $fileFin = ''
        if (-not [LocalSrFs]::VerifyPlainSingleLinkFileAndSha256($file, $expectedSha, [ref]$fileId, [ref]$fileFin)) { exit 8 }
        $parent = [IO.Path]::GetDirectoryName($file)
        $parentId = ''; $parentFin = ''
        if (-not [LocalSrFs]::VerifyCleanChain($parent, [ref]$parentId, [ref]$parentFin)) { exit 9 }
        if ($parentId -ne $liveDirId -or $parentFin -cne $liveDirFin) { exit 10 }
        $expectedFileFin = [IO.Path]::Combine($liveDirFin, [IO.Path]::GetFileName($file))
        if ($fileFin -cne $expectedFileFin) { exit 11 }
        exit 0
    }
    default {
        exit 2
    }
}
