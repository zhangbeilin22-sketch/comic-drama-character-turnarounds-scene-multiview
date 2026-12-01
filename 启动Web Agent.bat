@echo off
setlocal
title Character Three-Views Web Agent
cd /d "%~dp0"

set "PY="
if exist ".venv\Scripts\python.exe" set "PY=%~dp0.venv\Scripts\python.exe"
if not defined PY (
  for /f "delims=" %%i in ('py -3 -c "import sys;print(sys.executable)" 2^>nul') do set "PY=%%i"
)
if not defined PY (
  for /f "delims=" %%i in ('where python 2^>nul') do if not defined PY set "PY=%%i"
)
if not defined PY (
  echo ERROR: Python not found. Please install Python 3.
  pause
  exit /b 1
)

"%PY%" -c "import PIL" >nul 2>&1
if errorlevel 1 (
  echo ERROR: Pillow is missing. Install requirements.txt using the steps in README.md.
  pause
  exit /b 1
)

echo Starting Character Three-Views Web Agent ...
echo Python: %PY%
echo Keep this window open while using the Web Agent.
"%PY%" "%~dp0server.py" --open-browser
if errorlevel 1 (
  echo Web Agent could not start or exited with an error. See the message above.
  pause
  exit /b 1
)
