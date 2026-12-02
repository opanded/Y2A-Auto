#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""构建 macOS（Apple Silicon）发布包。

产物：dist/Y2A-Auto-<version>-macos-<arch>.tar.gz

设计取舍
--------
- **打源码，不打二进制**：ffmpeg/node 在 M1 上由 Homebrew 管理并跟随系统更新，
  torch 属可选 ASR 依赖（~500MB）。把它们塞进包只会让每次升级重新分发几百 MB。
- **白名单收集**：只打包运行所需的目录/文件，天然排除 cookies/、db/、
  downloads/、logs/、temp/、.venv/、__pycache__/、ffmpeg/（Windows 二进制）。
- **密钥零泄露**：config/config.json 永不入包，改为从它生成
  config/config.example.json，并把所有 *KEY*/*PASSWORD*/*SECRET* 置空。
- **可执行位**：.command 脚本在 tar 里显式写成 0755，解压即可双击运行。

用法：python tools/build_macos_release.py [--version 1.2.3]
"""
from __future__ import annotations

import argparse
import fnmatch
import json
import os
import shutil
import tarfile
import tempfile
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PKG_NAME = 'Y2A-Auto'

# 运行必需（白名单）
INCLUDE_DIRS = ['modules', 'templates', 'static', 'fonts', 'tests', 'packaging']
INCLUDE_FILES = [
    'app.py', 'requirements.txt', 'requirements-macos.txt', 'requirements-macos-asr.txt',
    'README.md', 'LICENSE', 'SECURITY.md', 'Makefile',
    'Dockerfile', 'Dockerfile.nobuildkit', 'docker-compose.yml', 'docker-compose-build.yml',
]
# 可选的运维工具（排除 Windows/路由器专用脚本）
INCLUDE_TOOLS = ['diagnose_env.py', 'render_subtitle_preview.py', 'bilibili_probe.py']

# 永不打包
EXCLUDE_DIR_NAMES = {
    '.git', '.venv', 'venv', '__pycache__', 'node_modules',
    'cookies', 'db', 'downloads', 'logs', 'temp', 'ffmpeg', 'acfunid', 'dist', '.idea',
}
EXCLUDE_FILE_PATTERNS = [
    '*.pyc', '*.pyo', '*.log', '*.bak', '*.bak-*', '.DS_Store', 'Thumbs.db',
    'run_background.bat', 'start.bat', 'start_y2a.vbs',
    'config.json',            # 真实配置（含密钥）——用 example 代替
    '*.bak-*', '.env', '*.pem', '*.key',
]
# config.json 里必须置空的键（子串匹配，大小写不敏感）
SECRET_KEY_HINTS = ('KEY', 'PASSWORD', 'SECRET', 'TOKEN')


def _ignored_file(path: Path) -> bool:
    name = path.name
    return any(fnmatch.fnmatch(name, pat) for pat in EXCLUDE_FILE_PATTERNS)


def _walk(base: Path):
    for dirpath, dirnames, filenames in os.walk(base):
        dirnames[:] = [d for d in dirnames if d not in EXCLUDE_DIR_NAMES]
        for fn in filenames:
            p = Path(dirpath) / fn
            if _ignored_file(p):
                continue
            yield p


def _copy(src: Path, dst_root: Path, staging: Path) -> None:
    rel = src.relative_to(dst_root)
    target = staging / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, target)


def build_example_config(staging: Path) -> dict:
    """从真实 config.json 生成脱敏模板。返回统计信息。"""
    src = ROOT / 'config' / 'config.json'
    out_dir = staging / 'config'
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / 'config.example.json'

    if not src.exists():
        out.write_text('{}\n', encoding='utf-8')
        return {'source': None, 'blanked': []}

    data = json.loads(src.read_text(encoding='utf-8'))
    blanked = []

    def _strip_url_creds(text: str) -> str:
        """把 http://user:pass@host 里的 user:pass 抹掉（含 | 分隔的多条）。"""
        parts = []
        for part in text.split('|'):
            if '://' in part and '@' in part:
                scheme, _, rest = part.partition('://')
                _, _, host = rest.rpartition('@')
                part = f'{scheme}://***:***@{host}'
            parts.append(part)
        return '|'.join(parts)

    for k, v in list(data.items()):
        upper = k.upper()
        if any(h in upper for h in SECRET_KEY_HINTS) and v:
            data[k] = ''
            blanked.append(k)
            continue
        if isinstance(v, str):
            # URL 里内嵌的账号密码（例：代理 http://user:pass@host:port）
            if '://' in v and '@' in v:
                cleaned = _strip_url_creds(v)
                if cleaned != v:
                    data[k] = cleaned
                    blanked.append(k + '(url-cred)')
                    continue
            # 本地绝对路径不该带出去
            if ':\\' in v or v.startswith('/Users/') or v.startswith('/home/'):
                data[k] = ''
                blanked.append(k)
    data.pop('BACKGROUND_TASK_ID', None)

    out.write_text(json.dumps(data, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    return {'source': str(src), 'blanked': sorted(set(blanked))}


def copy_platform_entry(staging: Path) -> None:
    """把 macOS 的 install/run 脚本放到包根，方便双击。"""
    mac = staging / 'packaging' / 'macos'
    for name in ('install.command', 'run.command'):
        s = mac / name
        if s.exists():
            shutil.copy2(s, staging / name)


def write_meta(staging: Path, version: str, manifest: list[str]) -> None:
    (staging / 'VERSION').write_text(version + '\n', encoding='utf-8')
    info = {
        'name': PKG_NAME,
        'version': version,
        'target': 'macOS Apple Silicon (arm64)',
        'built_at': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
        'built_on': os.name,
        'files': len(manifest),
        'note': '源码包：ffmpeg/node 由 Homebrew 管理，torch 为可选 ASR 依赖。',
    }
    (staging / 'BUILD_INFO.json').write_text(
        json.dumps(info, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    (staging / 'MANIFEST.txt').write_text('\n'.join(manifest) + '\n', encoding='utf-8')


def make_archive(staging: Path, out_path: Path, top_dir: str) -> None:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    if out_path.exists():
        out_path.unlink()

    def _filter(ti: tarfile.TarInfo):
        # 可执行位：脚本 + 目录
        if ti.name.endswith('.command') or ti.isdir():
            ti.mode = 0o755
        elif ti.name.endswith('.py'):
            ti.mode = 0o644
        ti.uid = ti.gid = 0
        ti.uname = ti.gname = ''
        return ti

    with tarfile.open(out_path, 'w:gz', compresslevel=6) as tar:
        tar.add(staging, arcname=top_dir, filter=_filter, recursive=True)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--version', default=time.strftime('%Y.%m.%d'))
    ap.add_argument('--arch', default='arm64', help='发布包标注的架构（默认 arm64）')
    args = ap.parse_args()

    version = args.version
    top_dir = f'{PKG_NAME}-macos-{version}'
    staging = Path(tempfile.mkdtemp(prefix='y2a-macos-pkg-'))
    manifest: list[str] = []

    try:
        # 1) 目录
        for d in INCLUDE_DIRS:
            base = ROOT / d
            if not base.exists():
                print(f'  跳过（不存在）：{d}')
                continue
            for f in _walk(base):
                _copy(f, ROOT, staging)
                manifest.append(str(f.relative_to(ROOT)).replace('\\', '/'))

        # 2) 顶层文件
        for name in INCLUDE_FILES:
            f = ROOT / name
            if f.exists():
                _copy(f, ROOT, staging)
                manifest.append(name)

        # 3) 运维工具（白名单）
        tools_dir = staging / 'tools'
        tools_dir.mkdir(parents=True, exist_ok=True)
        for name in INCLUDE_TOOLS:
            f = ROOT / 'tools' / name
            if f.exists():
                _copy(f, ROOT, staging)
                manifest.append(f'tools/{name}')

        # 4) 监控配置（用户自己的频道配置，无密钥）
        mon_dir = ROOT / 'config' / 'youtube_monitor'
        if mon_dir.exists():
            for f in sorted(mon_dir.glob('*.json')):
                _copy(f, ROOT, staging)
                manifest.append(str(f.relative_to(ROOT)).replace('\\', '/'))

        # 5) 脱敏配置模板
        stats = build_example_config(staging)
        manifest.append('config/config.example.json')

        # 6) 平台入口脚本
        copy_platform_entry(staging)
        manifest += ['install.command', 'run.command']

        # 7) 元信息
        write_meta(staging, version, sorted(set(manifest)))
        manifest += ['VERSION', 'BUILD_INFO.json', 'MANIFEST.txt']

        # 8) 打包
        out = ROOT / 'dist' / f'{PKG_NAME}-{version}-macos-{args.arch}.tar.gz'
        make_archive(staging, out, top_dir)

        size_mb = out.stat().st_size / 1024 / 1024
        print(f'\n构建成功：{out}')
        print(f'  版本    : {version}')
        print(f'  文件数  : {len(set(manifest))}')
        print(f'  体积    : {size_mb:.1f} MB')
        print(f'  已脱敏  : {", ".join(stats["blanked"]) or "（无）"}')
        return 0
    finally:
        shutil.rmtree(staging, ignore_errors=True)


if __name__ == '__main__':
    raise SystemExit(main())
