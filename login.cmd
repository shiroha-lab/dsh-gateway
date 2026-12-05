@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0codebuddy2api"

rem  usage:  login.cmd [cn|intl|intl-codebuddy]
set "SITE=%~1"
if "%SITE%"=="" set "SITE=cn"

if /i "%SITE%"=="cn"            set "LABEL=Domestic  (codebuddy.cn)"
if /i "%SITE%"=="intl"          set "LABEL=Intl WorkBuddy  (workbuddy.ai)"
if /i "%SITE%"=="intl-codebuddy" set "LABEL=Intl CodeBuddy  (codebuddy.ai)"

if not defined LABEL (
    echo.
    echo   [X] Unknown site "%SITE%"
    echo       Use one of: cn  intl  intl-codebuddy
    echo.
    pause
    exit /b 2
)

title WorkBuddy Gateway - Login (%SITE%)

if not exist ".venv\Scripts\python.exe" (
    echo.
    echo   [X] Virtual environment not found.
    echo       Run start.ps1 once to create it.
    echo.
    pause
    exit /b 1
)

echo.
echo   ==================================================
echo     Add account  -  %LABEL%
echo   ==================================================
echo.
echo     A browser window will open in a moment.
echo     Scan the QR code with the matching app on your phone.
echo.
echo     Keep this window open until you see "login success".
echo     You can run this again for more accounts.
echo.
echo   ==================================================
echo.

".venv\Scripts\python.exe" converter.py login --site %SITE%
set "RC=%ERRORLEVEL%"

echo.
if "%RC%"=="0" (
    echo   [OK] Account saved to auth2\
    echo        Close this window and refresh the console.
) else (
    echo   [X]  Login failed  ^(exit code %RC%^)
    echo        Check the network and try again.
)
echo.
pause
