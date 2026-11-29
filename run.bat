@echo off
setlocal
cd /d "%~dp0"

where python >nul 2>&1
if errorlevel 1 (
    echo Error: Python is not installed or not in PATH.
    exit /b 1
)

if not exist ".venv" (
    echo Creating virtual environment in .venv...
    python -m venv .venv
)

call .venv\Scripts\activate.bat

if "%~1"=="--install" goto install
python -c "import ccxt, pandas, pandas_ta" >nul 2>&1
if errorlevel 1 goto install
goto start

:install
echo Installing required libraries from requirements.txt...
python -m pip install --upgrade pip
python -m pip install -r requirements.txt

:start
echo Starting BTC/USDT paper-trading bot (press Ctrl+C to stop)...
python -u main.py
