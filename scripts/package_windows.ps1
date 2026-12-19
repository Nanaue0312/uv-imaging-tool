#Requires -Version 5.1
<#
.SYNOPSIS
    Package Windows portable ZIP and MSI installer (WiX v5) from build/dist.
.PARAMETER Tag
    Artifact tag label (e.g. v0.2.0). Defaults to v<AppVersion>.
.PARAMETER AppVersion
    Numeric 3-part or 4-part version required by MSI (e.g. 0.2.0). Defaults to CMakeLists.txt version.
.PARAMETER DistDir
    Path to deployed Windows runtime directory.
.PARAMETER OutputDir
    Output directory for ZIP and MSI artifacts.
.PARAMETER IncludeAdb
    If specified, copy adb.exe and WinUSB DLLs from local PATH/Scoop or download platform-tools.
#>
param(
    [string]$Tag = "",
    [string]$AppVersion = "",
    [string]$DistDir = "",
    [string]$OutputDir = "",
    [switch]$IncludeAdb
)

$ErrorActionPreference = "Stop"

$repoRoot = Split-Path -Parent $PSScriptRoot
if (-not $DistDir) {
    $DistDir = Join-Path $repoRoot "build\win-clang64-release\dist"
}
if (-not $OutputDir) {
    $OutputDir = Join-Path $repoRoot "build\release-artifacts"
}
if (-not $AppVersion) {
    $cmakeText = Get-Content (Join-Path $repoRoot "CMakeLists.txt") -Raw
    if ($cmakeText -match 'project\s*\(\s*uv_imaging_tool[\s\S]*?VERSION\s+([0-9]+\.[0-9]+\.[0-9]+)') {
        $AppVersion = $Matches[1]
    } elseif ($cmakeText -match 'set\s*\(\s*_uv_proj_version\s+"([0-9]+\.[0-9]+\.[0-9]+)"') {
        $AppVersion = $Matches[1]
    } else {
        $AppVersion = "0.2.0"
    }
}
if (-not $Tag) {
    $Tag = "v$AppVersion"
}

$exePath = Join-Path $DistDir "uv-imaging-tool.exe"
if (-not (Test-Path $exePath)) {
    throw "Deployed executable not found at $exePath. Run 'cmake --build --preset win-clang64-release --target deploy_windows' first."
}

if ($IncludeAdb) {
    $ptDest = Join-Path $DistDir "platform-tools"
    if (-not (Test-Path (Join-Path $ptDest "adb.exe"))) {
        $localAdbDir = $null
        $adbCmd = Get-Command adb -ErrorAction SilentlyContinue
        if ($adbCmd) {
            $candidateDir = Split-Path $adbCmd.Source
            if (Test-Path (Join-Path $candidateDir "AdbWinApi.dll")) {
                $localAdbDir = $candidateDir
            }
        }
        if (-not $localAdbDir) {
            $scoopAdb = Join-Path $env:USERPROFILE "scoop\apps\adb\current\platform-tools"
            if (Test-Path (Join-Path $scoopAdb "adb.exe")) {
                $localAdbDir = $scoopAdb
            }
        }
        New-Item -ItemType Directory -Force -Path $ptDest | Out-Null
        if ($localAdbDir) {
            Write-Host "Bundling local adb from $localAdbDir ..."
        } else {
            Write-Host "Downloading Android Platform-Tools (Windows) ..."
            $zipPath = Join-Path $env:TEMP "platform-tools-win.zip"
            $extractDir = Join-Path $env:TEMP "platform-tools-win"
            Remove-Item -Recurse -Force -ErrorAction SilentlyContinue $extractDir
            Invoke-WebRequest -Uri "https://dl.google.com/android/repository/platform-tools-latest-windows.zip" -OutFile $zipPath
            Expand-Archive -Path $zipPath -DestinationPath $extractDir -Force
            $localAdbDir = Join-Path $extractDir "platform-tools"
        }
        foreach ($f in @("adb.exe", "AdbWinApi.dll", "AdbWinUsbApi.dll", "NOTICE.txt")) {
            $src = Join-Path $localAdbDir $f
            if (Test-Path $src) {
                Copy-Item $src -Destination $ptDest -Force
            }
        }
    }
}

New-Item -ItemType Directory -Force -Path $OutputDir | Out-Null
$resolvedDist = (Resolve-Path $DistDir).Path
$resolvedOut = (Resolve-Path $OutputDir).Path

# 1. Portable ZIP
$zipName = "uv-imaging-tool-${Tag}-win64-portable.zip"
$zipOut = Join-Path $resolvedOut $zipName
$stageRoot = Join-Path $env:TEMP "uv-imaging-tool-portable-stage"
Remove-Item -Recurse -Force -ErrorAction SilentlyContinue $stageRoot
$stageApp = Join-Path $stageRoot "uv-imaging-tool-${Tag}-win64"
Copy-Item $resolvedDist -Destination $stageApp -Recurse
Compress-Archive -Path $stageApp -DestinationPath $zipOut -CompressionLevel Optimal -Force
Remove-Item -Recurse -Force -ErrorAction SilentlyContinue $stageRoot
Write-Host "Created portable ZIP: $zipOut"

# 2. MSI Installer (WiX v5)
$wixCmd = Get-Command wix -ErrorAction SilentlyContinue
if (-not $wixCmd) {
    throw "WiX CLI ('wix') not found. Install via: dotnet tool install --global wix --version 5.0.2 && wix extension add -g WixToolset.UI.wixext/5.0.2"
}

$wxsPath = Join-Path $repoRoot "packaging\windows\uv-imaging-tool.wxs"
$msiOut = Join-Path $resolvedOut "uv-imaging-tool-${Tag}-win64.msi"
Write-Host "Building MSI installer: $msiOut ..."
& $wixCmd.Source build $wxsPath `
    -arch x64 `
    -ext WixToolset.UI.wixext `
    -pdbtype none `
    -d "AppVersion=$AppVersion" `
    -d "DistDir=$resolvedDist" `
    -o $msiOut
if ($LASTEXITCODE -ne 0) {
    throw "wix build failed with exit code $LASTEXITCODE"
}
Write-Host "Created MSI installer: $msiOut"
