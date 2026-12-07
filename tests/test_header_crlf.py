"""F5（情报报告 D6）：响应头 CRLF 校验。

改前：`web.py::Response.send` 直接 `send_header(k, v)`，头值由数据拼装时
（典型是 `Content-Disposition`）可被注入 `\r\n` → 响应拆分。
改后：所有自定义响应头过 `sanitize_header()`：
  * **键**不是合法 token → 整条头**丢弃**；
  * **值**里的 `\r` / `\n` 一律**剥离**（裸 LF / CRLF / 折叠续行都算）。

测的是 `Response.send` 真正交给 `send_header` 的东西（用记录型 handler），
不是"函数返回值好看"。
"""
from __future__ import annotations

import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))

from pcc.web import Response, header_is_safe, json_response, sanitize_header  # noqa: E402


class _RecordingHandler:
    """记录型 handler：只实现 Response.send 会用到的那几个动作。"""

    command = "GET"

    def __init__(self):
        self.status = None
        self.headers: list[tuple[str, str]] = []
        self.body = b""
        self.wfile = self

    def send_response(self, status, message=None):
        self.status = status

    def send_header(self, name, value):
        self.headers.append((name, value))

    def end_headers(self):
        pass

    def write(self, data):
        self.body += data


def _sent(headers) -> list[tuple[str, str]]:
    h = _RecordingHandler()
    Response(body=b"ok", headers=list(headers)).send(h)
    return h.headers


class SanitizeUnitTests(unittest.TestCase):
    def test_crlf_in_value_is_stripped(self):
        name, value = sanitize_header("Content-Disposition",
                                      'attachment; filename="a\r\nSet-Cookie: x=1"')
        self.assertEqual(name, "Content-Disposition")
        self.assertNotIn("\r", value)
        self.assertNotIn("\n", value)

    def test_bare_lf_and_cr_are_stripped(self):
        for raw in ("a\nb", "a\rb", "a\r\r\n\nb"):
            _n, value = sanitize_header("X-Test", raw)
            self.assertNotIn("\n", value)
            self.assertNotIn("\r", value)

    def test_invalid_header_name_is_dropped(self):
        for bad in ("X Test", "X-Test:", "X-Test\r\nY", "", "X\tTest", "Ünicode"):
            self.assertIsNone(sanitize_header(bad, "v"), bad)

    def test_valid_name_token_ok(self):
        for good in ("Content-Disposition", "X-Test_1", "ETag", "Cache-Control"):
            self.assertIsNotNone(sanitize_header(good, "v"), good)

    def test_non_string_values_are_stringified(self):
        self.assertEqual(sanitize_header("Retry-After", 5), ("Retry-After", "5"))
        self.assertEqual(sanitize_header("X-Empty", None), ("X-Empty", ""))

    def test_header_is_safe_helper(self):
        self.assertTrue(header_is_safe("X-Test", "plain"))
        self.assertFalse(header_is_safe("X-Test", "a\r\nb"))
        self.assertFalse(header_is_safe("X Test", "plain"))


class ResponseSendTests(unittest.TestCase):
    def test_injected_crlf_does_not_split_headers(self):
        headers = _sent([("X-Test", "value\r\nSet-Cookie: evil=1")])
        names = [n for n, _v in headers]
        self.assertIn("X-Test", names)
        self.assertNotIn("Set-Cookie", names, "CRLF 注入把响应拆分了")
        value = dict(headers)["X-Test"]
        self.assertNotIn("\r", value)
        self.assertNotIn("\n", value)

    def test_unsafe_header_name_is_dropped_entirely(self):
        headers = _sent([("X Bad", "v"), ("X-Good", "v2")])
        names = [n for n, _v in headers]
        self.assertNotIn("X Bad", names)
        self.assertIn("X-Good", names)

    def test_all_sent_header_values_are_crlf_free(self):
        headers = _sent([
            ("Content-Disposition", 'attachment; filename="a\r\nX-Injected: 1"'),
            ("X-Multi", "a\nb\nc"),
            ("X-Ok", "fine"),
        ])
        for name, value in headers:
            self.assertNotIn("\r", value, name)
            self.assertNotIn("\n", value, name)
            self.assertNotIn(" ", name)          # 名字里不该出现空格
        self.assertEqual(len(headers), len({n for n, _ in headers}),
                         "同一响应里出现重复头名 = 被注入拆过")

    def test_content_disposition_case_from_api_system(self):
        """api_system 拼的 Content-Disposition 走同一条路（不需要各自修）。"""
        filename = 'pcc-backup"\r\nX-Owned: yes'
        resp = json_response({"ok": True}, 200, headers=[
            ("Content-Disposition", f'attachment; filename="{filename}"')])
        h = _RecordingHandler()
        resp.send(h)
        names = [n for n, _ in h.headers]
        self.assertNotIn("X-Owned", names)
        self.assertNotIn("\r", dict(h.headers)["Content-Disposition"])
        self.assertNotIn("\n", dict(h.headers)["Content-Disposition"])

    def test_normal_headers_are_untouched(self):
        headers = _sent([("Cache-Control", "no-cache"),
                         ("Retry-After", "1"),
                         ("ETag", '"abc-1"')])
        self.assertIn(("Cache-Control", "no-cache"), headers)
        self.assertIn(("Retry-After", "1"), headers)
        self.assertIn(("ETag", '"abc-1"'), headers)


if __name__ == "__main__":
    unittest.main()
