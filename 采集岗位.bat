@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
set PYTHONUTF8=1
set scripts=.claude\skills\boss-zhipin-apply\scripts
for /f "usebackq" %%i in (`python -c "import time;print(time.strftime('%%Y%%m%%d'))"`) do set today=%%i
set run_id=run%today%-wuhan
set queries=AI应用开发实习,大模型应用开发实习,Agent开发实习,Java后端实习,Python后端开发实习
echo 开始采集武汉的 AI 应用、Agent 和后端开发实习。请保持专用浏览器窗口已登录 BOSS 直聘。
python -B "%scripts%\collect.py" --run "%run_id%" --cities 武汉 --queries "%queries%" --max-groups 5 || goto :fail
python -B "%scripts%\filter.py" titles --run "%run_id%" || goto :fail
python -B "%scripts%\fetch_jd.py" --run "%run_id%" --tabs 2 || goto :fail
python -B "%scripts%\filter.py" jds --run "%run_id%" || goto :fail
echo 采集和初筛已完成。候选文件：data\%run_id%\reviewed.json
echo 请回到当前对话回复「采集完成」。
pause
exit /b 0
:fail
echo 采集中断（退出码 %errorlevel%）。若提示验证，请在浏览器里完成验证后再运行。
pause
exit /b 1
