@echo off
setlocal
rem This launcher creates no PowerShell shell. Python owns the maintenance inspection.
for %%I in ("%~dp0..") do set "_radar_root=%%~fI"
if "%~1"=="" goto usage
for %%I in ("%~f1") do set "_radar_audit=%%~dpI"
echo Audit: "%_radar_audit%"
echo Phase: INITIALIZING
if not "%~3"=="" goto usage
if "%~2"=="" goto preview
if "%~2"=="--execute" goto execute
goto usage
:preview
"%_radar_root%\.venv\Scripts\python.exe" "%_radar_root%\scripts\headless_remediation.py" execute --production-root "%_radar_root%" --manifest "%~f1"
goto finished
:execute
"%_radar_root%\.venv\Scripts\python.exe" "%_radar_root%\scripts\headless_remediation.py" execute --production-root "%_radar_root%" --manifest "%~f1" --execute
goto finished
:finished
set "_radar_result=%ERRORLEVEL%"
echo Headless runner exit code: %_radar_result%
exit /b %_radar_result%
:usage
echo Usage: run-remediation-headless.cmd absolute-manifest-path [--execute]
echo Default is read-only preview. Use standalone Command Prompt after closing VS Code.
exit /b 2
