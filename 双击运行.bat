@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo 正在检查依赖...
python -m pip install -r requirements.txt -q
echo.
echo 启动个人财务记账系统（Python 版）...
python app.py 5000
pause
