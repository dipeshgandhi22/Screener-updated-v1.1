@echo off
setlocal enabledelayedexpansion

REM Indian Stock Terminal - 1-Click Launcher for Windows 10/11 (Office-Laptop Friendly, No Admin Required)
REM Supports Windows Certificate Store TLS (Zscaler/Netskope corporate proxies) and zero-admin uv bootstrap.
REM Usage:
REM   Double-click start_windows.bat           (Local desktop launch -> http://127.0.0.1:8000)
REM   start_windows.bat --lan                  (Also expose on local Wi-Fi for phone browser access)

cd /d "%~dp0"
set "PATH=%USERPROFILE%\.local\bin;%USERPROFILE%\.cargo\bin;%LOCALAPPDATA%\Programs\Python\Python313;%LOCALAPPDATA%\Programs\Python\Python312;%LOCALAPPDATA%\Programs\Python\Python311;%LOCALAPPDATA%\Programs\Python\Python310;%USERPROFILE%\miniconda3;%USERPROFILE%\anaconda3;%LOCALAPPDATA%\miniconda3;%LOCALAPPDATA%\anaconda3;%PATH%"
REM Trust Windows Certificate Store root CAs (Zscaler, Netskope, Palo Alto, corporate proxies)
set "UV_SYSTEM_CERTS=true"
set "UV_HTTP_TIMEOUT=180"
set "UV_HTTP_RETRIES=10"

echo =================================================================
echo   INDIAN STOCK TERMINAL -- Windows Universal Launcher
echo   Zero Admin Rights ^| Corporate Proxy / TLS Ready
echo =================================================================

set "VENV_DIR=.venv"
set "VENV_PY=%VENV_DIR%\Scripts\python.exe"

REM Verify existing .venv is Python 3.10+
if not exist "%VENV_PY%" goto :setup_venv
"%VENV_PY%" -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>&1
if not errorlevel 1 goto :check_deps

echo -^> Existing %VENV_DIR% is older than Python 3.10. Upgrading...
rmdir /s /q "%VENV_DIR%"

:setup_venv
set "PY_CMD="
for %%V in (3.12 3.11 3.13 3.10) do (
    if not defined PY_CMD (
        py -%%V -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>&1
        if not errorlevel 1 set "PY_CMD=py -%%V"
    )
)
if defined PY_CMD goto :create_venv_py

python -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>&1
if not errorlevel 1 set "PY_CMD=python"
if defined PY_CMD goto :create_venv_py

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
if defined PY_CMD goto :create_venv_py

echo -^> Python 3.10+ not found. Bootstrapping standalone Python 3.11 via uv - no admin rights needed...
where uv >nul 2>&1
if not errorlevel 1 goto :create_venv_uv

powershell -NoProfile -ExecutionPolicy Bypass -Command "irm https://astral.sh/uv/install.ps1 | iex"
set "PATH=%USERPROFILE%\.local\bin;%USERPROFILE%\.cargo\bin;%PATH%"
where uv >nul 2>&1
if not errorlevel 1 goto :create_venv_uv

echo.
echo =================================================================
echo   OFFICE LAPTOP / RESTRICTED ENVIRONMENT FALLBACK
echo =================================================================
echo Could not auto-download Python 3.11 ^(corporate policy may block PowerShell scripts^).
echo Please install Python 3.11+ from https://www.python.org/downloads/ ^(or Microsoft Store^)
echo and then double-click install_windows.bat or start_windows.bat again.
echo =================================================================
pause
exit /b 1

:create_venv_uv
set "UV_OK=0"
for %%A in (1 2 3) do (
    if "!UV_OK!"=="0" (
        if exist "%VENV_DIR%" rmdir /s /q "%VENV_DIR%"
        uv venv "%VENV_DIR%" --python 3.11 --seed
        if not errorlevel 1 set "UV_OK=1"
        if "!UV_OK!"=="0" (
            echo -^> Download interrupted ^(attempt %%A/3^). Retrying...
            timeout /t 2 /nobreak >nul
        )
    )
)
if "!UV_OK!"=="0" (
    echo ERROR: uv failed to download Python 3.11 after 3 attempts ^(network connection reset^).
    echo Please install Python 3.11+ from https://www.python.org/downloads/ and re-run.
    pause
    exit /b 1
)
goto :check_deps

:create_venv_py
echo -^> Found compatible Python: !PY_CMD!. Creating %VENV_DIR%...
!PY_CMD! -m venv "%VENV_DIR%"
if errorlevel 1 (
    echo ERROR: Failed to create virtual environment with !PY_CMD!.
    pause
    exit /b 1
)

:check_deps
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

if "%NEED_INSTALL%"=="0" (
    echo -^> Environment and dependencies are up to date.
    goto :launch_app
)

echo -^> Installing / updating Python dependencies ^(first run takes 1-2 mins, Windows TLS enabled^)...
where uv >nul 2>&1
if not errorlevel 1 goto :install_with_uv

"%VENV_PY%" -m pip install --upgrade pip --quiet >nul 2>&1
"%VENV_PY%" -m pip install --use-feature=truststore -r requirements.txt
if not errorlevel 1 goto :deps_ok
"%VENV_PY%" -m pip install -r requirements.txt
if not errorlevel 1 goto :deps_ok
goto :deps_failed

:install_with_uv
uv pip install --python "%VENV_PY%" -r requirements.txt
if not errorlevel 1 goto :deps_ok
echo -^> uv pip install interrupted; retrying with standard pip...
"%VENV_PY%" -m pip install --retries 10 --timeout 120 --use-feature=truststore -r requirements.txt
if not errorlevel 1 goto :deps_ok
"%VENV_PY%" -m pip install --retries 10 --timeout 120 -r requirements.txt
if not errorlevel 1 goto :deps_ok

:deps_failed
echo.
echo ERROR: Failed to install dependencies.
echo Check your internet connection or corporate proxy settings and re-run start_windows.bat.
pause
exit /b 1

:deps_ok
if defined CUR_HASH echo !CUR_HASH!>"%REQ_HASH_FILE%"

:launch_app
if /i "%~1"=="--setup-only" (
    echo -^> Setup complete.
    endlocal
    exit /b 0
)
echo -^> Launching Indian Stock Terminal...
"%VENV_PY%" run.py %*
if errorlevel 1 (
    echo.
    echo Server exited with an error. Press any key to close.
    pause
)
endlocal
