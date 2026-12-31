@echo off
cd /d "%~dp0"
title TripSorter diagnosis
set PYTHONUTF8=1
".venv\Scripts\python.exe" "app\diagnose.py"
pause
