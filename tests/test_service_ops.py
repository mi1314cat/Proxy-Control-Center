"""「简单操作」直连执行：四个内核 × 三个动词的选路 + 三态结果 + 审计（PCC 2.1）。

用户原话（这是本文件的唯一需求来源）：

    我点击启动，感觉它直接调用了终端，这种简单操作就尽量给个提示就好，
    不要去终端。可以有个启动动画，但去终端是多此一举。

所以这里钉住四件事：

  1. **选路判定**（纯函数 `serviceops.decide_route`）：
     HY2 服务端 → `kctl server node <op> --name N`；xray/mihomo/sing-box →
     `kctl service <op>`（capabilities 里有 `service.control` 才走）；kctl 缺失或
     旧版 → PCC 执行器直调 `systemctl`。**四个内核 × 三个动词逐条断言**，不许只有
     一条"happy path"。

  2. **三态结果**：成功 = `ok:true` + 单元真状态；失败 = `ok:false` + kctl/systemctl
     原文 + `journal_tail`（前端 toast 的「查看日志」就靠它）；连单元都判定不出来 =
     `code:NO_UNIT`。退出码说成功但单元状态不对时，必须降级成 `STATE_MISMATCH`。

  3. **审计 + 快照刷新**：每次动作都写一条 `service.<op>` 审计，并把 cores 行的
     `service_status` / `last_check` 刷成动作**之后**的真实状态。RN 上 2026-12-07
     01:57 的启动没刷快照，`GET /api/cores` 一直显示 inactive —— 用户看到的"已停止"
     就是那份陈旧快照。

  4. **HTTP 面**：`POST /api/kernels/{project}/service` 必须是 admin 路由，失败时
     `code=service_failed` 且 detail 里带 journal 原文（不能只回一句"失败"）。

全部用**假 kctl.sh / 假 systemctl**（只按 argv 回写死 JSON 并记录调用），不依赖本机
装了哪个内核，也不执行任何真实内核脚本。
"""
from __future__ import annotations

import json
import os
import stat
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))

CORE_UNIT = {
    "xray": "xrayls.service",
    "mihomo": "mihomo.service",
    "sing-box": "sing-box.service",
}

#: 新版 kctl 的 capabilities（三个内核都声明 service.control）
CAPS_NEW = {
    "schema": 1, "role": "server",
    "commands": {
        "version": {"supported": True},
        "status": {"supported": True},
        "service.control": {"supported": True, "since": 1},
    },
}
#: 老版 kctl：没有 service.control（RN 上装过的旧 kctl 就是这样）
CAPS_OLD = {"schema": 1, "commands": {"version": {"supported": True}}}

#: HY2 的 capabilities：service.* 刻意 UNSUPPORTED，只有节点级命令
CAPS_HY2 = {
    "schema": 2, "role": "server",
    "commands": {
        "service.control": {"supported": False,
                            "reason": "PCC 不接管 HY2 服务控制（HY2 由 SSH 手工管理）"},
        "server.node.start": {"supported": True},
        "server.node.stop": {"supported": True},
        "server.node.restart": {"supported": True},
    },
}

_FAKE_KCTL = """#!/bin/bash
# 假 kctl：记录 argv，回放固定 JSON（不碰任何真实内核）
#   capabilities -> $FAKE_KCTL_CAPS（能力文档要按内核/版本不同）
#   其它        -> $FAKE_KCTL_DATA（动作结果）
printf '%s\\n' "$*" >> "$FAKE_KCTL_REC"
if [ "$1" = "capabilities" ] && [ -n "${FAKE_KCTL_CAPS:-}" ] && [ -f "$FAKE_KCTL_CAPS" ]; then
  cat "$FAKE_KCTL_CAPS"
  exit 0
fi
cat "$FAKE_KCTL_DATA"
exit "${FAKE_KCTL_RC:-0}"
"""


def _doc(data: dict, *, ok: bool = True, code: str = "OK", message: str = "ok") -> str:
    return json.dumps({"ok": ok, "code": code, "message": message, "data": data,
                       "meta": {"schema": 1, "project": "test"}}, ensure_ascii=False)


# ===================================================================== 选路（纯函数）
class RouteDecisionTest(unittest.TestCase):
    """四个内核 × 三个动词的选路表——**逐条**断言，不做参数化省略。"""

    def route(self, project, op, *, role="server", caps=CAPS_NEW, kctl="/k/kctl.sh",
              unit="", node=""):
        from pcc import serviceops
        return serviceops.decide_route(project, role, op, caps=caps, kctl=kctl,
                                       unit=unit, node=node)

    def test_three_cores_go_through_kctl_service(self):
        for project in ("xray", "mihomo", "sing-box"):
            for op in ("start", "stop", "restart"):
                with self.subTest(project=project, op=op):
                    plan = self.route(project, op)
                    self.assertEqual(plan["route"], "kctl.service")
                    self.assertEqual(plan["argv"][:3], ["bash", "/k/kctl.sh", "service"])
                    self.assertEqual(plan["argv"][3], op)
                    self.assertEqual(plan["kctl_op"], ["service", op])
                    self.assertEqual(plan["unit"], CORE_UNIT[project])
                    self.assertIn("service.control", plan["reason"])

    def test_hy2_server_uses_node_level_commands(self):
        for op in ("start", "stop", "restart"):
            with self.subTest(op=op):
                plan = self.route("hysteria2", op, caps=CAPS_HY2, node="hnode2113")
                self.assertEqual(plan["route"], "kctl.node")
                self.assertEqual(plan["kctl_op"],
                                 ["server", "node", op, "--name", "hnode2113"])
                self.assertEqual(plan["unit"], "hysteria-server@hnode2113.service")
                self.assertIn(f"server.node.{op}", plan["reason"])

    def test_hy2_default_node_maps_to_primary_unit(self):
        plan = self.route("hysteria2", "restart", caps=CAPS_HY2, node="default")
        self.assertEqual(plan["route"], "kctl.node")
        self.assertEqual(plan["unit"], "hysteria-server.service")

    def test_hy2_without_node_falls_back_to_systemctl(self):
        """快栏没有节点上下文时不许瞎猜节点：直接按主单元 systemctl。"""
        plan = self.route("hysteria2", "start", caps=CAPS_HY2, node="")
        self.assertEqual(plan["route"], "systemctl")
        self.assertEqual(plan["argv"], ["systemctl", "start", "hysteria-server.service"])

    def test_missing_kctl_falls_back_to_systemctl(self):
        for project in ("xray", "mihomo", "sing-box"):
            for op in ("start", "stop", "restart"):
                with self.subTest(project=project, op=op):
                    plan = self.route(project, op, kctl="")
                    self.assertEqual(plan["route"], "systemctl")
                    self.assertEqual(plan["argv"],
                                     ["systemctl", op, CORE_UNIT[project]])

    def test_old_kctl_without_service_control_falls_back(self):
        plan = self.route("sing-box", "stop", caps=CAPS_OLD)
        self.assertEqual(plan["route"], "systemctl")
        self.assertEqual(plan["argv"], ["systemctl", "stop", "sing-box.service"])
        self.assertIn("旧版", plan["reason"])

    def test_no_unit_and_no_kctl_reports_none(self):
        from pcc import serviceops
        plan = serviceops.decide_route("not-a-kernel", "server", "start", caps=None,
                                       kctl="", unit="")
        self.assertEqual(plan["route"], "none")
        self.assertEqual(plan["argv"], [])
        self.assertTrue(plan["reason"])

    def test_explicit_unit_wins_over_mapping(self):
        plan = self.route("hysteria2", "start", caps=CAPS_HY2, node="",
                          unit="hysteria-server@custom.service")
        self.assertEqual(plan["unit"], "hysteria-server@custom.service")

    def test_unknown_op_is_rejected(self):
        from pcc import serviceops
        with self.assertRaises(ValueError):
            serviceops.decide_route("sing-box", "server", "reload", caps=CAPS_NEW,
                                    kctl="/k")

    def test_state_judgement(self):
        from pcc import serviceops
        self.assertTrue(serviceops._state_ok("start", "active"))
        self.assertFalse(serviceops._state_ok("start", "inactive"))
        self.assertTrue(serviceops._state_ok("stop", "inactive"))
        self.assertTrue(serviceops._state_ok("stop", "failed"))
        self.assertFalse(serviceops._state_ok("stop", "active"))


# ===================================================================== 执行（三态）
class _FakeKctlBase(unittest.TestCase):
    def setUp(self):
        from pcc import kernelcli
        self.tmp = tempfile.mkdtemp(prefix="pcc-svc-")
        self.rec = os.path.join(self.tmp, "calls.txt")
        self.data = os.path.join(self.tmp, "doc.json")
        self.bin = os.path.join(self.tmp, "kctl.sh")
        with open(self.bin, "w", encoding="utf-8") as fh:
            fh.write(_FAKE_KCTL)
        os.chmod(self.bin, os.stat(self.bin).st_mode | stat.S_IXUSR)
        self.caps_path = os.path.join(self.tmp, "caps.json")
        self.old_env = {k: os.environ.get(k) for k in
                        ("FAKE_KCTL_DATA", "FAKE_KCTL_REC", "FAKE_KCTL_RC",
                         "FAKE_KCTL_CAPS")}
        os.environ["FAKE_KCTL_DATA"] = self.data
        os.environ["FAKE_KCTL_REC"] = self.rec
        os.environ["FAKE_KCTL_CAPS"] = self.caps_path
        os.environ.pop("FAKE_KCTL_RC", None)
        self.write_caps(CAPS_NEW)
        self.state = "active"
        self.journal: list[str] = []
        self._old_state = None
        kernelcli.invalidate()
        self._patch()

    def _patch(self):
        """readers 的 systemd 状态、journal_tail 一律打桩：本机没 systemd 也测。"""
        from pcc import readers, serviceops
        self._old_state = (readers.systemd_state, readers.systemd_enabled,
                           serviceops.journal_tail)
        readers.systemd_state = lambda unit: self.state
        readers.systemd_enabled = lambda unit: True
        serviceops.journal_tail = lambda unit, lines=40: list(self.journal)

    def tearDown(self):
        from pcc import readers, serviceops
        (readers.systemd_state, readers.systemd_enabled,
         serviceops.journal_tail) = self._old_state
        for k, v in self.old_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def write_caps(self, caps: dict):
        with open(self.caps_path, "w", encoding="utf-8") as fh:
            fh.write(_doc(caps))

    def write_doc(self, text: str):
        with open(self.data, "w", encoding="utf-8") as fh:
            fh.write(text)

    def calls(self) -> list[str]:
        if not os.path.exists(self.rec):
            return []
        with open(self.rec, encoding="utf-8") as fh:
            return [ln.strip() for ln in fh if ln.strip()]


class RunThreeStatesTest(_FakeKctlBase):
    """成功 / 失败带原文 / 退出码与状态不一致——三种结果都要如实。"""

    def run_op(self, project, op, *, node="", caps=CAPS_NEW):
        from pcc import serviceops
        return serviceops.run(project, "server", op, node=node, caps=caps,
                              kctl_path=self.bin)

    def test_kctl_success_reports_unit_state(self):
        self.write_doc(_doc({"action": "start", "final_state": "active"}))
        res = self.run_op("sing-box", "start")
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["route"], "kctl.service")
        self.assertEqual(res["state"], "active")
        self.assertEqual(res["unit"], "sing-box.service")
        self.assertEqual(res["code"], "OK")
        self.assertEqual(res["exit_code"], 0)
        self.assertIn("bash", res["command"])
        self.assertEqual(res["journal_tail"], [])
        self.assertEqual(self.calls(), ["service start --json"])

    def test_stop_success_is_judged_by_state_not_exit_code(self):
        self.write_doc(_doc({"action": "stop"}))
        self.state = "inactive"
        res = self.run_op("xray", "stop")
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["state"], "inactive")

    def test_kctl_failure_carries_kernel_message_and_journal(self):
        self.write_doc(_doc(None, ok=False, code="START_FAILED",
                            message="hysteria exited: bind: address already in use"))
        self.journal = ["2026-12-07T02:00:00 host sing-box[9]: bind failed"]
        res = self.run_op("hysteria2", "start", node="hnode2113", caps=CAPS_HY2)
        self.assertFalse(res["ok"])
        self.assertEqual(res["code"], "START_FAILED")
        self.assertEqual(res["route"], "kctl.node")
        self.assertIn("address already in use", res["message"])
        self.assertTrue(res["journal_tail"], "失败必须带 journalctl 原文")
        self.assertEqual(res["log_hint"]["tab"], "logs")
        self.assertEqual(res["log_hint"]["path"], "/cores/hysteria2?tab=logs")

    def test_kctl_ok_but_state_inactive_is_downgraded(self):
        """kctl 说成功、单元却没起来：必须降级成 STATE_MISMATCH，不能报"已启动"。"""
        self.write_doc(_doc({"action": "start"}))
        self.state = "inactive"
        self.journal = ["unit entered failed state"]
        res = self.run_op("mihomo", "start")
        self.assertFalse(res["ok"])
        self.assertEqual(res["code"], "STATE_MISMATCH")
        self.assertIn("inactive", res["message"])
        self.assertTrue(res["journal_tail"])

    def test_no_unit_reports_no_unit(self):
        from pcc import serviceops
        res = serviceops.run("not-a-kernel", role="server", op="start", caps=None,
                             kctl_path="", unit="")
        self.assertFalse(res["ok"])
        self.assertEqual(res["code"], "NO_UNIT")
        self.assertEqual(res["route"], "none")
        self.assertEqual(res["journal_tail"], [])


class SystemctlFallbackRunTest(_FakeKctlBase):
    """kctl 不可用时的兜底：真的调 `systemctl <op> <unit>`（PCC 执行器，不是终端）。"""

    def setUp(self):
        super().setUp()
        self.bin_dir = os.path.join(self.tmp, "bin")
        os.makedirs(self.bin_dir, exist_ok=True)
        self.sc_log = os.path.join(self.tmp, "systemctl.log")
        self.sc_rc = 0
        self.write_systemctl()
        self.old_path = os.environ.get("PATH", "")
        os.environ["PATH"] = self.bin_dir + os.pathsep + self.old_path

    def tearDown(self):
        os.environ["PATH"] = self.old_path
        super().tearDown()

    def write_systemctl(self):
        path = os.path.join(self.bin_dir, "systemctl")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("#!/bin/bash\n"
                     'printf "%s\\n" "$*" >> "$SC_LOG"\n'
                     'if [ "$SC_RC" != "0" ]; then echo "Job for $2 failed" >&2; fi\n'
                     'exit "${SC_RC:-0}"\n')
        os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR)

    def test_fallback_runs_systemctl_and_reports_output(self):
        from pcc import serviceops
        os.environ["SC_LOG"] = self.sc_log
        os.environ["SC_RC"] = "0"
        res = serviceops.run("sing-box", role="server", op="restart",
                             caps=None, kctl_path="", unit="sing-box.service")
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["route"], "systemctl")
        self.assertEqual(res["command"], "systemctl restart sing-box.service")
        with open(self.sc_log, encoding="utf-8") as fh:
            self.assertEqual([ln.strip() for ln in fh], ["restart sing-box.service"])

    def test_fallback_failure_keeps_stderr_and_journal(self):
        from pcc import serviceops
        os.environ["SC_LOG"] = self.sc_log
        os.environ["SC_RC"] = "1"
        self.journal = ["Job for sing-box.service failed because the control process exited"]
        res = serviceops.run("sing-box", role="server", op="start",
                             caps=None, kctl_path="", unit="sing-box.service")
        os.environ.pop("SC_RC", None)
        self.assertFalse(res["ok"])
        self.assertEqual(res["code"], "SYSTEMCTL_FAILED")
        self.assertIn("Job for", res["message"])
        self.assertTrue(res["journal_tail"])


# ===================================================================== 审计 + 快照
class _DbStub:
    def __init__(self, core_row=None):
        self.core_row = core_row
        self.executed: list[tuple[str, tuple]] = []
        self.audits: list[dict] = []

    def q1(self, sql, args=()):
        return self.core_row

    def execute(self, sql, args=()):
        self.executed.append((sql, tuple(args)))
        return 1

    def q(self, sql, args=()):
        return []

    def audit(self, actor, action, target="", result="ok", ip="", detail=None):
        self.audits.append({"actor": actor, "action": action, "target": target,
                            "result": result, "ip": ip, "detail": detail or {}})


def _req(ip="10.0.0.9", user="admin"):
    class _R:
        client_ip = ip
        ctx = {"user": {"username": user}}
    return _R()


class RecordAuditAndSnapshotTest(unittest.TestCase):
    def test_success_records_audit_and_refreshes_cores(self):
        from pcc import serviceops
        db = _DbStub()
        ctx = type("Ctx", (), {"db": db})()
        res = {"ok": True, "op": "start", "project": "sing-box", "role": "server",
               "route": "kctl.service", "reason": "kctl", "unit": "sing-box.service",
               "node": "", "command": "bash kctl service start", "exit_code": 0,
               "code": "OK", "state": "active", "enabled": True, "duration_ms": 42,
               "message": "ok", "journal_tail": []}
        serviceops.record(ctx, _req(), "sing-box", "server", res)
        self.assertEqual(len(db.executed), 1)
        sql, args = db.executed[0]
        self.assertIn("UPDATE cores SET service_status", sql)
        self.assertEqual(args[0], "active")
        self.assertEqual(args[2], "sing-box.service")
        self.assertEqual((args[3], args[4]), ("sing-box", "server"))
        self.assertEqual(len(db.audits), 1)
        a = db.audits[0]
        self.assertEqual(a["action"], "service.start")
        self.assertEqual(a["target"], "sing-box/server")
        self.assertEqual(a["result"], "ok")
        self.assertEqual(a["detail"]["route"], "kctl.service")
        self.assertEqual(a["detail"]["state"], "active")
        self.assertEqual(a["actor"], "admin")

    def test_failure_audit_says_failed_and_counts_journal(self):
        from pcc import serviceops
        db = _DbStub()
        ctx = type("Ctx", (), {"db": db})()
        res = {"ok": False, "op": "stop", "project": "xray", "role": "server",
               "route": "systemctl", "reason": "fallback", "unit": "xrayls.service",
               "node": "", "command": "systemctl stop xrayls.service", "exit_code": 1,
               "code": "SYSTEMCTL_FAILED", "state": "active", "enabled": True,
               "duration_ms": 12, "message": "Job for xrayls.service failed",
               "journal_tail": ["a", "b", "c"]}
        serviceops.record(ctx, _req(), "xray", "server", res)
        a = db.audits[0]
        self.assertEqual(a["result"], "failed")
        self.assertEqual(a["detail"]["code"], "SYSTEMCTL_FAILED")
        self.assertEqual(a["detail"]["journal_lines"], 3)
        self.assertEqual(db.executed[0][1][0], "active")   # 快照 = 动作后的真状态


# ===================================================================== HTTP 端点
class KernelServiceEndpointTest(_FakeKctlBase):
    def setUp(self):
        super().setUp()
        # 端点现在会按**部署角色**校验能力（安全审计 B6）：这里显式声明本实例
        # 是 server，否则 role.current() 会因 PCC_ROLE 为空而拒绝服务。
        from pcc.config import CONFIG
        self._old_role = CONFIG.role
        CONFIG.role = "server"
        self.db = _DbStub(core_row={"service_name": "sing-box.service",
                                    "project_id": "sing-box", "role": "server"})
        from pcc import kernelcli
        self._env_keys = {}
        for project in ("sing-box", "xray", "mihomo", "hysteria2"):
            key = "PCC_KERNEL_" + project.upper().replace("-", "_") + "_KCTL"
            self._env_keys[key] = os.environ.get(key)
            os.environ[key] = self.bin
        kernelcli.invalidate()

    def tearDown(self):
        from pcc import kernelcli
        from pcc.config import CONFIG
        CONFIG.role = self._old_role
        for k, v in self._env_keys.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        kernelcli.invalidate()
        super().tearDown()

    def call(self, project, body, *, admin=True):
        from pcc import api_system
        from pcc.util import ApiError
        from pcc.web import App, Request, Router

        class _Auth:
            def authenticate_user(self, req):
                req.ctx["user"] = {"id": 1, "username": "t",
                                   "role": "admin" if admin else "viewer"}
                return req.ctx["user"]

            def check_csrf(self, req):
                return None

            def require_admin(self, req):
                if not admin:
                    raise ApiError(403, "forbidden", "admin required")
                return None

        ctx = type("Ctx", (), {
            "db": self.db, "hub": None, "cfg": None, "probes": {},
            "reg": type("Reg", (), {"project": lambda self, pid: object()})(),
            "project_or_404": lambda self, pid: object(),
        })()
        router = Router()
        api_system.register(router, ctx)
        app = App(router, None)
        app.auth = _Auth()
        req = Request()
        req.method = "POST"
        req.path = f"/api/kernels/{project}/service"
        req.query = {}
        req.body = json.dumps(body).encode("utf-8")
        req.headers = {"content-type": "application/json"}
        req.ctx = {"user": {"username": "t"}, "csrf": True}
        req.client_ip = "127.0.0.1"
        try:
            resp = app.handle(req)
        except ApiError as e:
            return e.status, {"code": e.code, "message": e.message, "detail": e.detail}
        return getattr(resp, "status", 200), resp.body

    def test_route_is_registered_as_admin_only(self):
        from pcc import api_system
        from pcc.web import Router
        router = Router()
        api_system.register(router, type("Ctx", (), {"db": self.db})())
        found = [r for r in router.routes
                 if r.pattern == "/api/kernels/{project_id}/service"]
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0].method, "POST")
        self.assertEqual(found[0].auth, "admin")

    def test_success_returns_state_and_writes_audit(self):
        self.write_doc(_doc({"action": "start", "final_state": "active"}))
        code, body = self.call("sing-box", {"op": "start", "role": "server"})
        self.assertEqual(code, 200, body)
        self.assertTrue(body["ok"])
        self.assertEqual(body["state"], "active")
        self.assertEqual(body["route"], "kctl.service")
        self.assertEqual(len(self.db.audits), 1)
        self.assertEqual(self.db.audits[0]["action"], "service.start")

    def test_failure_is_500_with_journal_detail(self):
        self.write_doc(_doc(None, ok=False, code="START_FAILED", message="bind failed"))
        self.journal = ["sing-box[1]: listen failed"]
        code, body = self.call("sing-box", {"op": "start", "role": "server"})
        self.assertEqual(code, 500)
        self.assertEqual(body["code"], "service_failed")
        self.assertIn("bind failed", body["message"])
        self.assertTrue(body["detail"]["journal_tail"])
        self.assertEqual(self.db.audits[0]["result"], "failed")

    def test_bad_op_is_400(self):
        code, body = self.call("sing-box", {"op": "reload"})
        self.assertEqual(code, 400)
        self.assertEqual(body["code"], "bad_request")

    def test_non_admin_is_forbidden(self):
        code, body = self.call("sing-box", {"op": "start"}, admin=False)
        self.assertEqual(code, 403)

    def test_hy2_node_is_derived_from_core_unit(self):
        self.db.core_row = {"service_name": "hysteria-server@hnode2113.service",
                            "project_id": "hysteria2", "role": "server"}
        self.write_caps(CAPS_HY2)
        self.write_doc(_doc({"action": "restart"}))
        code, body = self.call("hysteria2", {"op": "restart", "role": "server"})
        self.assertEqual(code, 200, body)
        self.assertEqual(body["route"], "kctl.node")
        self.assertEqual(body["node"], "hnode2113")
        self.assertEqual(body["unit"], "hysteria-server@hnode2113.service")


if __name__ == "__main__":
    unittest.main()
