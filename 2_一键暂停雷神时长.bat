@echo off
chcp 65001 >nul
set PYTHONUTF8=1
cd /d "%~dp0"
python "%~dp0leigod_guard.py" --pause
if errorlevel 1 (
    echo.
    pause
) else (
    timeout /t 3 >nul
)
