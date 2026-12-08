"""常驻小字计数口径的验收测试（2026-12 密度整改）。

背景（前一轮只读审计的结论，已在本文件里钉住）：`scripts/check_ui_density.py`
只统计"class 与中文在同一行"的小字，而 JSX 的说明几乎总是写在**下一行**：

    <div className="mt-1 text-[11px] leading-relaxed text-faint">
      十几个汉字的解释，用户一进页面就常驻看得见。
    </div>

于是系统性漏数（实测漏掉 3~6 倍：64 → 232）。这里的测试用临时 .tsx 片段
钉住新口径：续行要计入、同一个元素只计一次、跨行最多看 3 行、遇到下一个
元素就停；同时验 `build_report()` 的输出结构（给交付报告用）。
"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))


LONG = "这一格说明写得比较长，用户一进页面就会常驻看到十几个汉字。"


class DensityScannerTests(unittest.TestCase):
    def setUp(self):
        import check_ui_density
        self.mod = check_ui_density

    def _scan(self, body: str) -> dict:
        with tempfile.NamedTemporaryFile("w", suffix=".tsx", encoding="utf-8",
                                         delete=False) as fh:
            fh.write(body)
            path = fh.name
        try:
            return self.mod.scan_file(path)
        finally:
            os.unlink(path)

    def test_class_and_chinese_on_the_same_line_still_counts(self):
        r = self._scan(f'<div className="text-[11px] text-faint">{LONG}</div>\n')
        self.assertEqual((r["hints"], r["small"]), (0, 1))

    def test_prose_on_the_next_line_is_counted(self):
        """这就是上一版漏掉 3~6 倍的写法：class 一行、说明下一行。"""
        r = self._scan(f'<div className="mt-1 text-[11px] leading-relaxed text-faint">\n'
                       f'  {LONG}\n'
                       f'</div>\n')
        self.assertEqual(r["small"], 1)

    def test_prose_is_not_counted_twice(self):
        """同一个小字容器：本行没字、下一行有字 —— 只计 1 条（不是每行一条）。"""
        r = self._scan(f'<div className="text-faint">\n'
                       f'  {LONG}\n'
                       f'</div>\n'
                       f'<div className="text-faint">\n'
                       f'  {LONG}\n'
                       f'</div>\n')
        self.assertEqual(r["small"], 1, "同一段文字在同一文件里只计一次")

    def test_lookahead_stops_at_the_next_element(self):
        """下一个元素开始前就停：子元素自己的字不算父容器的常驻小字。"""
        r = self._scan(f'<div className="mt-1 text-faint">\n'
                       f'  <span className="text-muted">\n'
                       f'    {LONG}\n'
                       f'  </span>\n'
                       f'</div>\n')
        self.assertEqual(r["small"], 0)

    def test_lookahead_is_capped_at_three_lines(self):
        three = self._scan(f'<div className="text-faint">\n'
                           f'  {LONG[:10]}\n'
                           f'  {LONG[:10]}\n'
                           f'  {LONG[:10]}\n'
                           f'</div>\n')
        self.assertEqual(three["small"], 1, "3 行内的续行要计入")
        four = self._scan(f'<div className="text-faint">\n'
                          f'  一二三\n'
                          f'  四五六\n'
                          f'  七八九\n'
                          f'  {LONG}\n'
                          f'</div>\n')
        self.assertEqual(four["small"], 0, "跨行最多看 3 行（第 4 行起的说明不算）")

    def test_short_kv_readings_are_not_prose(self):
        r = self._scan('<td className="text-[11px] text-faint">{row.port}</td>\n')
        self.assertEqual((r["hints"], r["small"]), (0, 0))

    def test_hint_attribute_counts_once(self):
        r = self._scan(f'<Field label="端口" hint="{LONG}" />\n')
        self.assertEqual(r["hints"], 1)

    def test_comments_are_skipped(self):
        r = self._scan(f'// className="text-faint" {LONG}\n'
                       f' * <div className="text-faint">{LONG}</div>\n')
        self.assertEqual((r["hints"], r["small"]), (0, 0))

    def test_report_shape_is_json_friendly(self):
        report = self.mod.build_report(top=3)
        self.assertIn("total", report)
        self.assertIsInstance(report["total"], int)
        self.assertLessEqual(len(report["files"]), 3)
        for row in report["files"]:
            self.assertEqual(set(row), {"path", "hints", "small", "kept", "samples"})
            self.assertTrue(row["path"].startswith("web" + os.sep + "src"))


if __name__ == "__main__":
    unittest.main()


class KeepMarkerTests(unittest.TestCase):
    """关键告知可以常驻，但必须显式标出来（data-keep）。"""

    def setUp(self):
        import check_ui_density
        self.mod = check_ui_density

    def test_data_keep_is_not_counted_as_explanation(self):
        fd, path = tempfile.mkstemp(suffix=".tsx")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write('<div data-keep className="text-[11px] text-faint">会断开当前连接，请确认后再继续操作。</div>\n')
                fh.write('<p className="text-[11px] text-faint">这一段是解释性说明文字，应该收进标题旁的问号。</p>\n')
            r = self.mod.scan_file(path)
        finally:
            os.unlink(path)
        self.assertEqual(r["kept"], 1)
        self.assertEqual(r["small"], 1)
