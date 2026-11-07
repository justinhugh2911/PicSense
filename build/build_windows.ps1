# Windows build script
#
# Console output is ASCII-only on purpose: Windows PowerShell 5.1 decodes .ps1
# files as ANSI unless they carry a UTF-8 BOM, so Chinese text in this file would
# be printed as mojibake.
#
# Usage (from the project root):
#    build\build_windows.bat                                # double-click friendly
#    pwsh -File build\build_windows.ps1                      # onedir (recommended)
#    pwsh -File build\build_windows.ps1 -Mode onefile        # single-file exe
#    pwsh -File build\build_windows.ps1 -SkipTests -Console  # fast debug build
#    pwsh -File build\build_windows.ps1 -Installer           # also build the setup exe
#    powershell -NoProfile -ExecutionPolicy Bypass -File build\build_windows.ps1
#
# "running scripts is disabled on this system" means ExecutionPolicy is
# Undefined (= Restricted on Windows client). Do NOT change it machine-wide:
# use build_windows.bat, or the -ExecutionPolicy Bypass form above. Both only
# affect that one process.
#
# VERSION SOURCE: version.json in the project root (packed into the exe).
# Never hard-code a version here or in Python.
#
# IMPORTANT: do NOT run build\<app>\<app>.exe -- that is PyInstaller's
# intermediate artifact. It has no _internal\ folder and fails with
# "Failed to load Python DLL ... python312.dll". Run dist\<app>\<app>.exe.
# This script deletes the intermediate exe after a successful build.

[CmdletBinding()]
param(
    [ValidateSet("onedir", "onefile")]
    [string]$Mode = "onedir",
    [string]$Python = "python",
    [switch]$SkipTests,
    [switch]$Clean,
    [switch]$Console,
    [switch]$ShipConfig,
    [switch]$Installer
)

$ErrorActionPreference = "Stop"
$ProjectDir = Split-Path -Parent $PSScriptRoot
$AppName = "PicSense"
$VersionFile = Join-Path $ProjectDir "version.json"
$ReleaseDir = Join-Path $ProjectDir "release"
Push-Location $ProjectDir

function Write-Step([string]$Text) {
    Write-Host ""
    Write-Host "=== $Text ===" -ForegroundColor Cyan
}

function Get-AppVersion {
    if (-not (Test-Path $VersionFile)) { throw "version.json not found: $VersionFile" }
    $json = Get-Content $VersionFile -Raw -Encoding UTF8 | ConvertFrom-Json
    if (-not $json.version) { throw "version.json has no 'version' field" }
    return [string]$json.version
}

try {
    $AppVersion = Get-AppVersion
    Write-Host "  version (from version.json): $AppVersion" -ForegroundColor Cyan

    Write-Step "1/6 Environment check"
    & $Python --version
    if ($LASTEXITCODE -ne 0) { throw "Python not found: $Python" }
    & $Python -c "import PySide6, PIL, piexif, mutagen, hachoir; print('runtime deps OK, PySide6=' + PySide6.__version__)"
    if ($LASTEXITCODE -ne 0) { throw "Missing runtime dependencies. Run: $Python -m pip install -r requirements.txt" }

    $icon = Join-Path $ProjectDir "assets\icon.ico"
    if (Test-Path $icon) {
        Write-Host ("  icon: {0} ({1} bytes)" -f $icon, (Get-Item $icon).Length)
    }
    else {
        Write-Host "  WARNING: assets\icon.ico missing; the exe will use the default icon." -ForegroundColor Yellow
    }

    if (-not $SkipTests) {
        Write-Step "2/6 Self-check (compile + pyflakes + tests + GUI smoke)"
        & $Python tools\verify.py
        if ($LASTEXITCODE -ne 0) { throw "Self-check failed; build aborted." }
    }
    else {
        Write-Step "2/6 Self-check skipped (-SkipTests)"
    }

    Write-Step "3/6 PyInstaller ($Mode)"
    $env:PICSENSE_BUILD_MODE = $Mode
    if ($Console) { $env:PICSENSE_BUILD_CONSOLE = "1" } else { Remove-Item Env:PICSENSE_BUILD_CONSOLE -ErrorAction SilentlyContinue }
    if ($ShipConfig) { $env:PICSENSE_SHIP_CONFIG = "1" } else { Remove-Item Env:PICSENSE_SHIP_CONFIG -ErrorAction SilentlyContinue }

    $pyArgs = @("PicSense.spec", "--noconfirm")
    if ($Clean) { $pyArgs += "--clean" }
    & $Python -m PyInstaller @pyArgs
    if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed." }

    Write-Step "4/6 Smoke test (launch the artifact headlessly)"
    $env:QT_QPA_PLATFORM = "offscreen"
    if ($Mode -eq "onefile") {
        $target = Join-Path $ProjectDir "dist\$AppName.exe"
    }
    else {
        $target = Join-Path $ProjectDir "dist\$AppName\$AppName.exe"
    }
    if (-not (Test-Path $target)) { throw "Artifact not found: $target" }

    $errFile = Join-Path $env:TEMP "picsense_smoke_err.txt"
    $outFile = Join-Path $env:TEMP "picsense_smoke_out.txt"
    $proc = Start-Process -FilePath $target -PassThru -WindowStyle Hidden `
        -RedirectStandardError $errFile -RedirectStandardOutput $outFile
    Start-Sleep -Seconds 12
    if ($proc.HasExited) {
        Write-Host "  FAILED: the artifact exited immediately (exit code $($proc.ExitCode))" -ForegroundColor Red
        Get-Content $errFile -ErrorAction SilentlyContinue | Select-Object -Last 20 | ForEach-Object { Write-Host "    $_" }
        throw "Built artifact does not start. See messages above."
    }
    Stop-Process -Id $proc.Id -Force -ErrorAction SilentlyContinue
    Write-Host "  OK: artifact started and stayed alive." -ForegroundColor Green

    Write-Step "5/6 Summary"
    if ($Mode -eq "onefile") {
        $size = [math]::Round((Get-Item $target).Length / 1MB, 1)
        Write-Host ("  Artifact: {0}  ({1} MB, single file)" -f $target, $size) -ForegroundColor Green
    }
    else {
        $files = Get-ChildItem (Split-Path -Parent $target) -Recurse -File
        $size = [math]::Round(($files | Measure-Object Length -Sum).Sum / 1MB, 1)
        Write-Host ("  Artifact: {0}  ({1} MB in {2} files)" -f $target, $size, $files.Count) -ForegroundColor Green
    }
    Write-Host "  config.json / patterns.json are created on first run next to the exe."

    if ($Installer) {
        Write-Step "6/6 Inno Setup installer"
        $compiler = $null
        foreach ($candidate in @(
                "E:\Inno Setup 6\ISCC.exe",
                "C:\Program Files (x86)\Inno Setup 6\ISCC.exe",
                "C:\Program Files\Inno Setup 6\ISCC.exe")) {
            if (Test-Path $candidate) { $compiler = $candidate; break }
        }
        if (-not $compiler) {
            $compiler = (Get-Command ISCC.exe -ErrorAction SilentlyContinue).Source
        }
        if (-not $compiler) {
            throw "ISCC.exe not found. Install Inno Setup 6, or build the installer manually."
        }
        Write-Host "  compiler: $compiler"
        & $compiler "/DAppVersion=$AppVersion" (Join-Path $ProjectDir "installer\PicSense.iss")
        if ($LASTEXITCODE -ne 0) { throw "Inno Setup failed." }
        $setup = Join-Path $ReleaseDir "$($AppName)_Setup_$AppVersion.exe"
        if (-not (Test-Path $setup)) { throw "Installer not found: $setup" }
        $mb = [math]::Round((Get-Item $setup).Length / 1MB, 1)
        Write-Host ("  Installer: {0}  ({1} MB)" -f $setup, $mb) -ForegroundColor Green
        Write-Host "  Next: python tools\make_release.py --artifact release\$($AppName)_Setup_$AppVersion.exe --base-url http://justinhugh.cn:9999/"
    }
    else {
        Write-Step "6/6 Inno Setup skipped (-Installer to build the setup exe)"
    }
}
finally {
    Pop-Location
    Remove-Item Env:PICSENSE_BUILD_MODE -ErrorAction SilentlyContinue
    Remove-Item Env:PICSENSE_BUILD_CONSOLE -ErrorAction SilentlyContinue
    Remove-Item Env:PICSENSE_SHIP_CONFIG -ErrorAction SilentlyContinue
}
