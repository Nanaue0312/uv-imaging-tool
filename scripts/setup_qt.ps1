#Requires -Version 5.1
<#
.SYNOPSIS
    Install Qt 6.8.3 LTS (MSVC 2022 x64) with required modules via aqtinstall.
.PARAMETER OutputDir
    Target directory for Qt installation. Defaults to $env:LOCALAPPDATA\uv-imaging-tool\Qt.
.PARAMETER QtVersion
    Qt version to install. Defaults to 6.8.3.
#>
param(
    [string]$OutputDir = (Join-Path $env:LOCALAPPDATA "uv-imaging-tool\Qt"),
    [string]$QtVersion = "6.8.3"
)

$ErrorActionPreference = "Stop"

$arch = "win64_msvc2022_64"
$qtPrefix = Join-Path $OutputDir "$QtVersion\msvc2022_64"
$qtConfig = Join-Path $qtPrefix "lib\cmake\Qt6\Qt6Config.cmake"

if (-not (Test-Path $qtConfig)) {
    New-Item -ItemType Directory -Force -Path $OutputDir | Out-Null

    $aqtCmd = $null
    if (Get-Command aqt -ErrorAction SilentlyContinue) {
        $aqtCmd = @("aqt")
    } elseif (Get-Command uvx -ErrorAction SilentlyContinue) {
        $aqtCmd = @("uvx", "--from", "aqtinstall", "aqt")
    } else {
        throw "Neither 'aqt' nor 'uvx' was found on PATH. Install uv (https://docs.astral.sh/uv/) or pip install aqtinstall."
    }

    Write-Host "Installing Qt $QtVersion ($arch) to $OutputDir ..."
    $argsList = @(
        "install-qt", "windows", "desktop", $QtVersion, $arch,
        "-m", "qtmultimedia", "qtshadertools", "qtimageformats",
        "-O", $OutputDir
    )
    if ($aqtCmd.Count -gt 1) {
        & $aqtCmd[0] @($aqtCmd[1..($aqtCmd.Count - 1)] + $argsList)
    } else {
        & $aqtCmd[0] @argsList
    }
    if ($LASTEXITCODE -ne 0) {
        throw "aqtinstall failed with exit code $LASTEXITCODE"
    }
} else {
    Write-Host "Qt $QtVersion already installed at $qtPrefix"
}

if (-not (Test-Path $qtConfig)) {
    throw "Expected Qt6Config.cmake not found at $qtConfig"
}

$repoRoot = Split-Path -Parent $PSScriptRoot
$pathFile = Join-Path $repoRoot ".cmake-qt-path"
$normalizedPrefix = $qtPrefix -replace '\\', '/'
Set-Content -Path $pathFile -Value $normalizedPrefix -NoNewline -Encoding UTF8

Write-Host "Qt prefix recorded in .cmake-qt-path: $normalizedPrefix"
