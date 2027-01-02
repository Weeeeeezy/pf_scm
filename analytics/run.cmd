@echo off
setlocal
cd /d "%~dp0.."
set "PY=%~dp0.venv\Scripts\python.exe"
if not exist "%PY%" (
  python -m venv analytics\.venv
  if errorlevel 1 exit /b 1
)
"%PY%" -c "import fastapi, uvicorn, websockets.sync.client, certifi" >nul 2>&1
if errorlevel 1 (
  "%PY%" -m pip install -r analytics\requirements.txt
  if errorlevel 1 exit /b 1
)
"%PY%" -X utf8 -m analytics %*
exit /b %errorlevel%
