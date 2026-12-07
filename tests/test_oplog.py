"""操作日志（oplog）的回归测试。

用户原话（为什么要这张表）：

    "在我们 PCC 面板做一个操作日志：我点了什么、它报了什么。有时候我跟你讲不明白，
     你可以通过这个日志知道我做了什么。"
    "日志在面板上最好有个控制，以防存储爆满，比如 7 天一循环，我可以设置。"

这里钉死六件事：

  1. **落库全字段**：谁 / 时间 / 哪个内核 / 动作 / 参数摘要（脱敏）/ 结果 / 错误原文前 N 行 / 耗时；
  2. **幂等采集**：反复 sync 不写重复行（ref 唯一索引 + 水位线）；
  3. **脱敏**：密码 / token / 私钥 / URL userinfo / 命令行参数一律抹掉（断言真值不出现）；
  4. **筛选/导出**：内核 / 动作 / 结果 / 时间 / 用户名 / 关键字，CSV+JSON 都能导；
  5. **保留策略**：到期清理、错误行单独保留更久、超行数清理、dry_run 不删、
     关闭自动清理就真不删；非法配置 400 且不落库；
  6. **不碰审计账本**：保留策略只清 oplog，audit 一行不少。
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))

#: 后台线程在测试里必须关掉（否则会跟断言抢时序）
os.environ.setdefault("PCC_OPLOG_WORKER", "0")


class _Base(unittest.TestCase):
    def setUp(self):
        from pcc.db import Database
        self.tmp = tempfile.mkdtemp(prefix="pcc-oplog-")
        self.db = Database(os.path.join(self.tmp, "pcc.db"))
        self.db.init()
        from pcc import oplog
        self.oplog = oplog

    # -- 造任务/审计 -------------------------------------------------------
    def task(self, tid="t1", *, action="core.install", project="xray", role="client",
             state="succeeded", created=1000.0, ended=1030.0, actor="admin",
             params=None, error="", result=None, title="安装客户端"):
        self.db.insert("tasks", {
            "id": tid, "action": action, "title": title, "host_id": "local",
            "project_id": project, "role": role, "state": state,
            "created_at": created, "ended_at": ended if state in (
                "succeeded", "failed", "cancelled", "timeout") else None,
            "started_at": created + 1, "created_by": actor,
            "params": json.dumps(params or {}, ensure_ascii=False),
            "error": error,
            "result": (json.dumps(result, ensure_ascii=False)
                       if isinstance(result, (dict, list)) else result),
        })

    def audit(self, action, *, actor="admin", result="ok", target="local",
              detail=None, ts=2000.0):
        self.db.insert("audit", {"ts": ts, "actor": actor, "action": action,
                                 "target": target, "ip": "127.0.0.1",
                                 "result": result,
                                 "detail": json.dumps(detail or {}, ensure_ascii=False)})

    def items(self, **kw):
        return self.oplog.query(self.db, **kw)["items"]


# =========================================================================== 表结构
class SchemaTest(_Base):
    def test_oplog_table_and_version(self):
        tables = {r[0] for r in self.db.q(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        self.assertIn("oplog", tables)
        from pcc.db import SCHEMA_VERSION
        self.assertGreaterEqual(SCHEMA_VERSION, 5)
        version = self.db.scalar("SELECT value FROM meta WHERE key='schema_version'")
        self.assertEqual(str(version), str(SCHEMA_VERSION))

    def test_ref_is_unique(self):
        row = {"ts": 1.0, "kind": "task", "ref": "task:x:create", "action": "a"}
        self.assertTrue(self.oplog._insert(self.db, row))
        self.assertFalse(self.oplog._insert(self.db, row))
        self.assertEqual(int(self.db.scalar("SELECT COUNT(*) FROM oplog", (), 0)), 1)


# =========================================================================== 采集
class CollectTest(_Base):
    def test_collects_start_and_finish_with_all_fields(self):
        self.task("t1", state="failed", error="boom line1\nboom line2",
                  params={"port": 443, "node": "n1"})
        out = self.oplog.sync(self.db)
        self.assertEqual(out["tasks_start"], 1)
        self.assertEqual(out["tasks_finish"], 1)
        rows = {r["phase"]: r for r in self.items()}
        start, finish = rows["start"], rows["finish"]
        self.assertEqual(start["actor"], "admin")
        self.assertEqual(start["project_id"], "xray")
        self.assertEqual(start["action"], "core.install")
        self.assertEqual(start["role"], "client")
        self.assertIn("443", json.dumps(start["params"]))
        self.assertEqual(finish["result"], "failed")
        self.assertIn("boom line1", finish["error_head"])
        self.assertEqual(finish["duration_ms"], 29000)   # 1030-1001=29s（从 started_at 算）

    def test_result_mapping_incl_rollback_and_timeout(self):
        self.task("ok", state="succeeded")
        self.task("to", state="timeout")
        self.task("rb", state="succeeded", result={"rolled_back": True})
        self.oplog.sync(self.db)
        by_task = {r["task_id"]: r for r in self.items() if r["phase"] == "finish"}
        self.assertEqual(by_task["ok"]["result"], "ok")
        self.assertEqual(by_task["to"]["result"], "timeout")
        self.assertEqual(by_task["rb"]["result"], "rollback")

    def test_sync_is_idempotent(self):
        self.task("t1")
        self.audit("config.read")
        first = self.oplog.sync(self.db)
        self.assertGreater(first["tasks_start"], 0)
        count_first = int(self.db.scalar("SELECT COUNT(*) FROM oplog", (), 0))
        second = self.oplog.sync(self.db)
        self.assertEqual(second, {"tasks_start": 0, "tasks_finish": 0, "audit": 0})
        self.assertEqual(int(self.db.scalar("SELECT COUNT(*) FROM oplog", (), 0)),
                         count_first)

    def test_audit_watermark_picks_up_new_rows_only(self):
        self.audit("config.read", ts=100.0)
        self.oplog.sync(self.db)
        self.audit("service.restart", ts=200.0, target="local/mihomo/server")
        out = self.oplog.sync(self.db)
        self.assertEqual(out["audit"], 1)
        actions = [i["action"] for i in self.items()]
        self.assertIn("service.restart", actions)
        self.assertIn("config.read", actions)
        # 再 sync 一次不再产生新行
        self.assertEqual(self.oplog.sync(self.db)["audit"], 0)

    def test_task_audit_rows_are_not_duplicated(self):
        """hub 会给每个任务写 task.create/task.finish 审计行；不能再记一遍。"""
        self.task("t1")
        self.audit("task.create:core.install", ts=1000.0)
        self.audit("task.finish:core.install", ts=1030.0)
        self.oplog.sync(self.db)
        kinds = [(i["kind"], i["action"]) for i in self.items()]
        self.assertFalse([k for k in kinds if k[1].startswith("task.create")], kinds)
        self.assertFalse([k for k in kinds if k[1].startswith("task.finish")], kinds)

    def test_kernel_is_inferred_from_audit_action(self):
        self.audit("node.delete:sing-box:server", target="local/sing-box/server")
        self.oplog.sync(self.db)
        self.assertEqual(self.items()[0]["project_id"], "sing-box")

    def test_missing_tables_do_not_raise(self):
        class _Broken:
            def q(self, *a, **k):
                raise RuntimeError("no such table")
        self.assertEqual(self.oplog.sync(_Broken()),
                         {"tasks_start": 0, "tasks_finish": 0, "audit": 0})


# =========================================================================== 脱敏
class RedactionTest(_Base):
    SECRETS = ("hunter2", "abc123def4567890", "550e8400-e29b-41d4-a716-446655440000",
               "s3cr3t", "MIIEowIBAAKCAQEA")

    def test_params_are_masked(self):
        self.task("t1", params={
            "port": 443,
            "password": "hunter2",
            "token": "abc123def4567890",
            "uuid": "550e8400-e29b-41d4-a716-446655440000",
            "url": "socks5://user:s3cr3t@1.2.3.4:1080",
            "note": "--password hunter2 --token abc123def4567890",
        })
        self.oplog.sync(self.db)
        start = [i for i in self.items() if i["phase"] == "start"][0]
        blob = json.dumps(start["params"], ensure_ascii=False)
        for secret in self.SECRETS:
            self.assertNotIn(secret, blob, f"{secret} 没被脱敏：{blob}")
        self.assertIn("443", blob)               # 非敏感参数要留着（否则日志没用）
        self.assertIn("***", blob)

    def test_error_text_secrets_and_private_key_masked(self):
        error = ("line1 password=hunter2\n"
                 "line2 token abc123def4567890\n"
                 "-----BEGIN RSA PRIVATE KEY-----\n"
                 "MIIEowIBAAKCAQEA\n"
                 "-----END RSA PRIVATE KEY-----\n"
                 "line5 socks5://user:s3cr3t@1.2.3.4:1080\n")
        self.task("t1", state="failed", error=error)
        self.oplog.sync(self.db)
        finish = [i for i in self.items() if i["phase"] == "finish"][0]
        for secret in self.SECRETS:
            self.assertNotIn(secret, finish["error_head"])
        self.assertIn("PRIVATE-KEY", finish["error_head"])
        self.assertIn("line1", finish["error_head"])

    def test_error_head_is_first_n_lines_only(self):
        body = "\n".join(f"line{i}" for i in range(40))
        head = self.oplog.error_head(body)
        self.assertEqual(len(head.splitlines()), self.oplog.ERROR_HEAD_LINES)
        self.assertIn("line0", head)
        self.assertNotIn("line20", head)

    def test_error_head_strips_ansi_and_truncates(self):
        head = self.oplog.error_head("\x1b[31mred\x1b[0m " + "x" * 5000)
        self.assertNotIn("\x1b", head)
        self.assertLessEqual(len(head), self.oplog.ERROR_HEAD_CHARS + 1)

    def test_redaction_is_used_by_export_too(self):
        self.task("t1", params={"password": "hunter2"})
        self.oplog.sync(self.db)
        text = self.oplog.export_text(self.db, "json")["text"]
        self.assertNotIn("hunter2", text)
        self.assertIn("***", text)


# =========================================================================== 查询
class QueryTest(_Base):
    def setUp(self):
        super().setUp()
        now = time.time()
        rows = [
            ("xray", "core.install", "failed", "alice", now - 100),
            ("xray", "service.restart", "ok", "alice", now - 200),
            ("mihomo", "core.install", "ok", "bob", now - 300),
            ("sing-box", "config.validate", "timeout", "carol", now - 400),
        ]
        for i, (kernel, action, result, actor, ts) in enumerate(rows):
            self.oplog._insert(self.db, {
                "ts": ts, "kind": "task", "ref": f"task:q{i}:finish", "task_id": f"q{i}",
                "actor": actor, "project_id": kernel, "action": action,
                "phase": "finish", "result": result, "params": '{"port":443}',
                "error_head": "boom" if result != "ok" else "",
            })

    def test_filter_by_kernel(self):
        got = self.items(kernel="mihomo")
        self.assertEqual([i["action"] for i in got], ["core.install"])
        self.assertEqual(got[0]["project_id"], "mihomo")

    def test_filter_by_action_prefix(self):
        got = self.items(action="core.")
        self.assertEqual(len(got), 2)
        self.assertTrue(all(i["action"].startswith("core.") for i in got))

    def test_filter_by_result_and_error_group(self):
        self.assertEqual(len(self.items(result="ok")), 2)
        self.assertEqual(len(self.items(result="error")), 2)   # failed + timeout

    def test_search_by_username(self):
        self.assertEqual([i["actor"] for i in self.items(actor="ali")], ["alice", "alice"])

    def test_search_by_keyword(self):
        got = self.items(q="boom")
        self.assertEqual(len(got), 2)

    def test_time_window(self):
        now = time.time()
        self.assertEqual(len(self.items(since=now - 250)), 2)
        self.assertEqual(len(self.items(until=now - 350)), 1)

    def test_limit_offset_and_total(self):
        page = self.oplog.query(self.db, limit=2, offset=1)
        self.assertEqual(len(page["items"]), 2)
        self.assertEqual(page["total"], 4)

    def test_facets_come_from_real_rows(self):
        facets = self.oplog.query(self.db)["facets"]
        self.assertEqual(sorted(facets["kernels"]), ["mihomo", "sing-box", "xray"])
        self.assertIn("alice", facets["actors"])
        self.assertIn("failed", facets["results"])


# =========================================================================== 导出
class ExportTest(_Base):
    def setUp(self):
        super().setUp()
        self.task("t1", params={"password": "hunter2", "port": 8443})
        self.oplog.sync(self.db)

    def test_csv_has_header_and_rows(self):
        bundle = self.oplog.export_text(self.db, "csv")
        self.assertTrue(bundle["filename"].endswith(".csv"))
        self.assertEqual(bundle["content_type"].split(";")[0], "text/csv")
        lines = bundle["text"].strip().splitlines()
        self.assertIn("操作人", lines[0])
        self.assertIn("错误原文", lines[0])
        self.assertEqual(len(lines), 1 + bundle["count"])
        self.assertNotIn("hunter2", bundle["text"])

    def test_json_export_shape(self):
        bundle = self.oplog.export_text(self.db, "json")
        doc = json.loads(bundle["text"])
        self.assertEqual(doc["count"], bundle["count"])
        self.assertIn("items", doc)
        self.assertTrue(doc["columns"])
        self.assertNotIn("hunter2", bundle["text"])

    def test_export_respects_limit_and_filters(self):
        self.task("t2", project="mihomo")
        self.oplog.sync(self.db)
        only_xray = self.oplog.export_text(self.db, "json", kernel="xray")
        doc = json.loads(only_xray["text"])
        self.assertTrue(all(i["project_id"] == "xray" for i in doc["items"]))
        limited = self.oplog.export_text(self.db, "csv", limit=1)
        self.assertEqual(limited["count"], 1)

    def test_bad_format_rejected(self):
        from pcc.util import ApiError
        with self.assertRaises(ApiError):
            self.oplog.export_text(self.db, "xlsx")

    def test_csv_injection_guard(self):
        self.assertEqual(self.oplog._csv_safe("=1+1"), "'=1+1")
        self.assertEqual(self.oplog._csv_safe("@cmd"), "'@cmd")
        self.assertEqual(self.oplog._csv_safe("normal"), "normal")


# =========================================================================== 保留策略
class RetentionTest(_Base):
    def _row(self, ref, ts, result="ok"):
        self.oplog._insert(self.db, {
            "ts": ts, "kind": "task", "ref": ref, "task_id": ref,
            "actor": "admin", "project_id": "xray", "action": "core.install",
            "phase": "finish", "result": result, "params": "{}", "error_head": "",
        })

    def test_defaults_are_conservative(self):
        cfg = self.oplog.settings(self.db)
        self.assertEqual(cfg["retention_days"], 7)
        self.assertEqual(cfg["max_rows"], 50000)
        self.assertEqual(cfg["error_retention_days"], 30)
        self.assertTrue(cfg["auto_prune"])
        self.assertIn(0, cfg["retention_choices"])      # 0 = 永久

    def test_prune_by_age_keeps_errors_longer(self):
        now = time.time()
        self._row("old-ok", now - 10 * 86400, "ok")
        self._row("old-failed", now - 10 * 86400, "failed")
        self._row("ancient-failed", now - 40 * 86400, "failed")
        self._row("fresh", now - 60, "ok")
        out = self.oplog.prune(self.db, now=now)
        self.assertEqual(out["by_age"], 1)              # 10 天前的普通行
        self.assertEqual(out["by_error_age"], 1)        # 40 天前的错误行
        refs = {r["ref"] for r in self.db.q("SELECT ref FROM oplog")}
        self.assertNotIn("old-ok", refs)
        self.assertIn("old-failed", refs)               # 错误行还没到 30 天
        self.assertIn("fresh", refs)

    def test_prune_by_max_rows(self):
        """超过最大行数就按时间删最旧的（保留最新的 max_rows 条）。"""
        now = time.time()
        with self.db.tx() as db:
            for i in range(1005):
                db.insert("oplog", {
                    "ts": now - (2000 - i), "kind": "task",
                    "ref": f"cap-{i}", "task_id": f"cap-{i}",
                    "actor": "admin", "project_id": "xray",
                    "action": "core.install", "phase": "finish",
                    "result": "ok", "params": "{}", "error_head": "",
                })
        self.oplog.save_settings(self.db, {"max_rows": 1000})
        out = self.oplog.prune(self.db, now=now, force=True)
        self.assertEqual(out["by_cap"], 5)
        self.assertEqual(int(self.db.scalar("SELECT COUNT(*) FROM oplog", (), 0)), 1000)
        refs = {r["ref"] for r in self.db.q("SELECT ref FROM oplog")}
        self.assertNotIn("cap-0", refs)                 # 最旧的先走
        self.assertIn("cap-1004", refs)                 # 最新的留着

    def test_dry_run_deletes_nothing(self):
        now = time.time()
        self._row("old", now - 30 * 86400, "ok")
        out = self.oplog.prune(self.db, now=now, dry_run=True)
        self.assertTrue(out["dry_run"])
        self.assertEqual(out["by_age"], 1)
        self.assertGreater(out["freed_bytes_est"], 0)
        self.assertEqual(int(self.db.scalar("SELECT COUNT(*) FROM oplog", (), 0)), 1)

    def test_auto_prune_off_really_skips(self):
        now = time.time()
        self._row("old", now - 100 * 86400, "ok")
        self.oplog.save_settings(self.db, {"auto_prune": False})
        out = self.oplog.prune(self.db, now=now)
        self.assertIn("skipped", out)
        self.assertEqual(int(self.db.scalar("SELECT COUNT(*) FROM oplog", (), 0)), 1)

    def test_forever_retention_keeps_everything(self):
        now = time.time()
        self._row("very-old", now - 3650 * 86400, "ok")
        self.oplog.save_settings(self.db, {"retention_days": 0,
                                           "error_retention_days": 0})
        self.oplog.prune(self.db, now=now, force=True)
        self.assertEqual(int(self.db.scalar("SELECT COUNT(*) FROM oplog", (), 0)), 1)

    def test_maybe_prune_is_throttled(self):
        now = time.time()
        self._row("old", now - 30 * 86400, "ok")
        first = self.oplog.maybe_prune(self.db, now=now)
        self.assertIsNotNone(first)
        self._row("old2", now - 30 * 86400, "ok")
        self.assertIsNone(self.oplog.maybe_prune(self.db, now=now + 10))

    def test_settings_validation_rejects_and_does_not_write(self):
        from pcc.util import ApiError
        with self.assertRaises(ApiError):
            self.oplog.save_settings(self.db, {"retention_days": 5})
        with self.assertRaises(ApiError):
            self.oplog.save_settings(self.db, {"max_rows": 10})
        with self.assertRaises(ApiError):
            self.oplog.save_settings(self.db, {"retention_days": 7,
                                               "error_retention_days": 3})
        self.assertEqual(self.oplog.settings(self.db)["retention_days"], 7)

    def test_settings_roundtrip(self):
        saved = self.oplog.save_settings(self.db, {
            "retention_days": 30, "max_rows": 100000, "error_retention_days": 90})
        self.assertEqual(saved["retention_days"], 30)
        self.assertEqual(saved["max_rows"], 100000)
        self.assertEqual(saved["error_retention_days"], 90)
        again = self.oplog.settings(self.db)
        self.assertEqual(again["retention_days"], 30)

    def test_prune_never_touches_audit_ledger(self):
        self.audit("auth.login", ts=1.0)
        self._row("old", time.time() - 100 * 86400)
        self.oplog.prune(self.db, now=time.time(), force=True)
        self.assertEqual(int(self.db.scalar("SELECT COUNT(*) FROM audit", (), 0)), 1)


# =========================================================================== 统计
class StatsTest(_Base):
    def test_stats_report_real_numbers(self):
        self.task("t1", state="failed", error="boom")
        self.oplog.sync(self.db)
        st = self.oplog.stats(self.db)
        self.assertGreaterEqual(st["rows"], 2)
        self.assertGreaterEqual(st["errors"], 1)
        self.assertGreater(st["bytes"], 0)
        self.assertGreater(st["avg_row_bytes"], 0)
        self.assertEqual(st["max_rows"], 50000)
        self.assertGreater(st["estimate_at_cap"], 0)
        self.assertTrue(st["per_kernel"])

    def test_stats_on_empty_db(self):
        st = self.oplog.stats(self.db)
        self.assertEqual(st["rows"], 0)
        self.assertEqual(st["errors"], 0)
        self.assertEqual(st["avg_row_bytes"], 0)
        self.assertEqual(st["estimate_at_cap"], 0)
        self.assertIn("note", st)


if __name__ == "__main__":
    unittest.main()
