@echo off
setlocal
cd /d "%~dp0"

set "PY=%LOCALAPPDATA%\Programs\Python\bili-venv\Scripts\python.exe"
if exist "%CD%\backend\.venv\Scripts\python.exe" set "PY=%CD%\backend\.venv\Scripts\python.exe"
if not exist "%PY%" set "PY=python"

set "PYTHONUTF8=1"
if exist "%CD%\tools\ffmpeg\bin\ffmpeg.exe" set "FFMPEG_BIN_PATH=%CD%\tools\ffmpeg\bin"
set "SHIZHI_REPO_ROOT=%CD%"
set "BACKEND_PORT=8484"
set "BACKEND_HOST=127.0.0.1"
set "VITE_BACKEND_ORIGIN=http://127.0.0.1:8484"
set "VITE_FRONTEND_PORT=3017"

rem Reuse a running workspace, otherwise wait for both local services to become ready.
"%PY%" -X utf8 "%CD%\backend\app\cli\__main__.py" open %*
exit /b %ERRORLEVEL%
