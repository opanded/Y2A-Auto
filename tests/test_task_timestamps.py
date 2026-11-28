"""任务卡片/表格上的时间戳展示。

起因
----
任务两套模板原先都只显示 updated_at，屏幕上只有一个「刚刚」，
看不出那是刚创建还是刚传完。用户问「这个刚刚是统计的什么时间」。

现在由 modules/task_view.py:build_task_timestamps() 给出时间点列表：
创建 / 更新（终态叫完成、失败）/ 字幕质检，模板只负责渲染。

同一批截图里还发现：已完成的旧任务旁边挂着「20:55 重试」——
完成路径不是每处都清 retry_after，残留值被无条件渲染了出来。
所以同时锁住 _show_retry 的门槛和 update_task 的清理。
"""

import pathlib
import unittest

from modules.task_view import build_task_timestamps, prepare_task_view

ROOT = pathlib.Path(__file__).resolve().parents[1]
ROW = ROOT / "templates" / "partials" / "task_row.html"
CARD = ROOT / "templates" / "partials" / "task_card.html"
TASK_MANAGER = ROOT / "modules" / "task_manager.py"


class BuildTaskTimestampsTests(unittest.TestCase):
    def test_pending_task_shows_created_and_updated(self):
        items = build_task_timestamps({
            'status': 'pending',
            'created_at': '2026-11-27 18:20:00',
            'updated_at': '2026-11-28 13:20:00',
        })
        self.assertEqual([i['label'] for i in items], ['创建', '更新'])
        self.assertEqual([i['key'] for i in items], ['created', 'updated'])

    def test_terminal_states_are_named_after_what_happened(self):
        for status, label in (('completed', '完成'), ('failed', '失败')):
            items = build_task_timestamps({
                'status': status,
                'created_at': '2026-11-27 18:20:00',
                'updated_at': '2026-11-28 13:20:00',
            })
            self.assertEqual(items[-1]['label'], label)

    def test_fresh_task_does_not_repeat_the_same_time(self):
        """新建任务 created_at == updated_at，写两遍只会让人以为有两次事件。"""
        items = build_task_timestamps({
            'status': 'pending',
            'created_at': '2026-11-28 13:20:00',
            'updated_at': '2026-11-28 13:20:00',
        })
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]['label'], '创建')

    def test_subtitle_qc_time_included_when_it_adds_information(self):
        items = build_task_timestamps({
            'status': 'completed',
            'created_at': '2026-11-27 18:20:00',
            'updated_at': '2026-11-28 13:20:00',
            'subtitle_qc_checked_at': '2026-11-27 19:00:00',
        })
        self.assertIn('字幕质检', [i['label'] for i in items])

    def test_qc_time_skipped_when_it_duplicates_another(self):
        items = build_task_timestamps({
            'status': 'completed',
            'created_at': '2026-11-27 18:20:00',
            'updated_at': '2026-11-28 13:20:00',
            'subtitle_qc_checked_at': '2026-11-28 13:20:00',
        })
        self.assertNotIn('字幕质检', [i['label'] for i in items])

    def test_task_without_timestamps_renders_nothing(self):
        self.assertEqual(build_task_timestamps({}), [])


class RetryBadgeVisibilityTests(unittest.TestCase):
    """retry_after 只在还等重试的状态下才有意义。"""

    def _view(self, status, retry_after):
        return prepare_task_view({
            'id': 'abc', 'status': status, 'retry_after': retry_after,
            'created_at': '2026-11-28 13:00:00', 'updated_at': '2026-11-28 13:00:00',
        })

    def test_pending_task_shows_the_retry_moment(self):
        self.assertTrue(self._view('pending', '2026-11-28 20:55:00')['_show_retry'])

    def test_completed_task_with_stale_value_hides_it(self):
        self.assertFalse(self._view('completed', '2026-11-28 20:55:00')['_show_retry'])

    def test_uploading_task_hides_it(self):
        self.assertFalse(self._view('uploading', '2026-11-28 20:55:00')['_show_retry'])

    def test_no_retry_after_means_no_badge(self):
        self.assertFalse(self._view('pending', None)['_show_retry'])

    def test_row_template_uses_the_gate(self):
        source = ROW.read_text(encoding='utf-8')
        self.assertIn('tv._show_retry', source)
        # 别再退回「有值就显示」的老写法
        self.assertNotIn('{% if task.retry_after %}', source)


class CompletionClearsRetryAfterTests(unittest.TestCase):
    """update_task 里补的那条兜底规则。

    完成路径有十几处，逐处补 retry_after=None 会漏；
    这里在 update_task 内部统一处理，测试盯住这段别被删掉。
    """

    def test_update_task_clears_retry_after_on_completion(self):
        source = TASK_MANAGER.read_text(encoding='utf-8')
        start = source.index('def update_task(')
        body = source[start:start + 4000]
        self.assertIn("kwargs.get('status') == TASK_STATES['COMPLETED']", body)
        self.assertIn("'retry_after' not in kwargs", body)
        self.assertIn("kwargs['retry_after'] = None", body)


class BothLayoutsShowEveryTimestampTests(unittest.TestCase):
    def test_row_and_card_render_from_the_view_model(self):
        for path in (ROW, CARD):
            source = path.read_text(encoding='utf-8')
            self.assertIn('tv._timestamps', source, path.name)
            # 旧的单值时间戳写法不该再出现
            self.assertNotIn('data-datetime="{{ task.updated_at or task.created_at }}"',
                             source, path.name)


if __name__ == "__main__":
    unittest.main()
