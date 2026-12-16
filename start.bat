@echo off
rem One-command launcher for Windows (cmd / PowerShell / double-click).
rem Starts backend (FastAPI :8000) and frontend (Vite :5173), then opens the browser.
rem For Git Bash / macOS / Linux use: bash start.sh
rem Stop: press Ctrl+C in this window; the backend console closes afterwards.
setlocal
set PYTHONIOENCODING=utf-8

cd /d "%~dp0backend" || exit /b 1
start "hc-backend" /min .venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000

cd /d "%~dp0frontend" || exit /b 1
call npm run dev -- --open

taskkill /fi "WINDOWTITLE eq hc-backend*" /f >nul 2>&1
endlocal
