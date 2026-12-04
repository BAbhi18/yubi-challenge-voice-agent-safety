@echo off
REM ===== One-click setup + end-to-end demo for Windows (no Docker needed) =====
cd /d "%~dp0"
set PYTHONUTF8=1
set PYTHONPATH=%~dp0src

where py >nul 2>nul
if %errorlevel%==0 (set "PY=py -3") else (set "PY=python")

if not exist ".venv\Scripts\python.exe" (
    echo [1/4] Creating virtual environment...
    %PY% -m venv .venv
    if errorlevel 1 (
        echo ERROR: Python not found. Install Python 3.10+ from python.org and tick "Add Python to PATH".
        pause
        exit /b 1
    )
) else (
    echo [1/4] Virtual environment already exists.
)
call ".venv\Scripts\activate.bat"

echo [2/4] Installing pinned packages...
python -m pip install -q -r requirements-dev.lock

echo [3/4] Running invariant test suite...
python -m pytest -q

echo [4/4] End-to-end demo: generate 100k calls, audit, held-out evaluation...
python -m vasafe demo

start "" "out\report.html"
echo.
echo Done. Results are in the "out" folder.
pause
