@echo off
rem Starts Combine Document Files. A folder or documents dropped onto this file open in it.
rem It offers to add anything it still needs the first time.
cd /d "%~dp0"
call :need_python "Combine Document Files"
if errorlevel 1 exit /b 1
start "" %PYW% combine_docx.py %*
exit /b

rem ---- The same Python check is in every tool's start file ----
rem call :need_python "Tool name" [oldest] [newest] finds a Python from 3.oldest (3.10 if not
rem given) to 3.newest (any newer if not given), adding 3.14 if there is none. PY and PYW start it.
:need_python
set "PY_LOW=%~2"
if "%PY_LOW%"=="" set "PY_LOW=10"
set "PY_HIGH=%~3"
if "%PY_HIGH%"=="" set "PY_HIGH=99"
rem Otherwise Python's install manager fetches its newest Python, which can be too new.
rem Its failures, and winget's, are negative numbers: "if errorlevel 1" misses them, so && and ||.
set "PYTHON_MANAGER_AUTOMATIC_INSTALL=false"
set "PY=py"
py -c "import sys; sys.exit(not (3, %PY_LOW%) <= sys.version_info[:2] <= (3, %PY_HIGH%))" >nul 2>nul && goto python_found
for %%v in (14 13 12 11 10) do if %%v geq %PY_LOW% if %%v leq %PY_HIGH% (
    py -3.%%v -c "import sys" >nul 2>nul && (set "PY=py -3.%%v" & goto python_found)
)
title %~1 needs Python
echo.
where py >nul 2>nul
if not errorlevel 1 goto add_python
echo  %~1 needs Python, which is free. This PC doesn't have it yet.
where winget >nul 2>nul
if errorlevel 1 goto python_by_hand
choice /c YN /m "  Install Python now (from python.org, through Windows' own installer)"
if errorlevel 2 goto python_declined
echo  If Windows asks you to agree to its terms, type Y and press Enter.
winget install --id Python.PythonInstallManager -e --source winget || goto python_by_hand
where py >nul 2>nul
if errorlevel 1 goto python_reopen
:add_python
echo  Adding Python 3.14, the version %~1 is tested with...
py install 3.14
py -3.14 -c "import sys" >nul 2>nul || goto python_by_hand
set "PY=py -3.14"
:python_found
set "PYW=pyw%PY:~2%"
set "PYTHON_MANAGER_AUTOMATIC_INSTALL="
exit /b 0
:python_by_hand
echo.
echo  Please install Python 3.14, the version %~1 is tested with, from
echo  https://www.python.org/downloads/ then double-click this file again.
pause
exit /b 1
:python_declined
echo  Nothing was installed. %~1 can't start without Python.
pause
exit /b 1
:python_reopen
echo  Python is installed. Double-click this file again to start %~1.
pause
exit /b 1
