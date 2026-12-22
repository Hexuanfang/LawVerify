@echo off
setlocal
set "ENTRY=%~dp0run.py"
if not exist "%ENTRY%" set "ENTRY=%~dp0run.pyc"
"%~dp0..\parsing\docling-cpu\runtime\python.exe" -B "%ENTRY%" %*
exit /b %ERRORLEVEL%
