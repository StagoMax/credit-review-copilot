@echo off
setlocal
powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0start-flow-sender.ps1" %*
exit /b %ERRORLEVEL%
