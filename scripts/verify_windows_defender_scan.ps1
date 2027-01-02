param(
  [Parameter(Mandatory = $true)]
  [string]$InstallerPath,

  [Parameter(Mandatory = $true)]
  [string]$HostBinaryPath,

  [string]$UninstallerPath = "",
  [string]$ReportPath = "",
  [switch]$RequireOperational,
  [switch]$CalibratePublishedReleases
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"
$PSNativeCommandUseErrorActionPreference = $false

function Fail-Or-Warn([string]$Reason) {
  if ($RequireOperational) {
    throw "Defender verification gate failed: $Reason"
  }
  Write-Host "::warning::Defender verification inconclusive on non-release runner: $Reason"
  if ($ReportPath) {
    @{
      status = "inconclusive"
      reason = $Reason
    } | ConvertTo-Json -Depth 5 | Out-File -FilePath $ReportPath -Encoding utf8
  }
  exit 0
}

if (-not (Test-Path -LiteralPath $InstallerPath)) {
  throw "InstallerPath does not exist: $InstallerPath"
}
if (-not (Test-Path -LiteralPath $HostBinaryPath)) {
  throw "HostBinaryPath does not exist: $HostBinaryPath"
}
if ($UninstallerPath -and -not (Test-Path -LiteralPath $UninstallerPath)) {
  throw "UninstallerPath does not exist: $UninstallerPath"
}

$mp = Get-ChildItem "$env:ProgramData\Microsoft\Windows Defender\Platform\*\MpCmdRun.exe" -ErrorAction SilentlyContinue |
  Sort-Object {
    try { [version]($_.Directory.Name -replace '-.*$', '') }
    catch { [version]"0.0" }
  } |
  Select-Object -Last 1 -ExpandProperty FullName
if (-not $mp) {
  $mp = Join-Path $env:ProgramFiles "Windows Defender\MpCmdRun.exe"
}
if (-not (Test-Path -LiteralPath $mp)) {
  Fail-Or-Warn "MpCmdRun.exe is not installed on this runner"
}

Start-Service WinDefend -ErrorAction SilentlyContinue
$sigExit = -1
foreach ($attempt in 1..3) {
  & $mp -SignatureUpdate | Out-Host
  $sigExit = $LASTEXITCODE
  if ($sigExit -eq 0) { break }
  Start-Sleep -Seconds (15 * $attempt)
}
if ($sigExit -ne 0) {
  & $mp -SignatureUpdate -MMPC | Out-Host
  $sigExit = $LASTEXITCODE
}

$status = Get-MpComputerStatus -ErrorAction SilentlyContinue
if (-not $status -or -not $status.AMServiceEnabled) {
  Fail-Or-Warn "Windows Defender antimalware service is not active"
}
$status | Format-List AMServiceEnabled, AMRunningMode, AMProductVersion, AMEngineVersion, AntivirusSignatureVersion, AntivirusSignatureAge, RealTimeProtectionEnabled | Out-Host
if ($null -ne $status.AntivirusSignatureAge -and $status.AntivirusSignatureAge -gt 3) {
  Fail-Or-Warn "Antivirus definitions are $($status.AntivirusSignatureAge) days old (signature update exit $sigExit)"
}

$mapsText = & $mp -ValidateMapsConnection 2>&1 | Out-String
$mapsExit = $LASTEXITCODE
Write-Host "MAPS connectivity check (exit $mapsExit): $($mapsText.Trim())"

function Invoke-DefenderFileScan([string]$PathToScan) {
  $output = & $mp -Scan -ScanType 3 -File $PathToScan -DisableRemediation 2>&1 | Out-String
  $code = $LASTEXITCODE
  return [pscustomobject]@{
    ExitCode = $code
    Output   = $output
  }
}

function Add-InternetZoneMark([string]$TargetFile) {
  $motw = "[ZoneTransfer]`r`nZoneId=3`r`nReferrerUrl=https://github.com/`r`nHostUrl=https://objects.githubusercontent.com/`r`n"
  Set-Content -LiteralPath $TargetFile -Stream Zone.Identifier -Value $motw -Encoding ascii
  $readBack = Get-Content -LiteralPath $TargetFile -Stream Zone.Identifier -Raw
  if ($readBack -notmatch '(?m)^ZoneId=3\r?$') {
    throw "Could not verify NTFS Zone.Identifier stream on $TargetFile"
  }
}

$workBase = if ($env:LSR) { $env:LSR } else { [IO.Path]::GetTempPath() }
$workDir = Join-Path $workBase ("defender-scan-" + [guid]::NewGuid().ToString("N"))
New-Item -ItemType Directory -Force -Path $workDir | Out-Null

try {
  # 1. Positive control (EICAR test string) proving custom file scanning detects threats on this runner.
  $eicarToken = "eicar-control-" + [guid]::NewGuid().ToString("N")
  $controlPath = Join-Path $workDir "$eicarToken.com"
  $eicar = 'X5O!P%@AP[4\PZX54(P^)7CC)7}$' + 'EICAR-STANDARD-ANTIVIRUS-TEST-FILE!$H+H*'
  $eicarStart = (Get-Date).AddSeconds(-2)
  $rtpBlockedWrite = $false
  $writeErrorText = ""
  try {
    [IO.File]::WriteAllText($controlPath, $eicar, [Text.Encoding]::ASCII)
  } catch {
    $rtpBlockedWrite = $true
    $writeErrorText = $_.Exception.Message
    Write-Host "Write to EICAR positive-control path threw exception: $writeErrorText"
  }
  if (-not $rtpBlockedWrite -and (Test-Path -LiteralPath $controlPath)) {
    $ctrl = Invoke-DefenderFileScan $controlPath
    Remove-Item -LiteralPath $controlPath -Force -ErrorAction SilentlyContinue
    if ($ctrl.ExitCode -ne 2 -or $ctrl.Output -notmatch 'Threat\s*:') {
      Fail-Or-Warn "EICAR positive control was not flagged by MpCmdRun (exit $($ctrl.ExitCode)): $($ctrl.Output)"
    }
    Write-Host "Positive control verified: Defender detected EICAR test file (exit 2)."
  } else {
    Remove-Item -LiteralPath $controlPath -Force -ErrorAction SilentlyContinue
    $confirmedRtpDetection = $false
    foreach ($poll in 1..5) {
      $threats = @(Get-MpThreatDetection -ErrorAction SilentlyContinue | Where-Object {
        ($_.InitialDetectionTime -and $_.InitialDetectionTime -ge $eicarStart) -and
        (($_.Resources -join ' ') -like "*$eicarToken*")
      })
      if ($threats.Count -gt 0) {
        $confirmedRtpDetection = $true
        break
      }
      $events = @(Get-WinEvent -FilterHashtable @{
        LogName   = 'Microsoft-Windows-Windows Defender/Operational'
        Id        = 1116, 1117, 1118, 1119
        StartTime = $eicarStart
      } -ErrorAction SilentlyContinue | Where-Object {
        $_.Message -like "*$eicarToken*"
      })
      if ($events.Count -gt 0) {
        $confirmedRtpDetection = $true
        break
      }
      Start-Sleep -Seconds 1
    }
    if (-not $confirmedRtpDetection) {
      Fail-Or-Warn "EICAR positive-control write failed or disappeared without a Windows Defender detection record ($writeErrorText)"
    }
    Write-Host "Positive control verified: Windows Defender real-time protection logged EICAR interception."
  }

  # 2. Optional calibration against published v0.8.3-beta and v0.8.4-beta CPU installers (diagnostic only).
  $calibration = @()
  if ($CalibratePublishedReleases) {
    foreach ($tag in @("v0.8.3-beta", "v0.8.4-beta")) {
      $calName = "LocalSR-$tag-Windows-CPU-x86_64.exe"
      $calUrl = "https://github.com/HerRei/local-upscale/releases/download/$tag/$calName"
      $calFile = Join-Path $workDir $calName
      try {
        Invoke-WebRequest -Uri $calUrl -OutFile $calFile -UseBasicParsing -TimeoutSec 120
        Add-InternetZoneMark $calFile
        $calScan = Invoke-DefenderFileScan $calFile
        Write-Host "Calibration scan [$tag] (exit $($calScan.ExitCode)):`n$($calScan.Output)"
        $calibration += @{
          tag       = $tag
          exit_code = $calScan.ExitCode
          output    = $calScan.Output.Trim()
        }
      } catch {
        Write-Host "Calibration download/scan skipped for ${tag}: $($_.Exception.Message)"
        $calibration += @{
          tag   = $tag
          error = $_.Exception.Message
        }
      } finally {
        Remove-Item -LiteralPath $calFile -Force -ErrorAction SilentlyContinue
      }
    }
  }

  # 3. Scan MOTW-marked copies of the built NSIS installer, localsr-next.exe, and optional uninstall.exe.
  $targets = @(
    @{ Label = "installer"; Source = (Resolve-Path -LiteralPath $InstallerPath).Path },
    @{ Label = "host"; Source = (Resolve-Path -LiteralPath $HostBinaryPath).Path }
  )
  if ($UninstallerPath) {
    $targets += @{ Label = "uninstaller"; Source = (Resolve-Path -LiteralPath $UninstallerPath).Path }
  }

  $results = @()
  foreach ($item in $targets) {
    $src = $item.Source
    $origHash = (Get-FileHash -LiteralPath $src -Algorithm SHA256).Hash.ToLowerInvariant()
    $copyName = "$($item.Label)-" + [IO.Path]::GetFileName($src)
    $scanCopy = Join-Path $workDir $copyName
    Copy-Item -LiteralPath $src -Destination $scanCopy -Force
    Add-InternetZoneMark $scanCopy

    $scan = Invoke-DefenderFileScan $scanCopy
    Write-Host "Defender scan [$($item.Label)] $copyName (sha256=$origHash, exit=$($scan.ExitCode)):`n$($scan.Output)"

    $stillExists = Test-Path -LiteralPath $scanCopy
    $postHash = if ($stillExists) {
      (Get-FileHash -LiteralPath $scanCopy -Algorithm SHA256).Hash.ToLowerInvariant()
    } else {
      ""
    }
    Remove-Item -LiteralPath $scanCopy -Force -ErrorAction SilentlyContinue

    $results += @{
      label     = $item.Label
      file      = [IO.Path]::GetFileName($src)
      sha256    = $origHash
      exit_code = $scan.ExitCode
      output    = $scan.Output.Trim()
      intact    = ($stillExists -and $postHash -eq $origHash)
    }

    if ($scan.Output -match 'Threat\s*:' -or -not $stillExists -or $postHash -ne $origHash) {
      throw "Microsoft Defender flagged $($item.Label) ($([IO.Path]::GetFileName($src))):`n$($scan.Output)"
    }
    if ($scan.ExitCode -ne 0) {
      Fail-Or-Warn "MpCmdRun returned non-zero scan code $($scan.ExitCode) on $([IO.Path]::GetFileName($src)): $($scan.Output)"
    }
  }

  if ($ReportPath) {
    @{
      status            = "clean"
      mpcmdrun          = $mp
      product_version   = [string]$status.AMProductVersion
      engine_version    = [string]$status.AMEngineVersion
      signature_version = [string]$status.AntivirusSignatureVersion
      signature_age     = $status.AntivirusSignatureAge
      maps_exit_code    = $mapsExit
      calibration       = $calibration
      scanned           = $results
    } | ConvertTo-Json -Depth 6 | Out-File -FilePath $ReportPath -Encoding utf8
  }

  Write-Host "Microsoft Defender verification passed with 0 detections across $($results.Count) artifact(s)."
} finally {
  Remove-Item -LiteralPath $workDir -Recurse -Force -ErrorAction SilentlyContinue
}
