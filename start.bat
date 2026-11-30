@echo off
setlocal DisableDelayedExpansion
cd /d "%~dp0" || exit /b 1
if /i "%~1"=="install" goto install
if /i "%~1"=="preserve-env" goto preserve
if not exist ".venv\Scripts\python.exe" (
  echo Local environment missing. Run start.bat install first.
  exit /b 1
)
".venv\Scripts\python.exe" -c "import sys; sys.exit(0 if sys.version_info >= (3,11) else 1)"
if errorlevel 1 (
  echo Python 3.11 or newer is required. Repair or recreate the local environment.
  exit /b 1
)
if /i "%~1"=="check" goto check
if /i "%~1"=="version" goto version
if "%~1"=="" (
  ".venv\Scripts\python.exe" -m automation serve
) else (
  ".venv\Scripts\python.exe" -m automation %*
)
exit /b %errorlevel%

:check
if not "%~2"=="" (
  echo Use start.bat check without arguments, or run scripts\verify_release.py directly.
  exit /b 1
)
".venv\Scripts\python.exe" scripts\verify_release.py
exit /b %errorlevel%

:version
if not "%~2"=="" (
  echo Use start.bat version without arguments.
  exit /b 1
)
".venv\Scripts\python.exe" scripts\install_status.py
exit /b %errorlevel%

:preserve
if /i not "%~2"=="--confirm-stopped" (
  echo Stop all local orchestrator processes first. Use start.bat preserve-env --confirm-stopped.
  exit /b 1
)
if not "%~3"=="" exit /b 1
py -3 -I scripts\preserve_environment.py --confirm-stopped
exit /b %errorlevel%

:install
if not "%~2"=="" (
  echo Use start.bat install without arguments.
  exit /b 1
)
if not exist ".venv\Scripts\python.exe" (
  if exist ".venv" (
    echo Existing environment is incomplete. Inspect it or use start.bat preserve-env --confirm-stopped.
    exit /b 1
  )
  py -3 -c "import sys; sys.exit(0 if sys.version_info >= (3,11) else 1)"
  if errorlevel 1 (
    echo Install Python 3.11 or newer with the Windows py launcher.
    exit /b 1
  )
  py -3 -m venv .venv
  if errorlevel 1 exit /b 1
)
".venv\Scripts\python.exe" -c "import sys; sys.exit(0 if sys.version_info >= (3,11) else 1)"
if errorlevel 1 exit /b 1
".venv\Scripts\python.exe" -m pip install -c requirements-constraints.txt -e ".[dev]"
if errorlevel 1 exit /b 1
".venv\Scripts\python.exe" -m pip check
if errorlevel 1 exit /b 1
".venv\Scripts\python.exe" -m automation doctor
if errorlevel 1 exit /b 1
".venv\Scripts\python.exe" scripts\install_status.py
exit /b %errorlevel%
