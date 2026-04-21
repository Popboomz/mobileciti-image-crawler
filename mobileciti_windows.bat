@echo off
setlocal
cd /d "%~dp0"
set "PYTHONIOENCODING=utf-8"
set "PYTHON_EXE="

for %%P in (
    "%LocalAppData%\Programs\Python\Python312\python.exe"
    "%LocalAppData%\Programs\Python\Python311\python.exe"
    "%LocalAppData%\Programs\Python\Python310\python.exe"
    "%ProgramFiles%\Python312\python.exe"
    "%ProgramFiles%\Python311\python.exe"
    "%ProgramFiles%\Python310\python.exe"
) do (
    if exist "%%~fP" (
        set "PYTHON_EXE=%%~fP"
        goto :python_found
    )
)

set "PYTHON_EXE=python"
"%PYTHON_EXE%" -c "import sys" >nul 2>nul
if errorlevel 1 (
    echo Python 3 was not found.
    echo Please install Python 3 and enable "Add Python to PATH".
    pause
    exit /b 1
)

:python_found
"%PYTHON_EXE%" -c "import requests" >nul 2>nul
if errorlevel 1 (
    echo Installing dependency: requests
    "%PYTHON_EXE%" -m pip install requests
    if errorlevel 1 (
        echo Failed to install requests.
        pause
        exit /b 1
    )
)

"%PYTHON_EXE%" "%~dp0mobileciti_image_crawler.py"
pause
