@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

rem ---------------------------------------------------------------------------
rem  English File Local Player - one-click setup + launch (Windows)
rem ---------------------------------------------------------------------------
rem Gate 7: `where python` also matches the Microsoft Store alias, which is not
rem a real interpreter.  Probe the interpreter itself instead.
python -c "import sys" >nul 2>nul
if errorlevel 1 (
  echo.
  echo Python was not found in PATH.
  echo.
  echo Please install Python 3.11+ from https://www.python.org/downloads/
  echo and tick "Add Python to PATH" during setup, then run this file again.
  echo.
  pause
  exit /b 1
)

set "NEED_DEPS=0"
if not exist ".venv\Scripts\python.exe" (
  echo Creating virtual environment .venv ...
  python -m venv .venv
  if errorlevel 1 (
    echo Failed to create the virtual environment.
    pause
    exit /b 1
  )
  set "NEED_DEPS=1"
)

rem Install dependencies only for a fresh .venv or when an import is missing,
rem so repeat offline launches start instantly with no network timeouts.
if "%NEED_DEPS%"=="0" (
  ".venv\Scripts\python.exe" -c "import fastapi, uvicorn, pymupdf, starlette; assert tuple(map(int, starlette.__version__.split('.')[:2])) >= (1, 10)" >nul 2>nul
  if errorlevel 1 set "NEED_DEPS=1"
)

if "%NEED_DEPS%"=="1" (
  echo Installing dependencies ...
  ".venv\Scripts\python.exe" -m pip install -r requirements.txt
  if errorlevel 1 (
    echo Dependency installation failed. Check your internet connection and try again.
    pause
    exit /b 1
  )
)

echo.
echo ============================================================
echo   English File Local Player - RUNNING
echo   URL: http://127.0.0.1:8765
echo   Keep this window open while studying.
echo   Close this window to stop the player.
echo ============================================================
echo.

start "" powershell -NoProfile -WindowStyle Hidden -Command "Start-Sleep -Seconds 2; Start-Process 'http://127.0.0.1:8765'"
".venv\Scripts\python.exe" -m uvicorn src.server:app --host 127.0.0.1 --port 8765

pause