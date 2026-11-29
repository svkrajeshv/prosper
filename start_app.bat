@echo off
setlocal
cd /d "%~dp0"
title BB Mid Band Dashboard

rem ---- find a real Python (py launcher first, then python) ----
set "PY="
py -3 -c "import sys" >nul 2>&1 && set "PY=py -3"
if not defined PY python -c "import sys" >nul 2>&1 && set "PY=python"
if not defined PY (
    echo [ERROR] Python is not installed. Install Python 3.9 or newer from python.org
    echo and tick "Add python.exe to PATH".
    pause
    exit /b 1
)

rem ---- required files ----
if not exist dashboard.py (
    echo [ERROR] dashboard.py not found in %~dp0
    pause
    exit /b 1
)
if not exist bb_midband_atm_signals.py (
    echo [ERROR] bb_midband_atm_signals.py not found in %~dp0
    pause
    exit /b 1
)

rem ---- install packages only if something is missing ----
%PY% -c "import flask, pandas, numpy, requests, dotenv, pyotp, tzdata, SmartApi" >nul 2>&1
if errorlevel 1 (
    echo Installing required packages, first run only...
    %PY% -m pip install flask pandas numpy requests python-dotenv pyotp logzero websocket-client smartapi-python tzdata yfinance matplotlib
    if errorlevel 1 (
        echo [ERROR] Package installation failed. Check your internet connection.
        pause
        exit /b 1
    )
)

rem ---- open the browser after 3 seconds, then run the dashboard ----
start "" cmd /c "timeout /t 3 >nul & start http://127.0.0.1:8050"
echo Dashboard running at http://127.0.0.1:8050  - press Ctrl+C to stop
%PY% dashboard.py
pause
endlocal
