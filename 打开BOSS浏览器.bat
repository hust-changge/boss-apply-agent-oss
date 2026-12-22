@echo off
chcp 65001 >nul
cd /d "%~dp0"
set PYTHONUTF8=1
python -B .claude\skills\boss-zhipin-apply\scripts\browser_cdp.py launch
pause
