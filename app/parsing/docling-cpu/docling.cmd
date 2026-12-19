@echo off
"%~dp0runtime\python.exe" -m docling.cli.main %*
exit /b %errorlevel%
