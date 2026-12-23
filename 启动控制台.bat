@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0scripts"

set "PY="
if exist "%USERPROFILE%\.workbuddy-ai\binaries\python\envs\bossbot\Scripts\python.exe" (
  set "PY=%USERPROFILE%\.workbuddy-ai\binaries\python\envs\bossbot\Scripts\python.exe"
)
if not defined PY if exist "%~dp0.venv\Scripts\python.exe" set "PY=%~dp0.venv\Scripts\python.exe"
if not defined PY set "PY=python"

echo Checking dependencies...
"%PY%" -c "import flask, playwright, websocket" >nul 2>&1
if errorlevel 1 (
  echo Installing dependencies from requirements.txt ...
  "%PY%" -m pip install -r "%~dp0requirements.txt" -i https://pypi.tuna.tsinghua.edu.cn/simple
)

echo.
echo Boss Hunter console -^> http://127.0.0.1:8787
echo Only listens on localhost. Press Ctrl+C to stop.
echo.
"%PY%" webui_api.py --port 8787
pause
