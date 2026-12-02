@echo off
setlocal
set "PYTHON_EXE=%~dp0..\.venv315\Scripts\python.exe"
if exist "%PYTHON_EXE%" goto :FOUND

set "PYTHON_EXE=%LOCALAPPDATA%\Programs\Python\Python315\python.exe"
if exist "%PYTHON_EXE%" goto :FOUND

where py.exe >nul 2>&1
if not errorlevel 1 (
    for /f "delims=" %%I in ('py -V:3.15 -c "import sys;print(sys.executable)" 2^>nul') do set "PYTHON_EXE=%%I"
)
if exist "%PYTHON_EXE%" goto :FOUND

set "PY_LAUNCHER=%LOCALAPPDATA%\Programs\Python\Launcher\py.exe"
if exist "%PY_LAUNCHER%" (
    for /f "delims=" %%I in ('"%PY_LAUNCHER%" -V:3.15 -c "import sys;print(sys.executable)" 2^>nul') do set "PYTHON_EXE=%%I"
)
if exist "%PYTHON_EXE%" goto :FOUND
exit /b 1

:FOUND
echo %PYTHON_EXE%
endlocal
exit /b 0
