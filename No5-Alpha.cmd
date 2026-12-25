@echo off
setlocal DisableDelayedExpansion
chcp 65001 >nul
cd /d "%~dp0"
if not exist "python\python.exe" goto missing
if not exist "config\lb5.json" goto missing
"python\python.exe" -X utf8 -u "agent\lb5_raid.py" %*
set "code=%errorlevel%"
if "%~1"=="" pause
exit /b %code%
:missing
echo 请在 Windows MXU 运行目录配置 config\lb5.json，详见 docs\LB5-Alpha.md。
pause
exit /b 1
