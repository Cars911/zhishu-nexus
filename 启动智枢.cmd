@echo off
rem GUI entry: double-click this file. The window is rendered by launcher\gui.ps1.
start "" powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File "%~dp0launcher\gui.ps1" %*
