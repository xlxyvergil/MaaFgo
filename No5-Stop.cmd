@echo off
setlocal DisableDelayedExpansion
chcp 65001 >nul
cd /d "%~dp0"
"python\python.exe" -X utf8 -u "agent\lb5_raid.py" --stop
if errorlevel 1 pause
