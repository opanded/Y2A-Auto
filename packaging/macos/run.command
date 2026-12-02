#!/bin/bash
# Y2A-Auto — macOS 启动脚本
#
# 用法：双击本文件；或在终端执行  ./run.command [端口]
# 默认端口 5001。浏览器会自动打开一次。
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT"

PORT="${1:-5001}"

if [ ! -x .venv/bin/python ]; then
  echo "未找到 .venv，请先运行 install.command"
  read -r -p "按回车退出..." _
  exit 1
fi

# 单实例保护：端口已被占用就直接打开浏览器
if lsof -nP -iTCP:"$PORT" -sTCP:LISTEN >/dev/null 2>&1; then
  echo "端口 $PORT 已有实例在运行，直接打开页面。"
  open "http://127.0.0.1:$PORT/"
  exit 0
fi

export PORT
export PYTHONIOENCODING=utf-8
mkdir -p logs

echo "启动 Y2A-Auto，端口 $PORT ...（关闭本窗口即停止服务）"
( sleep 3; open "http://127.0.0.1:$PORT/" >/dev/null 2>&1 || true ) &

exec .venv/bin/python app.py
