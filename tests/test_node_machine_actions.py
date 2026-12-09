"""无终端建/删节点（manifest 动作 + builtin 实现）。

用户的核心诉求："别什么都甩给我一个终端"。内核已经把非交互入口做出来了，
这里把它接成 manifest 动作，交互菜单作为逃生门保留。
"""
from __future__ import annotations

import json
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))

from pcc import actions, builtins, kernelcli  # noqa: E402


class MachineActionManifestTests(unittest.TestCase):
    def setUp(self):
        self._old = os.environ.get("PCC_MANIFESTS")
        os.environ["PCC_MANIFESTS"] = os.path.join(ROOT, "manifests")

    def tearDown(self):
        if self._old is None:
            os.environ.pop("PCC_MANIFESTS", None)
        else:
            os.environ["PCC_MANIFESTS"] = self._old

    def test_three_kernels_expose_machine_actions(self):
        reg = actions.init_registry()
        reg.reload() if hasattr(reg, "reload") else None
        for kid in ("mihomo", "xray", "sing-box"):
            proj = reg.project(kid)
            self.assertIsNotNone(proj, kid)
            for aid in ("node.create.machine", "node.delete.machine"):
                act = proj.action(aid)
                self.assertIsNotNone(act, f"{kid}/{aid} 缺失")
                self.assertEqual((act.exec or {}).get("kind"), "builtin")
                self.assertIn((act.exec or {}).get("name"), builtins.BUILTINS)

    def test_interactive_actions_are_still_there(self):
        """逃生门保留：交互式 node.create 仍然在（不删用户的既有路径）。"""
        os.environ["PCC_MANIFESTS"] = os.path.join(ROOT, "manifests")
        reg = actions.init_registry()
        for kid in ("mihomo", "xray", "sing-box"):
            act = reg.project(kid).action("node.create")
            self.assertIsNotNone(act, f"{kid} 的交互式 node.create 不该被删")
            self.assertEqual((act.exec or {}).get("kind"), "pty")


class MachineBuiltinTests(unittest.TestCase):
    def setUp(self):
        self._call = kernelcli.call
        self._caps = kernelcli.capabilities

    def tearDown(self):
        kernelcli.call, kernelcli.capabilities = self._call, self._caps

    def _run(self, name, params):
        logs = []
        return builtins.BUILTINS[name](params, lambda s, l: logs.append((s, l)),
                                       lambda p: None), logs

    def test_create_builds_expected_argv(self):
        got = {}
        def fake(project, *args, **kw):
            got["args"] = [project, *args]
            return {"ok": True, "data": {"node": "vless-01", "port": 30001}}
        kernelcli.call = fake
        out, logs = self._run("node.create.machine",
                              {"project_id": "mihomo", "proto": "vless-ws",
                               "port": "30001", "domain": "a.example.com"})
        self.assertEqual(got["args"],
                         ["mihomo", "server", "node", "create", "--proto", "vless-ws",
                          "--port", "30001", "--domain", "a.example.com"])
        self.assertEqual(out["exit_code"], 0)

    def test_create_rejects_bad_port(self):
        with self.assertRaises(RuntimeError):
            self._run("node.create.machine", {"project_id": "mihomo",
                                              "proto": "vless-ws", "port": "80"})

    def test_create_surfaces_kernel_failure(self):
        kernelcli.call = lambda project, *a, **kw: {"ok": False, "message": "端口被占用"}
        with self.assertRaises(RuntimeError) as cm:
            self._run("node.create.machine", {"project_id": "mihomo", "proto": "vless-ws"})
        self.assertIn("端口被占用", str(cm.exception))

    def test_delete_refuses_when_kernel_lacks_capability(self):
        kernelcli.capabilities = lambda k: {"commands": {
            "server.node.remove": {"supported": False, "reason": "缺 node.sh"}}}
        with self.assertRaises(RuntimeError) as cm:
            self._run("node.delete.machine", {"project_id": "xray", "name": "n1"})
        self.assertIn("server.node.remove", str(cm.exception))
        self.assertIn("node.sh", str(cm.exception))

    def test_delete_runs_when_supported(self):
        kernelcli.capabilities = lambda k: {"commands": {
            "server.node.remove": {"supported": True}}}
        got = {}
        def fake(project, *a, **kw):
            got["args"] = [project, *a]
            return {"ok": True, "data": {"removed": True}}
        kernelcli.call = fake
        out, _ = self._run("node.delete.machine", {"project_id": "mihomo", "name": "vless-01"})
        self.assertEqual(got["args"][:5], ["mihomo", "server", "node", "remove", "--name"])
