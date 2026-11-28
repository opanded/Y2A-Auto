"""监控记录卡片用的数字短写过滤器。

卡片里播放/点赞/评论三个数字并排，完整位数（1234567）会把卡片撑开，
所以统一压成 123.5万 这种写法。这是个纯函数，但写错了整页数字都会变形，
所以单独钉一遍。

注意：app.py 不方便整份 import（会拉起 Flask 应用与调度器），
这里按其它测试的做法用 ast 把函数摘出来单独执行。
"""

import ast
import pathlib
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
APP = ROOT / "app.py"


def _load_filter():
    source = APP.read_text(encoding="utf-8")
    module = ast.parse(source, filename=str(APP))
    for node in module.body:
        if isinstance(node, ast.FunctionDef) and node.name == "format_compact_number":
            isolated = ast.Module(body=[node], type_ignores=[])
            namespace = {}
            exec(compile(isolated, str(APP), "exec"), namespace)
            return namespace["format_compact_number"]
    raise AssertionError("app.py 里找不到 format_compact_number")


class CompactNumberTests(unittest.TestCase):
    def setUp(self):
        self.fmt = _load_filter()

    def test_keeps_small_numbers_readable(self):
        self.assertEqual(self.fmt(0), "0")
        self.assertEqual(self.fmt(7), "7")
        self.assertEqual(self.fmt(999), "999")
        self.assertEqual(self.fmt(1000), "1,000")

    def test_wan_range(self):
        self.assertEqual(self.fmt(10000), "1万")
        self.assertEqual(self.fmt(12000), "1.2万")
        self.assertEqual(self.fmt(1284000), "128.4万")
        self.assertEqual(self.fmt(99999999), "10000万")

    def test_yi_range(self):
        self.assertEqual(self.fmt(100000000), "1亿")
        self.assertEqual(self.fmt(123456789), "1.2亿")

    def test_missing_values_do_not_crash_the_page(self):
        # 历史记录里 like_count / comment_count 可能是 NULL
        for value in (None, "", "  "):
            self.assertEqual(self.fmt(value), "—")

    def test_garbage_falls_back(self):
        self.assertEqual(self.fmt("abc"), "—")


if __name__ == "__main__":
    unittest.main()
