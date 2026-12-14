@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo ============================================
echo   温控炉监控中心  Furnace Control
echo ============================================
echo.

where python >nul 2>nul
if errorlevel 1 (
  echo [错误] 未找到 Python，请先安装 Python 3.8+ 并勾选 "Add Python to PATH"。
  pause
  exit /b 1
)

echo 检查依赖...
python -m pip install -r requirements.txt --quiet

echo 正在启动服务，请稍候...
start "" "http://127.0.0.1:8888/"
python app.py
pause
