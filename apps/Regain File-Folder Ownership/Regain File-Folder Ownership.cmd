@echo off
rem Starts Regain File-Folder Ownership. Windows asks for admin rights: click Yes.
rem It needs nothing else: Windows PowerShell is part of every Windows 10 and 11 PC.
if not exist "%~dp0Regain File-Folder Ownership.ps1" goto missing
start "" "%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -STA -ExecutionPolicy Bypass -WindowStyle Hidden -File "%~dp0Regain File-Folder Ownership.ps1"
exit /b 0

:missing
rem Usually: it was double-clicked inside a zip file, so Windows took out only this one file.
title Regain File-Folder Ownership
echo.
echo  Regain File-Folder Ownership can't start: its other files aren't next to this one.
echo.
echo  If it came in a zip file, right-click the zip file, click "Extract All...",
echo  then open the new folder and double-click "Regain File-Folder Ownership.cmd" there.
echo.
pause
exit /b 1
