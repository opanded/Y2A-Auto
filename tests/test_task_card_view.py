"""任务列表卡片视图：集合（group_name）与手动排序（sort_order）。

与监控页同款能力，但任务列表是分页的，排序语义不同：

  - 监控页拖一次就提交「整表新顺序」；
  - 任务页拖拽发生在当前页（20 条）内，若把「这 20 条的新顺序」直接
    当成全局顺序写入，第 2 页拖一下就会把整页顶到全局最前面。
    所以 set_task_order 做**窗口内置换**：只置换这些任务现有的
    排序号槽位，其它任务一概不动。

用临时 SQLite 库直测（patch DB_PATH）。
"""

import pathlib
import sqlite3
import tempfile
import unittest
from unittest import mock

from modules import task_manager as tm

ROOT = pathlib.Path(__file__).resolve().parents[1]

SCHEMA = '''
    CREATE TABLE tasks (
        id TEXT PRIMARY KEY,
        name TEXT,
        status TEXT,
        video_title_original TEXT,
        video_title_translated TEXT,
        created_at TEXT,
        updated_at TEXT,
        group_name TEXT DEFAULT '',
        sort_order INTEGER
    )
'''


class TempTasksDbMixin:
    def _make_db(self):
        tmp = tempfile.mkdtemp(prefix='y2a-tasks-view-')
        self.addCleanup(__import__('shutil').rmtree, tmp, ignore_errors=True)
        path = pathlib.Path(tmp) / 'tasks.db'
        conn = sqlite3.connect(path)
        conn.execute(SCHEMA)
        conn.commit()
        conn.close()
        patcher = mock.patch.object(tm, 'DB_PATH', str(path))
        patcher.start()
        self.addCleanup(patcher.stop)
        return path

    def _insert(self, tid, name, created_at, **extra):
        conn = sqlite3.connect(self.path)
        try:
            cols = ['id', 'name', 'created_at']
            vals = [tid, name, created_at]
            for k, v in extra.items():
                cols.append(k)
                vals.append(v)
            conn.execute(
                f"INSERT INTO tasks ({', '.join(cols)}) VALUES ({', '.join('?' for _ in cols)})",
                vals,
            )
            conn.commit()
        finally:
            conn.close()

    def _col(self, tid, col):
        conn = sqlite3.connect(self.path)
        try:
            return conn.execute(f'SELECT {col} FROM tasks WHERE id = ?', (tid,)).fetchone()[0]
        finally:
            conn.close()

    def _list(self, order=None):
        return [t['id'] for t in tm.get_tasks_paginated(order=order)['tasks']]


class SetTaskGroupTests(TempTasksDbMixin, unittest.TestCase):
    def setUp(self):
        self.path = self._make_db()
        self._insert('t1', 'A', '2026-11-28 10:00:00')

    def test_assign_and_clear(self):
        self.assertEqual(tm.set_task_group('t1', 'SHAFT 系列'), 'SHAFT 系列')
        self.assertEqual(self._col('t1', 'group_name'), 'SHAFT 系列')
        self.assertEqual(tm.set_task_group('t1', ''), '')
        self.assertEqual(self._col('t1', 'group_name'), '')

    def test_trim_and_cap(self):
        saved = tm.set_task_group('t1', '  ' + '长' * 60 + ' ')
        self.assertEqual(len(saved), 50)


class SetTaskOrderTests(TempTasksDbMixin, unittest.TestCase):
    """窗口内置换：只动提交列表里的任务，其它任务的槽位不被挤走。"""

    def setUp(self):
        self.path = self._make_db()
        # 第 1 页的 4 条 + 第 2 页的 2 条；sort_order 已铺底
        self._insert('p1', 'A', '2026-11-28 10:00:00', sort_order=1)
        self._insert('p2', 'B', '2026-11-28 09:00:00', sort_order=2)
        self._insert('p3', 'C', '2026-11-28 08:00:00', sort_order=3)
        self._insert('p4', 'D', '2026-11-28 07:00:00', sort_order=4)
        self._insert('q1', 'E', '2026-11-28 06:00:00', sort_order=5)
        self._insert('q2', 'F', '2026-11-28 05:00:00', sort_order=6)

    def test_window_swap_keeps_other_pages_untouched(self):
        """在第 2 页拖拽（q2 提到 q1 前），第 1 页的槽位原样保留。"""
        tm.set_task_order(['q2', 'q1'])
        self.assertEqual(self._col('q2', 'sort_order'), 5)
        self.assertEqual(self._col('q1', 'sort_order'), 6)
        self.assertEqual(self._col('p1', 'sort_order'), 1)

    def test_window_swap_permutes_listed_ranks(self):
        tm.set_task_order(['p3', 'p1'])  # C 提到 A 前，B 不动
        self.assertEqual(self._col('p3', 'sort_order'), 1)
        self.assertEqual(self._col('p1', 'sort_order'), 3)
        self.assertEqual(self._col('p2', 'sort_order'), 2)
        self.assertEqual(self._col('p4', 'sort_order'), 4)

    def test_missing_sort_order_treated_as_tail_slot(self):
        self._insert('p9', 'G', '2026-11-28 04:00:00')  # 没排序号
        tm.set_task_order(['p9', 'p1'])
        # p9 没有槽位 → 补到尾部；p1 保留自己原来的槽位 1
        self.assertEqual(self._col('p9', 'sort_order'), 10_000_000_000)
        self.assertEqual(self._col('p1', 'sort_order'), 1)

    def test_duplicates_and_garbage_ignored(self):
        tm.set_task_order(['p2', 'p2', None, '', 'not-a-task'])
        # p2 与自己的槽位 2 交换 → 无变化；垃圾 ID 忽略
        self.assertEqual(self._col('p2', 'sort_order'), 2)

    def test_empty_call_is_noop(self):
        self.assertEqual(tm.set_task_order([]), 0)
        self.assertEqual(self._col('p1', 'sort_order'), 1)


class ManualOrderListingTests(TempTasksDbMixin, unittest.TestCase):
    def setUp(self):
        self.path = self._make_db()
        self._insert('a', 'A', '2026-11-28 10:00:00', sort_order=2)
        self._insert('b', 'B', '2026-11-28 09:00:00', sort_order=1)
        self._insert('c', 'C', '2026-11-28 08:00:00')  # 无排序号 → 排最后

    def test_default_order_is_created_desc(self):
        self.assertEqual(self._list(), ['a', 'b', 'c'])

    def test_manual_order_puts_pinned_first(self):
        self.assertEqual(self._list(order='manual'), ['b', 'a', 'c'])

    def test_pagination_counts_unaffected(self):
        data = tm.get_tasks_paginated(page=1, per_page=2, order='manual')
        self.assertEqual([t['id'] for t in data['tasks']], ['b', 'a'])
        self.assertEqual(data['total'], 3)


class UpdateTaskNeverTouchesViewFieldsTests(unittest.TestCase):
    """update_task 的白名单加了视图字段，但业务路径不该写它们。"""

    def test_allowed_columns_contain_view_fields(self):
        source = (ROOT / 'modules' / 'task_manager.py').read_text(encoding='utf-8')
        start = source.index('ALLOWED_COLUMNS = {')
        block = source[start:start + 3000]
        self.assertIn("'group_name': 'group_name = ?'", block)
        self.assertIn("'sort_order': 'sort_order = ?'", block)

    def test_completion_fallback_does_not_clear_group(self):
        """完成兜底只清 retry_after；集合和排序号不能被顺手抹掉。"""
        source = (ROOT / 'modules' / 'task_manager.py').read_text(encoding='utf-8')
        start = source.index("kwargs['updated_at'] = datetime.now().strftime")
        block = source[start:start + 600]
        self.assertIn("kwargs['retry_after'] = None", block)
        self.assertNotIn("kwargs['group_name']", block)
        self.assertNotIn("kwargs['sort_order']", block)


class TemplateWiringTests(unittest.TestCase):
    """任务页必须接上视图：工具栏、池容器、分区、两个接口。"""

    @classmethod
    def setUpClass(cls):
        cls.src = (ROOT / 'templates' / 'tasks.html').read_text(encoding='utf-8')
        cls.row = (ROOT / 'templates' / 'partials' / 'task_row.html').read_text(encoding='utf-8')
        cls.card = (ROOT / 'templates' / 'partials' / 'task_card.html').read_text(encoding='utf-8')

    def test_toolbar_and_pools_present(self):
        for marker in ('taskViewBar', 'taskViewSort', 'taskViewGroup',
                       'taskViewCollection', 'taskRowsPool', 'taskCardsPool',
                       'taskCardSections', 'taskGroupPop'):
            self.assertIn(marker, self.src)

    def test_row_and_card_carry_view_data(self):
        for src, name in ((self.row, 'row'), (self.card, 'card')):
            for attr in ('data-name', 'data-platform', 'data-group', 'data-created', 'data-updated'):
                self.assertIn(attr, src, f'{name} 缺少 {attr}')

    def test_group_menu_in_both_layouts(self):
        # 归组按钮由 task_actions 宏产出，行/卡两套布局共用
        actions = (ROOT / 'templates' / 'partials' / 'task_actions.html').read_text(encoding='utf-8')
        self.assertEqual(actions.count('data-group-menu'), 2,
                         '行布局与卡片布局各需要一个归组按钮')

    def test_js_calls_both_endpoints(self):
        self.assertIn("'/tasks/set_group'", self.src)
        self.assertIn("'/tasks/reorder'", self.src)

    def test_sse_hooks_re_render_sections(self):
        self.assertIn('window.taskView.scheduleRender()', self.src)
        self.assertIn('window.taskView.render()', self.src)


if __name__ == '__main__':
    unittest.main()
