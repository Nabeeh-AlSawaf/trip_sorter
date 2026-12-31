@echo off
setlocal
cd /d "%~dp0"
title TripSorter - keep this window open
set PYTHONUTF8=1
if not exist ".venv\Scripts\python.exe" (echo Run "1 - Install" first.& pause & exit /b 1)
".venv\Scripts\python.exe" "app\server.py"
if errorlevel 1 pause
