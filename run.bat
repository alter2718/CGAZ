@echo off
rem Launch the CGAZ interactive region selector with Python 3.14.
setlocal
set "PY=C:\Users\renzh\AppData\Local\Programs\Python\Python314\python.exe"
if not exist "%PY%" (
    echo [ERROR] Python 3.14 not found:
    echo         %PY%
    echo Edit run.bat and point PY to your Python 3.14 executable,
    echo or run:  py -3.14 map.py
    pause
    exit /b 1
)
cd /d "%~dp0"
"%PY%" map.py %*
if errorlevel 1 pause
