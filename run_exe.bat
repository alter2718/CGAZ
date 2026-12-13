@echo off
rem Launch the packaged EXE version.
rem The EXE can live in the project root or in bin\; it looks for ADM1/ADM2
rem in its own folder and in the parent folder automatically.
setlocal
cd /d "%~dp0"
if exist "%~dp0CGAZMap.exe" (
    start "" "%~dp0CGAZMap.exe"
    exit /b 0
)
if exist "%~dp0bin\CGAZMap.exe" (
    start "" "%~dp0bin\CGAZMap.exe"
    exit /b 0
)
echo [ERROR] CGAZMap.exe not found (checked project root and bin\).
echo Build it with build_exe.bat or run run.bat (source version).
pause
exit /b 1
