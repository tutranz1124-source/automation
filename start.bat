@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  py -3 -m venv .venv
  if errorlevel 1 exit /b 1
)
if "%~1"=="install" (
  ".venv\Scripts\python.exe" -m pip install -e ".[dev]"
  exit /b
)
if "%~1"=="" (
  ".venv\Scripts\python.exe" -m automation --help
) else (
  ".venv\Scripts\python.exe" -m automation %*
)
exit /b %errorlevel%
