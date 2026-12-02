#!/bin/bash
# Y2A-Auto — macOS 一键安装（Apple Silicon / M1 友好）
#
# 用法：双击本文件；或在终端执行  ./install.command
# 它做四件事：
#   1. 检查 Homebrew / Python 3.11+ / Node / ffmpeg，缺的用 brew 补
#   2. 建 .venv 并装 requirements-macos.txt（不含 torch）
#   3. 首次运行把 config/config.example.json 复制成 config.json
#   4. 自检（导入 app、检查 ffmpeg/yt-dlp/node），并打印启动方式
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT"

say() { printf '\033[1;36m[Y2A]\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m[警告]\033[0m %s\n' "$*"; }
die() { printf '\033[1;31m[失败]\033[0m %s\n' "$*"; exit 1; }

# ---------- 0. 架构确认 ----------
ARCH="$(uname -m)"
say "系统架构：$(uname -s) $ARCH"
if [ "$ARCH" != "arm64" ]; then
  warn "当前不是 arm64（Apple Silicon）。Intel Mac 也能跑，但轮子/性能不同。"
fi

# ---------- 1. 依赖检查 ----------
if ! command -v brew >/dev/null 2>&1; then
  warn "未检测到 Homebrew。"
  echo "请先安装 Homebrew（复制整行到终端执行）："
  echo '  /bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"'
  die "装好 Homebrew 后重新运行本脚本。"
fi
say "Homebrew: $(brew --prefix)"

PY_BIN=""
for cand in python3.13 python3.12 python3.11 python3; do
  if command -v "$cand" >/dev/null 2>&1; then
    ver="$("$cand" -c 'import sys;print("%d.%d"%sys.version_info[:2])' 2>/dev/null || echo 0.0)"
    major="${ver%%.*}"; minor="${ver##*.}"
    if [ "$major" -eq 3 ] && [ "$minor" -ge 11 ]; then
      PY_BIN="$cand"; break
    fi
  fi
done
if [ -z "$PY_BIN" ]; then
  say "未找到 Python 3.11+，用 brew 安装 python@3.12 ..."
  brew install python@3.12
  PY_BIN="python3.12"
fi
say "Python: $("$PY_BIN" -V 2>&1) ($(command -v "$PY_BIN"))"

MISSING=()
command -v ffmpeg  >/dev/null 2>&1 || MISSING+=("ffmpeg")
command -v ffprobe >/dev/null 2>&1 || MISSING+=("ffmpeg")   # 同一个包
command -v node    >/dev/null 2>&1 || MISSING+=("node")
if [ ${#MISSING[@]} -gt 0 ]; then
  # 去重
  UNIQ=$(printf '%s\n' "${MISSING[@]}" | sort -u | tr '\n' ' ')
  say "用 brew 安装：$UNIQ（node 是 yt-dlp 解 YouTube 挑战所需的 JS 运行时）"
  brew install $UNIQ
else
  say "ffmpeg: $(ffmpeg -version 2>/dev/null | head -1 | cut -c1-42)"
  say "node:   $(node -v)"
fi

# ---------- 2. 虚拟环境 + 依赖 ----------
if [ -d .venv ]; then
  say "复用已有 .venv"
else
  say "创建 .venv ..."
  "$PY_BIN" -m venv .venv
fi
# shellcheck disable=SC1091
source .venv/bin/activate
say "升级 pip / 安装依赖（首次约 2-5 分钟）..."
python -m pip install --upgrade pip >/dev/null
python -m pip install -r requirements-macos.txt

# ---------- 3. 配置初始化 ----------
mkdir -p config db logs downloads temp cookies
if [ ! -f config/config.json ]; then
  if [ -f config/config.example.json ]; then
    cp config/config.example.json config/config.json
    say "已生成 config/config.json（模板）。请填入 API Key / 代理等，或用设置页保存。"
  else
    warn "缺少 config/config.example.json，首次启动会由程序生成默认配置。"
  fi
fi

# ---------- 4. 自检 ----------
say "自检 ..."
python - <<'PY'
import importlib, shutil, sys
mods = ['flask', 'requests', 'yt_dlp', 'APScheduler', 'cryptography', 'PIL', 'lxml']
bad = []
for m in mods:
    try:
        importlib.import_module(m)
    except Exception as e:
        bad.append(f'{m}: {e}')
print('  Python 依赖：', 'OK' if not bad else 'FAIL -> ' + '; '.join(bad))
print('  ffmpeg：', shutil.which('ffmpeg') or 'MISSING')
print('  yt-dlp：', shutil.which('yt-dlp') or 'MISSING')
print('  node：  ', shutil.which('node') or 'MISSING（yt-dlp 解 YouTube 挑战会受影响）')
try:
    import ast, pathlib
    ast.parse(pathlib.Path('app.py').read_text(encoding='utf-8'))
    print('  app.py 语法：OK')
except Exception as e:
    print('  app.py 语法：FAIL', e)
sys.exit(1 if bad else 0)
PY

cat <<'EOF'

────────────────────────────────────────────
 安装完成
────────────────────────────────────────────
 启动：双击 run.command   （或终端 ./run.command）
 访问：http://127.0.0.1:5001

 首次使用建议顺序：
   1) 打开「设置」→ 填 YouTube API Key（监控需要）
   2) 设置 → 账号与登录：扫码登录 bilibili / AcFun
   3) 设置 → 网络与下载：需要代理时填代理地址
   4) 「YouTube监控」页 → 新建监控

 可选：语音转写（会额外拉 torch ~500MB）
   .venv/bin/pip install -r requirements-macos-asr.txt
────────────────────────────────────────────
EOF
