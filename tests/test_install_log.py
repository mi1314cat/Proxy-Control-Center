"""安装日志（install.sh → $DATA/logs/install-*.log → oplog → Web）的回归测试。

用户问题（原话）：

    "我希望这里面都有一个日志，你可以查到什么问题……我知道我们现在有那个操作日志，
     但我想知道的是：从我们安装开始就有那个日志吗？还是说我要进到 WEB 界面才会有？"

答案必须是"从 install.sh 第一步就有"，所以这里钉死七件事：

1. **格式**：日志行 = JSON Lines 结构化事件 + 原样控制台转录；开始时间、系统信息
   （发行版/内核/架构）、每步开始/结束/耗时、最终状态与访问入口都在里面。
2. **失败也有日志**：`die` → EXIT trap → abort 事件（退出码 + 失败步骤 + 排障建议），
   文件仍然落在数据目录 `logs/`，一条不少。
3. **密码绝不进日志**：初始/重设密码走 `say_secret`（原始终端 fd），日志里找不到。
4. **seed 到 oplog**：装完由 CLI 写一条 `kind=install|update` 的记录，字段齐全
   （role / version / commit / bind_scope / kctl 四核 / failed_step / log_path）。
5. **来源筛选**：`?source=op|install|update` 只筛出对应类别（未知来源不返回全部）。
6. **接口**：`GET /api/oplog/install-logs` 列表 + `/{id}` 原文（1 MiB 截断标注）。
7. **保留 20 份**：只删文件、不动 oplog 行；最新一份永不删。
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))
os.environ.setdefault("PCC_OPLOG_WORKER", "0")
os.environ.setdefault("PCC_NO_NET_PROBE", "1")   # 入口探测不许在测试里连外网

INSTALL_SH = os.path.join(ROOT, "install.sh")
REAL_MANIFESTS = os.path.join(ROOT, "manifests")
REAL_VENDOR = os.path.join(ROOT, "vendor", "kctl")
KCTLDIST = os.path.join(ROOT, "server", "pcc", "kctldist.py")


def _db(path: str):
    from pcc.db import Database
    db = Database(path)
    db.init()
    return db


class _ShellCase(unittest.TestCase):
    """source install.sh 后直接调用安装日志函数（脚本级测试，不真的安装）。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="pcc-install-log-")
        self.data = os.path.join(self.tmp, "data")
        self.etc = os.path.join(self.tmp, "etc")
        self.stage = os.path.join(self.tmp, "stage")
        os.makedirs(os.path.join(self.data), exist_ok=True)
        os.makedirs(self.etc, exist_ok=True)
        self.db_path = os.path.join(self.data, "pcc.db")
        _db(self.db_path)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    # -- helpers -----------------------------------------------------------
    def run_shell(self, body: str, check: bool = False) -> subprocess.CompletedProcess:
        prelude = f"""set -uo pipefail
export PCC_NO_NET_PROBE=1
export PCC_INSTALL_LOG_DIR={self.stage!r}
source {INSTALL_SH!r}
ROLE=server
ROOT={ROOT!r}
SRC_DIR={ROOT!r}
DATA={self.data!r}
ETC={self.etc!r}
UNIT=pcc-server.service
ENVFILE={self.etc}/server.env
PORT=8788
BIND=127.0.0.1
BIND_SCOPE=loopback
BASE_PATH=""
MODE=server
"""
        e = {**os.environ, "NO_COLOR": "1", "PCC_NO_NET_PROBE": "1",
             "PCC_INSTALL_LOG_DIR": self.stage}
        proc = subprocess.run(["bash", "-c", prelude + body], capture_output=True,
                              text=True, env=e, timeout=120)
        if check:
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        return proc

    def logs(self) -> list[str]:
        d = os.path.join(self.data, "logs")
        if not os.path.isdir(d):
            return []
        return sorted(os.path.join(d, n) for n in os.listdir(d) if n.endswith(".log"))

    def events(self, path: str) -> list[dict]:
        out = []
        with open(path, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                s = line.strip()
                if not s.startswith("{"):
                    continue
                try:
                    ev = json.loads(s)
                except ValueError:
                    continue
                if isinstance(ev, dict):
                    out.append(ev)
        return out


# =========================================================================== 1. 格式
class FormatTest(_ShellCase):
    def _success_run(self) -> tuple[str, str]:
        body = f"""
install_log_begin install
install_log_phase_begin "bind"
install_log_phase_end "bind"
install_log_context
say_secret "SUPER-SECRET-PASSWORD-123"
install_log_phase_begin "kctl_distribute"
install_log_kctl_state server {REAL_MANIFESTS!r} {REAL_VENDOR!r} {KCTLDIST!r}
install_log_phase_end "kctl_distribute"
install_log_finalize 0
"""
        proc = self.run_shell(body, check=True)
        files = self.logs()
        self.assertEqual(len(files), 1, proc.stdout + proc.stderr)
        return files[0], proc.stdout

    def test_log_moves_into_data_dir_and_name_is_utc(self):
        path, _ = self._success_run()
        self.assertRegex(os.path.basename(path), r"^install-\d{8}T\d{6}Z\.log$")
        self.assertEqual(os.path.dirname(path), os.path.join(self.data, "logs"))
        self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)

    def test_begin_has_start_time_and_system_info(self):
        path, _ = self._success_run()
        evs = self.events(path)
        begin = next(e for e in evs if e["event"] == "begin")
        d = begin["detail"]
        self.assertIsInstance(begin["ts"], (int, float))
        self.assertEqual(d["mode"], "install")
        for key in ("distro", "kernel", "arch", "python", "hostname", "version"):
            self.assertTrue(d.get(key), f"begin 事件缺 {key}: {d}")
        self.assertTrue(d["argv"] is not None)

    def test_each_phase_has_start_end_and_duration(self):
        path, _ = self._success_run()
        evs = [e for e in self.events(path) if e["event"] == "phase"]
        starts = [e for e in evs if e["detail"].get("phase") == "start"]
        ends = [e for e in evs if e["detail"].get("phase") == "end"]
        self.assertEqual(len(starts), 2)
        self.assertEqual(len(ends), 2)
        for e in ends:
            self.assertIn("duration_ms", e["detail"])
            self.assertRegex(str(e["detail"]["duration_ms"]), r"^\d+$")
        self.assertEqual({e["step"] for e in ends}, {"bind", "kctl_distribute"})

    def test_context_and_done_carry_role_and_entry(self):
        path, _ = self._success_run()
        evs = self.events(path)
        ctx = next(e for e in evs if e["event"] == "context")["detail"]
        self.assertEqual(ctx["role"], "server")
        self.assertEqual(ctx["bind"], "127.0.0.1")
        self.assertEqual(ctx["bind_scope"], "loopback")
        self.assertTrue(ctx["entry_url"].startswith("http://127.0.0.1:8788"))
        self.assertEqual(ctx["unit"], "pcc-server.service")
        done = next(e for e in evs if e["event"] == "done")
        self.assertEqual(done["detail"]["result"], "ok")
        self.assertEqual(done["detail"]["exit_code"], 0)
        self.assertIn("entry_url", done["detail"])

    def test_leading_zero_value_stays_a_string_and_json_stays_valid(self):
        """前导零的值（比如提交号 0341409）必须当**字符串**发，否则整行不是 JSON。

        2026-12-14 真实踩到：`_json_val` 的数字正则写成 `^-?[0-9]+$`，
        于是 `0341409` 被裸写进 detail —— 非法 JSON，消费方（面板/测试/任何
        json.loads）**整行丢弃**，安装日志里的 context 事件因此静默消失。
        """
        body = """
install_log_begin install
install_log_event info demo demo "前导零/detail 类型" "$(_json_obj commit 0341409 port 8080 rc 0)"
install_log_finalize 0
"""
        proc = self.run_shell(body, check=True)
        files = self.logs()
        self.assertEqual(len(files), 1, proc.stdout + proc.stderr)
        evs = self.events(files[0])
        demo = next(e for e in evs if e["event"] == "demo")["detail"]
        self.assertEqual(demo["commit"], "0341409", "前导零的提交号必须仍是字符串")
        self.assertEqual(demo["port"], 8080)
        self.assertEqual(demo["rc"], 0)
        # 整份日志的每一行 JSON 都必须能解析（一条坏行 = 一条静默丢失的事件）
        bad = []
        with open(files[0], encoding="utf-8", errors="replace") as fh:
            for i, line in enumerate(fh, 1):
                s = line.strip()
                if not s.startswith("{"):
                    continue                # 控制台转录行本来就是非 JSON
                try:
                    json.loads(s)
                except ValueError as e:     # noqa: PERF203
                    bad.append((i, str(e), s[:120]))
        self.assertFalse(bad, f"安装日志里有非法 JSON 行：{bad}")

    def test_kctl_results_four_lines(self):
        path, _ = self._success_run()
        kctl = [e for e in self.events(path) if e["event"] == "kctl"]
        self.assertEqual(len(kctl), 4, kctl)
        projects = {e["detail"]["project"] for e in kctl}
        self.assertEqual(projects, {"xray", "mihomo", "sing-box", "hysteria2"})
        for e in kctl:
            self.assertTrue(e["detail"]["result"], e)

    def test_transcript_lines_are_kept_verbatim(self):
        path, _ = self._success_run()
        with open(path, encoding="utf-8") as fh:
            raw = [ln for ln in fh if not ln.lstrip().startswith("{")]
        self.assertTrue(raw, "控制台转录不能丢（失败时它就是错误原文）")
        self.assertTrue(any("安装日志" in ln for ln in raw))

    def test_password_never_reaches_the_log(self):
        path, out = self._success_run()
        with open(path, encoding="utf-8", errors="replace") as fh:
            body = fh.read()
        self.assertNotIn("SUPER-SECRET-PASSWORD-123", body,
                         "密码进了可下载的日志 —— say_secret 没生效")
        self.assertIn("SUPER-SECRET-PASSWORD-123", out,
                      "密码仍然要显示在屏幕上（只给屏幕看）")

    def test_argv_is_masked(self):
        proc = self.run_shell(
            'INSTALL_LOG_ARGV="$(install_log_argv_masked --mode server '
            '--admin-pass hunter2 --bind 127.0.0.1)"\n'
            'printf "ARGV=%s\\n" "$INSTALL_LOG_ARGV"\n')
        self.assertIn("--admin-pass ***", proc.stdout)
        self.assertNotIn("hunter2", proc.stdout)


# =========================================================================== 2. 失败也有日志
class FailureTest(_ShellCase):
    def test_die_leaves_abort_event_and_hints(self):
        proc = self.run_shell("""
install_log_begin install
install_log_phase_begin "copy_files"
die "模拟失败：端口 8788 被占用"
""", check=False)
        self.assertNotEqual(proc.returncode, 0)
        files = self.logs()
        self.assertEqual(len(files), 1, "安装失败时也必须有日志文件")
        evs = self.events(files[0])
        abort = next(e for e in evs if e["event"] == "abort")
        self.assertEqual(abort["level"], "error")
        self.assertEqual(abort["detail"]["exit_code"], 1)
        self.assertEqual(abort["detail"]["failed_step"], "copy_files")
        self.assertIn("模拟失败", abort["msg"])
        hints = [e for e in evs if e["event"] == "hint"]
        self.assertTrue(hints, "失败时必须给出可复制的排障建议")
        joined = " ".join(e["msg"] for e in hints)
        for needle in ("--mode diag", "systemctl status", "ss -lntp"):
            self.assertIn(needle, joined)
        # 错误原文也要在文件里（用户描述不清时靠它定位）
        with open(files[0], encoding="utf-8", errors="replace") as fh:
            self.assertIn("模拟失败：端口 8788 被占用", fh.read())

    def test_failed_run_is_recorded_in_oplog_as_failed(self):
        proc = self.run_shell("""
install_log_begin install
install_log_phase_begin "start_service"
die "模拟失败：服务没起来"
""", check=False)
        self.assertNotEqual(proc.returncode, 0)
        db = _db(self.db_path)
        from pcc import oplog
        items = oplog.query(db, source="install")["items"]
        self.assertEqual(len(items), 1)
        row = items[0]
        self.assertEqual(row["result"], "failed")
        self.assertEqual(row["kind"], "install")
        params = row["params"] if isinstance(row["params"], dict) else json.loads(row["params"])
        self.assertEqual(params["failed_step"], "start_service")
        self.assertEqual(params["exit_code"], 1)
        self.assertTrue(params["log_path"].endswith(".log"))


# =========================================================================== 3. seed → oplog
class SeedTest(_ShellCase):
    def test_seed_writes_full_summary(self):
        body = f"""
install_log_begin update
install_log_phase_begin "copy_files"
install_log_phase_end "copy_files"
install_log_context
install_log_kctl_state server {REAL_MANIFESTS!r} {REAL_VENDOR!r} {KCTLDIST!r}
install_log_finalize 0
"""
        self.run_shell(body, check=True)
        db = _db(self.db_path)
        from pcc import oplog
        items = oplog.query(db, source="update")["items"]
        self.assertEqual(len(items), 1, "source=update 应该有且只有一条")
        row = items[0]
        self.assertEqual(row["kind"], "update")
        self.assertEqual(row["action"], "update.run")
        self.assertEqual(row["role"], "server")
        self.assertEqual(row["result"], "ok")
        params = row["params"] if isinstance(row["params"], dict) else json.loads(row["params"])
        for key in ("role", "version", "commit", "bind_scope", "log_path", "log_id",
                    "kctl", "steps", "system", "result", "exit_code"):
            self.assertIn(key, params, f"安装/更新记录缺字段 {key}")
        self.assertEqual(len(params["kctl"]), 4, "kctl 分发结果必须四核各一行")
        self.assertTrue(params["log_path"].startswith(self.data))
        self.assertEqual(row["result_label"], "成功")

    def test_seed_is_idempotent(self):
        self.run_shell("install_log_begin update\ninstall_log_finalize 0\n", check=True)
        db = _db(self.db_path)
        from pcc import oplog
        log = self.logs()[0]
        oplog.ingest_install_log(db, log, role="server", mode="update", result="ok",
                                 exit_code=0)
        self.assertEqual(oplog.query(db, source="update")["total"], 1,
                         "ref=install:<id> 必须幂等")

    def test_seed_without_database_is_skipped_not_failed(self):
        empty = os.path.join(self.tmp, "nodata")
        os.makedirs(empty, exist_ok=True)
        out = subprocess.run(
            [sys.executable, "-m", "pcc.oplog", "seed", "--file", "/dev/null",
             "--data-dir", empty],
            cwd=ROOT, capture_output=True, text=True,
            env={**os.environ, "PYTHONPATH": os.path.join(ROOT, "server")})
        self.assertEqual(out.returncode, 3)
        self.assertIn("跳过摄入", out.stderr)
        self.assertFalse(os.path.exists(os.path.join(empty, "pcc.db")),
                         "数据库不存在时不能凭空建一个")


# =========================================================================== 4. 来源筛选
class SourceFilterTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="pcc-oplog-src-")
        self.db = _db(os.path.join(self.tmp, "pcc.db"))
        from pcc import oplog
        self.oplog = oplog
        self.db.insert("tasks", {
            "id": "t1", "action": "core.install", "title": "装内核", "host_id": "local",
            "project_id": "xray", "role": "client", "state": "succeeded",
            "created_at": 1000.0, "ended_at": 1010.0, "started_at": 1001.0,
            "created_by": "admin", "params": "{}", "error": "", "result": "{}",
        })
        self.db.insert("audit", {"ts": 1001.0, "actor": "admin", "action": "auth.login",
                                 "target": "local", "ip": "127.0.0.1",
                                 "result": "ok", "detail": "{}"})
        self.log = os.path.join(self.tmp, "install-20260101T000000Z.log")
        with open(self.log, "w", encoding="utf-8") as fh:
            fh.write('{"ts":1,"event":"begin","level":"info","step":"begin",'
                     '"msg":"开始","detail":{"mode":"install","distro":"x",'
                     '"kernel":"y","arch":"z"}}\n')
            fh.write('{"ts":2,"event":"done","level":"info","step":"done",'
                     '"msg":"完成","detail":{"result":"ok","exit_code":0}}\n')
        self.oplog.sync(self.db)
        self.oplog.ingest_install_log(self.db, self.log, role="server",
                                      mode="install", result="ok", exit_code=0)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_op_source_is_tasks_and_audit(self):
        kinds = {i["kind"] for i in self.oplog.query(self.db, source="op")["items"]}
        self.assertEqual(kinds, {"task", "audit"})

    def test_install_source_only_install_rows(self):
        items = self.oplog.query(self.db, source="install")["items"]
        self.assertEqual([i["kind"] for i in items], ["install"])

    def test_unknown_source_is_not_treated_as_all(self):
        self.assertEqual(self.oplog.query(self.db, source="nonsense")["total"], 0)

    def test_facets_expose_sources(self):
        facets = self.oplog.query(self.db)["facets"]
        self.assertIn("install", facets["sources"])
        self.assertIn("source_labels", facets)

    def test_export_respects_source(self):
        bundle = self.oplog.export_text(self.db, "json", source="install")
        payload = json.loads(bundle["text"])
        self.assertEqual([i["kind"] for i in payload["items"]], ["install"])


# =========================================================================== 5. 接口 + 6. 保留
class ApiTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="pcc-install-api-")
        self.db = _db(os.path.join(self.tmp, "pcc.db"))
        from pcc.config import CONFIG
        self._orig_dir = CONFIG.data_dir
        self._orig_role = CONFIG.role
        CONFIG.data_dir = self.tmp
        CONFIG.role = "server"
        self.logs_dir = os.path.join(self.tmp, "logs")
        os.makedirs(self.logs_dir, exist_ok=True)

    def tearDown(self):
        from pcc.config import CONFIG
        CONFIG.data_dir = self._orig_dir
        CONFIG.role = self._orig_role
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _write(self, name: str, body: str) -> str:
        path = os.path.join(self.logs_dir, name)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(body)
        return path

    def _app(self):
        from pcc import api_system
        from pcc.web import App, Router

        class _Auth:
            def require_admin(self, req):
                return None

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

    def _call(self, method, path, body=None):
        import urllib.parse
        from pcc.util import ApiError
        from pcc.web import Request
        app = self._app()
        req = Request()
        req.method = method
        path, _, qs = path.partition("?")
        req.path = path
        req.raw_path = path
        req.query = urllib.parse.parse_qs(qs) if qs else {}
        req.body = json.dumps(body or {}).encode()
        req.ctx = {"user": {"id": 1, "username": "tester", "role": "admin"},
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

    # -- 列表 --------------------------------------------------------------
    def test_list_endpoint_shape(self):
        self._write("install-20260101T000000Z.log",
                    '{"ts":1,"event":"begin","level":"info","step":"begin",'
                    '"msg":"开始","detail":{"mode":"install","role":"server",'
                    '"version":"0.2.0","commit":"abc1234","distro":"d","kernel":"k","arch":"a"}}\n'
                    '{"ts":2,"event":"done","level":"info","step":"done",'
                    '"msg":"完成","detail":{"result":"ok","exit_code":0}}\n')
        status, body = self._call("GET", "/api/oplog/install-logs")
        self.assertEqual(status, 200)
        self.assertEqual(body["count"], 1)
        item = body["items"][0]
        self.assertEqual(item["id"], "install-20260101T000000Z")
        self.assertEqual(item["result"], "ok")
        self.assertEqual(item["role"], "server")
        self.assertEqual(item["version"], "0.2.0")
        self.assertIn("download_url", item)
        self.assertEqual(body["keep"], 20)

    def test_detail_endpoint_returns_text(self):
        self._write("install-20260101T000000Z.log",
                    '{"ts":1,"event":"begin","level":"info","step":"begin",'
                    '"msg":"开始","detail":{"mode":"install"}}\n'
                    'cp: cannot stat web/dist\n')
        status, body = self._call(
            "GET", "/api/oplog/install-logs/install-20260101T000000Z")
        self.assertEqual(status, 200)
        self.assertIn("cannot stat", body["text"])
        self.assertFalse(body["truncated"])
        self.assertEqual(body["id"], "install-20260101T000000Z")

    def test_detail_endpoint_truncates_at_1mib(self):
        big = "x" * (1024 * 1024 + 500)
        self._write("install-20260101T000001Z.log", big)
        status, body = self._call("GET", "/api/oplog/install-logs/install-20260101T000001Z")
        self.assertEqual(status, 200)
        self.assertTrue(body["truncated"])
        self.assertLessEqual(len(body["text"].encode("utf-8")), 1024 * 1024)
        self.assertIn("截断", body["note"])

    def test_detail_endpoint_rejects_traversal_and_unknown(self):
        for bad in ("../etc/passwd", "install-..%2F..%2Fetc", "nope"):
            status, _ = self._call("GET", f"/api/oplog/install-logs/{bad}")
            self.assertIn(status, (400, 404), f"{bad} 必须被拒绝，实际 {status}")

    def test_detail_is_sanitized(self):
        self._write("install-20260101T000002Z.log",
                    "PCC_ADMIN_PASS=hunter2\n--admin-pass hunter2\n")
        status, body = self._call("GET", "/api/oplog/install-logs/install-20260101T000002Z")
        self.assertEqual(status, 200)
        self.assertNotIn("hunter2", body["text"], "下载内容必须脱敏")

    # -- 保留 20 份 ---------------------------------------------------------
    def test_retention_keeps_20_files_and_never_the_newest(self):
        from pcc import oplog
        base = time.time() - 100000
        for i in range(25):
            path = self._write(f"install-20260101T00{i:04d}Z.log", "line\n")
            os.utime(path, (base + i * 60, base + i * 60))
        out = oplog.prune_install_logs(self.tmp, keep=20)
        self.assertEqual(out["deleted_count"], 5)
        left = sorted(os.listdir(self.logs_dir))
        self.assertEqual(len(left), 20)
        self.assertIn("install-20260101T000024Z.log", left, "最新一份不能被删")
        self.assertNotIn("install-20260101T000000Z.log", left, "最旧的 5 份要被删")

    def test_retention_only_touches_install_logs(self):
        from pcc import oplog
        other = self._write("server.log", "keep me\n")
        for i in range(21):
            self._write(f"install-20260101T00{i:04d}Z.log", "line\n")
        out = oplog.prune_install_logs(self.tmp, keep=20)
        self.assertEqual(out["deleted_count"], 1)
        self.assertTrue(os.path.exists(other))

    def test_retention_does_not_touch_oplog_rows(self):
        from pcc import oplog
        log = self._write("install-20260101T000000Z.log",
                          '{"ts":1,"event":"begin","detail":{"mode":"install"}}\n')
        db = _db(self.db.path)
        oplog.ingest_install_log(db, log, role="server", mode="install",
                                 result="ok", exit_code=0)
        before = oplog.query(db, source="install")["total"]
        for i in range(30):
            self._write(f"install-2026010{i % 9}T00{i:04d}Z.log", "line\n")
        oplog.prune_install_logs(self.tmp, keep=20, db=db)
        self.assertEqual(oplog.query(db, source="install")["total"], before,
                         "清理安装日志只删文件，不能删 oplog 行")


# =========================================================================== 7. 接线 / 文档
class WiringTest(unittest.TestCase):
    def _read(self, name: str) -> str:
        with open(os.path.join(ROOT, name), encoding="utf-8") as fh:
            return fh.read()

    def test_install_sh_has_log_infrastructure(self):
        sh = self._read("install.sh")
        for needle in ("install_log_begin()", "install_log_phase_begin()",
                       "install_log_phase_end()", "install_log_finalize()",
                       "install_log_on_exit()", "install_log_seed()",
                       "say_secret()", "install_log_kctl_state()"):
            self.assertIn(needle, sh, f"install.sh 缺 {needle}")

    def test_install_and_update_both_start_a_log(self):
        sh = self._read("install.sh")
        self.assertIn("install_log_begin install", sh)
        self.assertIn("install_log_begin update", sh)
        self.assertEqual(sh.count("install_log_finalize 0"), 2,
                         "install_role / update_role 都要收尾写 oplog")

    def test_die_records_failure(self):
        sh = self._read("install.sh")
        start = sh.index("die()  {")
        body = sh[start:sh.index("}", start)]
        self.assertIn("install_log_fail", body)

    def test_trap_is_registered(self):
        sh = self._read("install.sh")
        self.assertIn("trap install_log_on_exit EXIT", sh)

    def test_proxyctl_has_oplog_subcommand(self):
        tool = self._read("proxyctl")
        self.assertIn("oplog_cmd()", tool)
        self.assertIn("oplog)       oplog_cmd", tool)
        self.assertIn("proxyctl oplog list", tool)

    def test_syntax(self):
        for name in ("install.sh", "proxyctl"):
            proc = subprocess.run(["bash", "-n", os.path.join(ROOT, name)],
                                  capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, f"{name}: {proc.stderr}")

    def test_docs_describe_format_and_location(self):
        doc = self._read(os.path.join("docs", "23-install-log.md"))
        for needle in ("install-<UTC>.log", "JSON Lines", "proxyctl oplog seed",
                       "/var/log/pcc-install", "logs/"):
            self.assertIn(needle, doc, f"文档缺 {needle}")


if __name__ == "__main__":
    unittest.main()
