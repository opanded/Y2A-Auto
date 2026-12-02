"""bilibili 登录租约 + 下载地区回退。

B 站扫码 Cookie 文件不携带过期时间戳（expires=None），"租约"由两条
信息合成：新凭据写入时间（login_at）与远程校验结果（last_ok）。
界面用 login_at + BILI_LEASE_DAYS 画进度条提醒重新赋权。

yt-dlp 的「uploader has not made this video available in your country」
不是视频真下不了：实测日本出口被单独上锁时，韩国/欧美/港台均可用。
任务下载命中该错误后按 GEO_FALLBACK_PROXIES 列表依次经备用地区出口
重试（韩国 17891 → 欧美 17892）。注意备用出口是数据中心 IP 时，
YouTube 可能上机器人墙（连 cookies 也不放行），此时只能如实失败。
"""

import json
import os
import shutil
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from modules.bilibili_auth import (  # noqa: E402
    get_lease_status,
    record_lease_check,
    record_lease_login,
)
from modules.task_manager import _is_geo_blocked_download_failure  # noqa: E402


class LeaseStateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='y2a-lease-')
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.cookie_file = os.path.join(self.tmp, 'bili_cookies.json')
        with open(self.cookie_file, 'w', encoding='utf-8') as f:
            json.dump({'SESSDATA': 'abc', 'bili_jct': 'def', 'DedeUserID': '1'}, f)

    def test_login_then_check_flow(self):
        record_lease_login(self.cookie_file)
        st = get_lease_status(self.cookie_file, 30)
        self.assertEqual(st['level'], 'ok')
        self.assertEqual(st['days_left'], 30.0)

        record_lease_check(self.cookie_file, False, '校验未通过')
        st = get_lease_status(self.cookie_file, 30)
        self.assertEqual(st['level'], 'invalid')
        self.assertIn('校验未通过', st['note'])

        record_lease_check(self.cookie_file, True, '通过')
        st = get_lease_status(self.cookie_file, 30)
        self.assertEqual(st['level'], 'ok')
        self.assertTrue(st['last_ok'])

    def test_login_with_unchanged_cookie_keeps_anchor(self):
        record_lease_login(self.cookie_file)
        first = get_lease_status(self.cookie_file, 30)['login_at']
        time.sleep(1.1)
        record_lease_login(self.cookie_file)
        self.assertEqual(get_lease_status(self.cookie_file, 30)['login_at'], first)

    def test_missing_cookie_file_is_invalid(self):
        st = get_lease_status(os.path.join(self.tmp, 'nope.json'), 30)
        self.assertEqual(st['level'], 'invalid')

    def test_old_login_age_turns_danger(self):
        record_lease_login(self.cookie_file)
        # 把 login_at 改成 29 天前
        path = os.path.join(self.tmp, 'bili_lease.json')
        with open(path, encoding='utf-8') as f:
            state = json.load(f)
        old = time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(time.time() - 29 * 86400))
        state['login_at'] = old
        with open(path, 'w', encoding='utf-8') as f:
            json.dump(state, f)
        st = get_lease_status(self.cookie_file, 30)
        self.assertEqual(st['level'], 'danger')
        self.assertLessEqual(st['days_left'], 1.1)


class GeoFallbackTests(unittest.TestCase):
    def test_country_error_is_geo_blocked(self):
        self.assertTrue(_is_geo_blocked_download_failure(
            'yt-dlp执行错误: ERROR: [youtube] X: The uploader has not made '
            'this video available in your country'))

    def test_other_permanent_failures_are_not_geo(self):
        self.assertFalse(_is_geo_blocked_download_failure('视频不可用或无法访问'))
        self.assertFalse(_is_geo_blocked_download_failure('this video is private'))
        self.assertFalse(_is_geo_blocked_download_failure(''))

    def test_geo_fallback_config_defaults(self):
        with open(os.path.join(ROOT, 'modules', 'config_manager.py'), encoding='utf-8') as f:
            src = f.read()
        self.assertIn('"GEO_FALLBACK_ENABLED": True', src)
        self.assertIn('GEO_FALLBACK_PROXIES', src)
        # 默认值必须是空串：发布包里不能出现任何真实代理地址/凭据，
        # 具体线路由用户在自己的 config.json 里填（| 分隔多条）。
        self.assertIn('"GEO_FALLBACK_PROXIES": ""', src)

    def test_no_proxy_credentials_in_source_defaults(self):
        """源码默认值里不得出现 user:pass@host 形态的代理凭据。

        发布包会整份打包 modules/，默认值里的凭据等于泄露。
        注释里的说明文字（如「填写 http://user:pass@host:port」）不算。
        """
        import re
        with open(os.path.join(ROOT, 'modules', 'config_manager.py'), encoding='utf-8') as f:
            src = f.read()
        pattern = re.compile(r'https?://[^"\s/:]+:[^"\s/@]+@')
        offenders = []
        for idx, line in enumerate(src.split('\n'), 1):
            stripped = line.strip()
            if stripped.startswith('#'):
                continue
            # 去掉行尾注释后再判断，避免把说明文字当成配置
            code_part = stripped.split(' #')[0]
            if pattern.search(code_part):
                offenders.append((idx, code_part[:80]))
        self.assertEqual(offenders, [], f'默认配置里出现代理凭据: {offenders[:3]}')

    def test_download_supports_proxy_override(self):
        with open(os.path.join(ROOT, 'modules', 'youtube_handler.py'), encoding='utf-8') as f:
            src = f.read()
        self.assertIn('proxy_override=None', src)
        self.assertIn('proxy_override or build_proxy_url(config)', src)

    def test_retry_chain_lists_proxies_in_order(self):
        with open(os.path.join(ROOT, 'modules', 'task_manager.py'), encoding='utf-8') as f:
            src = f.read()
        self.assertIn("config.get('GEO_FALLBACK_PROXIES')", src)
        self.assertIn('for geo_proxy in geo_proxies:', src)
        self.assertIn('经备用地区出口重试下载', src)


if __name__ == '__main__':
    unittest.main()
