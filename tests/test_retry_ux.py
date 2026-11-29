"""失败任务「重试」的两个回归：

1. NameError: name 'config' is not defined
   —— 地区回退块在 _download_video_file 里引用了局部变量 config，
   该作用域只有 self.config；用户点重试直接崩在错误弹窗里。
   锁定：geo 回退块必须用 self.config。

2. 重试点击后跳页丢失筛选视图
   —— start_task_route 曾无条件 redirect(url_for('tasks'))，
   用户在「失败/需处理」筛选页点重试会被甩到无筛选的任务页第 1 页，
   找不到重试进度。现在 AJAX 请求返回 JSON（行内 SSE 更新），
   普通表单提交跳回来源筛选页。
"""

import os
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TASK_MANAGER = os.path.join(ROOT, 'modules', 'task_manager.py')
APP = os.path.join(ROOT, 'app.py')
ACTIONS = os.path.join(ROOT, 'templates', 'partials', 'task_actions.html')
TASKS = os.path.join(ROOT, 'templates', 'tasks.html')


def read(path):
    with open(path, encoding='utf-8') as f:
        return f.read()


class GeoFallbackScopeTests(unittest.TestCase):
    def test_geo_block_uses_self_config(self):
        """地区回退块在 _download_video_file（self 作用域）里，必须用 self.config。"""
        src = read(TASK_MANAGER)
        start = src.index('def _download_video_file')
        body = src[start:start + 6000]
        self.assertIn("self.config.get('GEO_FALLBACK_PROXIES')", body)
        self.assertIn("self.config.get('GEO_FALLBACK_ENABLED', True)", body)
        # 不能再出现裸 config 引用（NameError 根源）
        self.assertNotIn('str(config.get(\'GEO_FALLBACK_PROXIES\')', body)


class StartTaskAjaxTests(unittest.TestCase):
    def test_start_task_route_returns_json_for_ajax(self):
        src = read(APP)
        start = src.index('def start_task_route')
        body = src[start:src.index('def ', start + 10)]
        self.assertIn('if _is_ajax_request():', body)
        self.assertIn("'task_id': task_id", body)
        self.assertIn("jsonify({", body)

    def test_non_ajax_redirect_keeps_back_filter(self):
        src = read(APP)
        start = src.index('def start_task_route')
        body = src[start:src.index('def ', start + 10)]
        self.assertIn("request.form.get('back')", body)
        # 防开放重定向：只接受站内相对路径
        self.assertIn("startswith('/')", body)
        self.assertIn("not back.startswith('//')", body)

    def test_start_and_retry_forms_marked_ajax(self):
        src = read(ACTIONS)
        self.assertIn("data-ajax-start=\"1\"", src)
        self.assertIn("a.endpoint == 'start_task_route'", src)

    def test_tasks_page_binds_the_handler(self):
        src = read(TASKS)
        self.assertIn("form[data-ajax-start=\"1\"]", src)
        self.assertIn("handleAjaxStartSubmit", src)
        # 不跳页的关键：preventDefault
        self.assertIn("event.preventDefault();", src)


if __name__ == '__main__':
    unittest.main()
