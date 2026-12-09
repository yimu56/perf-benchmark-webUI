@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo Applying perf-benchmark upstream fixes ...
echo.
where py >nul 2>nul
if %errorlevel%==0 (
  py -3 apply_patches.py %*
) else (
  python apply_patches.py %*
)
echo.
pause
