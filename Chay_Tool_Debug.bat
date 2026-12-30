@echo off
chcp 65001 >nul
setlocal
set "APP_DIR=%~dp0"
set "PYTHON=C:\Program Files\Python310\python.exe"

if exist "%PYTHON%" (
    "%PYTHON%" "%APP_DIR%main.py"
) else (
    python "%APP_DIR%main.py"
)

if %errorlevel% neq 0 (
    echo.
    echo [LOI] Ung dung dung voi ma loi %errorlevel%.
    pause
)
