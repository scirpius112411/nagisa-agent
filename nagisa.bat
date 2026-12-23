@echo off
rem Double-click to open the nagisa-agent menu.
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0nagisa.ps1" %*
set "RC=%errorlevel%"
if not "%RC%"=="0" if "%~1"=="" pause
exit /b %RC%
