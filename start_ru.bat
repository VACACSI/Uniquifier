@echo off
setlocal DisableDelayedExpansion
set "UNIKK_LANGUAGE=ru"
powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0launch.ps1" %*
exit /b %errorlevel%
