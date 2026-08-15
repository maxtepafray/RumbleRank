@echo off
setlocal
cd /d "%~dp0"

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
echo Starting Rumble Rank at http://127.0.0.1:8765
start "" "http://127.0.0.1:8765/"
%PY% api_server.py
if errorlevel 1 pause
