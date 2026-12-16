@echo off
setlocal
set PYTHONIOENCODING=utf-8
"%~dp0.venv\Scripts\python.exe" -m augur %*
