@echo off
rem The autoapply commands of the installed app, for a terminal: autoapply.cmd status
setlocal
set "R="
for /f "usebackq delims=" %%L in ("%~dp0current.txt") do if not defined R set "R=%%L"
"%~dp0%R%\python.exe" -m autoapply %*
