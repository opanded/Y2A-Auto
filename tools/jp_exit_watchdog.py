#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""路由器出口看门狗：按「日本 → 韩国 → 欧美」分级保出口可用，且绝不落香港/澳门/新加坡。

规则（用户 2026-11-29 指定）：
  1. 优先在日本节点之间切换；
  2. 当前区域连续 3 轮（约 15 分钟）所有候选延迟测试全都不通，才降级到下一区域；
  3. 降级顺序：日本 → 韩国 → 欧美；只要上一级区域恢复健康，立即回升；
  4. 永不选择香港 / 澳门 / 新加坡 等难以使用 AI 的地区节点；
  5. 主出口组（EGRESS_GROUPS）跟随当前区域；Y2A-JP/Y2A-KR 专用组
     （17890=日本 / 17891=韩国，git 推送备用出口）按设计各自钉死本区域
     节点，不在本脚本的漂移管辖范围（Y2A-KR 已于 2026-11-29 由原
     Y2A-HK 香港线弃用改建）。

由 Windows 计划任务 Y2A-JP-Exit-Watchdog 每 5 分钟调度一次；
全部正常时零写入、零连接打断。状态（当前区域/连续失败计数）存
logs/jp_exit_state.json，跨运行累计"连续多轮全不通"。
"""
import json
import logging
import os
import re
import urllib.parse
import urllib.request

BASE = 'http://192.168.8.1:9090'
SECRET = 'gW4c2gij'
HDR = {'Authorization': f'Bearer {SECRET}'}

# 区域分级：priority 从高到低；候选按节点名关键字动态匹配订阅
TIERS = [
    ('JP',   re.compile(r'日本')),
    ('KR',   re.compile(r'韩国|首尔|KR')),
    ('EUUS', re.compile(r'欧美|美国|英国|德国|法国|荷兰|波兰|瑞典|西班牙|意大利|加拿大|土耳其|'
                        r'洛杉矶|圣何塞|西雅图|纽约|芝加哥|伦敦|法兰克福|阿姆斯特丹|都柏林')),
]
# 无论何时都不允许的地区（用户点名 + 同类难用 AI 的地区）
BANNED = re.compile(r'香港|澳门|新加坡|狮城|HK|MO\b')
# 不归本脚本管的组：专用 HK 备用出口、直连/拦截组、GLOBAL
SKIP_GROUPS = {'Y2A-KR', 'Y2A-JP', '🎯 全球直连', '🍃 应用净化', '🛑 全球拦截', 'GLOBAL'}

EGRESS_GROUPS = [
    '🚀 节点选择', '🌍 国外媒体', '🐟 漏网之鱼', '💬 Ai平台',
    '📢 谷歌FCM', '📲 电报信息', '🍎 苹果服务', 'Ⓜ️ 微软服务',
]
FAIL_THRESHOLD = 3          # 连续 N 轮全不通才降级
STATE_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                          'logs', 'jp_exit_state.json')


def setup_logger():
    log_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'logs')
    os.makedirs(log_dir, exist_ok=True)
    from logging.handlers import RotatingFileHandler
    handler = RotatingFileHandler(os.path.join(log_dir, 'jp_exit_watchdog.log'),
                                  maxBytes=512 * 1024, backupCount=2, encoding='utf-8')
    handler.setFormatter(logging.Formatter('%(asctime)s %(levelname)s %(message)s'))
    log = logging.getLogger('jp-exit-watchdog')
    log.addHandler(handler)
    log.setLevel(logging.INFO)
    return log


def api(path, payload=None):
    req = urllib.request.Request(
        BASE + path,
        headers=HDR,
        data=json.dumps(payload).encode('utf-8') if payload is not None else None,
        method='PUT' if payload is not None else 'GET')
    with urllib.request.urlopen(req, timeout=15) as r:
        body = r.read().decode('utf-8')
        return json.loads(body) if body and r.status != 204 else {}


def flush_connections():
    req = urllib.request.Request(BASE + '/connections', headers=HDR, method='DELETE')
    urllib.request.urlopen(req, timeout=10)


def delay(node, timeout_ms=4000):
    q = urllib.parse.quote(node)
    try:
        return api(f'/proxies/{q}/delay?timeout={timeout_ms}&url=http://www.gstatic.com/generate_204').get('delay')
    except Exception:
        return None


def load_state():
    try:
        with open(STATE_PATH, encoding='utf-8') as f:
            return json.load(f)
    except Exception:
        return {'tier': 'JP', 'fail_streak': 0}


def save_state(state):
    tmp = STATE_PATH + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(state, f, ensure_ascii=False)
    os.replace(tmp, STATE_PATH)


def tier_candidates(tier, all_nodes):
    """当前区域的健康候选在 delay 之后才知道；这里先给出该区域的全部节点名。"""
    pattern = next(p for t, p in TIERS if t == tier)
    return [n for n in all_nodes if pattern.search(n) and not BANNED.search(n)]


def test_tier(candidates):
    """测全部候选，返回 {node: delay or None}。"""
    return {c: delay(c) for c in candidates}


def decide(state, all_nodes, test_fn):
    """纯决策函数，方便自测。返回 (target_node or None, new_state, actions, log)。

    每轮都从优先级最高的区域（日本）开始扫描，取第一个有健康候选的区域
    作为目标 —— 高级区域恢复即自动回升；当前区域全死则计连败，达到
    FAIL_THRESHOLD 才降级到下一个区域。
    actions: [(group, node)] 需要执行的切换列表。
    """
    state = dict(state)
    state.setdefault('tier', 'JP')
    state.setdefault('fail_streak', 0)
    actions = []
    log = []

    tier_order = [t for t, _ in TIERS]
    tier = state['tier'] if state['tier'] in tier_order else 'JP'

    # 从日本开始按优先级扫：第一个有健康候选的区域即目标
    chosen_tier = chosen_node = None
    for t in tier_order:
        results = test_fn(tier_candidates(t, all_nodes))
        healthy = sorted(((n, d) for n, d in results.items() if d is not None),
                         key=lambda x: x[1])
        for n, d in results.items():
            if d is None:
                log.append(f'{t} 候选 {n}: 不通')
        if healthy:
            chosen_tier, chosen_node = t, healthy[0][0]
            log.append(f'{t} 健康: ' + ', '.join(f'{n}({d}ms)' for n, d in healthy))
            break
        log.append(f'{t} 全部候选不通')

    if chosen_tier is None:
        log.append('所有区域均无健康候选，保持现状')
        return None, state, actions, log

    idx_chosen = tier_order.index(chosen_tier)
    idx_current = tier_order.index(tier)

    if chosen_tier == tier:
        # 本区域有健康候选：连败清零；节点选择交给漂移检查
        state['fail_streak'] = 0
        return chosen_node, state, actions, log

    if idx_chosen < idx_current:
        # 高级区域恢复：立即回升（日本优先）
        log.append(f'区域回升 {tier} -> {chosen_tier}，出口 {chosen_node}')
        state['tier'] = chosen_tier
        state['fail_streak'] = 0
        for g in EGRESS_GROUPS:
            actions.append((g, chosen_node))
        return chosen_node, state, actions, log

    # 目标区域在当前区域之下 = 当前区域全死：计连败，达阈值才降级
    state['fail_streak'] = state.get('fail_streak', 0) + 1
    if state['fail_streak'] < FAIL_THRESHOLD:
        log.append(f'{tier} 全死，连败 {state["fail_streak"]}/{FAIL_THRESHOLD}，暂不降级')
        return None, state, actions, log
    log.append(f'区域降级 {tier} -> {chosen_tier}，出口 {chosen_node}')
    state['tier'] = chosen_tier
    state['fail_streak'] = 0
    for g in EGRESS_GROUPS:
        actions.append((g, chosen_node))
    return chosen_node, state, actions, log


def main(selftest=False):
    log = setup_logger()

    if selftest:
        ok = selftest_run()
        log.info(f'自测 {"通过" if ok else "失败"}')
        print('SELFTEST', 'OK' if ok else 'FAIL')
        return

    try:
        proxies = api('/proxies')['proxies']
    except Exception as e:
        log.warning(f'Clash API 不可达: {e}')
        return

    all_nodes = [k for k, v in proxies.items()
                 if v.get('type') not in ('Selector', 'URLTest', 'Fallback',
                                          'LoadBalance', 'Direct', 'Reject')
                 and k not in ('DIRECT', 'REJECT', 'GLOBAL', 'COMPATIBLE', 'PASS',
                               'PASS-RULE', 'REJECT-DROP')]

    state = load_state()
    node, new_state, actions, loglines = decide(state, all_nodes, test_tier)
    for line in loglines:
        log.info(line)

    # 当前各组选中值（用于漂移判断）
    egress_now = {g: proxies[g].get('now', '') for g in EGRESS_GROUPS}
    if node is None:
        for line in loglines[-1:]:
            pass
        return

    tier = new_state['tier']
    tier_pattern = next(p for t, p in TIERS if t == tier)

    # 组装切换清单：主出口组当前选中不在目标区域内 → 切；
    # 已在目标区域内且是健康节点 → 尊重现状（不覆盖手工选择）。
    for g in EGRESS_GROUPS:
        now = egress_now[g]
        if now == node:
            continue
        in_region = tier_pattern.search(now) and not BANNED.search(now)
        if in_region:
            continue  # 同区域的手动/既有选择，不动
        actions.append((g, node))

    if not actions:
        log.info(f'正常：tier={tier} 出口={node}，无漂移')
        save_state(new_state)
        return

    for g, n in actions:
        try:
            api(f'/proxies/{urllib.parse.quote(g)}', {'name': n})
            log.warning(f'{g}: {egress_now[g]} -> {n}')
        except Exception as e:
            log.error(f'{g}: 切换失败 {e}')
    flush_connections()
    save_state(new_state)


def selftest_run():
    """离线决策自测：不碰真实 API。"""
    nodes = ['日本A 隧道 1.2x', '日本98 CDN隧道 1.3x',
             'PRO 韩国02 | 4x', '韩国01 隧道 | 1.3x',
             'PRO 美国01 2x', '德国01 CDN隧道 | 1.2x',
             '香港HKBGP01 隧道 1.2x', 'PRO 新加坡03 | 4x']
    all_nodes = nodes
    ok = True

    def make_test(health):
        def test_fn(candidates):
            return {c: (200 if c in health else None) for c in candidates}
        return test_fn

    # 1) JP 健康：选 JP 最快节点，无动作
    st = {'tier': 'JP', 'fail_streak': 0}
    node, st2, acts, logl = decide(dict(st), all_nodes, make_test({'日本A 隧道 1.2x'}))
    ok &= node == '日本A 隧道 1.2x' and st2['tier'] == 'JP' and not acts

    # 2) JP 全死且其它区域也全死：无处可切，保持现状
    st = {'tier': 'JP', 'fail_streak': 0}
    node, st2, acts, logl = decide(dict(st), all_nodes, make_test(set()))
    ok &= node is None and st2['tier'] == 'JP' and not acts

    # 2b) JP 全死但韩国活着：计连败一次，未达阈值不降级
    st = {'tier': 'JP', 'fail_streak': 0}
    node, st2, acts, logl = decide(dict(st), all_nodes, make_test({'PRO 韩国02 | 4x'}))
    ok &= node is None and st2['fail_streak'] == 1 and not acts and st2['tier'] == 'JP'

    # 3) JP 全死达到阈值：降级韩国，选韩国健康节点，8 组切换
    st = {'tier': 'JP', 'fail_streak': FAIL_THRESHOLD - 1}
    node, st2, acts, logl = decide(dict(st), all_nodes, make_test({'PRO 韩国02 | 4x'}))
    groups = [g for g, n in acts]
    ok &= st2['tier'] == 'KR' and node == 'PRO 韩国02 | 4x' and len(groups) == len(EGRESS_GROUPS)

    # 4) 韩国也全死达到阈值：降级欧美；绝不选香港/新加坡
    st = {'tier': 'KR', 'fail_streak': FAIL_THRESHOLD - 1}
    node, st2, acts, logl = decide(dict(st), all_nodes, make_test({'PRO 美国01 2x'}))
    ok &= st2['tier'] == 'EUUS' and node == 'PRO 美国01 2x'
    ok &= all(('香港' not in n and '新加坡' not in n) for g, n in acts)

    # 5) EUUS 期间日本恢复：立即回升日本
    st = {'tier': 'EUUS', 'fail_streak': 0}
    node, st2, acts, logl = decide(dict(st), all_nodes, make_test({'日本A 隧道 1.2x'}))
    ok &= st2['tier'] == 'JP' and node == '日本A 隧道 1.2x' and len(acts) == len(EGRESS_GROUPS)

    # 6) 漂移防护：出口被人改到香港（BANNED），JP 健康时钉回
    st = {'tier': 'JP', 'fail_streak': 0}
    node, st2, acts, logl = decide(dict(st), all_nodes, make_test({'日本A 隧道 1.2x', '香港HKBGP01 隧道 1.2x'}))
    ok &= node == '日本A 隧道 1.2x' and st2['tier'] == 'JP'

    return bool(ok)


if __name__ == '__main__':
    import sys
    main(selftest='--selftest' in sys.argv)
