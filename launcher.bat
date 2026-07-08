@echo off
setlocal
cd /d "%~dp0"

py -3 updater.py --launch
if errorlevel 1 (
  python updater.py --launch
)

endlocal
