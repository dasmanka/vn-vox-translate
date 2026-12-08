@echo off
setlocal EnableExtensions EnableDelayedExpansion

title VN-Vox ^& Translate — Accessibility ^& Multi-Voice Companion
cd /d "%~dp0"

set "PORT=17420"
set "URL=http://127.0.0.1:%PORT%"
set "VENV_DIR=%~dp0.venv"
set "PYTHON_BIN="

where py >nul 2>nul
if %errorlevel%==0 (
    set "PYTHON_BIN=py -3"
) else (
    where python >nul 2>nul
    if %errorlevel%==0 (
        set "PYTHON_BIN=python"
    )
)

if "%PYTHON_BIN%"=="" (
    echo [ERROR] Python 3.10+ was not found in PATH.
    echo Please install Python 3 from https://www.python.org/downloads/ and check "Add Python to PATH".
    pause
    exit /b 1
)

if not exist "%VENV_DIR%\Scripts\python.exe" (
    echo [VN-Vox] Creating portable virtual environment...
    %PYTHON_BIN% -m venv "%VENV_DIR%"
    if errorlevel 1 (
        echo [ERROR] Failed to create virtual environment.
        pause
        exit /b 1
    )
)

set "VENV_PY=%VENV_DIR%\Scripts\python.exe"
set "STAMP_FILE=%VENV_DIR%\.deps_installed_v1"

if not exist "%STAMP_FILE%" (
    echo [VN-Vox] Installing dependencies into portable .venv (first launch only)...
    "%VENV_PY%" -m pip install --upgrade pip --quiet
    "%VENV_PY%" -m pip install -r "%~dp0requirements.txt"
    if errorlevel 1 (
        echo [ERROR] Dependency installation failed. Check internet connection and retry.
        pause
        exit /b 1
    )
    echo installed>"%STAMP_FILE%"
)

echo.
echo ============================================================
echo   VN-Vox ^& Translate is starting on %URL%
echo   Press Ctrl+C in this window to stop the companion server.
echo ============================================================
echo.

"%VENV_PY%" -m vnvox --host 127.0.0.1 --port %PORT% --open-browser

if errorlevel 1 (
    echo.
    echo [VN-Vox] Server exited with an error.
    pause
)
endlocal
