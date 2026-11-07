@echo off
REM ============================================================
REM  Windows build launcher (double-click this file)
REM
REM  Why this exists:
REM    Your system ExecutionPolicy is Undefined (= Restricted on Windows
REM    client), so PowerShell refuses to run build_windows.ps1:
REM      "build_windows.ps1 cannot be loaded because running scripts
REM       is disabled on this system."
REM    This .bat launches the same script with -ExecutionPolicy Bypass.
REM    Bypass applies ONLY to this child PowerShell process; it does not
REM    change any system setting and does not weaken anything globally.
REM
REM  Usage:
REM    double-click            -> onedir build (recommended)
REM    build_windows.bat -Console
REM    build_windows.bat -SkipTests -Clean     (fast rebuild)
REM    build_windows.bat -Installer            (also build PicSense_Setup_x.exe)
REM ============================================================
setlocal
cd /d "%~dp0"

powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0build_windows.ps1" %*
set "CODE=%ERRORLEVEL%"

echo.
if not "%CODE%"=="0" (
    echo [FAILED] exit code %CODE%
) else (
    echo [DONE] artifact: dist\PicSense\PicSense.exe
)
echo.
pause
exit /b %CODE%
