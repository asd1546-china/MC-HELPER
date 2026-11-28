@echo off
chcp 65001 >nul
title MemFree - Deep Clean (Admin)
cd /d "%~dp0"
net session >nul 2>&1
if %errorlevel% neq 0 (
    echo Requesting administrator rights... Please allow the UAC prompt.
    powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
    exit /b
)
where python >nul 2>nul
if %errorlevel%==0 (
    python "%~dp0mem_free.py" --once --deep
) else (
    py -3 "%~dp0mem_free.py" --once --deep
)
echo.
echo [Done] Press any key to close.
pause >nul
