@echo off
setlocal
cd /d "%~dp0"
title Prosper Dashboard

rem Usage:  start_app.bat        build the React app if needed, run the dashboard (classic UI at /, React at /app/)
rem         start_app.bat dev    also start the React dev server with instant reload (http://localhost:5173/app/)
set "MODE=%~1"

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
    echo [ERROR] dashboard.py not found in "%~dp0"
    pause
    exit /b 1
)
if not exist bb_midband_atm_signals.py (
    echo [ERROR] bb_midband_atm_signals.py not found in "%~dp0"
    pause
    exit /b 1
)

rem ---- install Python packages only if something is missing ----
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

rem ---- React app (frontend\) ----
set "OPEN_URL=http://127.0.0.1:8050/app/"
if not exist frontend\package.json goto no_react
where npm >nul 2>&1
if errorlevel 1 (
    echo [WARNING] Node.js is not installed, so the React app cannot be built.
    echo           Install Node.js 20+ from nodejs.org to use it. Starting the classic dashboard only.
    goto no_react
)
if exist frontend\node_modules goto deps_ok
echo Installing React app packages, first run only...
pushd frontend
call npm ci --no-fund --no-audit
set "ERR=%ERRORLEVEL%"
popd
if not "%ERR%"=="0" (
    echo [WARNING] React package install failed. Starting the classic dashboard only.
    goto no_react
)
:deps_ok
if /i "%MODE%"=="dev" goto dev_server

rem Rebuild only when the build is missing or a source file is newer than it.
powershell -NoProfile -Command "$d='frontend\dist\index.html'; if(-not (Test-Path $d)){exit 1}; $t=(Get-Item $d).LastWriteTime; $n=Get-ChildItem frontend\src,frontend\index.html,frontend\package.json,frontend\vite.config.ts -Recurse -File | Where-Object LastWriteTime -gt $t | Select-Object -First 1; if($n){exit 1}"
if not errorlevel 1 goto react_ready
echo Building the React app...
pushd frontend
call npm run build
set "ERR=%ERRORLEVEL%"
popd
if not "%ERR%"=="0" (
    echo [WARNING] React build failed - see the messages above. Starting the classic dashboard only.
    goto no_react
)
:react_ready
echo React app:        %OPEN_URL%
goto run

:dev_server
rem Separate window so its output stays readable; close that window to stop it.
start "Prosper React dev server" /d frontend cmd /k "npm run dev -- --port 5173"
set "OPEN_URL=http://localhost:5173/app/"
echo React dev server: %OPEN_URL%  (separate window, reloads on every change)
goto run

:no_react
set "OPEN_URL=http://127.0.0.1:8050"

:run
echo Classic dashboard: http://127.0.0.1:8050
echo Press Ctrl+C to stop the dashboard.
start "" cmd /c "timeout /t 4 >nul & start %OPEN_URL%"
%PY% dashboard.py
pause
endlocal
