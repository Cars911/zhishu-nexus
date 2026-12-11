@echo off
setlocal
rem CLI entry: pass actions and options through to launcher\cli.ps1.
set "PS=powershell.exe"
where pwsh.exe >nul 2>nul && set "PS=pwsh.exe"
"%PS%" -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0launcher\cli.ps1" %*
exit /b %errorlevel%
