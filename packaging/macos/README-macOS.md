# Y2A-Auto · macOS 部署说明（Apple Silicon / M1）

本包是 **纯源码 + 一键安装脚本** 形式，不带二进制。之所以不打包成 `.app`：
项目依赖 ffmpeg / node / yt-dlp 三个外部可执行文件，M1 上它们应由 Homebrew
管理并随系统更新；把 500MB 的 ffmpeg 和 torch 塞进 `.app` 只会让每次更新
都重新分发一次二进制。

---

## 1. 三步跑起来

```bash
# 解压后进入目录
cd Y2A-Auto-macos

# ① 安装（首次 2~5 分钟）
./install.command        # 双击也可以

# ② 启动
./run.command

# ③ 浏览器访问
open http://127.0.0.1:5001
```

首次运行 macOS 会因为文件来自「未签名开发者」而拦一下：

> 右键点击 `install.command` → **打开** → 在弹窗里再点「打开」

或者终端里去掉隔离标记（推荐，一次解决）：

```bash
xattr -dr com.apple.quarantine .
chmod +x install.command run.command
```

---

## 2. 安装脚本做了什么

| 步骤 | 说明 |
|---|---|
| 检查 Homebrew | 没有就给出官方安装命令 |
| 检查 Python ≥ 3.11 | 缺则 `brew install python@3.12` |
| 检查 ffmpeg / node | 缺则 `brew install ffmpeg node`。**node 是 yt-dlp 解 YouTube n-challenge 必需的 JS 运行时**，缺了下载会失败 |
| 建 `.venv` 并装依赖 | `requirements-macos.txt`（**不含 torch**） |
| 生成 `config/config.json` | 从 `config/config.example.json` 复制 |
| 自检 | 导入 flask/yt_dlp 等、检查 ffmpeg/yt-dlp/node、校验 app.py 语法 |

---

## 3. 为什么默认不装 torch

`requirements.txt` 里的 `silero-vad` 会连带 `torch` + `torchaudio`（M1 上约
500MB）。这套只服务**语音转写（ASR）**，而：

- 本包默认 `SPEECH_RECOGNITION_ENABLED=false`；
- 没有 YouTube 字幕的视频才会用到 ASR；
- `vad_processor` 对 `ImportError` 有降级处理（回退固定分片），不装不会崩。

需要转写时再装：

```bash
.venv/bin/pip install -r requirements-macos-asr.txt
```

同时要有一个**真正支持 `/audio/transcriptions`** 的服务填进 `WHISPER_BASE_URL`；
多数纯文本 LLM 网关（如各种 workbuddy/one-api 端点）没有该路由，请求会 405。

---

## 4. 配置要点（M1 上容易踩的）

打开「设置」页逐项配置，或直接编辑 `config/config.json`：

| 项 | 说明 |
|---|---|
| `YOUTUBE_API_KEY` | YouTube Data API v3 密钥，监控必需 |
| `PORT` | 环境变量，默认 5001（`./run.command 8080` 可改） |
| `OPENAI_BASE_URL` / `OPENAI_API_KEY` | 翻译/标签用的 OpenAI 兼容端点 |
| `WHISPER_BASE_URL` | 仅 ASR 用；留空会继承 `OPENAI_BASE_URL` |
| `YOUTUBE_PROXY_URL` | 需要代理时填，例如 `http://127.0.0.1:7890` |
| `BILIBILI_COOKIES_PATH` | 默认 `cookies/bili_cookies.json`，设置页扫码后自动写入 |

**路径都是相对的**，整个目录可以随便搬（例如放进 `~/Applications/Y2A-Auto`），
只要保持目录结构不变。

### 代理
macOS 上常见的是 ClashX / Stash / Surge 的本地端口（7890 等）。在
「设置 → 网络与下载」填入 `http://127.0.0.1:7890` 即可；如果只让 YouTube
流量走代理，保持 `YOUTUBE_PROXY_ENABLED=true` 而其它项留空。

---

## 5. 开机自启（可选，launchd）

```bash
# 把 APP_DIR 换成你的实际路径
APP_DIR="$HOME/Applications/Y2A-Auto"
mkdir -p ~/Library/LaunchAgents
sed "s#__APP_DIR__#$APP_DIR#g" "$APP_DIR/packaging/macos/com.y2a.auto.plist.template" \
  > ~/Library/LaunchAgents/com.y2a.auto.plist
launchctl load ~/Library/LaunchAgents/com.y2a.auto.plist
```

停止 / 卸载：

```bash
launchctl unload ~/Library/LaunchAgents/com.y2a.auto.plist
rm ~/Library/LaunchAgents/com.y2a.auto.plist
```

---

## 6. 数据都在哪

| 路径 | 内容 |
|---|---|
| `config/config.json` | 全部配置（含密钥，**不要提交/分享**） |
| `cookies/` | bilibili / AcFun / YouTube 登录态（等同账号权限） |
| `db/tasks.db` | 任务队列 |
| `db/youtube_monitor.db` | 监控配置与历史 |
| `downloads/` | 下载的视频与字幕 |
| `logs/` | 运行日志 |

备份只需拷 `config/`、`cookies/`、`db/` 三处。

---

## 7. 常见问题

**Q：`./install.command` 提示 Permission denied**
`chmod +x install.command run.command` 后再运行。

**Q：下载报 `Sign in to confirm you're not a bot`**
YouTube 对数据中心 IP 的风控。优先用家宽出口；并把
`cookies/yt_cookies.txt` 更新为浏览器导出的有效 Cookie。

**Q：下载报 `SSL: UNEXPECTED_EOF_WHILE_READING`**
代理节点 TLS 不稳。换节点；本项目内置的「下载前 TLS 探测」会在劣化窗口
等待重探（最多 2 分钟）。

**Q：上传报 `Bilibili登录态无效`**
Cookie 过期。设置 → 账号与登录 → 重新扫码；该页有「登录租约」进度条，
到期前会提醒。

**Q：端口 5001 被系统占用**
`./run.command 5002`。

**Q：想跑测试**
```bash
.venv/bin/python -m unittest discover -s tests -p "test_*.py"
```
