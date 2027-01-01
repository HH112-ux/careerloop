@echo off
setlocal EnableExtensions DisableDelayedExpansion

set "SCRIPT_DIR=%~dp0"
set "LAUNCHER=%SCRIPT_DIR%start-beta.py"
if not exist "%LAUNCHER%" set "LAUNCHER=%SCRIPT_DIR%release\beta\start-beta.py"
if not exist "%LAUNCHER%" (
  echo [start-beta] ERROR: start-beta.py was not found. 1>&2
  exit /b 1
)

set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
set "PYTHON_CHECK=import struct,sys; raise SystemExit(0 if sys.version_info[:2]==(3,12) and struct.calcsize('P')==8 else 1)"

where py >nul 2>&1
if errorlevel 1 goto try_python
py -3.12 -c "%PYTHON_CHECK%" >nul 2>&1
if errorlevel 1 goto try_python
py -3.12 "%LAUNCHER%" %*
exit /b %ERRORLEVEL%

:try_python
where python >nul 2>&1
if errorlevel 1 goto try_python312
python -c "%PYTHON_CHECK%" >nul 2>&1
if errorlevel 1 goto try_python312
python "%LAUNCHER%" %*
exit /b %ERRORLEVEL%

:try_python312
where python3.12 >nul 2>&1
if errorlevel 1 goto missing_python
python3.12 -c "%PYTHON_CHECK%" >nul 2>&1
if errorlevel 1 goto missing_python
python3.12 "%LAUNCHER%" %*
exit /b %ERRORLEVEL%

:missing_python
echo [start-beta] ERROR: Python 3.12 64-bit was not found. 1>&2
echo [start-beta] Install Python 3.12 x64 from https://www.python.org/downloads/windows/ 1>&2
echo [start-beta] Then verify with: py -3.12 --version 1>&2
exit /b 1
