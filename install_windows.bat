@echo off
setlocal enabledelayedexpansion

REM Indian Stock Terminal - 1-Time Windows Setup (Zero Admin Rights)
REM Sets up Python + dependencies ONCE, registers silent background auto-start on Windows login,
REM and creates Desktop + Start Menu shortcuts so you NEVER need to run a .bat file again.
REM To remove auto-start later: install_windows.bat --uninstall

cd /d "%~dp0"
set "APP_DIR=%~dp0"
if "%APP_DIR:~-1%"=="\" set "APP_DIR=%APP_DIR:~0,-1%"
set "STARTUP_DIR=%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup"
set "STARTMENU_DIR=%APPDATA%\Microsoft\Windows\Start Menu\Programs"
set "DESKTOP_DIR=%USERPROFILE%\Desktop"
set "STARTUP_VBS=%STARTUP_DIR%\IndianStockTerminal.vbs"

if /i "%~1"=="--uninstall" goto :do_uninstall

echo =================================================================
echo   INDIAN STOCK TERMINAL -- 1-Time Windows Setup
echo   No Admin Rights ^| Silent Auto-Start on Login ^| Desktop Icon
echo =================================================================
echo.

call "%APP_DIR%\start_windows.bat" --setup-only
if errorlevel 1 (
    echo.
    echo Setup could not finish. Fix the error above and re-run install_windows.bat.
    pause
    exit /b 1
)

set "PYTHONW=%APP_DIR%\.venv\Scripts\pythonw.exe"
if not exist "%PYTHONW%" set "PYTHONW=%APP_DIR%\.venv\Scripts\python.exe"

REM 1. Create silent background auto-start VBS (zero black CMD window on Windows login)
(
    echo Set WshShell = CreateObject^("WScript.Shell"^)
    echo WshShell.CurrentDirectory = "%APP_DIR%"
    echo WshShell.Run """%PYTHONW%"" ""%APP_DIR%\run.py"" --no-browser --port 8000", 0, False
) > "%APP_DIR%\.ist_autostart_bg.vbs"

REM 2. Create silent 1-click desktop launcher VBS (opens browser instantly; auto-starts server if stopped)
(
    echo Set WshShell = CreateObject^("WScript.Shell"^)
    echo WshShell.CurrentDirectory = "%APP_DIR%"
    echo WshShell.Run """%PYTHONW%"" ""%APP_DIR%\run.py"" --port 8000", 0, False
) > "%APP_DIR%\.ist_open_app.vbs"

REM 3. Register silent background auto-start in User Startup folder (zero admin needed)
copy /y "%APP_DIR%\.ist_autostart_bg.vbs" "%STARTUP_VBS%" >nul

REM 4. Create Desktop and Start Menu shortcuts pointing to the silent launcher
set "SHORTCUT_SCRIPT=%TEMP%\ist_create_shortcuts.vbs"
(
    echo Set oWS = WScript.CreateObject^("WScript.Shell"^)
    echo Sub MakeShortcut^(destPath^)
    echo   Set oLink = oWS.CreateShortcut^(destPath^)
    echo   oLink.TargetPath = "wscript.exe"
    echo   oLink.Arguments = """%APP_DIR%\.ist_open_app.vbs"""
    echo   oLink.WorkingDirectory = "%APP_DIR%"
    echo   oLink.Description = "Indian Stock Terminal - 100%% Local On-Device"
    echo   oLink.Save
    echo End Sub
    echo MakeShortcut "%DESKTOP_DIR%\Indian Stock Terminal.lnk"
    echo MakeShortcut "%STARTMENU_DIR%\Indian Stock Terminal.lnk"
) > "%SHORTCUT_SCRIPT%"
cscript //nologo "%SHORTCUT_SCRIPT%" >nul 2>&1
del /f /q "%SHORTCUT_SCRIPT%" >nul 2>&1

echo.
echo =================================================================
echo   SETUP COMPLETE!
echo =================================================================
echo   * Background auto-start enabled on Windows login ^(no CMD window^)
echo   * Desktop ^& Start Menu shortcuts created: "Indian Stock Terminal"
echo   * Launching Indian Stock Terminal in your browser now...
echo     ^(Bookmark http://127.0.0.1:8000 or click the Desktop icon anytime^)
echo =================================================================

wscript.exe "%APP_DIR%\.ist_open_app.vbs"
timeout /t 4 /nobreak >nul
endlocal
exit /b 0

:do_uninstall
echo Removing Indian Stock Terminal auto-start and shortcuts...
if exist "%STARTUP_VBS%" del /f /q "%STARTUP_VBS%"
if exist "%DESKTOP_DIR%\Indian Stock Terminal.lnk" del /f /q "%DESKTOP_DIR%\Indian Stock Terminal.lnk"
if exist "%STARTMENU_DIR%\Indian Stock Terminal.lnk" del /f /q "%STARTMENU_DIR%\Indian Stock Terminal.lnk"
if exist "%APP_DIR%\.ist_autostart_bg.vbs" del /f /q "%APP_DIR%\.ist_autostart_bg.vbs"
if exist "%APP_DIR%\.ist_open_app.vbs" del /f /q "%APP_DIR%\.ist_open_app.vbs"
echo Done. Auto-start and shortcuts removed ^(your local watchlists/data are untouched^).
pause
endlocal
exit /b 0
