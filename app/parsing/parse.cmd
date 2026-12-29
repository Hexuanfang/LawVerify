@echo off
setlocal
set "ENTRY=%~dp0parse.py"
if not exist "%ENTRY%" set "ENTRY=%~dp0parse.pyc"
"%~dp0docling-cpu\runtime\python.exe" -B "%ENTRY%" %*
exit /b %errorlevel%
