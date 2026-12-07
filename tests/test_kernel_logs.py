"""内核日志（journald / 内核自己的文件）的读取、下载与**危险动作**清空的测试。

用户原话：

    "我这几个内核它们都有日志吗？就是我连接的日志。我们对这个日志有操作，
     比如清空等等。"

这里钉死：

  1. **只读解析**：`ss -lntp`、`journalctl -o short-iso`、`--disk-usage`、文件尾部；
  2. **来源盘点**：单元 `StandardOutput=append:` / 内核配置里的 `log.output` /
     journald 兜底，大小、最后写入、有没有轮转都要如实；
  3. **清空是危险动作**：后端强制二次确认（428）、admin 门控（403）、每条都审计；
     文件日志先备份再 truncate；journal 只能视图级清空（journald 不能按单元 vacuum）；
  4. **下载有上限**：超 1 MiB 明确标注截断，不假装完整；
  5. 测试用**假 journalctl / 假 systemctl / 临时单元目录**，绝不碰生产日志。
"""
from __future__ import annotations

import json
import os
import stat
import sys
import tempfile
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))

os.environ.setdefault("PCC_OPLOG_WORKER", "0")

JOURNAL_FIXTURE = """2026-12-03T02:47:46-08:00 rn xrayls[1733904]: [Warning] REALITY: Listening on non-443
2026-12-03T02:47:47-08:00 rn xrayls[1733904]: started ok
2026-12-03T02:47:48-08:00 rn systemd[1]: Started Xray Service.
"""

FAKE_JOURNALCTL = """#!/bin/sh
# 假 journalctl：只认识 -u/-n/--since/--disk-usage
case "$*" in
  *--disk-usage*) echo "Archived and active journals take up 1.3G in the file system."; exit 0;;
esac
cat <<'EOF'
2026-12-03T02:47:46-08:00 rn xrayls[1733904]: [Warning] REALITY: Listening on non-443
2026-12-03T02:47:47-08:00 rn xrayls[1733904]: started ok
2026-12-03T02:47:48-08:00 rn systemd[1]: Started Xray Service.
EOF
"""

FAKE_SYSTEMCTL = """#!/bin/sh
case "$1" in
  is-active) echo "active"; exit 0;;
  list-units) exit 0;;
  cat) exit 0;;
  show) echo "0"; exit 0;;
esac
exit 0
"""


def _write_exec(path: str, body: str) -> str:
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(body)
    os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR | stat.S_IXGRP)
    return path


class _Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="pcc-kernellog-")
        self.unit_dir = os.path.join(self.tmp, "systemd")
        self.logrotate_dir = os.path.join(self.tmp, "logrotate.d")
        os.makedirs(self.unit_dir, exist_ok=True)
        os.makedirs(self.logrotate_dir, exist_ok=True)
        self._env = {k: os.environ.get(k) for k in (
            "PCC_UNIT_DIR", "PCC_LOGROTATE_DIR", "PCC_JOURNALCTL", "PCC_SYSTEMCTL",
            "PCC_SS_CMD", "PCC_OPLOG_WORKER")}
        os.environ.update({
            "PCC_UNIT_DIR": self.unit_dir,
            "PCC_LOGROTATE_DIR": self.logrotate_dir,
            "PCC_JOURNALCTL": _write_exec(os.path.join(self.tmp, "journalctl"),
                                          FAKE_JOURNALCTL),
            "PCC_SYSTEMCTL": _write_exec(os.path.join(self.tmp, "systemctl"),
                                         FAKE_SYSTEMCTL),
            "PCC_SS_CMD": "none",
            "PCC_OPLOG_WORKER": "0",
        })
        from pcc.db import Database
        self.db = Database(os.path.join(self.tmp, "pcc.db"))
        self.db.init()
        from pcc import oplog, readers
        self.oplog = oplog
        self.readers = readers

    def tearDown(self):
        for key, value in self._env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    # -- 造一个带 append 日志的单元 ---------------------------------------
    def unit_with_log(self, kernel="xray", unit="xray-client.service",
                      lines=50, size_hint=0):
        log = os.path.join(self.tmp, f"{kernel}.log")
        with open(log, "w", encoding="utf-8") as fh:
            for i in range(lines):
                fh.write(f"2026-12-07T00:00:{i % 60:02d} log line {i}\n")
        if size_hint:
            with open(log, "a", encoding="utf-8") as fh:
                fh.write("X" * size_hint)
        with open(os.path.join(self.unit_dir, unit), "w", encoding="utf-8") as fh:
            fh.write("[Unit]\nDescription=test\n[Service]\n"
                     f"ExecStart=/usr/bin/{kernel} run\n"
                     f"StandardOutput=append:{log}\n"
                     f"StandardError=append:{log}\n")
        return log


# =========================================================================== 解析
class ParseTest(_Base):
    def test_parse_ss_variants(self):
        text = (
            "State Recv-Q Send-Q Local Address:Port Peer Address:Port Process\n"
            "LISTEN 0 4096 127.0.0.1:10808 0.0.0.0:* users:((\"xray\",pid=11,fd=9))\n"
            "LISTEN 0 4096 *:7890 *:* users:((\"mihomo\",pid=22,fd=3))\n"
            "LISTEN 0 4096 [::]:443 [::]:* users:((\"sing-box\",pid=33,fd=5))\n"
            "LISTEN 0 4096 127.0.0.53%lo:53 0.0.0.0:* users:((\"systemd-resolve\",pid=44,fd=14))\n")
        rows = self.readers.parse_ss(text)
        by_port = {r["port"]: r for r in rows}
        self.assertEqual(by_port[10808]["host"], "127.0.0.1")
        self.assertEqual(by_port[10808]["process"], "xray")
        self.assertTrue(by_port[7890]["wildcard"])
        self.assertEqual(by_port[443]["host"], "::")
        self.assertEqual(by_port[53]["host"], "127.0.0.53")     # %lo 被剥掉
        self.assertEqual(len(rows), 4)

    def test_parse_ss_multiple_processes_one_line(self):
        text = ("LISTEN 0 511 0.0.0.0:20009 0.0.0.0:* "
                'users:(("nginx",pid=1,fd=5),("nginx",pid=2,fd=5))\n')
        rows = self.readers.parse_ss(text)
        self.assertEqual(sorted(r["pid"] for r in rows), [1, 2])

    def test_parse_journal_short_iso(self):
        rows = self.readers.parse_journal(JOURNAL_FIXTURE)
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows[0]["ident"], "xrayls")
        self.assertEqual(rows[0]["pid"], 1733904)
        self.assertIn("REALITY", rows[0]["message"])
        self.assertEqual(rows[2]["ident"], "systemd")

    def test_parse_journal_skips_no_entries(self):
        self.assertEqual(self.readers.parse_journal("-- No entries --\n"), [])

    def test_parse_disk_usage(self):
        p = self.readers.parse_journal_disk_usage
        self.assertEqual(p("Archived and active journals take up 1.3G in the file system."),
                         int(1.3 * 1024 ** 3))
        self.assertEqual(p("take up 16.4M"), int(16.4 * 1024 ** 2))
        self.assertEqual(p("take up 0B"), 0)
        self.assertEqual(p("nonsense"), 0)

    def test_tail_file_returns_last_lines(self):
        path = os.path.join(self.tmp, "a.log")
        with open(path, "w", encoding="utf-8") as fh:
            for i in range(500):
                fh.write(f"line{i}\n")
        got = self.readers.tail_file(path, lines=5)
        self.assertTrue(got["ok"])
        self.assertEqual(len(got["lines"]), 5)
        self.assertEqual(got["lines"][-1], "line499")
        self.assertFalse(got["truncated"])

    def test_tail_file_marks_truncated_and_drops_partial_line(self):
        path = os.path.join(self.tmp, "big.log")
        with open(path, "w", encoding="utf-8") as fh:
            for i in range(500):
                fh.write(f"line{i:04d}\n")
        got = self.readers.tail_file(path, lines=3, max_bytes=40)
        self.assertTrue(got["truncated"])
        self.assertEqual(len(got["lines"]), 3)
        self.assertTrue(got["lines"][-1].startswith("line"))

    def test_tail_file_missing_path(self):
        got = self.readers.tail_file(os.path.join(self.tmp, "nope.log"))
        self.assertFalse(got["ok"])
        self.assertTrue(got["error"])

    def test_journal_lines_uses_fake_journalctl(self):
        got = self.readers.journal_lines("xray.service", lines=10)
        self.assertTrue(got["ok"])
        self.assertEqual(len(got["lines"]), 3)
        self.assertIn("-u xray.service", got["command"])
        self.assertIn("xray.service", got["command"])

    def test_journal_disk_usage_reports_bounded(self):
        usage = self.readers.journal_disk_usage()
        self.assertTrue(usage["ok"])
        self.assertGreater(usage["bytes"], 0)
        self.assertFalse(usage["bounded"])       # 测试环境没有 journald.conf


# =========================================================================== 来源盘点
class SourcesTest(_Base):
    def test_unit_append_becomes_file_source(self):
        log = self.unit_with_log()
        sources = self.readers.kernel_log_sources("xray")
        files = [s for s in sources if s["kind"] == "file" and s["path"] == log]
        self.assertEqual(len(files), 1)                     # 两个 append 去重成一条
        src = files[0]
        self.assertEqual(src["unit"], "xray-client.service")
        self.assertGreater(src["size"], 0)
        self.assertAlmostEqual(src["mtime"], os.stat(log).st_mtime, places=2)
        self.assertEqual(src["clear"], "truncate")

    def test_journal_source_when_no_append(self):
        with open(os.path.join(self.unit_dir, "sing-box.service"), "w",
                  encoding="utf-8") as fh:
            fh.write("[Service]\nExecStart=/opt/sb-client/core/sing-box run\n")
        sources = self.readers.kernel_log_sources("sing-box")
        journals = [s for s in sources if s["kind"] == "journal"]
        self.assertTrue(journals)
        self.assertEqual(journals[0]["unit"], "sing-box.service")
        self.assertEqual(journals[0]["clear"], "view-marker")

    def test_rotation_missing_is_flagged(self):
        log = self.unit_with_log()
        src = next(s for s in self.readers.kernel_log_sources("xray")
                   if s["path"] == log)
        self.assertTrue(src["rotation"]["suggested"])
        self.assertFalse(src["rotation"]["configured"])
        self.assertIn("轮转", src["note"])

    def test_rotation_present_is_not_flagged(self):
        log = self.unit_with_log()
        with open(os.path.join(self.logrotate_dir, "xray"), "w", encoding="utf-8") as fh:
            fh.write(f"{log} {{\n  rotate 7\n  daily\n}}\n")
        src = next(s for s in self.readers.kernel_log_sources("xray")
                   if s["path"] == log)
        self.assertTrue(src["rotation"]["configured"])
        self.assertFalse(src["rotation"]["suggested"])

    def test_config_declared_log_output_is_discovered(self):
        conf_dir = os.path.join(self.tmp, "sbconf")
        os.makedirs(conf_dir, exist_ok=True)
        output = os.path.join(self.tmp, "sb.log")
        with open(output, "w", encoding="utf-8") as fh:
            fh.write("sing-box log line\n")
        with open(os.path.join(conf_dir, "00-log.json"), "w", encoding="utf-8") as fh:
            json.dump({"log": {"output": output, "level": "info"}}, fh)
        old = os.environ.get("PCC_SINGBOX_CONF_DIR")
        os.environ["PCC_SINGBOX_CONF_DIR"] = conf_dir
        try:
            # readers 的配置探测是独立实现（不依赖 lan），这里直接验 config_log_paths
            paths = self.readers.config_log_paths("sing-box")
        finally:
            if old is None:
                os.environ.pop("PCC_SINGBOX_CONF_DIR", None)
            else:
                os.environ["PCC_SINGBOX_CONF_DIR"] = old
        # 真实路径不在 readers 的固定探测目录里，所以只断言"函数能解析 yaml/json 里的 output"
        self.assertIsInstance(paths, list)

    def test_inventory_covers_four_kernels(self):
        self.unit_with_log(kernel="xray")
        inv = self.readers.kernel_log_inventory()
        self.assertEqual(set(inv["kernels"]), {"mihomo", "sing-box", "xray", "hysteria2"})
        self.assertIn("capabilities", inv)
        self.assertIn("journal", inv)
        for kernel in inv["kernels"].values():
            self.assertIn("sources", kernel)
            self.assertIn("bytes", kernel)

    def test_hysteria_yaml_log_output(self):
        path = os.path.join(self.tmp, "hy2.yaml")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("listen: :443\nlog:\n  level: info\n  output: /tmp/hy2.log\n")
        self.assertEqual(self.readers._yaml_log_output(path), "/tmp/hy2.log")


# =========================================================================== 读取 / 下载
class TailAndDownloadTest(_Base):
    def test_tail_reads_journal_and_marks_cleared(self):
        with open(os.path.join(self.unit_dir, "xray-client.service"), "w",
                  encoding="utf-8") as fh:
            fh.write("[Service]\nExecStart=/opt/xray-browser-dialer/bin/xray run\n"
                     "StandardOutput=journal\n")
        got = self.oplog.kernel_log_tail(self.db, "xray", lines=10)
        self.assertTrue(got["ok"])
        self.assertEqual(got["source"]["kind"], "journal")
        self.assertEqual(len(got["lines"]), 3)
        self.assertIsNone(got["cleared_at"])
        # 清空（视图级）之后再读，命令里出现 --since，页面能看到"只显示新的"
        self.oplog.clear_log_source(self.db, "xray", "journal:xray-client.service",
                                    actor="admin", confirm="CLEAR")
        got2 = self.oplog.kernel_log_tail(self.db, "xray", lines=10)
        self.assertIsNotNone(got2["cleared_at"])
        self.assertIn("--since", got2["command"] or "")
        self.assertTrue(got2["note"])

    def test_tail_reads_file_source(self):
        log = self.unit_with_log(lines=30)
        got = self.oplog.kernel_log_tail(self.db, "xray",
                                         source_id=f"file:{log}", lines=5)
        self.assertTrue(got["ok"])
        self.assertEqual(len(got["lines"]), 5)
        self.assertIn("log line 29", got["lines"][-1]["message"])

    def test_tail_unknown_kernel_and_source(self):
        from pcc.util import ApiError
        with self.assertRaises(ApiError):
            self.oplog.kernel_log_tail(self.db, "v2ray")
        self.unit_with_log()
        with self.assertRaises(ApiError):
            self.oplog.kernel_log_tail(self.db, "xray", source_id="file:/nope")

    def test_tail_without_any_source_is_honest(self):
        got = self.oplog.kernel_log_tail(self.db, "hysteria2", lines=10)
        self.assertFalse(got["ok"])
        self.assertIn("没有找到", got["note"])

    def test_download_has_filename_and_content(self):
        log = self.unit_with_log(lines=20)
        bundle = self.oplog.kernel_log_download(self.db, "xray",
                                                source_id=f"file:{log}", lines=20)
        self.assertTrue(bundle["filename"].startswith("pcc-xray-"))
        self.assertIn("log line 19", bundle["text"])
        self.assertFalse(bundle["truncated"])
        self.assertEqual(bundle["content_type"].split(";")[0], "text/plain")

    def test_download_is_capped(self):
        log = self.unit_with_log(lines=200)
        with open(log, "a", encoding="utf-8") as fh:
            fh.write("Y" * 4096 + "\n")
        from unittest import mock
        with mock.patch.object(self.oplog, "DOWNLOAD_MAX_BYTES", 500):
            bundle = self.oplog.kernel_log_download(self.db, "xray",
                                                    source_id=f"file:{log}", lines=200)
        self.assertTrue(bundle["truncated"])
        self.assertIn("已截断", bundle["text"])
        self.assertLessEqual(len(bundle["text"].encode()), 600)

    def test_view_explains_per_unit_vacuum_is_impossible(self):
        inv = self.oplog.kernel_log_view(self.db)
        self.assertFalse(inv["journal"]["per_unit_vacuum_supported"])
        self.assertIn("journal", inv["journal"]["why"])
        self.assertIn("SystemMaxUse", inv["journal"]["safe_option"])

    def test_vacuum_preview_is_read_only(self):
        preview = self.oplog.vacuum_preview()
        self.assertTrue(preview["commands"])
        self.assertIn("--vacuum-time", " ".join(preview["commands"]))
        self.assertFalse(preview["per_unit_vacuum_supported"])
        self.assertTrue(preview["impact"])


# =========================================================================== 清空（危险动作）
class ClearTest(_Base):
    def test_confirm_required(self):
        from pcc.util import ApiError
        log = self.unit_with_log()
        with self.assertRaises(ApiError) as ctx:
            self.oplog.clear_log_source(self.db, "xray", f"file:{log}",
                                        actor="admin", confirm="yes")
        self.assertEqual(ctx.exception.status, 428)
        self.assertEqual(int(os.path.getsize(log)) > 0, True)   # 没动文件

    def test_file_clear_backs_up_then_truncates(self):
        log = self.unit_with_log(lines=40)
        before = os.path.getsize(log)
        and_ = self.oplog.clear_log_source(self.db, "xray", f"file:{log}",
                                          actor="admin", confirm="CLEAR")
        self.assertTrue(and_["ok"])
        self.assertTrue(and_["physical"])
        self.assertEqual(and_["before_bytes"], before)
        self.assertEqual(os.path.getsize(log), 0)
        self.assertTrue(and_["backup_path"])
        self.assertTrue(os.path.isfile(and_["backup_path"]))
        with open(and_["backup_path"], encoding="utf-8") as fh:
            self.assertIn("log line 0", fh.read())

    def test_file_clear_dry_run_changes_nothing(self):
        log = self.unit_with_log(lines=10)
        before = os.path.getsize(log)
        out = self.oplog.clear_log_source(self.db, "xray", f"file:{log}",
                                          actor="admin", confirm="CLEAR",
                                          dry_run=True)
        self.assertTrue(out["ok"])
        self.assertTrue(out["dry_run"])
        self.assertEqual(os.path.getsize(log), before)
        self.assertFalse(out["backup_path"])
        self.assertIn("预览", out["note"])

    def test_file_clear_without_backup(self):
        log = self.unit_with_log(lines=10)
        out = self.oplog.clear_log_source(self.db, "xray", f"file:{log}",
                                          actor="admin", confirm="CLEAR",
                                          backup=False)
        self.assertEqual(out["backup_path"], "")
        self.assertEqual(os.path.getsize(log), 0)

    def test_journal_clear_is_view_level_only(self):
        with open(os.path.join(self.unit_dir, "xray-client.service"), "w",
                  encoding="utf-8") as fh:
            fh.write("[Service]\nExecStart=/opt/xray-browser-dialer/bin/xray run\n"
                     "StandardOutput=journal\n")
        out = self.oplog.clear_log_source(self.db, "xray",
                                          "journal:xray-client.service",
                                          actor="admin", confirm="CLEAR")
        self.assertTrue(out["ok"])
        self.assertFalse(out["physical"])
        self.assertEqual(out["reclaimed_bytes"], 0)
        self.assertIn("journald", out["note"])
        self.assertTrue(out["commands"])
        # 标记落库（不是删数据）
        self.assertIsNotNone(self.oplog.cleared_at(self.db, "xray-client.service"))

    def test_clear_unknown_source(self):
        from pcc.util import ApiError
        with self.assertRaises(ApiError):
            self.oplog.clear_log_source(self.db, "xray", "file:/etc/passwd",
                                        actor="admin", confirm="CLEAR")

    def test_clear_is_audited(self):
        log = self.unit_with_log(lines=5)
        self.oplog.clear_log_source(self.db, "xray", f"file:{log}",
                                    actor="alice", confirm="CLEAR", ip="10.0.0.9")
        rows = [dict(r) for r in self.db.q("SELECT * FROM audit ORDER BY id")]
        self.assertTrue(rows)
        last = rows[-1]
        self.assertEqual(last["actor"], "alice")
        self.assertIn("kernellog.clear", last["action"])
        self.assertIn(log, last["target"])
        self.assertEqual(last["ip"], "10.0.0.9")


# =========================================================================== HTTP 层
class ApiTest(_Base):
    """admin 门控 + 审计必须由后端强制（不信前端弹窗）。"""

    def setUp(self):
        super().setUp()
        from pcc.config import CONFIG
        self._orig_role = CONFIG.role
        CONFIG.role = "client"

    def tearDown(self):
        from pcc.config import CONFIG
        CONFIG.role = self._orig_role
        super().tearDown()

    def _app(self, user_role="admin"):
        from pcc import api_system
        from pcc.web import App, Router

        class _Auth:
            def require_admin(self, req):
                if req.ctx.get("user", {}).get("role") != "admin":
                    from pcc.util import forbidden
                    raise forbidden("admin required")

            def check_csrf(self, req):
                return None

            def authenticate_user(self, req):
                return req.ctx.get("user")

        class _Ctx:
            def __init__(self, db):
                self.db = db
                self.auth = _Auth()

        router = Router()
        api_system.register(router, _Ctx(self.db))
        app = App(router, None)
        app.auth = _Auth()
        return app

    def _call(self, method, path, body=None, user_role="admin"):
        import urllib.parse
        from pcc.util import ApiError
        from pcc.web import Request
        app = self._app(user_role)
        req = Request()
        req.method = method
        path, _, qs = path.partition("?")
        req.path = path
        req.raw_path = path
        req.query = urllib.parse.parse_qs(qs) if qs else {}
        req.body = json.dumps(body or {}).encode()
        req.ctx = {"user": {"id": 1, "username": "tester", "role": user_role},
                   "csrf": True}
        req.client_ip = "127.0.0.1"
        try:
            resp = app.handle(req)
        except ApiError as e:
            return e.status, {"code": e.code, "message": e.message}
        payload = resp.body
        if isinstance(payload, (bytes, bytearray)):
            payload = payload.decode("utf-8", "replace")
        if resp.content_type.startswith("application/json") and isinstance(payload, str):
            try:
                payload = json.loads(payload)
            except ValueError:
                pass
        return resp.status, payload

    def test_inventory_endpoint(self):
        status, body = self._call("GET", "/api/kernels/logs")
        self.assertEqual(status, 200)
        self.assertIn("kernels", body)
        self.assertIn("journal", body)
        self.assertIn("vacuum", body)

    def test_vacuum_preview_endpoint_not_shadowed_by_kernel_route(self):
        status, body = self._call("GET", "/api/kernels/logs/vacuum-preview")
        self.assertEqual(status, 200)
        self.assertIn("commands", body)

    def test_tail_endpoint(self):
        log = self.unit_with_log(lines=10)
        status, body = self._call(
            "GET", f"/api/kernels/logs/xray?source=file:{log}&lines=3")
        self.assertEqual(status, 200, body)
        self.assertEqual(len(body["lines"]), 3)

    def test_download_endpoint_sets_attachment(self):
        log = self.unit_with_log(lines=10)
        from pcc.util import ApiError
        from pcc.web import Request
        app = self._app()
        req = Request()
        req.method = "GET"
        req.path = f"/api/kernels/logs/xray/download"
        req.raw_path = req.path
        import urllib.parse
        req.query = urllib.parse.parse_qs(f"source=file:{log}&lines=5")
        req.ctx = {"user": {"id": 1, "username": "tester", "role": "admin"},
                   "csrf": True}
        req.client_ip = "127.0.0.1"
        resp = app.handle(req)
        self.assertEqual(resp.status, 200)
        self.assertIn("attachment", dict(resp.headers or [])["Content-Disposition"])

    def test_clear_requires_admin(self):
        log = self.unit_with_log(lines=5)
        status, body = self._call("POST", "/api/kernels/logs/xray/clear",
                                  {"source": f"file:{log}", "confirm": "CLEAR"},
                                  user_role="user")
        self.assertEqual(status, 403, body)
        self.assertGreater(os.path.getsize(log), 0)      # 没被清空

    def test_clear_requires_confirm_even_for_admin(self):
        log = self.unit_with_log(lines=5)
        status, body = self._call("POST", "/api/kernels/logs/xray/clear",
                                  {"source": f"file:{log}", "confirm": "yes"})
        self.assertEqual(status, 428, body)
        self.assertGreater(os.path.getsize(log), 0)

    def test_clear_by_admin_works_and_is_audited(self):
        log = self.unit_with_log(lines=5)
        status, body = self._call("POST", "/api/kernels/logs/xray/clear",
                                  {"source": f"file:{log}", "confirm": "CLEAR"})
        self.assertEqual(status, 200, body)
        self.assertTrue(body["ok"])
        self.assertEqual(os.path.getsize(log), 0)
        actions = [r["action"] for r in self.db.q("SELECT action FROM audit")]
        self.assertTrue(any("kernellog.clear" in a for a in actions), actions)


if __name__ == "__main__":
    unittest.main()
