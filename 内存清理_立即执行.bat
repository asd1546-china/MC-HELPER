@echo off
chcp 65001 >nul
title MemFree - Clean Once
cd /d "%~dp0"
where python >nul 2>nul
if %errorlevel%==0 (
    python "%~dp0mem_free.py" --once %*
) else (
    py -3 "%~dp0mem_free.py" --once %*
)
echo.
echo [Done] Press any key to close.
pause >nul
