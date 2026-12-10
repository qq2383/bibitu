@echo off
cd /d "%~dp0"
title Bibitu

rem Pick a python that actually has PySide6.
rem pythonw dies silently when the module is missing, so check first.

py -3.12 -c "import PySide6" >nul 2>nul
if errorlevel 1 goto try313
start "" pyw -3.12 "%~dp0main.py"
exit /b 0

:try313
py -3.13 -c "import PySide6" >nul 2>nul
if errorlevel 1 goto try3
start "" pyw -3.13 "%~dp0main.py"
exit /b 0

:try3
py -3 -c "import PySide6" >nul 2>nul
if errorlevel 1 goto trypy
start "" pyw -3 "%~dp0main.py"
exit /b 0

:trypy
python -c "import PySide6" >nul 2>nul
if errorlevel 1 goto nodep
start "" pythonw "%~dp0main.py"
exit /b 0

:nodep
echo.
echo ============================================================
echo   Bibitu cannot start - no Python with PySide6 was found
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
