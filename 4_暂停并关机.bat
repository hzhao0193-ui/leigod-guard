@echo off
chcp 65001 >nul
set PYTHONUTF8=1
cd /d "%~dp0"
python "%~dp0leigod_guard.py" --pause-and-shutdown
if errorlevel 1 (
    echo.
    pause
)
