@echo off

chcp 65001 >nul

title BiliWav v7.9.4

cd /d "%~dp0"

where py >nul 2>nul

if %errorlevel%==0 (

    py -3 main.py

    goto :end

)

where python >nul 2>nul

if %errorlevel%==0 (

    python main.py

    goto :end

)

echo.

echo  [X] 没找到 Python。请先安装 Python 3.8+： https://www.python.org/downloads/

echo      安装时勾选 "Add Python to PATH" 和 "tcl/tk and IDLE"，装完再双击本文件。

echo.

pause

exit /b 1

:end

if not %errorlevel%==0 pause

