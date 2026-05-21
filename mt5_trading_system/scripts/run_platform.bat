@echo off
title MT5 Trading Platform - Daemon Run Loop
echo =================================================================
echo       MT5 AUTOMATED TRADING PLATFORM - DAEMON ENGINE
echo =================================================================
echo.

:: 1. Define paths (adjust to target VPS environment if necessary)
set PYTHON_EXE=python
set MT5_PATH="C:\Program Files\MetaTrader 5\terminal64.exe"

:: 2. Auto-start MT5 terminal if not running
tasklist /FI "IMAGENAME eq terminal64.exe" 2>NUL | find /I /N "terminal64.exe">NUL
if "%ERRORLEVEL%"=="0" (
    echo [INFO] MetaTrader 5 terminal is already running.
) else (
    echo [INFO] Starting MetaTrader 5 terminal...
    start "" %MT5_PATH%
    timeout /t 10 /nobreak
)

:: 3. Platform Crash-Recovery Execution Loop
:RUN_LOOP
echo [INFO] Starting Trading Platform main.py...
%PYTHON_EXE% main.py
echo.
echo [WARNING] Trading Platform exited with code %ERRORLEVEL%.
echo [INFO] Restarting in 5 seconds...
timeout /t 5 /nobreak
goto RUN_LOOP
