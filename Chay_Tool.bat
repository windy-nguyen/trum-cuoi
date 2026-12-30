@echo off
setlocal
set "APP_DIR=%~dp0"
set "PYTHONW=C:\Program Files\Python310\pythonw.exe"

if exist "%PYTHONW%" (
    start "" "%PYTHONW%" "%APP_DIR%main.py"
    exit /b 0
)

where pythonw >nul 2>nul
if %errorlevel%==0 (
    start "" pythonw "%APP_DIR%main.py"
    exit /b 0
)

start "" python "%APP_DIR%main.py"
exit /b 0
