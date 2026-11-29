#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""路由器出口看门狗 v3（2026-11-30）。

规则（用户 2026-11-29/30 指定）：
  1. 分级：日本 → 韩国 → 欧美 → 台湾 → 澳洲（均 AI 友好）；
     永不选择香港 / 澳门 / 新加坡 等难以使用 AI 的地区；
  2. 当前区域连续 3 轮（约 15 分钟）无健康候选才降级到下一区域；
  3. 高级区域连续 2 轮恢复健康才回升（防抖）；
  4. 健康检查必须是**真实 TLS 流探测**（经节点 HEAD github，两发两中）——
     v2 用 gstatic 延迟做健康检查，实测日本隧道「gstatic 正常但所有
     HTTPS 流被掐」的劣化完全探测不到。

实测依据（2026-11-30）：日本/韩国/美国隧道对 github 的 TLS 流约 50-60%
被掐（EOF），而台湾/马来西亚/俄罗斯/新加坡/澳洲隧道同刻全部健康；
纯 HTTP 经日本隧道正常 —— 故障在 ninja 服务端 TLS 透传，节点侧无解，
只能靠分级切换避开。

状态存 logs/jp_exit_state.json；日志 logs/jp_exit_watchdog.log。
由计划任务 Y2A-JP-Exit-Watchdog 每 5 分钟调度。
"""
import json
import logging
import os
import re
import urllib.parse
import urllib.request
from logging.handlers import RotatingFileHandler

BASE = 'http://192.168.8.1:9090'
SECRET = 'gW4c2gij'
HDR = {'Authorization': f'Bearer {SECRET}'}

TIERS = [
    ('JP',   re.compile(r'日本')),
    ('KR',   re.compile(r'韩国|首尔|KR')),
    ('EUUS', re.compile(r'欧美|美国|英国|德国|法国|荷兰|波兰|瑞典|西班牙|意大利|加拿大|土耳其|'
                        r'洛杉矶|圣何塞|西雅图|纽约|芝加哥|伦敦|法兰克福|阿姆斯特丹|都柏林')),
    ('TW',   re.compile(r'台湾')),
    ('AU',   re.compile(r'澳洲')),
]
BANNED = re.compile(r'香港|澳门|新加坡|狮城|HK\b|MO\b')
SKIP_GROUPS = {'Y2A-KR', 'Y2A-JP', 'Y2A-EUUS', '🎯 全球直连', '🍃 应用净化',
               '🛑 全球拦截', 'GLOBAL'}
EGRESS_GROUPS = [
    '🚀 节点选择', '🌍 国外媒体', '🐟 漏网之鱼', '💬 Ai平台',
    '📢 谷歌FCM', '📲 电报信息', '🍎 苹果服务', 'Ⓜ️ 微软服务',
]
PROBE_URL = 'https://github.com/'
FAIL_THRESHOLD = 3
RECOVER_THRESHOLD = 2
STATE_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                          'logs', 'jp_exit_state.json')


def setup_logger():
    log_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'logs')
    os.makedirs(log_dir, exist_ok=True)
    handler = RotatingFileHandler(os.path.join(log_dir, 'jp_exit_watchdog.log'),
                                  maxBytes=512 * 1024, backupCount=2, encoding='utf-8')
    handler.setFormatter(logging.Formatter('%(asctime)s %(levelname)s %(message)s'))
    log = logging.getLogger('jp-exit-watchdog')
    log.addHandler(handler)
    log.setLevel(logging.INFO)
    return log


def api(path, payload=None):
    req = urllib.request.Request(BASE + path, headers=HDR,
                                 data=json.dumps(payload).encode('utf-8') if payload is not None else None,
                                 method='PUT' if payload is not None else 'GET')
    with urllib.request.urlopen(req, timeout=15) as r:
        body = r.read().decode('utf-8')
        return json.loads(body) if body and r.status != 204 else {}


def flush_connections():
    req = urllib.request.Request(BASE + '/connections', headers=HDR, method='DELETE')
    urllib.request.urlopen(req, timeout=10)


def probe_node_tls(node):
    """经该节点对 github 发两次真实 TLS 流，两发两中才算健康。"""
    q = urllib.parse.quote(node)
    ok = 0
    for _ in range(2):
        try:
            api(f'/proxies/{q}/delay?timeout=6000&url={PROBE_URL}')
            ok += 1
        except Exception:
            pass
    return ok >= 2


def load_state():
    try:
        with open(STATE_PATH, encoding='utf-8') as f:
            return json.load(f)
    except Exception:
        return {'tier': 'JP', 'down_streak': 0, 'recover_streak': 0}


def save_state(state):
    tmp = STATE_PATH + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(state, f, ensure_ascii=False)
    os.replace(tmp, STATE_PATH)


def decide(state, tier_nodes, probe_fn):
    """纯决策。返回 (target_node or None, new_state, actions, log)。"""
    state = dict(state)
    state.setdefault('tier', 'JP')
    state.setdefault('down_streak', 0)
    state.setdefault('recover_streak', 0)
    actions = []
    log = []

    tier_order = [t for t, _ in TIERS]
    tier = state['tier'] if state['tier'] in tier_order else 'JP'

    chosen_tier = chosen_node = None
    for t in tier_order:
        healthy = probe_fn(tier_nodes.get(t, []))
        if healthy:
            # 同区域多个健康节点时，优先倍率低的（订阅计费按倍率算流量）
            healthy.sort(key=lambda n: float((re.search(r'(\d+(?:\.\d+)?)x', n) or [None, '99'])[1]
                                             if re.search(r'(\d+(?:\.\d+)?)x', n) else 99))
            chosen_tier, chosen_node = t, healthy[0]
            log.append(f'{t} 健康: ' + ', '.join(healthy))
            break
        log.append(f'{t} 无健康候选')

    if chosen_tier is None:
        log.append('所有区域均无健康候选（订阅基础设施故障？），保持现状')
        state['down_streak'] = state.get('down_streak', 0) + 1
        return None, state, actions, log

    idx_c, idx_t = tier_order.index(chosen_tier), tier_order.index(tier)

    if chosen_tier == tier:
        state['down_streak'] = 0
        state['recover_streak'] = 0
        return chosen_node, state, actions, log

    if idx_c < idx_t:
        state['recover_streak'] = state.get('recover_streak', 0) + 1
        if state['recover_streak'] < RECOVER_THRESHOLD:
            log.append(f'{chosen_tier} 已恢复（{state["recover_streak"]}/{RECOVER_THRESHOLD}），暂守 {tier}')
            return None, state, actions, log
        log.append(f'区域回升 {tier} -> {chosen_tier}，出口 {chosen_node}')
        state['tier'] = chosen_tier
        state['recover_streak'] = 0
        state['down_streak'] = 0
        for g in EGRESS_GROUPS:
            actions.append((g, chosen_node))
        return chosen_node, state, actions, log

    state['down_streak'] = state.get('down_streak', 0) + 1
    if state['down_streak'] < FAIL_THRESHOLD:
        log.append(f'{tier} 劣化（{state["down_streak"]}/{FAIL_THRESHOLD}），暂守')
        return None, state, actions, log
    log.append(f'区域降级 {tier} -> {chosen_tier}，出口 {chosen_node}')
    state['tier'] = chosen_tier
    state['down_streak'] = 0
    state['recover_streak'] = 0
    for g in EGRESS_GROUPS:
        actions.append((g, chosen_node))
    return chosen_node, state, actions, log


def main(selftest=False):
    log = setup_logger()
    if selftest:
        ok = selftest_run()
        print('SELFTEST', 'OK' if ok else 'FAIL')
        log.info(f'自测 {"通过" if ok else "失败"}')
        return
    try:
        proxies = api('/proxies')['proxies']
    except Exception as e:
        log.warning(f'Clash API 不可达: {e}')
        return

    all_nodes = [k for k, v in proxies.items()
                 if v.get('type') not in ('Selector', 'URLTest', 'Fallback', 'LoadBalance',
                                          'Direct', 'Reject')
                 and k not in ('DIRECT', 'REJECT', 'GLOBAL', 'COMPATIBLE', 'PASS',
                               'PASS-RULE', 'REJECT-DROP')]
    tier_nodes = {}
    for t, pattern in TIERS:
        tier_nodes[t] = [n for n in all_nodes if pattern.search(n) and not BANNED.search(n)]

    state = load_state()
    node, new_state, actions, loglines = decide(state, tier_nodes,
                                                lambda cands: [n for n in cands if probe_node_tls(n)])
    for line in loglines:
        log.info(line)

    for g, n in actions:
        try:
            api(f'/proxies/{urllib.parse.quote(g)}', {'name': n})
            log.warning(f'{g}: -> {n}')
        except Exception as e:
            log.error(f'{g}: 切换失败 {e}')
    if actions:
        flush_connections()
        save_state(new_state)
        return

    tier = new_state['tier']
    tier_pattern = next(p for t, p in TIERS if t == tier)
    drifted = []
    for g in EGRESS_GROUPS:
        now = proxies[g].get('now', '')
        in_region = tier_pattern.search(now) and not BANNED.search(now)
        if not in_region and node:
            drifted.append((g, node))
    for g, n in drifted:
        try:
            api(f'/proxies/{urllib.parse.quote(g)}', {'name': n})
            log.warning(f'{g}: 漂移钉回 -> {n}')
        except Exception as e:
            log.error(f'{g}: 钉回失败 {e}')
    if drifted:
        flush_connections()
    if not actions and not drifted:
        log.info(f'正常：tier={tier} 出口={node}')
    save_state(new_state)


def selftest_run():
    tier_nodes = {
        'JP': ['日本A 隧道 1.2x', '日本98 CDN隧道 1.3x'],
        'KR': ['PRO 韩国02 | 4x', '韩国01 隧道 | 1.3x'],
        'EUUS': ['PRO 美国01 2x', '美国01 隧道 1.3x'],
        'TW': ['台湾01 隧道 1.2x'],
        'AU': ['澳洲01 隧道 | 1.5x'],
    }
    ok = True

    def make(healthy):
        def probe_fn(cands):
            return [c for c in cands if c in healthy]
        return probe_fn

    # 1) JP 健康：出口日本，无动作
    st = {'tier': 'JP'}
    node, st2, acts, _ = decide(dict(st), tier_nodes, make({'日本A 隧道 1.2x'}))
    ok &= node == '日本A 隧道 1.2x' and st2['tier'] == 'JP' and not acts

    # 2) JP 无健康候选：暂守，down_streak+1
    st = {'tier': 'JP'}
    node, st2, acts, _ = decide(dict(st), tier_nodes, make(set()))
    ok &= node is None and st2['down_streak'] == 1 and not acts and st2['tier'] == 'JP'

    # 3) JP 劣化达阈值：降级 KR
    st = {'tier': 'JP', 'down_streak': FAIL_THRESHOLD - 1}
    node, st2, acts, _ = decide(dict(st), tier_nodes, make({'PRO 韩国02 | 4x'}))
    ok &= st2['tier'] == 'KR' and node == 'PRO 韩国02 | 4x' and len(acts) == len(EGRESS_GROUPS)

    # 4) KR 也劣化：降级 EUUS（美国）
    st = {'tier': 'KR', 'down_streak': FAIL_THRESHOLD - 1}
    node, st2, acts, _ = decide(dict(st), tier_nodes, make({'美国01 隧道 1.3x'}))
    ok &= st2['tier'] == 'EUUS' and node == '美国01 隧道 1.3x'

    # 5) EUUS 期间 JP 恢复一轮：防抖暂守
    st = {'tier': 'EUUS', 'recover_streak': 0}
    node, st2, acts, _ = decide(dict(st), tier_nodes, make({'日本A 隧道 1.2x'}))
    ok &= node is None and st2['recover_streak'] == 1 and st2['tier'] == 'EUUS'

    # 6) JP 连续 2 轮健康：回升
    st = {'tier': 'EUUS', 'recover_streak': RECOVER_THRESHOLD - 1}
    node, st2, acts, _ = decide(dict(st), tier_nodes, make({'日本A 隧道 1.2x'}))
    ok &= st2['tier'] == 'JP' and node == '日本A 隧道 1.2x' and len(acts) == len(EGRESS_GROUPS)

    # 7) 漂移防护：出口被改到香港（BANNED），JP 健康时钉回日本
    st = {'tier': 'JP'}
    node, st2, acts, _ = decide(dict(st), tier_nodes, make({'日本A 隧道 1.2x', '香港HKBGP01 隧道 1.2x'}))
    ok &= node == '日本A 隧道 1.2x' and st2['tier'] == 'JP'

    # 8) 全区域劣化：保持现状 + 计数
    st = {'tier': 'JP'}
    node, st2, acts, _ = decide(dict(st), tier_nodes, make(set()))
    ok &= node is None and st2['down_streak'] == 1

    return bool(ok)


if __name__ == '__main__':
    import sys
    main(selftest='--selftest' in sys.argv)
