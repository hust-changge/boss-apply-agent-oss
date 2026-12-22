@echo off
chcp 65001 >nul
cd /d "%~dp0"
set PYTHONUTF8=1
python -c "import pypdf, pypdfium2, PIL.Image" 2>nul || python -m pip install -q -r requirements.txt
python -B -m workbench.server --open
pause
