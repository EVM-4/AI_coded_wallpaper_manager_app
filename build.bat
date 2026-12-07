@echo off
setlocal
REM Reproducible Windows build script for Wallpaper Manager.
REM Produces a single-file, no-console executable at dist\WallpaperManager.exe

cd /d "%~dp0"

echo Checking dependencies...
python -m pip install -r requirements.txt
if errorlevel 1 (
    echo Failed to install dependencies.
    exit /b 1
)

echo Building single-file Windows executable...
python -m PyInstaller --noconfirm --clean --onefile --windowed --workpath "%TEMP%\WallpaperManager_build" --name WallpaperManager app.py
if errorlevel 1 (
    echo PyInstaller build failed.
    exit /b 1
)

echo.
echo Build succeeded! Executable is at:
echo   %~dp0dist\WallpaperManager.exe
endlocal
