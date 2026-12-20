@echo off
cd /d "%~dp0"
title 2BP - Auto Restart

rem This window must stay: it waits for the exit code and restarts 2BP.
rem 2BP itself runs without a console. Closing this window does not close
rem 2BP; it only stops the auto-restart. Logs: 2BP menu Help > Log window.
set BP2_WAIT=1

rem Check that the "python" found here has PySide6. If not, restarting
rem would only fail again every 5 seconds, so stop and show which one it is.
rem (A launcher started through the Python install manager can put another
rem Python first in PATH.)
python -c "import PySide6" >nul 2>&1
if errorlevel 1 (
    echo.
    echo [ERROR] PySide6 was not found by this python:
    python -c "import sys; print('    ' + sys.executable)"
    echo.
    echo  If you started this from a launcher, its PATH may point to a different Python.
    echo  If this is your first time running 2BP, please run setup_2bp.bat first.
    echo.
    pause
    goto :EOF
)

:LOOP
echo.
echo ========================================
echo  Starting 2BP...
echo ========================================
echo.

python futaba2b_qt.py
set EXIT_CODE=%errorlevel%

if %EXIT_CODE% == 0 (
    echo.
    echo 2BP exited normally.
    goto END
)

echo.
python -c "import sys,datetime; sys.stdout.reconfigure(encoding='utf-8'); now=datetime.datetime.now().strftime('%%Y/%%m/%%d %%H:%%M:%%S'); print('\033[91m\033[1m=========================================\033[0m'); print('\033[91m\033[1m  [CRASH] 2BP crashed!\033[0m'); print('\033[91m\033[1m  Date/Time : ' + now + '\033[0m'); print('\033[91m\033[1m  Exit Code : %EXIT_CODE%\033[0m'); print('\033[91m\033[1m=========================================\033[0m')"
echo.
echo Restarting in 5 seconds... (Ctrl+C to cancel)
echo.
timeout /t 5 /nobreak > nul

goto LOOP

:END
pause
