@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo Starting Perf-Benchmark Web UI ...
echo.
where py >nul 2>nul
if %errorlevel%==0 (
  py -3 benchui.py --open
) else (
  python benchui.py --open
)
if errorlevel 1 (
  echo.
  echo [ERROR] Failed to start the Web UI.
  echo Make sure Python 3.10+ is installed and available in PATH, then run:
  echo     python benchui.py --open
  pause
)
