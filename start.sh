#!/usr/bin/env bash
# Furnace Control — launcher for Linux / macOS
set -e
cd "$(dirname "$0")"

if ! command -v python3 >/dev/null 2>&1; then
  echo "[错误] 未找到 python3，请先安装 Python 3.8+。" >&2
  exit 1
fi

echo "检查依赖..."
python3 -m pip install -r requirements.txt --quiet

echo "正在启动服务: http://127.0.0.1:8888/"
# Open browser if available (non-fatal)
if command -v xdg-open >/dev/null 2>&1; then
  xdg-open "http://127.0.0.1:8888/" >/dev/null 2>&1 &
elif command -v open >/dev/null 2>&1; then
  open "http://127.0.0.1:8888/" >/dev/null 2>&1 &
fi

exec python3 app.py
