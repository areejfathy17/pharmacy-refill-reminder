@echo off
REM ------------------------------------------------------------------
REM  Starts the Pharmacy Medicine Reminder (dashboard + reminder API).
REM  Keep this window open. Close it (or press Ctrl+C) to stop.
REM ------------------------------------------------------------------
cd /d "%~dp0.."

if exist ".venv\Scripts\activate.bat" call ".venv\Scripts\activate.bat"

python run_server.py
pause
