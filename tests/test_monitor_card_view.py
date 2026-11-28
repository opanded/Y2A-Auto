"""监控卡片视图：集合（group_name）与手动排序（sort_order）。

背景
----
监控页配置卡片以前固定按 created_time 倒序排列，卡片之间既不能
归组也不能调序；12+ 个配置时只能从上往下扫。现在：

  - monitor_configs 增加 group_name（自定义集合标签）与 sort_order
    （手动排序号）两列，由卡片拖拽 / 集合菜单经专门接口维护；
  - 编辑表单不含这两个字段，update_monitor_config 必须沿用旧值，
    否则每保存一次配置就把集合和排序抹掉（本文件锁住这一点）；
  - 迁移铺底按 created_time 倒序（最新=1），保持迁移前的可见顺序。

用临时 SQLite 库直测（绕开 __init__ 的 API/调度器初始化）。
"""

import os
import shutil
import sqlite3
import tempfile
import unittest

from modules.youtube_monitor import YouTubeMonitor


def _make_monitor(self):
    tmp = tempfile.mkdtemp(prefix='y2a-mon-view-')
    self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
    monitor = YouTubeMonitor.__new__(YouTubeMonitor)
    monitor.api_key = None
    monitor.youtube = None
    monitor.youtube_http = None
    monitor.scheduler = None
    monitor._last_fetch_had_errors = False
    monitor._api_proxy_enabled = False
    monitor._last_api_init_error = None
    monitor._last_fetch_quota_skipped = False
    monitor._quota_depleted_day = None
    monitor._quota_tables_ready = False
    monitor.db_path = os.path.join(tmp, 'youtube_monitor.db')
    monitor._init_database()
    # _init_database 对空库会从 config/youtube_monitor/ 恢复全部配置文件
    # （共享真实配置目录），测试要的是干净库，恢复完统一清掉。
    conn = sqlite3.connect(monitor.db_path)
    try:
        conn.execute('DELETE FROM monitor_configs')
        conn.execute("DELETE FROM sqlite_sequence WHERE name = 'monitor_configs'")
        conn.commit()
    finally:
        conn.close()
    return monitor


def _insert_config(monitor, name, created_time, **extra):
    conn = sqlite3.connect(monitor.db_path)
    try:
        cols = ['name', 'created_time']
        vals = [name, created_time]
        for k, v in extra.items():
            cols.append(k)
            vals.append(v)
        conn.execute(
            f"INSERT INTO monitor_configs ({', '.join(cols)}) "
            f"VALUES ({', '.join('?' for _ in cols)})",
            vals,
        )
        conn.commit()
        return conn.execute('SELECT last_insert_rowid()').fetchone()[0]
    finally:
        conn.close()


class MigrationSeedingTests(unittest.TestCase):
    """迁移铺底跑在「已有数据的老库」上，用老结构建表再触发迁移。"""

    def setUp(self):
        tmp = tempfile.mkdtemp(prefix='y2a-mon-seed-')
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        self.monitor = YouTubeMonitor.__new__(YouTubeMonitor)
        self.monitor.api_key = None
        self.monitor.youtube = None
        self.monitor.youtube_http = None
        self.monitor.scheduler = None
        self.monitor._last_fetch_had_errors = False
        self.monitor._api_proxy_enabled = False
        self.monitor._last_api_init_error = None
        self.monitor._last_fetch_quota_skipped = False
        self.monitor._quota_depleted_day = None
        self.monitor._quota_tables_ready = False
        self.monitor.db_path = os.path.join(tmp, 'youtube_monitor.db')

        # 老库形态：没有 group_name / sort_order 列
        conn = sqlite3.connect(self.monitor.db_path)
        try:
            conn.execute('''
                CREATE TABLE monitor_configs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL,
                    enabled BOOLEAN DEFAULT 1,
                    created_time TEXT DEFAULT CURRENT_TIMESTAMP,
                    updated_time TEXT DEFAULT CURRENT_TIMESTAMP
                )
            ''')
            for day, name in ((1, '早'), (15, '中'), (28, '晚')):
                conn.execute(
                    'INSERT INTO monitor_configs (name, created_time) VALUES (?, ?)',
                    (name, f'2026-11-{day:02d} 08:00:00'),
                )
            conn.commit()
        finally:
            conn.close()

        # 触发迁移：ALTER 补列 + 按 created_time 倒序铺底
        self.monitor._init_database()

    def test_columns_exist(self):
        conn = sqlite3.connect(self.monitor.db_path)
        try:
            names = {r[1] for r in conn.execute('PRAGMA table_info(monitor_configs)')}
        finally:
            conn.close()
        self.assertIn('group_name', names)
        self.assertIn('sort_order', names)

    def test_seed_order_matches_previous_visible_order(self):
        """迁移铺底 = created_time 倒序（最新在前），与旧页面一致。"""
        configs = self.monitor.get_monitor_configs()
        self.assertEqual([c['name'] for c in configs], ['晚', '中', '早'])


class SetGroupTests(unittest.TestCase):
    def setUp(self):
        self.monitor = _make_monitor(self)
        self.cid = _insert_config(self.monitor, 'SHAFT-物语系列', '2026-11-20 08:00:00')

    def test_assign_and_clear_group(self):
        saved = self.monitor.set_config_group(self.cid, 'SHAFT 系列')
        self.assertEqual(saved, 'SHAFT 系列')
        self.assertEqual(
            self.monitor.get_monitor_config(self.cid)['group_name'], 'SHAFT 系列')

        saved = self.monitor.set_config_group(self.cid, '')
        self.assertEqual(saved, '')
        self.assertEqual(
            self.monitor.get_monitor_config(self.cid)['group_name'], '')

    def test_name_is_trimmed_and_capped(self):
        saved = self.monitor.set_config_group(self.cid, '  ' + '长' * 60 + ' ')
        self.assertEqual(len(saved), 50)
        self.assertEqual(saved, '长' * 50)
        self.assertFalse(saved.startswith(' '))
        self.assertFalse(saved.endswith(' '))


class SetOrderTests(unittest.TestCase):
    def setUp(self):
        self.monitor = _make_monitor(self)
        self.ids = [
            _insert_config(self.monitor, name, f'2026-11-{day:02d} 08:00:00')
            for day, name in ((1, 'A'), (2, 'B'), (3, 'C'), (4, 'D'))
        ]

    def _order(self):
        return [c['id'] for c in self.monitor.get_monitor_configs()]

    def test_reorder_moves_listed_first_rest_appended(self):
        """未列出的 D 排到已列出三个之后，不丢也不占前位。"""
        self.monitor.set_config_order([self.ids[2], self.ids[0]])
        self.assertEqual(self._order(), [self.ids[2], self.ids[0], self.ids[1], self.ids[3]])

    def test_full_reverse(self):
        order = list(reversed(self.ids))
        self.monitor.set_config_order(order)
        self.assertEqual(self._order(), order)

    def test_invalid_and_duplicate_ids_ignored(self):
        self.monitor.set_config_order([self.ids[1], self.ids[1], 'x', None, -5, 0])
        # 只有 B 被提前；A/C/D 按原相对顺序跟在后面
        self.assertEqual(self._order(), [self.ids[1], self.ids[0], self.ids[2], self.ids[3]])

    def test_empty_call_is_noop(self):
        before = self._order()
        self.assertEqual(self.monitor.set_config_order([]), 0)
        self.assertEqual(self._order(), before)


class EditPreservesViewFieldsTests(unittest.TestCase):
    """编辑表单不传 group_name/sort_order，保存后必须原样保留。"""

    def setUp(self):
        self.monitor = _make_monitor(self)
        self.cid = _insert_config(
            self.monitor, 'SHAFT-FateEXTRA', '2026-11-22 08:00:00',
            group_name='SHAFT 系列', sort_order=7)
        self.monitor._save_config_to_file = lambda *a, **k: None
        self.monitor._update_schedule = lambda *a, **k: None

    def _edit(self):
        self.monitor.update_monitor_config(self.cid, {'name': 'SHAFT-FateEXTRA'})

    def test_group_and_order_survive_edit(self):
        self._edit()
        cfg = self.monitor.get_monitor_config(self.cid)
        self.assertEqual(cfg['group_name'], 'SHAFT 系列')
        self.assertEqual(cfg['sort_order'], 7)

    def test_enabled_flag_toggle_does_not_touch_group(self):
        conn = sqlite3.connect(self.monitor.db_path)
        conn.execute('UPDATE monitor_configs SET enabled = 0 WHERE id = ?', (self.cid,))
        conn.commit()
        conn.close()
        self._edit()
        cfg = self.monitor.get_monitor_config(self.cid)
        self.assertEqual(cfg['group_name'], 'SHAFT 系列')
        self.assertEqual(cfg['sort_order'], 7)


class TemplateWiringTests(unittest.TestCase):
    """页面必须接上这套视图：工具栏、卡片数据、两个接口。"""

    @classmethod
    def setUpClass(cls):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(root, 'templates', 'youtube_monitor.html'), encoding='utf-8') as fh:
            cls.tpl = fh.read()
        with open(os.path.join(root, 'app.py'), encoding='utf-8') as fh:
            cls.app_src = fh.read()

    def test_toolbar_and_sections_present(self):
        for marker in ('monitorToolbar', 'monitorSearch', 'monitorSort',
                       'monitorGroupBy', 'monitorSections', 'monitorConfigGrid'):
            self.assertIn(marker, self.tpl)

    def test_cards_carry_view_data(self):
        for attr in ('data-config-id', 'data-enabled', 'data-type',
                     'data-group', 'data-last-run', 'data-processed'):
            self.assertIn(attr, self.tpl)

    def test_group_menu_button_and_pop(self):
        self.assertIn('data-group-menu', self.tpl)
        self.assertIn('groupPop', self.tpl)

    def test_js_calls_both_endpoints(self):
        self.assertIn("'/youtube_monitor/set_group'", self.tpl)
        self.assertIn("'/youtube_monitor/reorder'", self.tpl)

    def test_routes_registered_json_only(self):
        self.assertIn("def youtube_monitor_reorder():", self.app_src)
        self.assertIn("def youtube_monitor_set_group():", self.app_src)
        self.assertIn("'order 必须是配置 ID 数组'", self.app_src)


if __name__ == '__main__':
    unittest.main()
