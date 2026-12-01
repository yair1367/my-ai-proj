@echo off
rem Double-click to start the server (this runs start-server.ps1 without needing to change PowerShell's script policy).
rem Extra options are passed through, for example:  start-server.cmd -Port 9000
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0start-server.ps1" %*
if errorlevel 1 pause
