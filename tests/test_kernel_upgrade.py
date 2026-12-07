"""内核升级（PCC 侧）的接口契约测试。

用户原话："我更新内核之后，它会自己去重启，尝试能否重启成功。成功就成功；**如果重启失败，
应该有个回退，返回原本的内核版本**。可以做到吗？"

这里钉的不是实现细节，而是**PCC 与内核之间的契约**：
  * 能力闸门：kctl 声明了 `server.upgrade` 才算支持；xray / mihomo / sing-box 没有这条命令
    → 如实 `supported=false` + 具体缺什么（绝不假装能升）；
  * 预览透传 `--dry-run`，把「当前 / 目标 / 会重启哪些单元 / 断流预估」摊平；
  * 执行把内核返回的**五态原样**映射成 job 状态：OK / NOOP / PREFLIGHT_FAILED /
    ROLLED_BACK / ROLLBACK_FAILED —— 前端只按 code 上色，PCC 不重算；
  * 失败**不吞**：内核的 code / message / data（含 binary_backup、kernel_error、errors、
    manual_commands）一个都不丢；
  * `POST` 必须 admin + 显式确认令牌（428），非 admin 一律 403 且**一次 kctl 都不跑**；
  * 审计留下 start 与终态两条记录。

数据全部来自**假 kctl.sh**（只按 argv 输出写死 JSON + 往 --progress-file 写进度），
不碰本机任何服务、不下载任何东西。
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

from pcc import kernel_upgrade as ku  # noqa: E402

ENV_KCTL = "PCC_KERNEL_{}_KCTL"
WEB = os.path.join(ROOT, "web", "src")


# --------------------------------------------------------------------------- 假 kctl
def _write_kctl(dir_: str, body: str) -> str:
    path = os.path.join(dir_, "kctl.sh")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("#!/usr/bin/env bash\nset -u\n" + body)
    os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


#: 支持升级的假 kctl：capabilities 里声明 server.upgrade；
#: `server upgrade --dry-run` 走预演分支；真升级先往 --progress-file 写两行进度再吐结果。
KCTL_SUPPORTED = r'''
args="$*"
if [[ "$args" == *capabilities* ]]; then
  cat <<'JSON'
{"ok":true,"code":"OK","message":"ok","data":{"commands":{"server.upgrade":{"supported":true,"since":13},"server.nodes":{"supported":true,"since":2},"server.doctor":{"supported":true,"since":11}}},"meta":{"schema":1,"project":"hysteria2"}}
JSON
  exit 0
fi
pf=""
prev=""
for a in "$@"; do
  if [[ "$prev" == "--progress-file" ]]; then pf="$a"; fi
  prev="$a"
done
if [[ "$args" == *"--dry-run"* ]]; then
  cat <<JSON
{"ok":true,"code":"NOOP","message":"可升级=true","data":{"dry_run":true,"upgradable":true,"from_version":"2.12.3","to_version":"2.14.0","units":[{"name":"hysteria-server@n1.service","unit":"hysteria-server@n1","node":"n1","kind":"instance","state_before":"active","state_after":"active","left_untouched":false},{"name":"hysteria-server@n2.service","unit":"hysteria-server@n2","node":"n2","kind":"instance","state_before":"inactive","state_after":"inactive","left_untouched":true}],"estimate":{"active_units":1,"units":2,"per_unit_ms":2500,"sequential_ms":2500,"restart_units":["hysteria-server@n1"],"note":"逐个单元串行重启：单节点断流≈2500ms"},"verify":{"mode":"release-digest","expected_sha256":"aaaa"},"reason":""},"meta":{"schema":1,"project":"hysteria2"}}
JSON
  exit 0
fi
if [[ -n "$pf" ]]; then
  printf '{"ts":1,"stage":"download","pct":20,"detail":"下载 hysteria-linux-amd64"}\n' >>"$pf"
  printf '{"ts":2,"stage":"restart","pct":84,"detail":"重启 hysteria-server@n1.service"}\n' >>"$pf"
fi
cat "$PCC_TEST_UP_RESULT"
exit "${PCC_TEST_UP_RC:-0}"
'''


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="pcc-upgrade-")
        ku.reset_jobs()
        from pcc import kernelcli
        kernelcli.invalidate()

    def tearDown(self):
        for var in list(os.environ):
            if var.startswith("PCC_KERNEL_") or var.startswith("PCC_TEST_"):
                del os.environ[var]
        from pcc import kernelcli
        kernelcli.invalidate()

    # ------------------------------------------------------------------ 工具
    def use_kctl(self, project: str, body: str = KCTL_SUPPORTED) -> str:
        d = os.path.join(self.tmp, project)
        os.makedirs(d, exist_ok=True)
        path = _write_kctl(d, body)
        os.environ[ENV_KCTL.format(project.upper().replace("-", "_"))] = path
        from pcc import kernelcli
        kernelcli.invalidate()
        return path

    def result_doc(self, code: str, data: dict | None = None, ok: bool | None = None,
                   message: str = "done") -> str:
        """把内核 doc 落到文件，假 kctl 直接 cat 它（保持"内核原文"形状）。"""
        if ok is None:
            ok = code in ("OK", "NOOP")
        doc = {"ok": ok, "code": code, "message": message,
               "data": data or {}, "meta": {"schema": 1, "project": "hysteria2"}}
        p = os.path.join(self.tmp, "result.json")
        with open(p, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(doc, ensure_ascii=False))
        os.environ["PCC_TEST_UP_RESULT"] = p
        os.environ["PCC_TEST_UP_RC"] = "0" if ok else "1"
        return p

    def wait_job(self, project: str, job_id: str, timeout: float = 20.0) -> dict:
        deadline = time.time() + timeout
        while time.time() < deadline:
            j = ku.job(project, job_id)
            if j["state"] not in ("queued", "running"):
                return j
            time.sleep(0.05)
        self.fail(f"升级任务在 {timeout}s 内没有结束: {ku.job(project, job_id)}")

    def run_upgrade(self, project: str = "hysteria2", **kw) -> dict:
        out = ku.start(project, **kw)
        return self.wait_job(project, out["job_id"])


# --------------------------------------------------------------------------- 能力闸门
class SupportGateTests(Base):
    def test_hysteria2_supported_when_kctl_declares_it(self):
        self.use_kctl("hysteria2")
        info = ku.support("hysteria2")
        self.assertTrue(info["supported"], info)
        self.assertEqual(info["since"], 13)
        self.assertTrue(info["rollback"])

    def test_other_kernels_report_unsupported_with_needs(self):
        """xray / mihomo / sing-box：不能说"支持"，而且要说清缺什么。"""
        for project in ("xray", "mihomo", "sing-box"):
            body = r'''
cat <<'JSON'
{"ok":true,"code":"OK","message":"ok","data":{"commands":{"server.nodes":{"supported":true,"since":3}}},"meta":{"schema":1,"project":"xray"}}
JSON
'''
            self.use_kctl(project, body)
            info = ku.support(project)
            self.assertFalse(info["supported"], info)
            self.assertTrue(info["reason"])
            self.assertTrue(info["needs"], f"{project} 必须写清要补什么")
            self.assertIn("server.upgrade", info["reason"])

    def test_missing_kctl_is_unsupported_not_crash(self):
        os.environ[ENV_KCTL.format("HYSTERIA2")] = os.path.join(self.tmp, "nope", "kctl.sh")
        from pcc import kernelcli
        kernelcli.invalidate()
        info = ku.support("hysteria2")
        self.assertFalse(info["supported"])
        self.assertIn("kctl", info["reason"])

    def test_unknown_project(self):
        info = ku.support("nginx")
        self.assertFalse(info["supported"])
        self.assertIn("未知内核", info["reason"])


# --------------------------------------------------------------------------- 预览
class PlanTests(Base):
    def test_plan_passes_dry_run_and_flattens_fields(self):
        self.use_kctl("hysteria2")
        plan = ku.plan("hysteria2")
        self.assertTrue(plan["available"], plan)
        self.assertEqual(plan["from_version"], "2.12.3")
        self.assertEqual(plan["to_version"], "2.14.0")
        self.assertTrue(plan["upgradable"])
        self.assertEqual(plan["restart_units"], ["hysteria-server@n1"])
        self.assertEqual(plan["units"][0]["name"], "hysteria-server@n1.service")
        self.assertEqual(plan["units"][1]["state_before"], "inactive")
        self.assertTrue(plan["units"][1]["left_untouched"])
        self.assertIn("断流", plan["estimate"]["note"])
        self.assertEqual(plan["verify"]["mode"], "release-digest")

    def test_plan_degraded_when_unsupported(self):
        self.use_kctl("mihomo", 'echo \'{"ok":true,"code":"OK","message":"","data":{"commands":{}},"meta":{"schema":1,"project":"mihomo"}}\'\n')
        plan = ku.plan("mihomo")
        self.assertFalse(plan["available"])
        self.assertFalse(plan["supported"])
        self.assertTrue(plan["reason"])

    def test_plan_swallows_kernel_error_into_reason(self):
        """kctl 报错不该让 UI 500：如实给 available=false + 内核原文。"""
        self.use_kctl("hysteria2", r'''
if [[ "$*" == *capabilities* ]]; then
  echo '{"ok":true,"code":"OK","message":"","data":{"commands":{"server.upgrade":{"supported":true,"since":13}}},"meta":{"schema":1,"project":"hysteria2"}}'
  exit 0
fi
echo '{"ok":false,"code":"NETWORK_ERROR","message":"访问上游 release 失败","data":null,"meta":{"schema":1,"project":"hysteria2"}}'
exit 7
''')
        plan = ku.plan("hysteria2")
        self.assertFalse(plan["available"])
        self.assertEqual(plan["kernel_code"], "NETWORK_ERROR")
        self.assertIn("上游", plan["reason"])


# --------------------------------------------------------------------------- 五态
class FiveStateTests(Base):
    """状态机五态：PCC 只映射，不重算。"""

    CASES = [
        ("OK", "succeeded", "升级成功", "ok"),
        ("NOOP", "noop", "已是目标版本", "ok"),
        ("PREFLIGHT_FAILED", "aborted", "已中止（生产未动）", "bad"),
        ("ROLLED_BACK", "rolled_back", "已自动回退", "warn"),
        ("ROLLBACK_FAILED", "rollback_failed", "回滚失败：需要人工", "bad"),
    ]

    def test_each_state_maps_to_job_state(self):
        for code, job_state, _label, _tone in self.CASES:
            with self.subTest(code=code):
                ku.reset_jobs()
                self.use_kctl("hysteria2")
                self.result_doc(code, {"from_version": "2.12.3", "to_version": "2.14.0",
                                       "binary_backup": f"/tmp/bak/{code}",
                                       "rolled_back": code in ("ROLLED_BACK", "ROLLBACK_FAILED"),
                                       "rollback_verified": code == "ROLLED_BACK"},
                                message=f"kernel says {code}")
                job = self.run_upgrade()
                self.assertEqual(job["kernel_state"], code)
                self.assertEqual(job["state"], job_state)
                self.assertEqual(job["label"], _label)
                self.assertEqual(job["tone"], _tone)

    def test_rolled_back_keeps_kernel_original_text_and_backup(self):
        """已回退：内核原文 + 备份路径必须透出（用户要照着核对/手工救）。"""
        self.use_kctl("hysteria2")
        self.result_doc("ROLLED_BACK", {
            "from_version": "2.12.3", "to_version": "2.14.0",
            "binary_backup": "/tmp/hy2-kernel-backup/20261207T035022Z-2.14.0/hysteria-2.14.0",
            "binary_sha256_before": "fc25", "binary_sha256_after": "fc25",
            "rolled_back": True, "rollback_verified": True,
            "kernel_error": "FATAL runtime error: quic: failed to listen",
            "errors": ["重启后验证失败: hysteria-server@n1.service（not_stable）"],
            "units": [{"name": "hysteria-server@n1.service", "unit": "hysteria-server@n1",
                       "node": "n1", "state_before": "active", "state_after": "active",
                       "restarted": True, "verify_ok": False, "restart_ms": 793,
                       "rollback_restarted": True, "port": 10000, "port_listening": False}],
        }, message="升级失败 → 已自动回退")
        job = self.run_upgrade()
        self.assertTrue(job["rolled_back"])
        self.assertTrue(job["rollback_verified"])
        self.assertIn("hy2-kernel-backup", job["binary_backup"])
        self.assertIn("quic", job["kernel_error"])
        self.assertEqual(job["units"][0]["restart_ms"], 793)
        self.assertTrue(job["units"][0]["rollback_restarted"])
        self.assertIn("已自动回退", job["message"])

    def test_rollback_failed_exposes_manual_commands(self):
        self.use_kctl("hysteria2")
        self.result_doc("ROLLBACK_FAILED", {
            "from_version": "2.12.3", "to_version": "2.14.0",
            "binary_backup": "/tmp/bak/hysteria-2.12.3", "rolled_back": True,
            "rollback_verified": False,
            "manual_commands": ["install -m 0755 /tmp/bak/hysteria-2.12.3 /usr/local/bin/hysteria",
                                "systemctl restart hysteria-server@n1.service"],
            "errors": ["回退后端口未监听: hysteria-server@n1:10000"],
        }, message="回退未通过复核")
        job = self.run_upgrade()
        self.assertEqual(job["state"], "rollback_failed")
        self.assertFalse(job["rollback_verified"])
        self.assertEqual(len(job["manual_commands"]), 2)
        self.assertIn("systemctl restart", job["manual_commands"][1])


# --------------------------------------------------------------------------- 失败不吞
class FailureIsNotSwallowedTests(Base):
    def test_kernel_failure_keeps_code_data_and_errors(self):
        self.use_kctl("hysteria2")
        self.result_doc("PREFLIGHT_FAILED", {
            "from_version": "2.14.0", "to_version": "9.9.9",
            "stage": "preflight", "reason": "config_rejected",
            "changed": False,
            "per_node": [{"name": "n1", "preflight": "failed", "config_ok": False,
                          "reason": "", "log_tail": ["FATAL invalid config: acl"]}],
            "errors": ["新二进制解析不了这些节点的配置: n1（已中止，生产仍是旧内核）"],
        }, message="配置预检失败：新内核解析不了节点 yaml，已中止（生产未动）")
        job = self.run_upgrade()
        self.assertEqual(job["state"], "aborted")
        self.assertEqual(job["kernel_state"], "PREFLIGHT_FAILED")
        self.assertFalse(job["rolled_back"])
        self.assertEqual(job["message"], "配置预检失败：新内核解析不了节点 yaml，已中止（生产未动）")
        self.assertIn("n1", job["per_node"][0]["name"])
        self.assertEqual(job["per_node"][0]["preflight"], "failed")
        self.assertIn("已中止", job["result"]["data"]["errors"][0])

    def test_cli_error_becomes_error_state_not_exception(self):
        """kctl 退货（VERSION_NOT_FOUND 之类）：job 里如实记，接口不炸。"""
        self.use_kctl("hysteria2")
        self.result_doc("VERSION_NOT_FOUND", None,
                        message="版本不存在: 2.13.99（上游 tag 形如 app/v2.13.99）")
        job = self.run_upgrade(to="2.13.99")
        self.assertEqual(job["state"], "error")
        self.assertEqual(job["kernel_state"], "VERSION_NOT_FOUND")
        self.assertEqual(job["label"], "目标版本不存在")
        self.assertIn("2.13.99", job["message"])
        self.assertIn("2.13.99", job["error"])

    def test_progress_file_is_consumed(self):
        """进度只可能来自 --progress-file（stdout 只有最后一行 JSON）→ 必须读它。"""
        self.use_kctl("hysteria2")
        self.result_doc("OK", {"from_version": "2.12.3", "to_version": "2.14.0",
                               "binary_backup": "/tmp/bak/x", "changed": True},
                        message="升级成功: 2.12.3 → 2.14.0")
        job = self.run_upgrade()
        stages = [s["stage"] for s in job["stages"]]
        self.assertIn("download", stages)
        self.assertIn("restart", stages)
        self.assertGreaterEqual(job["pct"], 84)


# --------------------------------------------------------------------------- 审计
class AuditTests(Base):
    def _db(self):
        from pcc.db import Database
        db = Database(os.path.join(self.tmp, "pcc.db"))
        db.init()
        return db

    def test_start_and_finish_are_audited(self):
        self.use_kctl("hysteria2")
        self.result_doc("ROLLED_BACK", {"from_version": "2.12.3", "to_version": "2.14.0",
                                        "binary_backup": "/tmp/bak/x", "rolled_back": True,
                                        "rollback_verified": True},
                        message="回退了")
        db = self._db()
        out = ku.start("hysteria2", to="latest", actor="alice", ip="127.0.0.1", db=db)
        self.wait_job("hysteria2", out["job_id"])
        # 加 id 兜底：start 与终态两条审计可能落在同一微秒，只按 ts 排序在
        # SQLite 里不稳定（全量跑时偶发把 start 当成"终态"断言失败）。
        rows = [dict(r) for r in db.q(
            "SELECT actor, action, target, result FROM audit ORDER BY ts, id")]
        actions = [r["action"] for r in rows]
        self.assertIn("kernel.upgrade.start", actions)
        self.assertTrue(any(a.startswith("kernel.upgrade.rolled_back") for a in actions), actions)
        start = next(r for r in rows if r["action"] == "kernel.upgrade.start")
        self.assertEqual(start["actor"], "alice")
        self.assertIn(out["job_id"], start["target"])
        fin = next(r for r in rows if r["action"] != "kernel.upgrade.start")
        self.assertEqual(fin["result"], "failed")

    def test_audit_failure_does_not_break_upgrade(self):
        """审计表写不进去也不能让升级"看起来失败"。"""
        self.use_kctl("hysteria2")
        self.result_doc("OK", {"from_version": "2.12.3", "to_version": "2.14.0"},
                        message="成功")
        db = self._db()
        db.audit = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("db is locked"))
        job = self.run_upgrade(db=db)
        self.assertEqual(job["state"], "succeeded")


# --------------------------------------------------------------------------- HTTP 端点
class _AuthStub:
    """最小 auth 桩：角色可控；require_admin 与真实现同语义（403 forbidden）。"""

    def __init__(self, role: str = "admin"):
        self.role = role

    def authenticate_user(self, req):
        req.ctx["user"] = {"id": 1, "username": "tester", "role": self.role}
        return req.ctx["user"]

    def check_csrf(self, req):
        return None

    def require_admin(self, req):
        from pcc.util import forbidden
        if (req.ctx.get("user") or {}).get("role") != "admin":
            raise forbidden("admin required")


class ApiTests(Base):
    def setUp(self):
        super().setUp()
        from pcc.config import CONFIG
        self._old_role = CONFIG.role
        CONFIG.role = "server"        # 能力闸门读 CONFIG.role（与真实部署一致）

    def tearDown(self):
        from pcc.config import CONFIG
        CONFIG.role = self._old_role
        super().tearDown()

    def _app(self, role: str = "admin"):
        from pcc.web import App, Router
        from pcc import api_kernel_upgrade
        router = Router()
        ctx = type("Ctx", (), {"db": None})()

        class _Ctx:
            db = None

        api_kernel_upgrade.register(router, _Ctx())
        app = App(router, _AuthStub(role))
        return app

    def _call(self, method: str, path: str, body=None, role: str = "admin"):
        from pcc.util import ApiError
        from pcc.web import Request
        app = self._app(role)
        req = Request()
        req.method = method
        req.path = path
        req.query = {}
        req.body = json.dumps(body or {}).encode()
        req.ctx = {}
        req.client_ip = "127.0.0.1"
        try:
            resp = app.handle(req)
            body = getattr(resp, "body", None)
            if isinstance(body, (bytes, bytearray)):
                body = json.loads(body.decode("utf-8") or "null")
            return getattr(resp, "status", 200), body
        except ApiError as e:
            return e.status, {"code": e.code, "message": e.message,
                              "detail": getattr(e, "detail", None)}

    def test_non_admin_is_denied_and_kctl_never_runs(self):
        self.use_kctl("hysteria2")
        called = []
        orig = ku.start
        ku.start = lambda *a, **k: called.append(a) or {}
        try:
            status, payload = self._call("POST", "/api/kernels/hysteria2/upgrade",
                                         {"to": "latest", "confirm": "kernel.upgrade"},
                                         role="user")
        finally:
            ku.start = orig
        self.assertEqual(status, 403, payload)
        self.assertEqual(payload["code"], "forbidden")
        self.assertEqual(called, [], "非 admin 不允许碰 kctl")

    def test_confirmation_token_required(self):
        self.use_kctl("hysteria2")
        status, payload = self._call("POST", "/api/kernels/hysteria2/upgrade",
                                     {"to": "latest"})
        self.assertEqual(status, 428, payload)
        self.assertEqual(payload["detail"]["confirm_required"], "kernel.upgrade")

    def test_bad_params_rejected_before_kctl(self):
        self.use_kctl("hysteria2")
        status, _ = self._call("POST", "/api/kernels/hysteria2/upgrade",
                               {"to": "latest", "from_file": "/x", "confirm": "kernel.upgrade"})
        self.assertEqual(status, 400)
        status, _ = self._call("POST", "/api/kernels/hysteria2/upgrade",
                               {"to": "latest", "sha256": "zz", "confirm": "kernel.upgrade"})
        self.assertEqual(status, 400)
        status, _ = self._call("POST", "/api/kernels/nope/upgrade", {"confirm": "kernel.upgrade"})
        self.assertEqual(status, 404)

    def test_unsupported_kernel_returns_409_with_needs(self):
        self.use_kctl("xray", '''
echo '{"ok":true,"code":"OK","message":"","data":{"commands":{"server.nodes":{"supported":true,"since":3}}},"meta":{"schema":1,"project":"xray"}}'
''')
        status, payload = self._call("POST", "/api/kernels/xray/upgrade",
                                     {"to": "latest", "confirm": "kernel.upgrade"})
        self.assertEqual(status, 409, payload)
        self.assertEqual(payload["code"], "upgrade_unsupported")
        self.assertTrue(payload["detail"]["needs"])

    def test_post_returns_job_and_polling_works(self):
        self.use_kctl("hysteria2")
        self.result_doc("OK", {"from_version": "2.12.3", "to_version": "2.14.0",
                               "binary_backup": "/tmp/bak/h", "changed": True},
                        message="升级成功: 2.12.3 → 2.14.0")
        status, payload = self._call("POST", "/api/kernels/hysteria2/upgrade",
                                     {"to": "latest", "confirm": "kernel.upgrade"})
        self.assertEqual(status, 200, payload)
        job_id = payload["job_id"]
        self.assertTrue(payload["poll"].endswith(job_id))
        job = self.wait_job("hysteria2", job_id)
        self.assertEqual(job["state"], "succeeded")
        self.assertEqual(job["to_version"], "2.14.0")

    def test_preview_is_read_only_and_available(self):
        self.use_kctl("hysteria2")
        status, payload = self._call("GET", "/api/kernels/hysteria2/upgrade")
        self.assertEqual(status, 200, payload)
        self.assertTrue(payload["available"])
        self.assertEqual(payload["restart_units"], ["hysteria-server@n1"])
        self.assertIn("ROLLED_BACK", payload["states"])


# --------------------------------------------------------------------------- 前端接线
class WorkspaceWiringTests(unittest.TestCase):
    """前端只认那一条路：`askDanger('update')` **分流**到升级弹窗（不再先弹通用确认），
    「原生功能」列表里点同一动作也走同一弹窗；弹窗只用 `/api/kernels/<p>/upgrade*`。"""

    @classmethod
    def setUpClass(cls):
        with open(os.path.join(WEB, "pages", "KernelWorkspace.tsx"), encoding="utf-8") as fh:
            cls.src = fh.read()

    def test_update_click_opens_upgrade_modal_instead_of_generic_confirm(self):
        self.assertIn("kind === 'update' && projectId === 'hysteria2' && action.id === 'core.update_kernel'", self.src)
        self.assertIn("setUpgradeOpen(true)", self.src)
        # runAction 兜底同一条（从动作列表点也一样）
        self.assertIn("if (projectId === 'hysteria2' && a.id === 'core.update_kernel') { setUpgradeOpen(true); return }", self.src)

    def test_modal_uses_only_the_upgrade_endpoints(self):
        i = self.src.index("function KernelUpgradeModal")
        body = self.src[i:]
        self.assertIn("/api/kernels/${projectId}/upgrade`", body)
        self.assertIn("/api/kernels/${projectId}/upgrade`, {", body)
        self.assertIn("/api/kernels/${projectId}/upgrade/jobs/${jobId}`", body)
        # 确认令牌 + 只允许 latest（版本号由内核解析）
        self.assertIn("confirm: 'kernel.upgrade'", body)
        self.assertIn("to: 'latest'", body)

    def test_three_state_copy_is_present(self):
        body = self.src
        for text in ("升级成功", "已自动回退到升级前版本", "回滚失败：需要人工",
                     "已中止：生产未改动", "手工恢复命令", "备份路径"):
            self.assertIn(text, body, f"缺少三态文案: {text}")
        # 五态 → 三色：内核 code 直接决定颜色，不在前端重新判断
        self.assertIn("ROLLED_BACK", body)
        self.assertIn("ROLLBACK_FAILED", body)
        self.assertIn("PREFLIGHT_FAILED", body)

    def test_preview_lists_units_and_estimate(self):
        body = self.src[self.src.index("function KernelUpgradeModal"):]
        self.assertIn("会重启这些单元", body)
        self.assertIn("restart_units", body)
        self.assertIn("estimate", body)
        self.assertIn("断流", body)


if __name__ == "__main__":
    unittest.main()
