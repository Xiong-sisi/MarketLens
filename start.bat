@echo off
cd /d "%~dp0"
set "STOCK_PY=python"
if exist "%~dp0..\.venv\Scripts\python.exe" set "STOCK_PY=%~dp0..\.venv\Scripts\python.exe"
"%STOCK_PY%" server.py
pause
