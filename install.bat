@echo off
setlocal
cd /d "%~dp0"
title AzerothPanel - install
echo === AzerothPanel install ===
echo.

where python >nul 2>nul || (echo [ERROR] Python was not found in PATH. Install Python 3.12 or newer. & goto :fail)
python -c "import sys; sys.exit(sys.version_info < (3, 12))" || (echo [ERROR] Python 3.12 or newer is required. & goto :fail)
where npm >nul 2>nul || (echo [ERROR] npm was not found in PATH. Install Node.js 22.12 or newer. & goto :fail)
node -e "const [a, b] = process.versions.node.split('.').map(Number); process.exit((a === 20 && b >= 19) || (a === 22 && b >= 12) || a > 22 ? 0 : 1)" || (echo [ERROR] Node.js 20.19 or newer in version 20, or 22.12 or newer, is required. & goto :fail)

if exist "data\panel.pid" if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" -m backend running >nul 2>nul
    if errorlevel 3 (
        echo [ERROR] The panel is running. Run stop.bat first.
        goto :fail
    )
)

if not exist ".venv\Scripts\python.exe" (
    echo Creating Python virtual environment...
    python -m venv .venv || goto :fail
)
rem An environment made by an older Python keeps that version.
".venv\Scripts\python.exe" -c "import sys; sys.exit(sys.version_info < (3, 12))" || (echo [ERROR] The installed packages use an older Python. Run clean.bat, then install.bat again. & goto :fail)
echo Installing backend packages...
".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -q -r requirements.txt || goto :fail

echo Installing frontend packages...
pushd frontend
call npm ci --no-fund --no-audit || (popd & goto :fail)
echo Building frontend...
call npm run build || (popd & goto :fail)
popd

echo.
echo [OK] Install finished. Run start.bat to open the panel.
pause
exit /b 0

:fail
echo.
echo [FAILED] Install did not complete. See the messages above.
pause
exit /b 1
