@echo off
chcp 65001 >nul
cd /d "%~dp0"
set "PYTHONIOENCODING=utf-8"
set "PYTHONUTF8=1"

rem 优先使用随包附带的运行环境（便携版，不依赖本机已安装 Python）
if exist "%~dp0runtime\python\pythonw.exe" goto check_args

where py >nul 2>nul
if not errorlevel 1 goto use_py
where python >nul 2>nul
if errorlevel 1 goto no_python
python "%~dp0paper_counter.py" %*
goto done

:check_args
if not "%~1"=="" goto use_portable_console
start "" "%~dp0runtime\python\pythonw.exe" "%~dp0paper_counter.py"
goto done

:use_portable_console
"%~dp0runtime\python\python.exe" "%~dp0paper_counter.py" %*
goto done

:use_py
py -3 "%~dp0paper_counter.py" %*
goto done

:no_python
echo.
echo [错误] 未找到程序运行环境。
echo        请确认本文件夹内有 runtime\python\pythonw.exe，并且已经完整解压压缩包。
echo        若使用源码版，请安装 Python 3.10 或更高版本，安装时勾选 "Add python.exe to PATH"。
echo.
pause
exit /b 1

:done
if errorlevel 1 pause
