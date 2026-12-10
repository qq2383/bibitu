@echo off
cd /d "%~dp0"

rem run.bat          -> bibitu (default)
rem run.bat player   -> apps\player
set "APP=%~1"
if "%APP%"=="" set "APP=bibitu"
set "ENTRY=%~dp0apps\%APP%\main.py"
title %APP%

if not exist "%ENTRY%" goto noapp

rem Pick a python that actually has PySide6.
rem pythonw dies silently when the module is missing, so check first.

py -3.12 -c "import PySide6" >nul 2>nul
if errorlevel 1 goto try313
start "" pyw -3.12 "%ENTRY%"
exit /b 0

:try313
py -3.13 -c "import PySide6" >nul 2>nul
if errorlevel 1 goto try3
start "" pyw -3.13 "%ENTRY%"
exit /b 0

:try3
py -3 -c "import PySide6" >nul 2>nul
if errorlevel 1 goto trypy
start "" pyw -3 "%ENTRY%"
exit /b 0

:trypy
python -c "import PySide6" >nul 2>nul
if errorlevel 1 goto nodep
start "" pythonw "%ENTRY%"
exit /b 0

:noapp
echo.
echo   Unknown app: %APP%
echo.
echo   Available:
dir /b "%~dp0apps"
echo.
pause
exit /b 1

:nodep
echo.
echo ============================================================
echo   Cannot start - no Python with PySide6 was found
echo ============================================================
echo.
echo   Install it first:
echo.
echo       py -3.12 -m pip install pyside6
echo.
echo   Then run this file again.
echo ============================================================
echo.
pause
exit /b 1
