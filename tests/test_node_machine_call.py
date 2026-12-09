"""内核非交互建节点：PCC 侧接线（kctl server node create --json）。

分工原则：能力表由**内核自己**维护（`kctl.sh capabilities --json` 里的
`server.node.create`）。PCC 只做两件事：
  1. 内核说支持 → 直接调 `kctl.sh server node create ... --json`，不往交互菜单灌 stdin；
  2. 内核说不支持 → 保持原路径，绝不假装能建。
"""
from __future__ import annotations

import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))

from pcc import kernelcli, node_run  # noqa: E402


class MachineCreateArgsTests(unittest.TestCase):
    def setUp(self):
        self._caps = kernelcli.capabilities

    def tearDown(self):
        kernelcli.capabilities = self._caps

    def test_args_when_kernel_supports(self):
        # 真实形状：{"commands": {"server.node.create": {...}}}
        kernelcli.capabilities = lambda k: {
            "commands": {"server.node.create": {"supported": True}}}
        args = node_run.machine_create_args("mihomo", "vless-ws", 30001, "a.example.com")
        self.assertEqual(args, ["server", "node", "create", "--proto", "vless-ws",
                                "--port", "30001", "--domain", "a.example.com"])

    def test_empty_when_unsupported(self):
        kernelcli.capabilities = lambda k: {
            "commands": {"server.node.create": {"supported": False, "reason": "交互式"}}}
        self.assertEqual(node_run.machine_create_args("xray", "vless", 30001), [])

    def test_empty_when_capabilities_unreadable(self):
        def boom(k):
            raise RuntimeError("no kctl")
        kernelcli.capabilities = boom
        self.assertEqual(node_run.machine_create_args("sing-box", "vless", None), [])

    def test_hysteria2_keeps_its_own_path(self):
        kernelcli.capabilities = lambda k: {"commands": {"server.node.create": {"supported": True}}}
        self.assertEqual(node_run.machine_create_args("hysteria2", "hysteria2", 10000), [])

    def test_default_protocol_maps_to_concrete_id(self):
        """表单默认是 "default"，但 kctl 只认具体协议 id。"""
        kernelcli.capabilities = lambda k: {"commands": {"server.node.create": {"supported": True}}}
        self.assertIn("vless-ws", node_run.machine_create_args("mihomo", "default", 30000))
        self.assertIn("vless", node_run.machine_create_args("xray", "default", 30000))

    def test_port_optional(self):
        kernelcli.capabilities = lambda k: {"commands": {"server.node.create": {"supported": True}}}
        self.assertEqual(node_run.machine_create_args("mihomo", "reality", None),
                         ["server", "node", "create", "--proto", "reality"])


class ExecuteMachineTests(unittest.TestCase):
    def setUp(self):
        self._call = kernelcli.call

    def tearDown(self):
        kernelcli.call = self._call

    def _runner(self):
        run = node_run.NodeRun.__new__(node_run.NodeRun)
        run.logs = {}
        run.kernels = {}
        run.add_log = lambda kernel, line, stream="stdout": run.logs.setdefault(
            kernel, []).append(line)
        return run

    def test_success_maps_to_ok(self):
        kernelcli.call = lambda project, *args, **kw: {
            "ok": True, "code": "OK", "message": "created",
            "data": {"node": "vless-ws-01", "protocol": "vless-ws", "port": 30001}}
        res = self._runner()._execute_machine("mihomo", ["server", "node", "create"])
        self.assertTrue(res["ok"])
        self.assertIn("vless-ws-01", res["message"])

    def test_cli_error_is_not_reported_as_success(self):
        def raise_cli(project, *args, **kw):
            raise kernelcli.CliError("mihomo", "CONFLICT", "端口被占用")
        kernelcli.call = raise_cli
        res = self._runner()._execute_machine("mihomo", ["server", "node", "create"])
        self.assertFalse(res["ok"])
        self.assertIn("端口被占用", res["message"])
