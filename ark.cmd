@echo off
rem ARK desktop launcher.
rem   ark            start ARK (backend + tray assistant), no console window
rem   ark doctor     run the startup checks in this console
rem   ark assistant  tray assistant only (backend already running)
setlocal
set "ARK_ROOT=%~dp0"
if "%~1"=="" (
  if not exist "%ARK_ROOT%venv\Scripts\pythonw.exe" (
    echo ARK: venv not found. Run "python -m venv venv" and "venv\Scripts\pip install -r requirements.txt" first.
    exit /b 1
  )
  start "" /D "%ARK_ROOT%" "%ARK_ROOT%venv\Scripts\pythonw.exe" -m ark
  exit /b 0
)
"%ARK_ROOT%venv\Scripts\python.exe" -m ark %*
exit /b %ERRORLEVEL%
