@echo off
rem Rebuild bin\CGAZMap.exe with PyInstaller (Python 3.14 environment).
setlocal
set "PY=C:\Users\renzh\AppData\Local\Programs\Python\Python314\python.exe"
set "SP=%LOCALAPPDATA%\Programs\Python\Python314\Lib\site-packages"
cd /d "%~dp0"
if not exist "%PY%" (
    echo [ERROR] Python 3.14 not found: %PY%
    pause
    exit /b 1
)
"%PY%" -m PyInstaller --noconfirm --clean --onefile --windowed ^
  --name CGAZMap --icon "assets\app.ico" ^
  --distpath "bin" --workpath "build\pyi" --specpath "build\pyi" ^
  --exclude-module matplotlib --exclude-module scipy --exclude-module seaborn ^
  --exclude-module PIL --exclude-module sklearn --exclude-module IPython ^
  --exclude-module pyqt5-tools ^
  --collect-all pyogrio --collect-all pyproj --collect-all shapely ^
  --add-binary "%SP%\pyogrio.libs\*.dll;pyogrio.libs" ^
  --add-binary "%SP%\pyproj.libs\*.dll;pyproj.libs" ^
  --add-binary "%SP%\shapely.libs\*.dll;shapely.libs" ^
  --add-binary "%SP%\numpy.libs\*.dll;numpy.libs" ^
  --add-binary "%SP%\pandas.libs\*.dll;pandas.libs" ^
  map.py
if errorlevel 1 (
    echo [ERROR] PyInstaller build failed.
    pause
    exit /b 1
)
echo.
echo Build finished: bin\CGAZMap.exe
pause
