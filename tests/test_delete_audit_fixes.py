"""删除审计（handoff/verify-2026-12-11/DELETE-AUDIT.md）修复的回归测试。

覆盖四条 P0 + P1/P2 的可验证部分：

  * P0-1 能力表撒谎：`preflight` 的"真命令 + 文件"判据（mihomo 缺 src/ 不能删/建）；
  * P0-2 幽灵行：删节点成功后 `nodes` 行被清掉、`/api/nodes` 不再返回它；
  * P0-3 kctl 根：设置项（rootprefs）优先、装完 `kctl version` 校验、根不对要告警；
  * P0-4 重装副作用：单元安全字段合并、分享服务幂等自检、节点配置自动恢复；
  * P2 分享未自动吊销：缺 share_client.py 时降级成"手动吊销指引"（不吞掉）。

全部用临时目录 + 假 kctl/假 systemctl，**不碰宿主机**。
"""
from __future__ import annotations

import io
import json
import os
import sys
import tarfile
import tempfile
import types
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))
MANIFESTS = os.path.join(ROOT, "manifests")


def _write(path: str, text: str, mode: int | None = None) -> str:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)
    if mode is not None:
        os.chmod(path, mode)
    return path


FAKE_KCTL = """#!/usr/bin/env bash
set -u
case "${1:-}" in
  capabilities) printf '%s\\n' "$FAKE_CAP_DOC" ;;
  version)
    if [ "${FAKE_VERSION_FAIL:-0}" = "1" ]; then
      printf '%s\\n' '{"ok":false,"code":"DEPENDENCY_MISSING","message":"找不到安装目录"}'
      exit 7
    fi
    printf '%s\\n' "$FAKE_VER_DOC" ;;
  *) printf '%s\\n' '{"ok":true,"code":"OK","message":"","data":{},"meta":{"schema":1}}' ;;
esac
"""

class _KernelSideTest(unittest.TestCase):
    """统一的临时环境 + 假 kctl。"""

    def setUp(self):
        from pcc.config import CONFIG
        from pcc import kernelcli, kctlroot, rootprefs
        self.CONFIG = CONFIG
        self.tmp = tempfile.mkdtemp(prefix="pcc-delaudit-")
        self._saved = {k: getattr(CONFIG, k) for k in
                       ("data_dir", "etc_dir", "state_dir", "local_scripts_base")}
        CONFIG.data_dir = os.path.join(self.tmp, "data")
        CONFIG.etc_dir = os.path.join(self.tmp, "etc")
        CONFIG.state_dir = os.path.join(self.tmp, "state")
        CONFIG.local_scripts_base = os.path.join(self.tmp, "projects")
        os.makedirs(CONFIG.data_dir, exist_ok=True)
        rootprefs.invalidate()
        kctlroot.invalidate()
        kernelcli.invalidate()
        self.kernelcli = kernelcli
        self.rootprefs = rootprefs
        self.kroot = kctlroot
        self._env = {}

    def tearDown(self):
        for key, val in self._env.items():
            if val is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = val
        for k, v in self._saved.items():
            setattr(self.CONFIG, k, v)
        self.rootprefs.invalidate()
        self.kroot.invalidate()
        self.kernelcli.invalidate()

    def setenv(self, **kw) -> None:
        for key, val in kw.items():
            self._env.setdefault(key, os.environ.get(key))
            if val is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = str(val)
        self.kernelcli.invalidate()
        self.kroot.invalidate()

    def make_kctl(self, project: str, root: str, caps: dict, **env) -> str:
        path = _write(os.path.join(root, "kctl.sh"), FAKE_KCTL, 0o755)
        ver = {"ok": True, "code": "OK", "message": "",
               "data": {"version": "1.0"},
               "meta": {"schema": 1, "root": env.get("FAKE_ROOT") or root,
                        "root_valid": env.get("FAKE_ROOT_VALID", True)}}
        self.setenv(**{f"PCC_KERNEL_{project.upper().replace('-', '_')}_KCTL": path,
                       "FAKE_CAP_DOC": json.dumps(
                           {"ok": True, "code": "OK", "message": "",
                            "data": {"commands": caps}, "meta": {"schema": 1}}),
                       "FAKE_VER_DOC": json.dumps(ver),
                       **{k: v for k, v in env.items()
                          if k not in ("FAKE_ROOT", "FAKE_ROOT_VALID")}})
        return path


# =========================================================================== preflight
class PreflightTests(_KernelSideTest):
    def test_mihomo_remove_needs_src_even_if_caps_say_supported(self):
        from pcc import preflight
        root = os.path.join(self.tmp, "mihomo")
        os.makedirs(os.path.join(root, "conf", "config.d"), exist_ok=True)
        self.make_kctl("mihomo", root,
                       {"server.node.remove": {"supported": True}})
        v = preflight.check("mihomo", "server.node.remove", name="reality-99")
        self.assertFalse(v["usable"], v)
        self.assertIn("src/conf", v["reason"])
        self.assertIn("supported", v["reason"])

    def test_mihomo_remove_ok_when_panel_script_exists(self):
        from pcc import preflight
        root = os.path.join(self.tmp, "mihomo")
        _write(os.path.join(root, "src", "conf", "Reality.sh"), "#!/bin/bash\n", 0o755)
        os.makedirs(os.path.join(root, "conf", "config.d"), exist_ok=True)
        self.make_kctl("mihomo", root,
                       {"server.node.remove": {"supported": True}})
        self.assertTrue(preflight.check("mihomo", "server.node.remove",
                                        name="reality-99")["usable"])

    def test_mihomo_remove_refuses_protocol_without_panel_script(self):
        from pcc import preflight
        root = os.path.join(self.tmp, "mihomo")
        _write(os.path.join(root, "src", "conf", "Reality.sh"), "#!/bin/bash\n")
        os.makedirs(os.path.join(root, "conf", "config.d"), exist_ok=True)
        self.make_kctl("mihomo", root,
                       {"server.node.remove": {"supported": True}})
        v = preflight.check("mihomo", "server.node.remove", name="vmess-01")
        self.assertFalse(v["usable"])
        self.assertIn("vmess", v["reason"])

    def test_mihomo_create_needs_all_sh(self):
        from pcc import preflight
        root = os.path.join(self.tmp, "mihomo")
        os.makedirs(root, exist_ok=True)
        self.make_kctl("mihomo", root,
                       {"server.node.create": {"supported": True}})
        v = preflight.check("mihomo", "server.node.create")
        self.assertFalse(v["usable"])
        self.assertIn("all.sh", v["reason"])
        _write(os.path.join(root, "src", "conf", "all.sh"), "#!/bin/bash\n")
        self.assertTrue(preflight.check("mihomo", "server.node.create")["usable"])

    def test_kernel_without_version_subcommand_is_not_a_root_failure(self):
        """精简 kctl 没有 version 子命令：不能因此判"根不对"（能力表仍是真命令）。"""
        from pcc import preflight
        root = os.path.join(self.tmp, "xray")
        _write(os.path.join(root, "conf", "node.sh"), "#!/bin/bash\n")
        _write(os.path.join(root, "conf", "lib", "print.sh"), "#!/bin/bash\n")
        path = os.path.join(root, "kctl.sh")
        _write(path, """#!/usr/bin/env bash
case "${1:-}" in
  capabilities) echo '{"ok":true,"code":"OK","data":{"commands":{"server.node.remove":{"supported":true}}},"meta":{"schema":1}}' ;;
  *) echo '{"ok":false,"code":"UNSUPPORTED","message":"nope"}'; exit 3 ;;
esac
""", 0o755)
        self.setenv(PCC_KERNEL_XRAY_KCTL=path)
        v = preflight.check("xray", "server.node.remove", probe=True)
        self.assertTrue(v["usable"], v)

    def test_capability_gate_uses_preflight(self):
        from pcc import actions
        root = os.path.join(self.tmp, "mihomo")
        os.makedirs(os.path.join(root, "conf", "config.d"), exist_ok=True)
        self.make_kctl("mihomo", root,
                       {"server.node.remove": {"supported": True}})
        ok, why = actions.capability_gate("mihomo", "server.node.remove")
        self.assertFalse(ok)
        self.assertIn("src/conf", why)


# =========================================================================== 幽灵行
class GhostRowTests(_KernelSideTest):
    def _ctx(self):
        from pcc.actions import Registry
        from pcc.db import Database
        from pcc.hub import Hub
        db = Database(os.path.join(self.tmp, "pcc.db"))
        db.init()
        db.insert("hosts", {"id": "local", "name": "local", "address": "127.0.0.1",
                            "kind": "local", "transport": "local", "notes": "",
                            "enabled": 1, "created_at": 1, "updated_at": 1})
        hub = Hub(db)
        return types.SimpleNamespace(db=db, hub=hub, reg=Registry(MANIFESTS),
                                     cfg=None, probes={})

    def _task(self, ctx, action="node.delete.machine", state="succeeded",
              project="xray", name="gone-01"):
        ctx.hub.create_task(action, "local", project, "server", {"name": name},
                            title="删除节点")
        tid = ctx.db.q1("SELECT id FROM tasks ORDER BY created_at DESC LIMIT 1")["id"]
        ctx.hub.finish_task(tid, state, exit_code=0, result={"ok": True})
        return ctx.db.q1("SELECT * FROM tasks WHERE id=?", (tid,))

    def test_deleted_node_row_is_removed_and_api_hides_it(self):
        """删成功后 /api/nodes 不再包含该 id（审计 ❌-6 的验收项）。"""
        from pcc import post_action
        from pcc.db import to_dict
        ctx = self._ctx()
        gone = os.path.join(self.tmp, "gone-01.json")     # 已删：文件不存在
        ctx.db.insert("nodes", {
            "id": "node_gone", "host_id": "local", "project_id": "xray",
            "role": "server", "node_key": "gone-01.json", "name": "gone-01",
            "config_state": "ok", "source_config_ref": gone,
            "created_at": 1, "updated_at": 1})
        ctx.db.insert("nodes", {
            "id": "node_live", "host_id": "local", "project_id": "xray",
            "role": "server", "node_key": "live-01.json", "name": "live-01",
            "created_at": 1, "updated_at": 1})
        task = to_dict(self._task(ctx))
        with mock.patch("pcc.inventory.scan_host",
                        lambda *a, **k: {"kernels": 4, "nodes": 1}):
            patch = post_action.handle(ctx, task)
        self.assertEqual([r["id"] for r in patch["ghost_rows"]["removed"]],
                         ["node_gone"])
        # GET /api/nodes（真 Router + 真 App）
        from pcc import api_system
        from pcc.web import App, Router
        router = Router()
        api_system.register(router, ctx)
        app = App(router, None)

        class _Auth:
            def authenticate_user(self, req):
                req.ctx["user"] = {"id": 1, "username": "t", "role": "admin"}
                return req.ctx["user"]

            def require_admin(self, req):
                return None

            def check_csrf(self, req):
                return None

        app.auth = _Auth()
        from pcc.web import Request
        req = Request()
        req.method = "GET"
        req.path = "/api/nodes"
        req.query = {}
        req.ctx = {"user": {"username": "t", "role": "admin"}, "csrf": True}
        req.client_ip = "127.0.0.1"
        resp = app.handle(req)
        raw_body = getattr(resp, "body", b"") or b"{}"
        doc = raw_body if isinstance(raw_body, dict) else json.loads(raw_body.decode())
        ids = [n["id"] for n in doc.get("nodes", [])]
        self.assertNotIn("node_gone", ids)
        self.assertIn("node_live", ids)

    def test_row_is_kept_when_config_file_still_exists(self):
        from pcc import post_action
        from pcc.db import to_dict
        ctx = self._ctx()
        live = _write(os.path.join(self.tmp, "still-here.json"), "{}")
        ctx.db.insert("nodes", {
            "id": "node_x", "host_id": "local", "project_id": "xray",
            "role": "server", "node_key": "still-here.json", "name": "still-here",
            "source_config_ref": live, "created_at": 1, "updated_at": 1})
        task = to_dict(self._task(ctx, name="still-here"))
        with mock.patch("pcc.inventory.scan_host", lambda *a, **k: {}):
            patch = post_action.handle(ctx, task)
        self.assertEqual([r["id"] for r in patch["ghost_rows"]["removed"]], [])
        self.assertTrue(patch["ghost_rows"]["kept"])
        self.assertIsNotNone(ctx.db.q1("SELECT id FROM nodes WHERE id='node_x'"))

    def test_only_successful_destructive_tasks_are_handled(self):
        from pcc import post_action
        self.assertTrue(post_action.should_handle("node.delete.machine", "succeeded"))
        self.assertTrue(post_action.should_handle("core.install.server", "succeeded"))
        self.assertFalse(post_action.should_handle("node.delete.machine", "failed"))
        self.assertFalse(post_action.should_handle("service.start", "succeeded"))

    def test_share_revoke_degrades_to_manual_guide(self):
        """P2：内核说"找不到 share_client.py"时，降级出可执行的手动指引。"""
        from pcc import post_action
        from pcc.db import to_dict
        ctx = self._ctx()
        task = to_dict(self._task(ctx, name="gone-01"))
        ctx.hub.append_logs(task["id"], [{
            "stream": "stdout",
            "line": "[!] 找不到 share_client.py —— 分享未自动吊销, 请到菜单 10 手动检查"}])
        host = {"id": "local", "transport": "local"}
        res = post_action.revoke_shares(ctx, task, host, "xray", "gone-01")
        self.assertIn("分享", res.get("guide", ""))
        self.assertIn("手动吊销", res["guide"])
        self.assertIn("xray", res["guide"])


# =========================================================================== 单元合并
class UnitMergeTests(unittest.TestCase):
    OLD = """[Unit]
Description=sing-box
After=network.target

[Service]
Type=simple
ExecStart=/root/catmi/sing-box/sing-box run -c /root/catmi/sing-box/config
AmbientCapabilities=CAP_NET_ADMIN CAP_NET_BIND_SERVICE CAP_NET_RAW
CapabilityBoundingSet=CAP_NET_ADMIN CAP_NET_BIND_SERVICE CAP_NET_RAW
LimitNOFILE=65536

[Install]
WantedBy=multi-user.target
"""

    NEW = """[Unit]
Description=sing-box
After=network-online.target

[Service]
Type=simple
ExecStart=/root/catmi/sing-box/sing-box run -c /root/catmi/sing-box/config

[Install]
WantedBy=multi-user.target
"""

    def test_security_fields_survive_a_reinstall(self):
        from pcc import unitfiles
        merged, changes = unitfiles.merge_text(self.NEW, self.OLD)
        self.assertIn("AmbientCapabilities=CAP_NET_ADMIN", merged)
        self.assertIn("CapabilityBoundingSet=", merged)
        self.assertIn("LimitNOFILE=65536", merged)
        # 合并只发生在 [Service]，[Install] 段内容不变
        self.assertIn("[Install]\nWantedBy=multi-user.target", merged)
        keys = {c["key"] for c in changes}
        self.assertEqual(keys, {"AmbientCapabilities", "CapabilityBoundingSet",
                                "LimitNOFILE"})

    def test_weaker_value_is_restored_to_the_baseline(self):
        from pcc import unitfiles
        weaker = self.NEW.replace("Type=simple", "Type=simple\nLimitNOFILE=1024")
        merged, changes = unitfiles.merge_text(weaker, self.OLD)
        self.assertIn("LimitNOFILE=65536", merged)
        self.assertNotIn("LimitNOFILE=1024", merged)
        limit = next(c for c in changes if c["key"] == "LimitNOFILE")
        self.assertEqual(limit["action"], "restored")
        self.assertEqual(limit["new"], "1024")

    def test_snapshot_and_merge_after_install_on_disk(self):
        from pcc import unitfiles
        unit_dir = tempfile.mkdtemp(prefix="pcc-units-")
        path = os.path.join(unit_dir, "sing-box.service")
        _write(path, self.OLD)
        snap = unitfiles.snapshot(["sing-box.service"], unit_dir=unit_dir,
                                  dest_dir=os.path.join(unit_dir, "snap"))
        self.assertIn("sing-box.service", snap["units"])
        _write(path, self.NEW)           # 安装器覆盖成精简版
        out = unitfiles.merge_after_install(snap, unit_dir=unit_dir)
        self.assertTrue(out["ok"])
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
        self.assertIn("LimitNOFILE=65536", text)
        self.assertIn("AmbientCapabilities=", text)


# =========================================================================== 分享服务
class ShareServiceSelfCheckTests(_KernelSideTest):
    def _layout(self):
        etc = os.path.join(self.tmp, "etc-share")
        unit_dir = os.path.join(self.tmp, "systemd")
        os.makedirs(unit_dir, exist_ok=True)
        _write(os.path.join(unit_dir, "proxy-share-service.service"),
               "[Service]\nEnvironmentFile=/etc/proxy-share-service/env\n")
        return etc, unit_dir

    def test_missing_runtime_files_are_created_idempotently(self):
        from pcc import shareguard
        etc, unit_dir = self._layout()
        calls: list = []

        def fake_systemctl(*a, **k):
            calls.append(a)
            if a and a[0] == "is-active":
                return 0, "active"
            if a and a[0] == "is-enabled":
                return 0, "enabled"
            return 0, ""

        with mock.patch.object(shareguard, "_systemctl", fake_systemctl):
            res = shareguard.ensure(log=None, etc_dir=etc, unit_dir=unit_dir,
                                    data_dir=os.path.join(self.tmp, "share-data"))
        self.assertTrue(res["ok"], res)
        self.assertTrue(os.path.isfile(os.path.join(etc, "env")))
        token_path = os.path.join(etc, "admin.token")
        self.assertTrue(os.path.isfile(token_path))
        with open(token_path, encoding="utf-8") as fh:
            token1 = fh.read()
        # 再跑一次：既有 token 绝不能被轮换（否则用户全部分享链接失效）
        with mock.patch.object(shareguard, "_systemctl", fake_systemctl):
            shareguard.ensure(log=None, etc_dir=etc, unit_dir=unit_dir,
                              data_dir=os.path.join(self.tmp, "share-data"))
        with open(token_path, encoding="utf-8") as fh:
            token2 = fh.read()
        self.assertEqual(token1, token2)
        self.assertEqual(os.stat(token_path).st_mode & 0o777, 0o600)

    def test_not_installed_is_a_noop(self):
        from pcc import shareguard
        base = os.path.join(self.tmp, "nope")
        res = shareguard.ensure(etc_dir=base, unit_dir=base, data_dir=base)
        self.assertFalse(res["installed"])
        self.assertTrue(res["ok"])

    def test_still_inactive_is_reported_not_swallowed(self):
        from pcc import shareguard
        etc, unit_dir = self._layout()
        with mock.patch.object(shareguard, "_systemctl", lambda *a, **k: (1, "boom")), \
             mock.patch.object(shareguard, "_journal", lambda *a, **k: "start failed"):
            res = shareguard.ensure(etc_dir=etc, unit_dir=unit_dir,
                                    data_dir=os.path.join(self.tmp, "d"))
        self.assertFalse(res["ok"])
        self.assertIn("没有进入 active", res["detail"])
        self.assertIn("未就绪", shareguard.summary_text(res))


# =========================================================================== 节点恢复
class RestoreNodesTests(_KernelSideTest):
    def _backup(self, items: list[str]) -> str:
        root = os.path.join(self.tmp, "root-backups")
        os.makedirs(root, exist_ok=True)
        base = os.path.join(root, "pcc-uninstall-backup-20261211-010101")
        os.makedirs(base, exist_ok=True)
        archive = os.path.join(base, "sing-box-server.tar.gz")
        with tarfile.open(archive, "w:gz") as tf:
            for item in items:
                data = json.dumps({"from": "backup"}).encode()
                info = tarfile.TarInfo(item.lstrip("/"))
                info.size = len(data)
                tf.addfile(info, io.BytesIO(data))
        _write(os.path.join(base, "MANIFEST.json"), json.dumps({
            "project_id": "sing-box", "role": "server",
            "items": items, "archive": archive, "created_at": 1}))
        return root

    def test_missing_node_files_are_restored_without_overwriting(self):
        from pcc import restore
        target = os.path.join(self.tmp, "sb-conf")
        os.makedirs(target, exist_ok=True)
        _write(os.path.join(target, "00-direct.json"), '{"fresh": true}')
        root = self._backup([os.path.join(target, "00-direct.json"),
                             os.path.join(target, "vless-01.json")])
        res = restore.restore_missing("sing-box", "server", root=root, max_age=0)
        self.assertTrue(res["found"], res)
        self.assertEqual(res["nodes"], 1)      # 只把 vless-01.json 算节点
        self.assertTrue(os.path.isfile(os.path.join(target, "vless-01.json")))
        with open(os.path.join(target, "00-direct.json"), encoding="utf-8") as fh:
            self.assertEqual(fh.read(), '{"fresh": true}')   # 新装文件没被覆盖

    def test_stale_backup_is_not_restored_automatically(self):
        """很旧的备份不自动搬回来（避免用户主动重装时被"复活"旧节点）。"""
        from pcc import restore
        target = os.path.join(self.tmp, "old-conf")
        os.makedirs(target, exist_ok=True)
        root = self._backup([os.path.join(target, "trojan-01.json")])
        base = os.path.join(root, "pcc-uninstall-backup-20261211-010101")
        man = os.path.join(base, "MANIFEST.json")
        with open(man, encoding="utf-8") as fh:
            doc = json.load(fh)
        doc["created_at"] = 1          # 1970：远超 7 天
        _write(man, json.dumps(doc))
        res = restore.restore_missing("sing-box", "server", root=root)
        self.assertTrue(res["found"])
        self.assertEqual(res["restored"], [])
        self.assertIn("不自动恢复", res["reason"])
        self.assertFalse(os.path.exists(os.path.join(target, "trojan-01.json")))

    def test_no_backup_is_silent(self):
        from pcc import restore
        res = restore.restore_missing("xray", "server",
                                      root=os.path.join(self.tmp, "none"))
        self.assertFalse(res["found"])
        self.assertEqual(res["restored"], [])


# =========================================================================== kctl 根
class KctlRootTests(_KernelSideTest):
    def test_settings_root_wins_over_discovery(self):
        from pcc import rootprefs
        root = os.path.join(self.tmp, "sb")
        os.makedirs(os.path.join(root, "conf"), exist_ok=True)
        _write(os.path.join(root, "conf", "x.sh"), "#!/bin/bash\n")
        rootprefs.set("sing-box", root)
        info = self.kroot.root_of("sing-box")
        self.assertEqual(info["root"], root)
        self.assertEqual(info["source"], "settings")
        self.assertTrue(info["valid"])
        self.assertEqual(info["env"].get("SINGBOX_ROOT"), root)
        self.assertEqual(rootprefs.get("sing-box"), root)
        _write(os.path.join(root, "kctl.sh"), FAKE_KCTL, 0o755)
        self.assertTrue(self.kernelcli.find_kctl("sing-box").startswith(root))

    def test_install_root_check_reports_wrong_root(self):
        from pcc import kernel_install as ki
        root = os.path.join(self.tmp, "xray-root")
        os.makedirs(root, exist_ok=True)
        wrong = os.path.join(self.tmp, "elsewhere")
        os.makedirs(wrong, exist_ok=True)
        self.make_kctl("xray", root, {"server.node.remove": {"supported": True}},
                       FAKE_ROOT=wrong)
        with mock.patch.dict(ki.INSTALL_ROOTS, {("xray", "server"): root}):
            res = ki.check_kctl_root("xray", "server")
        self.assertTrue(res["checked"])
        self.assertFalse(res["ok"])
        self.assertIn("不一致", res["reason"])

    def test_share_unit_touch_detection(self):
        """只有本次安装重写过分享服务单元时才做分享服务自检（避免误报 degraded）。"""
        from pcc import kernel_install as ki
        before = ki.share_unit_stamp()
        self.assertFalse(ki.share_unit_touched(before), "没动过就不该判动过")
        self.assertTrue(ki.share_unit_touched({"present": False, "mtime": 0, "size": 0})
                        in (True, False))   # 宿主机没有该单元时也不该抛错

    def test_version_without_root_fields_is_accepted(self):
        """xray/mihomo 的 kctl version 不回报 root —— 不能因此判成"找不到根"。"""
        from pcc import kernel_install as ki
        root = os.path.join(self.tmp, "xray-root")
        os.makedirs(root, exist_ok=True)
        self.make_kctl("xray", root, {"server.node.remove": {"supported": True}},
                       FAKE_ROOT=root)
        self.setenv(FAKE_VER_DOC=json.dumps({
            "ok": True, "code": "OK", "message": "", "data": {"version": "1.0"},
            "meta": {"schema": 1}}))
        with mock.patch.dict(ki.INSTALL_ROOTS, {("xray", "server"): root}):
            res = ki.check_kctl_root("xray", "server")
        self.assertTrue(res["checked"])
        self.assertTrue(res["ok"], res)
        self.assertIn("未回报 root", res["reason"])

    def test_install_root_check_ok(self):
        from pcc import kernel_install as ki
        root = os.path.join(self.tmp, "xray-root")
        os.makedirs(root, exist_ok=True)
        self.make_kctl("xray", root, {"server.node.remove": {"supported": True}},
                       FAKE_ROOT=root)
        with mock.patch.dict(ki.INSTALL_ROOTS, {("xray", "server"): root}):
            res = ki.check_kctl_root("xray", "server")
        self.assertTrue(res["checked"])
        self.assertTrue(res["ok"], res)


if __name__ == "__main__":
    unittest.main()


# =========================================================================== 安装后置检查
class KernelInstallPostCheckTests(_KernelSideTest):
    """装完后置检查（P0-3/P0-4）在真编排里的行为。"""

    def setUp(self):
        super().setUp()
        from pcc.context import Ctx
        from pcc.db import Database
        from pcc.hub import Hub
        from pcc import kernel_install as ki
        self.ki = ki
        self.CONFIG.role = "server"
        self._saved_role = "server"
        self.db = Database(os.path.join(self.tmp, "pcc.db"))
        self.db.init()
        self.db.insert("hosts", {"id": "local", "name": "local",
                                 "address": "127.0.0.1", "kind": "local",
                                 "transport": "local", "notes": "", "enabled": 1,
                                 "created_at": 1, "updated_at": 1})
        self.ctx = Ctx(db=self.db, auth=None, hub=Hub(self.db), reg=None,
                       cfg=self.CONFIG)
        from pcc.readers import CoreReport

        def fake_report(kernel, role, installed=True, version="9.9.9", health="ok"):
            rep = CoreReport(kernel, role)
            rep.installed = installed
            rep.engine_version = version
            rep.state_health = health
            rep.last_error = "" if installed else "not found"
            return rep

        self._patches = [
            mock.patch.dict("pcc.kernel_install._PROBES",
                            {f"{k}.server": (lambda kk=k: fake_report(kk, "server"))
                             for k in ("xray", "mihomo", "sing-box", "hysteria2")}),
            mock.patch.object(ki, "has_systemd", lambda: False),
            # 这些用例不验证 kctl 分发；别往宿主机真实安装根写文件
            mock.patch("pcc.kctldist.dist_project", lambda *a, **k: []),
            # 不让真实清点连到宿主机
            mock.patch("pcc.inventory.scan_host", lambda *a, **k: {}),
        ]
        for p in self._patches:
            p.start()

    def tearDown(self):
        for p in reversed(self._patches):
            p.stop()
        super().tearDown()

    def _script(self) -> None:
        _write(os.path.join(self.CONFIG.local_scripts_base, "xray",
                            "bin", "xray_install.sh"),
               "#!/bin/bash\necho installing\n", 0o755)

    def _wait(self, run_id: str, timeout: float = 30.0) -> dict:
        import time
        end = time.time() + timeout
        while time.time() < end:
            snap = self.ki.snapshot(self.ctx, run_id)
            if snap.get("state") != "running":
                return snap
            time.sleep(0.05)
        self.fail("install run did not finish")

    def test_kctl_root_check_failure_marks_warning(self):
        self._script()
        fail = {"checked": True, "ok": False, "expected": "/root/catmi/xray",
                "root": "", "reason": "安装了但 kctl 找不到根（期望 /root/catmi/xray）"}
        with mock.patch.object(self.ki, "check_kctl_root", lambda *a, **k: fail):
            run_id, _ = self.ki.start(self.ctx, ["xray"], "server", "tester")
            snap = self._wait(run_id)
        self.assertEqual(snap["state"], "degraded", snap)
        k = snap["kernels"][0]
        self.assertEqual(k["state"], "degraded")
        self.assertIn("kctl", k["warning"])
        self.assertIn("找不到根", k["warning"])
        self.assertIn("有警告", snap["summary"]["text"])

    def test_kctl_absent_is_not_a_warning(self):
        self._script()
        skip = {"checked": False, "ok": None, "expected": "/root/catmi/xray",
                "root": "", "reason": "没有找到 kctl.sh"}
        with mock.patch.object(self.ki, "check_kctl_root", lambda *a, **k: skip):
            run_id, _ = self.ki.start(self.ctx, ["xray"], "server", "tester")
            snap = self._wait(run_id)
        self.assertEqual(snap["state"], "succeeded", snap)
        self.assertEqual(snap["kernels"][0]["warning"], "")

    def test_share_service_not_ready_marks_warning(self):
        self._script()

        def fake_ensure(log=None, **kw):
            return {"ok": False, "installed": True,
                    "detail": "proxy-share-service.service 没有进入 active",
                    "actions": [], "status": {}, "unit": "proxy-share-service.service"}

        ok_svc = {"judged": True, "ok": True, "unit": "xrayls.service",
                  "enabled": True, "running": True, "listening": True,
                  "listen_ports": [443], "actions": [], "detail": "",
                  "suggestion": ""}
        with mock.patch.object(self.ki, "check_kctl_root",
                               lambda *a, **k: {"checked": False, "ok": None}), \
             mock.patch.object(self.ki, "has_systemd", lambda: True), \
             mock.patch.object(self.ki, "share_unit_touched", lambda before: True), \
             mock.patch.object(self.ki, "converge_service",
                               lambda *a, **k: dict(ok_svc)), \
             mock.patch("pcc.shareguard.ensure", fake_ensure):
            run_id, _ = self.ki.start(self.ctx, ["xray"], "server", "tester")
            snap = self._wait(run_id)
        self.assertEqual(snap["state"], "degraded", snap)
        self.assertIn("分享服务", snap["kernels"][0]["warning"])

    def test_node_restore_is_recorded_and_logged(self):
        self._script()

        def fake_restore(project, role, log=None, **kw):
            if log:
                log("检测到 15 个节点配置备份（/root/pcc-uninstall-backup-x），已自动恢复 3 项")
            return {"found": True, "dir": "/root/pcc-uninstall-backup-x",
                    "archive": "", "restored": ["/root/catmi/xray/conf/a.json"],
                    "skipped": [], "nodes": 15, "reason": ""}

        with mock.patch.object(self.ki, "check_kctl_root",
                               lambda *a, **k: {"checked": False, "ok": None}), \
             mock.patch("pcc.restore.restore_missing", fake_restore):
            run_id, _ = self.ki.start(self.ctx, ["xray"], "server", "tester")
            snap = self._wait(run_id)
        self.assertEqual(snap["state"], "succeeded", snap)
        self.assertEqual(snap["kernels"][0]["restore"]["nodes"], 15)
        logs = self.db.q("SELECT line FROM task_logs WHERE task_id=? ORDER BY seq",
                         (run_id,))
        text = "\n".join(str(r["line"] or "") for r in logs)
        self.assertIn("15 个节点配置备份", text)
