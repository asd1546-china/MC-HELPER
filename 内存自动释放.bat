@echo off
chcp 65001 >nul
title MemFree - Auto Memory Releaser
cd /d "%~dp0"
where python >nul 2>nul
if %errorlevel%==0 (
    python "%~dp0mem_free.py" %*
) else (
    py -3 "%~dp0mem_free.py" %*
)
echo.
echo [MemFree stopped] Press any key to close.
pause >nul
