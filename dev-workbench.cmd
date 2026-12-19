@echo off
setlocal
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\desktop\dev-workbench.ps1" %*
set "DEV_EXIT=%ERRORLEVEL%"
endlocal & exit /b %DEV_EXIT%
