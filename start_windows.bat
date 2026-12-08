@echo off
setlocal enabledelayedexpansion

REM Indian Stock Terminal - 1-Click Launcher for Windows 10/11 (Office-Laptop Friendly, No Admin Required)
REM Supports Windows Certificate Store TLS (Zscaler/Netskope corporate proxies) and zero-admin uv bootstrap.
REM Usage:
REM   Double-click start_windows.bat           (Local desktop launch)
REM   start_windows.bat --lan                  (Expose on local Wi-Fi for phone access)

cd /d "%~dp0"
set "PATH=%USERPROFILE%\.local\bin;%USERPROFILE%\.cargo\bin;%LOCALAPPDATA%\Programs\Python\Python313;%LOCALAPPDATA%\Programs\Python\Python312;%LOCALAPPDATA%\Programs\Python\Python311;%LOCALAPPDATA%\Programs\Python\Python310;%USERPROFILE%\miniconda3;%USERPROFILE%\anaconda3;%LOCALAPPDATA%\miniconda3;%LOCALAPPDATA%\anaconda3;%PATH%"
REM Trust Windows Certificate Store root CAs (Zscaler, Netskope, Palo Alto, corporate proxies)
set "UV_NATIVE_TLS=true"

echo =================================================================
echo   INDIAN STOCK TERMINAL -- Windows Universal Launcher
echo   (Zero Admin Rights ^| Corporate Proxy / TLS Ready)
echo =================================================================

set "VENV_DIR=.venv"
set "VENV_PY=%VENV_DIR%\Scripts\python.exe"
set "USE_UV=0"

REM Verify existing .venv is Python 3.10+
if exist "%VENV_PY%" (
    "%VENV_PY%" -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>&1
    if errorlevel 1 (
        echo -^> Existing %VENV_DIR% is older than Python 3.10. Upgrading...
        rmdir /s /q "%VENV_DIR%"
    )
)

if not exist "%VENV_PY%" (
    set "PY_CMD="
    for %%V in (3.12 3.11 3.13 3.10) do (
        if not defined PY_CMD (
            py -%%V -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>&1
            if not errorlevel 1 set "PY_CMD=py -%%V"
        )
    )
    if not defined PY_CMD (
        python -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>&1
        if not errorlevel 1 set "PY_CMD=python"
    )
    if not defined PY_CMD (
        for %%P in (
            "%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
            "%LOCALAPPDATA%\Programs\Python\Python311\python.exe"
            "%LOCALAPPDATA%\Programs\Python\Python313\python.exe"
            "%LOCALAPPDATA%\Programs\Python\Python310\python.exe"
            "%USERPROFILE%\miniconda3\python.exe"
            "%USERPROFILE%\anaconda3\python.exe"
        ) do (
            if not defined PY_CMD if exist %%P (
                %%P -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>&1
                if not errorlevel 1 set "PY_CMD=%%P"
            )
        )
    )

    if defined PY_CMD (
        echo -^> Found compatible Python (!PY_CMD!). Creating %VENV_DIR%...
        !PY_CMD! -m venv "%VENV_DIR%"
    ) else (
        echo -^> Python 3.10+ not found. Bootstrapping standalone Python 3.11 via uv (no admin rights needed)...
        where uv >nul 2>&1
        if errorlevel 1 (
            powershell -NoProfile -ExecutionPolicy Bypass -Command "irm https://astral.sh/uv/install.ps1 | iex"
            set "PATH=%USERPROFILE%\.local\bin;%USERPROFILE%\.cargo\bin;%PATH%"
        )
        where uv >nul 2>&1
        if errorlevel 1 (
            echo.
            echo =================================================================
            echo   CORPORATE / OFFICE LAPTOP FALLBACK OPTIONS
            echo =================================================================
            echo Your IT policy may block PowerShell downloads or local Python setup.
            echo You have 2 zero-admin alternatives that work on office laptops:
            echo   1. EASIEST: Open the hosted web app in Chrome/Edge and click
            echo      "Install App" in the top bar ^(zero downloads, zero admin^).
            echo   2. PORTABLE ZIP: Download IndianStockTerminal-Windows-Portable.zip
            echo      from Releases, unzip anywhere, and run IndianStockTerminal.exe.
            echo =================================================================
            pause
            exit /b 1
        )
        uv venv "%VENV_DIR%" --python 3.11
        set "USE_UV=1"
    )
)

set "REQ_HASH_FILE=%VENV_DIR%\.requirements.sha256"
set "CUR_HASH="
for /f "skip=1 tokens=1" %%H in ('certutil -hashfile requirements.txt SHA256 2^>nul') do (
    if not defined CUR_HASH set "CUR_HASH=%%H"
)
set "PREV_HASH="
if exist "%REQ_HASH_FILE%" set /p PREV_HASH=<"%REQ_HASH_FILE%"

set "NEED_INSTALL=0"
if not exist "%VENV_DIR%\Scripts\uvicorn.exe" set "NEED_INSTALL=1"
if defined CUR_HASH if /i not "%CUR_HASH%"=="%PREV_HASH%" set "NEED_INSTALL=1"

if "%NEED_INSTALL%"=="1" (
    echo -^> Installing / updating Python dependencies ^(first run takes 1-2 mins, Windows TLS enabled^)...
    where uv >nul 2>&1
    if not errorlevel 1 (
        uv pip install --native-tls --python "%VENV_PY%" -r requirements.txt
    ) else (
        "%VENV_PY%" -m pip install --upgrade pip --quiet >nul 2>&1
        "%VENV_PY%" -m pip install --use-feature=truststore -r requirements.txt
        if errorlevel 1 (
            "%VENV_PY%" -m pip install -r requirements.txt
        )
    )
    if errorlevel 1 (
        echo.
        echo ERROR: Failed to install dependencies.
        echo If you are on a corporate office laptop behind a firewall/proxy:
        echo   - Use IndianStockTerminal-Windows-Portable.zip from Releases ^(all dependencies pre-bundled^).
        pause
        exit /b 1
    )
    if defined CUR_HASH echo !CUR_HASH!>"%REQ_HASH_FILE%"
) else (
    echo -^> Environment and dependencies are up to date.
)

echo -^> Launching Indian Stock Terminal...
"%VENV_PY%" run.py %*
if errorlevel 1 (
    echo.
    echo Server exited with an error. Press any key to close.
    pause
)
endlocal
