@echo off
setlocal
cd /d "%~dp0.."

where py >nul 2>nul
if %errorlevel%==0 (
  set "PY=py -3"
  goto :run
)
where python >nul 2>nul
if %errorlevel%==0 (
  set "PY=python"
  goto :run
)

echo.
echo Python is not installed. Windows needs it once:
echo   https://www.python.org/downloads/
echo Check "Add python.exe to PATH", then run this file again.
echo.
start "" "https://www.python.org/downloads/"
pause
exit /b 1

:run
%PY% -m rumble_rank %*
if errorlevel 1 pause
