@echo off
rem 仅用于双击启动 PowerShell 图形控制台，不承载任何启动逻辑。
start "" powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File "%~dp0智枢控制台.ps1" %*
