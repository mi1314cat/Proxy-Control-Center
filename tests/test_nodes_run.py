"""四核「一键建节点」测试（问题 4）。

用户原话：
    「我想四个内核都生成节点，点一下说没有内核；而且我想知道这个点击会不会又跳终端。
      能不能像一键安装那样：填一张有默认值的表格 → 后台自动跑 → 只给我看'已完成'。」

守的不变量：
  1. **每项都有默认值**：不改任何一格也能直接点「一键创建」；
  2. **协议白名单**：不支持的要**拒绝并说明**（三个内核只能整组创建、只有 HY2 能指定单协议），
     而且一个内核被拒绝**不阻塞**其它内核；
  3. **右栏「自定义」的协议下拉必须有值**：`node_protocols` 三级回落到内核
     capabilities / 动作清单 / COMBOS 兜底，绝不清空成手输（2026-12-14 P0）；
  4. **端口**：优先用内核自己的能力（HY2 `kctl server ports free`），没有则用 PCC 端口规划；
  5. **后台状态机**：pending → running → succeeded / failed / skipped，失败不阻塞、
     汇总是人话（"4 个内核：3 成功 1 失败"）；
  6. **绝对不跳终端、不跳 /console**（源码契约：前端组件里没有 navigate / consoleUrl /
     window.location，后端不给 pty 动作）；
  7. **不自动启用、不自动放行端口**：结果里只给"下一步"按钮。
"""
from __future__ import annotations

import os
import re
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))
WEB = os.path.join(ROOT, "web", "src")


class DefaultsTests(unittest.TestCase):
    """表单默认值：每项都非空，且白名单只有一个真源（后端）。"""

    def setUp(self):
        from pcc import node_run
        self.nr = node_run
        self.tmp = tempfile.mkdtemp(prefix="pcc-nodes-def-")
        self._env = mock.patch.dict(os.environ, {"PCC_KERNEL_XRAY_DIR": self.tmp})
        self._env.start()

    def tearDown(self):
        self._env.stop()

    def test_every_field_has_a_default(self):
        d = self.nr.defaults()
        self.assertEqual(d["kernels"], ["xray", "mihomo", "sing-box", "hysteria2"],
                         "默认四核全选")
        self.assertEqual(d["prefix"], "pcc")
        self.assertEqual(d["port_mode"], "auto")
        self.assertIn(d["cert_mode"], ("existing", "self"))
        self.assertEqual(d["protocol"], "default")
        self.assertTrue(d["port_modes"])
        self.assertTrue(d["cert_modes"])
        self.assertIn("不自动", d["note"], "默认值说明里要写清不自动启服务/放行")

    def test_protocol_whitelist_is_backend_owned(self):
        """左栏「预设」卡的**派发模式**枚举：三个内核只能整组创建、HY2 可指定单协议。

        ⚠ 这一条守的是 `protocols` 的**原来的语义**，不是"协议 id 清单"。
        右栏「自定义」要的真协议清单是 `node_protocols`（见 NodeProtocolsTests）——
        两个字段同名不同义，2026-12-14 的 P0 就是把它们当成了同一份。
        """
        d = self.nr.defaults()
        self.assertEqual(d["kernels_meta"]["hysteria2"]["protocols"],
                         ["hysteria2", "default"])
        for k in ("xray", "mihomo", "sing-box"):
            self.assertEqual(d["kernels_meta"][k]["protocols"], ["default"],
                             f"{k} 的原生入口不接受协议参数")
            self.assertTrue(d["kernels_meta"][k]["why_default_only"],
                            "要能解释为什么只有默认组合")

    def test_params_defaults_when_body_is_empty(self):
        p = self.nr.make_params({})
        self.assertEqual(p["kernels"], list(self.nr.KERNELS))
        self.assertEqual(p["prefix"], "pcc")
        self.assertEqual(p["port_mode"], "auto")
        self.assertEqual(p["cert_mode"], "existing")
        self.assertIsNone(p["fixed_port"])

    def test_bad_params_are_rejected(self):
        from pcc.util import ApiError
        with self.assertRaises(ApiError):
            self.nr.make_params({"kernels": []})
        with self.assertRaises(ApiError):
            self.nr.make_params({"port_mode": "whatever"})
        with self.assertRaises(ApiError):
            self.nr.make_params({"cert_mode": "whatever"})
        with self.assertRaises(ApiError):
            self.nr.make_params({"fixed_port": 70000})


class NodeProtocolsTests(unittest.TestCase):
    """右栏「自定义：按字段建一个」的**真协议 id 清单**：三级回落，各一条。

    P0（2026-12-14，用户原话「它需要我去手输协议」）：
      左栏「预设」卡的**派发模式枚举**（default | hysteria2）被右栏当成协议清单复用，
      前端把 'default' 过滤掉 → 选项清空 → 掉进手输协议 id 的分支。
    所以这里把两份数据分开钉死：`protocols` 只服务左栏（见 DefaultsTests），
    `node_protocols` 只服务右栏，且必须**非空**（空 = 用户又要手输）。

    三级回落（顺序即优先级，任一级失败只回落、绝不抛错）：
      ① 内核 `capabilities.commands["server.node.create"].protocols`（非空才用）
      ② `manifests/projects/<k>.json` 的 `node.create.machine.params.proto.values`
      ③ `COMBOS[k]["protocols"]`（老行为兜底）
    """

    def setUp(self):
        from pcc import node_run
        self.nr = node_run
        self.mandir = os.path.join(ROOT, "manifests")

    def _real_manifest_registry(self):
        """把动作清单换成仓库里那一份（测试环境不保证 PCC_MANIFESTS 指对）。"""
        return mock.patch.object(self.nr.actions, "REGISTRY",
                                 self.nr.actions.Registry(self.mandir))

    # ---------------------------------------------------------------- ① capabilities
    def test_capabilities_non_empty_wins(self):
        """① 内核自己报了协议清单 → 直接用，不去读 manifest。"""
        asked: list[str] = []

        def fake_spec(project, command, **kw):
            asked.append(f"{project}:{command}")
            return {"supported": True, "protocols": ["vless", "trojan"]}

        with mock.patch.object(self.nr.kernelcli, "command_spec", fake_spec):
            got = self.nr.node_protocols("mihomo")
        self.assertEqual(got, ["vless", "trojan"])
        self.assertEqual(asked, ["mihomo:server.node.create"],
                         "要问内核自己那条能力表，问的必须是 node.create")

    # -------------------------------------------------------------------- ② manifest
    def test_empty_capabilities_falls_back_to_manifest(self):
        """② capabilities 为空（内核没装/不支持）→ 用随包发布的动作清单。"""
        with mock.patch.object(self.nr.kernelcli, "command_spec",
                               lambda project, command, **kw: {"supported": False,
                                                               "protocols": []}), \
                self._real_manifest_registry():
            got = {k: self.nr.node_protocols(k)
                   for k in ("xray", "mihomo", "sing-box")}
        for kernel, protos in got.items():
            self.assertTrue(protos, f"{kernel} 的协议清单不能为空（空 = 又让用户手输）")
            self.assertNotEqual(protos, ["default"],
                                f"{kernel} 不许拿左栏派发枚举当协议清单")
        self.assertIn("vless", got["xray"])
        self.assertIn("vless-ws", got["mihomo"], "mihomo 清单给的是 gen 档位名")
        self.assertIn("tuic", got["sing-box"])

    # ------------------------------------------------------------------ ③ COMBOS 兜底
    def test_both_sources_empty_falls_back_to_dispatch_enum(self):
        """③ 两处都没清单（老机器 / 老清单）→ 保持老行为，不炸。"""
        with mock.patch.object(self.nr.kernelcli, "command_spec",
                               lambda *a, **kw: {}), \
                mock.patch.object(self.nr, "_manifest_node_protocols", lambda k: []):
            self.assertEqual(self.nr.node_protocols("xray"), ["default"])
            self.assertEqual(self.nr.node_protocols("hysteria2"),
                             ["hysteria2", "default"])

    # --------------------------------------------------------------------- 容错
    def test_broken_sources_never_raise(self):
        """命令失败 / 超时 / 清单坏了 → 只回落，绝不让 /defaults 抛 500。"""
        def boom(*a, **kw):
            raise RuntimeError("kctl 超时")

        with mock.patch.object(self.nr.kernelcli, "command_spec", boom), \
                mock.patch.object(self.nr.actions, "registry", boom):
            for kernel in self.nr.KERNELS:
                self.assertTrue(self.nr.node_protocols(kernel), kernel)

    # ------------------------------------------------------------------ 接口形状
    def test_defaults_carries_both_fields_apart(self):
        """`/api/nodes/run/defaults` 两个字段并列下发，谁也不许顶掉谁。"""
        with mock.patch.object(self.nr.kernelcli, "command_spec",
                               lambda *a, **kw: {}), \
                self._real_manifest_registry():
            d = self.nr.defaults()
        meta = d["kernels_meta"]
        for kernel in self.nr.KERNELS:
            self.assertTrue(meta[kernel]["node_protocols"],
                            f"{kernel} 的右栏下拉不许为空")
        self.assertIn("vless", meta["xray"]["node_protocols"])
        # 左栏那份原样不动（预设卡与 resolve_protocol 还在用它）
        self.assertEqual(meta["xray"]["protocols"], ["default"])
        self.assertEqual(meta["hysteria2"]["protocols"], ["hysteria2", "default"])


class CustomProtoDropdownTests(unittest.TestCase):
    """前端真值：右栏协议下拉取 `node_protocols`，且不再教用户手输协议 id。

    「tsc 通过」不算数：直接读源码，钉住取值与文案（本项目惯例，见
    `test_web_p1_fixes.py` / `test_node_form_wiring.py`）。
    """

    def setUp(self):
        with open(os.path.join(WEB, "components", "NodeRun.tsx"),
                  encoding="utf-8") as fh:
            self.src = fh.read()

    def test_dropdown_reads_node_protocols(self):
        self.assertIn("node_protocols: string[]", self.src, "类型里要有这一格")
        self.assertIn("kernels_meta[activeProject]?.node_protocols", self.src,
                      "自定义区的协议下拉要取真协议清单")
        self.assertNotIn("kernels_meta[activeProject]?.protocols", self.src,
                         "不许再复用左栏派发枚举（'default' 会被过滤成空 → 手输）")

    def test_left_column_dispatch_enum_is_untouched(self):
        """左栏「预设」卡继续用 `protocols`（两个字段同名不同义，不能互相顶替）。"""
        self.assertIn("meta(k).protocols", self.src)
        self.assertIn("def.kernels_meta[def.kernels[0]]?.protocols", self.src)

    def test_no_more_type_the_protocol_id_guidance(self):
        """「先填一个协议 id 再读字段表」已经不成立（协议清单现在是直接给的）。"""
        for stale in ("先填一个", "协议清单要读一次字段表才知道"):
            self.assertNotIn(stale, self.src, f"这句引导文案已经不成立了：{stale!r}")


class NamingAndPortTests(unittest.TestCase):
    """节点名清洗 + 端口挑选。"""

    def setUp(self):
        from pcc import node_run
        self.nr = node_run

    def test_hy2_name_meets_kernel_contract(self):
        """HY2 的命名契约：^[a-z0-9][a-z0-9_-]{0,23}$ 且不能是保留名。"""
        for raw in ("pcc", "PCC Main!", "  RN-US  ", "config", "hysteria", "-x-"):
            name = self.nr.clean_name(raw, "hysteria2", 31000)
            self.assertRegex(name, r"^[a-z0-9][a-z0-9_-]{0,23}$",
                             f"{raw!r} → {name!r}")
            self.assertNotIn(name, ("config", "default", "hysteria", "server"))

    def test_other_kernels_prefix_kept_but_sanitised(self):
        self.assertEqual(self.nr.clean_name("pcc", "xray"), "pcc-xray")
        self.assertEqual(self.nr.clean_name("A B!", "sing-box"), "a-b-sing-box")

    def test_hy2_uses_its_own_free_port_capability(self):
        """端口优先用内核自己的能力（kctl server ports free），失败了才退回通道规划。"""
        d = tempfile.mkdtemp(prefix="pcc-nodes-port-")
        kctl = os.path.join(d, "kctl.sh")
        with open(kctl, "w", encoding="utf-8") as fh:
            fh.write('#!/bin/bash\nif [ "$1 $2 $3 $4" = "server ports free --count" ]; then\n'
                     '  echo \'{"ok":true,"code":"OK","data":{"start":31500,'
                     '"end":31500,"count":1}}\'\n  exit 0\nfi\n'
                     'if [ "$1" = "capabilities" ]; then\n'
                     '  echo \'{"ok":true,"data":{"commands":{"server.ports.free":'
                     '{"supported":true}}}}\'\n  exit 0\nfi\nexit 0\n')
        os.chmod(kctl, 0o755)
        with mock.patch.object(self.nr.batch, "detect",
                               lambda k: {"script": kctl} if k == "hysteria2"
                               else {"script": "", "available": False,
                                     "install_dir": "", "reason": ""}):
            self.nr.batch._CAPS_CACHE.clear()
            port, note = self.nr._hy2_free_port(None)
        self.assertEqual(port, 31500, note)
        self.assertIn("ports free", note)

    def test_hy2_falls_back_to_planning_when_capability_missing(self):
        with mock.patch.object(self.nr.batch, "detect",
                               lambda k: {"script": "", "available": False,
                                          "install_dir": "", "reason": ""}):
            port, note = self.nr._hy2_free_port(None)
        self.assertIsNone(port)
        self.assertIn("端口规划", note)


class ProtocolWhitelistTests(unittest.TestCase):
    """协议白名单：不支持的要拒绝**并说明**，且不阻塞其它内核。"""

    def setUp(self):
        from pcc import node_run
        self.nr = node_run
        self.tmp = tempfile.mkdtemp(prefix="pcc-nodes-proto-")

    def test_resolve_allows_default_everywhere(self):
        for k in self.nr.KERNELS:
            proto, reject = self.nr.resolve_protocol(k, "default")
            self.assertEqual(proto, "default")
            self.assertEqual(reject, "")

    def test_resolve_rejects_unknown_protocol_with_reason(self):
        proto, reject = self.nr.resolve_protocol("xray", "vless")
        self.assertEqual(proto, "vless")
        self.assertTrue(reject)
        self.assertIn("不支持协议", reject)
        self.assertIn("default", reject, "要说清可选什么")
        self.assertIn("整组创建", reject, "要说清为什么（kctl server.node.create 不支持）")

    def test_hy2_accepts_explicit_hysteria2(self):
        proto, reject = self.nr.resolve_protocol("hysteria2", "hysteria2")
        self.assertEqual((proto, reject), ("hysteria2", ""))

    def test_rejected_kernel_does_not_block_others(self):
        """一个内核被协议白名单拒掉，其它内核照跑（失败不阻塞）。"""
        plan = {
            "ok": True, "base_port": 30000, "cert": None, "notes": [],
            "warnings": [], "kernels": [
                {"kernel": "xray", "label": "Xray", "ok": False,
                 "available": True, "reason": "不支持协议 'vless'",
                 "code": "unsupported_protocol", "gate": {}, "protocol": "vless",
                 "node_name": "", "argv": [], "combo": [], "notes": []},
                {"kernel": "mihomo", "label": "Mihomo", "ok": True,
                 "available": True, "reason": "", "gate": {}, "protocol": "default",
                 "node_name": "pcc-mihomo", "argv": ["bash", "all.sh", "--quick"],
                 "env": {}, "combo": ["vmess"], "notes": []},
            ]}
        run = self.nr.NodeRun("task-x", plan, "tester")
        calls: list[str] = []
        seen: dict[str, int] = {}

        def fake_exec(_self, kernel, item):
            calls.append(kernel)
            return {"ok": True, "code": 0, "stdout": "ok"}

        def fake_probe(kernel, role="server"):
            # 建完后内核真的写出了节点（P1-2 之后"0 新增"不再算成功，
            # 所以这里要让 mihomo 真的多出一个节点，才能断言"succeeded"）
            seen[kernel] = seen.get(kernel, 0) + 1
            if seen[kernel] == 1:
                return []
            return [{"name": "pcc-mihomo", "protocol": "vmess", "port": 30002}]

        with mock.patch.object(self.nr.NodeRun, "_execute", fake_exec), \
                mock.patch.object(self.nr, "probe_nodes", fake_probe), \
                mock.patch.object(self.nr.batch, "_validate",
                                  lambda *a, **kw: {"ok": None, "detail": "test"}):
            run.run()
        snap = run.snapshot()
        by = {k["kernel"]: k["state"] for k in snap["kernels"]}
        self.assertEqual(by["xray"], "skipped")
        self.assertEqual(by["mihomo"], "succeeded")
        self.assertEqual(calls, ["mihomo"], "被拒的内核不该被执行")
        self.assertIn("1 成功", snap["summary"]["text"])
        self.assertIn("1 跳过", snap["summary"]["text"])


class RunStateMachineTests(unittest.TestCase):
    """后台状态机：成功/失败/重试、失败不阻塞、汇总是人话。"""

    def setUp(self):
        from pcc import node_run
        self.nr = node_run

    def _plan(self, kernels, ok_map=None):
        ok_map = ok_map or {}
        return {
            "ok": True, "base_port": 30000, "cert": None, "notes": ["自动挑端口"],
            "warnings": [], "kernels": [
                {"kernel": k, "label": self.nr.KERNEL_LABEL.get(k, k),
                 "ok": ok_map.get(k, True), "available": True,
                 "reason": "" if ok_map.get(k, True) else "被门控挡住",
                 "gate": {}, "protocol": "default", "node_name": f"pcc-{k}",
                 "argv": ["bash", "x.sh"], "env": {}, "combo": ["a"], "notes": []}
                for k in kernels]}

    def _patch(self, *, nodes=None, fails=(), validate_ok=True,
               validate_detail=""):
        """统一打桩：执行结果 / 节点清点（第一次空、之后有）/ 内核校验。"""
        nodes = nodes or {}
        seen: dict[str, int] = {}

        def fake_exec(_self, kernel, item):
            if kernel in fails:
                return {"ok": False, "code": 3, "stdout": "boom",
                        "message": fails[kernel]}
            return {"ok": True, "code": 0, "stdout": "ok"}

        def fake_probe(kernel, role="server"):
            seen[kernel] = seen.get(kernel, 0) + 1
            # 第一次 = 建之前（空），第二次 = 建之后（内核真的写出节点）
            return [] if seen[kernel] == 1 else list(nodes.get(kernel, []))

        def fake_validate(*a, **kw):
            return {"ok": validate_ok, "detail": validate_detail}

        # HY2 建完由 PCC 主动调内核 start；测试里一律打桩，并记录"启动了谁"
        self.started_nodes = []
        start_fails = getattr(self, "start_fails", ())

        def fake_node_action(values):
            name = values.get("node")
            self.started_nodes.append(name)
            mode = (getattr(self, "start_modes", {}) or {}).get(name)
            if mode == "rolled_back":
                return {"state": "ROLLED_BACK", "kernel_error": "配置校验失败已回滚",
                        "final_state": "inactive", "unit": f"hysteria-server@{name}.service"}
            if mode == "not_running":          # 命令 OK，但实例没起来
                return {"state": "OK", "final_state": "inactive",
                        "unit": f"hysteria-server@{name}.service"}
            if name in start_fails:
                return {"state": "START_FAILED", "kernel_error": "systemctl 返回 failed",
                        "final_state": "failed", "unit": f"hysteria-server@{name}.service"}
            return {"state": "OK", "final_state": "active",
                    "unit": f"hysteria-server@{name}.service"}

        return [
            mock.patch.object(self.nr.NodeRun, "_execute", fake_exec),
            mock.patch.object(self.nr, "probe_nodes", fake_probe),
            mock.patch.object(self.nr.batch, "_validate", fake_validate),
            mock.patch.object(self.nr.hy2, "node_action", fake_node_action),
        ]

    def _run(self, run, patches, *, callback=None):
        for p in patches:
            p.start()
        try:
            run.run()
        finally:
            for p in patches:
                p.stop()

    def test_failure_does_not_block_and_summary_is_human(self):
        plan = self._plan(["xray", "mihomo", "sing-box", "hysteria2"])
        run = self.nr.NodeRun("task-1", plan, "tester")
        nodes = {"xray": [{"name": "pcc-xray", "protocol": "vless", "port": 30001}],
                 "mihomo": [{"name": "pcc-mihomo", "protocol": "vmess", "port": 30002}],
                 "sing-box": [],
                 "hysteria2": [{"name": "pcc-hy2", "protocol": "hysteria2",
                                "port": 30003}]}
        self._run(run, self._patch(nodes=nodes,
                                   fails={"sing-box": "sing-box 入口退出码 3：配置冲突"}))
        snap = run.snapshot()
        by = {k["kernel"]: k for k in snap["kernels"]}
        self.assertEqual(by["sing-box"]["state"], "failed")
        self.assertIn("配置冲突", by["sing-box"]["message"])
        self.assertEqual(by["xray"]["state"], "succeeded")
        self.assertEqual(by["mihomo"]["state"], "succeeded")
        self.assertEqual(by["hysteria2"]["state"], "succeeded")
        self.assertEqual(snap["state"], "failed")
        self.assertIn("4 个内核：3 成功", snap["summary"]["text"])
        self.assertIn("1 失败", snap["summary"]["text"])
        # 成功的那几行要能直接看到"节点名+端口+协议"
        self.assertTrue(by["xray"]["new_nodes"])
        self.assertEqual(by["xray"]["new_nodes"][0]["port"], 30001)
        self.assertIn("pcc-xray", by["xray"]["message"])

    def test_gated_kernel_is_skipped_not_failed(self):
        """被门控挡住的内核 → skipped（不是 failed）。

        注意：另一边 xray 必须**真的多出节点**才算 succeeded —— 0 新增是 degraded
        （RN 2026-12-11 P1-2），见 `DegradedOnNoNewNodesTests`。
        """
        plan = self._plan(["xray", "mihomo"], ok_map={"mihomo": False})
        run = self.nr.NodeRun("task-2", plan, "tester")
        self._run(run, self._patch(
            nodes={"xray": [{"name": "pcc-xray", "protocol": "vless", "port": 30001}]}))
        by = {k["kernel"]: k for k in run.snapshot()["kernels"]}
        self.assertEqual(by["mihomo"]["state"], "skipped")
        self.assertIn("被门控挡住", by["mihomo"]["message"])
        self.assertEqual(by["xray"]["state"], "succeeded")

    def test_validation_failure_turns_success_into_failed(self):
        """退出码 0 但内核校验不过 → 不算成功（不许假装）。"""
        plan = self._plan(["xray"])
        run = self.nr.NodeRun("task-3", plan, "tester")
        self._run(run, self._patch(validate_ok=False,
                                   validate_detail="xray -test 失败"))
        k = run.snapshot()["kernels"][0]
        self.assertEqual(k["state"], "failed")
        self.assertIn("校验失败", k["message"])
        self.assertIn("xray -test 失败", k["message"])

    def test_empty_validation_detail_still_says_something(self):
        """校验失败但内核没给原因 → 也要写出人话（不许只剩一个冒号）。"""
        plan = self._plan(["hysteria2"])
        run = self.nr.NodeRun("task-3b", plan, "tester")
        self._run(run, self._patch(validate_ok=False, validate_detail=""))
        k = run.snapshot()["kernels"][0]
        self.assertEqual(k["state"], "failed")
        tail = k["message"].split("配置校验失败：", 1)[-1].strip()
        self.assertTrue(tail, f"冒号后面不许是空的：{k['message']!r}")
        self.assertIn("内核校验器没有给出原因", tail)

    def test_hy2_node_is_started_but_firewall_stays_manual(self):
        """新契约（用户要求）：HY2 建完**自动启动**；放行端口仍不自动做，只给按钮。

        「不自动放行」保留：开防火墙是有风险的写操作，不能因为一次点选就静默放行。
        """
        plan = self._plan(["hysteria2"])
        run = self.nr.NodeRun("task-4", plan, "tester")
        nodes = {"hysteria2": [{"name": "pcc-hy2", "protocol": "hysteria2",
                                "port": 31000}]}
        self._run(run, self._patch(nodes=nodes))
        k = run.snapshot()["kernels"][0]
        self.assertEqual(k["state"], "succeeded", k)
        # 自动启动必须真的发生（用户诉求："一键之下节点应当起来"）
        self.assertIn("pcc-hy2", self.started_nodes)
        ids = {s["id"] for s in k["next_steps"]}
        self.assertIn("hy2.node.start", ids)
        self.assertIn("hy2.firewall.allow", ids)
        for s in k["next_steps"]:
            self.assertTrue(s["path"].startswith("/api/"))
            self.assertFalse(s.get("manual"))

    def test_hy2_start_failure_is_reported_not_silent(self):
        """内核 start 失败 → 该内核状态必须是 failed 且带上原因，不能报"成功"。"""
        plan = self._plan(["hysteria2"])
        run = self.nr.NodeRun("task-5", plan, "tester")
        nodes = {"hysteria2": [{"name": "pcc-hy2", "protocol": "hysteria2", "port": 31000}]}
        self.start_fails = ("pcc-hy2",)
        try:
            self._run(run, self._patch(nodes=nodes))
        finally:
            self.start_fails = ()
        k = run.snapshot()["kernels"][0]
        self.assertEqual(k["state"], "failed", k)
        self.assertIn("启动失败", k["message"])
        self.assertIn("pcc-hy2", k["message"])

    def test_rolled_back_start_counts_as_failure(self):
        """内核回报 ROLLED_BACK（失败已回滚）时，不能算"已启动"。"""
        plan = self._plan(["hysteria2"])
        run = self.nr.NodeRun("task-6", plan, "tester")
        nodes = {"hysteria2": [{"name": "pcc-hy2", "protocol": "hysteria2", "port": 31000}]}
        self.start_modes = {"pcc-hy2": "rolled_back"}
        try:
            self._run(run, self._patch(nodes=nodes))
        finally:
            self.start_modes = {}
        k = run.snapshot()["kernels"][0]
        self.assertEqual(k["state"], "failed", k)
        self.assertIn("启动失败", k["message"])

    def test_state_ok_but_unit_inactive_still_fails(self):
        """命令返回 OK 但单元其实没起来（final_state≠active）→ 必须判失败。"""
        plan = self._plan(["hysteria2"])
        run = self.nr.NodeRun("task-7", plan, "tester")
        nodes = {"hysteria2": [{"name": "pcc-hy2", "protocol": "hysteria2", "port": 31000}]}
        self.start_modes = {"pcc-hy2": "not_running"}
        try:
            self._run(run, self._patch(nodes=nodes))
        finally:
            self.start_modes = {}
        k = run.snapshot()["kernels"][0]
        self.assertEqual(k["state"], "failed", k)
        self.assertIn("启动失败", k["message"])

    def test_other_kernel_next_step_has_no_fake_firewall_endpoint(self):
        """xray/mihomo/sing-box 没有放行接口 → 只给「待放行」提示，不编假按钮。"""
        plan = self._plan(["mihomo"])
        run = self.nr.NodeRun("task-5", plan, "tester")
        nodes = {"mihomo": [{"name": "pcc-mihomo", "protocol": "vmess", "port": 32000}]}
        self._run(run, self._patch(nodes=nodes))
        steps = {s["id"]: s for s in run.snapshot()["kernels"][0]["next_steps"]}
        self.assertIn("mihomo.service.start", steps)
        self.assertTrue(steps["mihomo.service.start"]["path"]
                        .startswith("/api/kernels/"))
        manual = steps["mihomo.firewall.manual"]
        self.assertTrue(manual.get("manual"), "没有接口就不许画成按钮")
        self.assertNotIn("path", manual)

    def test_summary_text_for_running_state(self):
        plan = self._plan(["xray", "mihomo"])
        run = self.nr.NodeRun("task-6", plan, "tester")
        text = run.summary()["text"]
        self.assertIn("正在为 2 个内核建节点", text)


class ValidationReasonTests(unittest.TestCase):
    """校验失败的原因**不许为空**（RN 2026-12-08 现场只剩一个冒号）。

    真实现场（task_logs）：
        节点已生成但配置校验失败：
    后面什么都没有 —— 因为 kctl 回的是 `MISSING_DEPENDENCY`，原因在顶层
    `message` 里，而 PCC 只读了 `data.errors`/stderr（两者都空）。
    """

    def setUp(self):
        from pcc import batch
        self.batch = batch
        self.tmp = tempfile.mkdtemp(prefix="pcc-hy2validate-")
        # 假安装目录 + 假 kctl：按现场那样只回顶层 message，data.errors 为空
        self.install = os.path.join(self.tmp, "hy2")
        os.makedirs(self.install, exist_ok=True)
        self.kctl = os.path.join(self.install, "kctl.sh")
        self._write(self.kctl, """#!/usr/bin/env bash
case "$1 $2 $3" in
  "server config validate")
    printf '%s\n' '{"ok":false,"code":"MISSING_DEPENDENCY","message":"缺少依赖: 缺少可用的 hy2-panel-b.sh（找过 /root/catmi/hy2/hy2-panel-b.sh）","data":null}'
    exit 7 ;;
esac
printf '%s\n' '{"ok":true,"code":"OK","message":"ok","data":{"ok":true}}'
""")
        # 面板与 kctl 同目录（生产上就是这么落的）
        self.panel = os.path.join(self.install, "hy2-panel-b.sh")
        self._write(self.panel, "#!/usr/bin/env bash\n# __HY2_JSON__\nexit 0\n")

    def _write(self, path: str, text: str) -> None:
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.chmod(path, 0o755)

    def test_missing_dependency_reason_is_nonempty_and_names_it(self):
        val = self.batch._validate("hysteria2", self.install, node_name="pcc-hy2")
        self.assertIs(val["ok"], False)
        detail = str(val.get("detail") or "")
        self.assertTrue(detail.strip(), "detail 不许为空（界面就是靠它说清原因）")
        self.assertIn("hy2-panel-b.sh", detail, "要带上缺的依赖名")
        self.assertEqual(val.get("code"), "MISSING_DEPENDENCY",
                         "内核的结构化 code 要一起带回去（界面/日志靠它分类）")

    def test_validator_receives_the_panel_through_env(self):
        """校验必须和建节点用同一个面板（HY2_PANEL_B 指过去）。"""
        self._write(self.kctl, """#!/usr/bin/env bash
case "$1 $2 $3" in
  "server config validate")
    printf '{"ok":false,"code":"X","message":"panel=%s","data":null}\n' "${HY2_PANEL_B:-none}"
    exit 7 ;;
esac
exit 0
""")
        val = self.batch._validate("hysteria2", self.install, node_name="n")
        self.assertIn(self.panel, str(val.get("detail") or ""),
                      "校验器没拿到 HY2_PANEL_B → 面板在源码缓存时又会假失败")

    def test_silent_validator_still_yields_a_reason(self):
        """校验器失败但一声不吭：也要给出命令与退出码，不留空串。"""
        self._write(self.kctl, "#!/usr/bin/env bash\nexit 9\n")
        val = self.batch._validate("hysteria2", self.install, node_name="n")
        self.assertIs(val["ok"], False)
        detail = str(val.get("detail") or "")
        self.assertIn("内核校验器没有给出原因", detail)
        self.assertIn("config validate", detail, "要让人看到是哪条命令")


class ExecutorRobustnessTests(unittest.TestCase):
    """真起子进程：交互式内核入口不能把整轮任务挂死（RN 2026-12-08 实测）。

    `mihomo/src/conf/all.sh --quick` 仍会读 stdin；PCC 之前把 stdin 开成 PIPE 又
    不关，它就一直等 —— 真机上跑了 23 分钟、零输出，整轮任务卡在第一个内核。
    """

    def setUp(self):
        from pcc import node_run
        self.nr = node_run
        self.tmp = tempfile.mkdtemp(prefix="pcc-nodes-exec-")

    def _script(self, body: str) -> str:
        path = os.path.join(self.tmp, "entry.sh")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("#!/bin/bash\n" + body)
        os.chmod(path, 0o755)
        return path

    def _run(self, kernel: str, script: str, **env):
        plan = {"ok": True, "base_port": 30000, "cert": None, "notes": [],
                "warnings": [], "kernels": [
                    {"kernel": kernel, "label": kernel, "ok": True, "available": True,
                     "reason": "", "gate": {}, "protocol": "default",
                     "node_name": f"pcc-{kernel}", "argv": ["bash", script],
                     "env": {}, "combo": [], "notes": []}]}
        run = self.nr.NodeRun("task-exec", plan, "tester")
        item = run.kernels[kernel]
        old = {k: os.environ.get(k) for k in env}
        os.environ.update({k: str(v) for k, v in env.items()})
        try:
            return run, run._execute(kernel, item)
        finally:
            for k, v in old.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v

    def test_entry_that_reads_stdin_gets_eof_instead_of_hanging(self):
        """读 stdin 的入口必须立刻拿到 EOF（DEVNULL），不许挂住。"""
        script = self._script('read -r x || true\necho "got[$x] ok"\nexit 0\n')
        run, res = self._run("mihomo", script, PCC_NODE_IDLE=10, PCC_NODE_TIMEOUT=10)
        self.assertTrue(res["ok"], res)
        self.assertIn("got[] ok", res["stdout"])

    def test_silent_entry_hits_idle_timeout_and_is_killed(self):
        """零输出卡死：按 idle 超时杀掉并如实报错（不是干等 900s）。"""
        script = self._script("sleep 30\n")
        t0 = time.time()
        run, res = self._run("mihomo", script, PCC_NODE_IDLE=1,
                             PCC_NODE_TIMEOUT=60)
        self.assertFalse(res["ok"])
        self.assertIn("没有任何输出", res["message"])
        self.assertIn("等交互输入", res["message"])
        self.assertLess(time.time() - t0, 15, "必须真的提前杀掉，不能等满 60s")

    def test_singbox_answers_are_fed_then_stdin_closed(self):
        """sing-box 的 batch.sh 会问两个问题：喂 2 / 0 后立刻 EOF。"""
        script = self._script('read -r a; read -r b; read -r c || true\n'
                             'echo "a=$a b=$b c=${c:-EOF}"\nexit 0\n')
        run, res = self._run("sing-box", script, PCC_NODE_IDLE=10, PCC_NODE_TIMEOUT=10)
        self.assertTrue(res["ok"], res)
        self.assertIn("a=2 b=0 c=EOF", res["stdout"])

    def test_other_kernels_never_receive_singbox_answers(self):
        """答案只给 sing-box：别的内核收到多余 stdin 会做出错误选择。"""
        script = self._script('read -r a || true\necho "a=[${a}]"\nexit 0\n')
        run, res = self._run("xray", script, PCC_NODE_IDLE=10, PCC_NODE_TIMEOUT=10)
        self.assertTrue(res["ok"], res)
        self.assertIn("a=[]", res["stdout"])


class SingboxValidatorTests(unittest.TestCase):
    """sing-box 的校验器必须是**内核二进制**，不是"安装目录里的 sing-box.sh"。

    RN 2026-12-08 实测：`/root/catmi/sing-box/sing-box.sh` 不存在（入口脚本在
    `src/sing-box.sh` / 源码缓存里），旧实现 `bash <install>/sing-box.sh check`
    必然失败 → 12 个已经建好的节点被误报成"配置校验失败：No such file or directory"。
    """

    def setUp(self):
        from pcc import batch
        self.batch = batch
        self.tmp = tempfile.mkdtemp(prefix="pcc-sb-val-")
        os.makedirs(os.path.join(self.tmp, "config"), exist_ok=True)
        with open(os.path.join(self.tmp, "config", "vless-01.json"), "w") as fh:
            fh.write("{}")

    def _binary(self, body: str) -> str:
        p = os.path.join(self.tmp, "sing-box")
        with open(p, "w", encoding="utf-8") as fh:
            fh.write("#!/bin/bash\necho \"$@\"\n" + body)
        os.chmod(p, 0o755)
        return p

    def test_uses_binary_check_with_root_and_config_dir(self):
        self._binary("exit 0\n")
        val = self.batch._validate("sing-box", self.tmp, timeout=30)
        self.assertTrue(val["ok"], val)
        self.assertIn("check", val["cmd"])
        self.assertIn("-C", val["cmd"])
        self.assertIn(os.path.join(self.tmp, "config"), val["cmd"])
        self.assertNotIn("sing-box.sh", val["cmd"], "不能再去跑安装目录里不存在的脚本")

    def test_binary_check_failure_is_reported_as_false(self):
        self._binary("echo 'bad config' >&2\nexit 1\n")
        val = self.batch._validate("sing-box", self.tmp, timeout=30)
        self.assertFalse(val["ok"])
        self.assertIn("bad config", val["detail"])

    def test_no_validator_is_unknown_not_failure(self):
        """连二进制都没有 → ok=None（"本次未校验"），不是"校验失败"。"""
        val = self.batch._validate("sing-box", os.path.join(self.tmp, "empty"),
                                   timeout=30)
        self.assertIsNone(val["ok"])
        self.assertIn("未校验", val["detail"])


class NoTerminalContractTests(unittest.TestCase):
    """源码契约：一键建节点**绝不跳终端 / 绝不跳 /console**。

    这条是用户明确担心的：「我想知道这个点击会不会又跳终端」。
    所以不靠自觉 —— 直接扫源码，出现跳转痕迹就失败。
    """

    FORBIDDEN = (
        "useNavigate", "navigate(", "consoleUrl", "window.location",
        "location.href", "/console", "TerminalSquare", "Terminal",
    )

    def _read(self, rel: str) -> str:
        path = os.path.join(WEB, rel)
        with open(path, "r", encoding="utf-8") as fh:
            return fh.read()

    def test_frontend_component_has_no_navigation(self):
        src = self._read(os.path.join("components", "NodeRun.tsx"))
        # 注释里出现这些词是允许的（解释"为什么不做"）；只看真正的 JSX/调用
        code = "\n".join(
            ln for ln in src.splitlines()
            if not ln.strip().startswith(("*", "//", "/*")))
        for token in self.FORBIDDEN:
            self.assertNotIn(token, code,
                             f"一键建节点组件里出现了跳转痕迹：{token}")
        self.assertIn("/api/nodes/run", code, "必须只调后台接口")

    def test_deploy_page_puts_no_terminal_hook_around_node_run(self):
        src = self._read(os.path.join("pages", "Deploy.tsx"))
        self.assertIn("<NodeRunPanel />", src)
        # 组件只被挂载一次，且不带任何 onOpenTerminal / onNavigate 之类的回调
        self.assertEqual(src.count("<NodeRunPanel />"), 1)
        self.assertNotRegex(src, r"<NodeRunPanel[^>]+on[A-Z]")

    def test_backend_never_returns_a_pty_action_for_nodes(self):
        """后端的下一步动作里不许出现终端 / console 跳转目标。"""
        from pcc import node_run
        plan = {"ok": True, "base_port": 30000, "cert": None, "notes": [],
                "warnings": [], "kernels": []}
        steps = node_run._next_steps("mihomo", [{"name": "n", "port": 32000}], {})
        steps += node_run._next_steps("hysteria2", [{"name": "pcc-hy2",
                                                    "port": 31000}], {})
        self.assertTrue(steps)
        for s in steps:
            path = s.get("path") or ""
            self.assertNotIn("/console", path)
            self.assertNotIn("pty", path)
            self.assertFalse(path.startswith("/api/pty"), path)
        # 更不能自己偷偷启服务：编排只"给按钮"
        self.assertFalse(hasattr(node_run, "_autostart"))


def _first_empty_then(nodes: list[dict]):
    """probe_nodes 的桩：第一次（建之前）空，之后（建之后）给节点。"""
    state = {"n": 0}

    def probe(kernel, role="server"):
        state["n"] += 1
        return [] if state["n"] == 1 else list(nodes)
    return probe


class ApiTests(unittest.TestCase):
    """接口层：默认值 / 启动 / 轮询 / 日志（真路由 + 真 session）。"""

    def setUp(self):
        from pcc.config import CONFIG
        self.CONFIG = CONFIG
        self.tmp = tempfile.mkdtemp(prefix="pcc-nodes-api-")
        self._saved = {k: getattr(CONFIG, k) for k in
                       ("role", "data_dir", "etc_dir", "state_dir")}
        CONFIG.role = "server"
        CONFIG.data_dir = os.path.join(self.tmp, "data")
        CONFIG.etc_dir = os.path.join(self.tmp, "etc")
        CONFIG.state_dir = os.path.join(self.tmp, "data", "state")
        CONFIG.ensure_dirs()
        from pcc import api_install, node_run
        from pcc.auth import AuthManager
        from pcc.context import Ctx
        from pcc.db import Database
        from pcc.hub import Hub
        from pcc.web import App, Router
        self.nr = node_run
        self.db = Database(CONFIG.db_path)
        self.db.init()
        self.db.insert("hosts", {"id": "local", "name": "local", "address": "127.0.0.1",
                                 "kind": "local", "transport": "local", "notes": "",
                                 "enabled": 1, "created_at": 1, "updated_at": 1})
        self.auth = AuthManager(self.db)
        self.auth.create_user("admin", "Admin-Pass-2026!x", role="admin")
        self.ctx = Ctx(db=self.db, auth=self.auth, hub=Hub(self.db), reg=None,
                       cfg=CONFIG)
        router = Router()
        api_install.register(router, self.ctx)
        self.app = App(router, self.auth)
        sess = self.auth.login("admin", "Admin-Pass-2026!x", "127.0.0.1", "test")
        self.sid, self.csrf = sess["session"], sess["csrf"]
        # 计划/执行全部打桩：不碰真机
        self._patches = [
            mock.patch.object(node_run, "plan", lambda params: {
                "ok": True, "base_port": 30000, "cert": None,
                "notes": ["自动挑端口"], "warnings": [],
                "kernels": [{"kernel": "xray", "label": "Xray", "ok": True,
                             "available": True, "reason": "", "gate": {},
                             "protocol": "default", "node_name": "pcc-xray",
                             "argv": ["bash", "x.sh"], "env": {}, "combo": ["a"],
                             "notes": []}]}),
            mock.patch.object(node_run.NodeRun, "_execute",
                              lambda self_, k, i: {"ok": True, "code": 0,
                                                   "stdout": "created"}),
            mock.patch.object(node_run, "probe_nodes",
                              _first_empty_then([{"name": "pcc-xray",
                                                  "protocol": "vless",
                                                  "port": 30001}])),
            mock.patch.object(node_run.batch, "_validate",
                              lambda *a, **kw: {"ok": True, "detail": ""}),
        ]
        for p in self._patches:
            p.start()

    def tearDown(self):
        for p in self._patches:
            p.stop()
        for k, v in self._saved.items():
            setattr(self.CONFIG, k, v)

    # ---- 请求辅助
    def _get(self, path: str):
        import urllib.parse
        from pcc.web import Request, parse_cookies_into
        parsed = urllib.parse.urlsplit(path)
        req = Request()
        req.method = "GET"
        req.path = parsed.path
        req.raw_path = path
        req.query = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
        req.client_ip = "127.0.0.1"
        req.headers = {"cookie": f"pcc_session_v2={self.sid}"}
        parse_cookies_into(req, req.headers["cookie"])
        return self.app.handle(req)

    def _post(self, path: str, body: dict):
        import json as _json
        from pcc.web import Request, parse_cookies_into
        req = Request()
        req.method = "POST"
        req.path = path
        req.raw_path = path
        req.query = {}
        req.client_ip = "127.0.0.1"
        req.headers = {"cookie": f"pcc_session_v2={self.sid}",
                       "content-type": "application/json",
                       "x-csrf-token": self.csrf}
        parse_cookies_into(req, req.headers["cookie"])
        req.body = _json.dumps(body).encode()
        return self.app.handle(req)

    def test_defaults_endpoint(self):
        body = self._get("/api/nodes/run/defaults").body
        self.assertEqual(set(body["defaults"]["kernels"]),
                         {"xray", "mihomo", "sing-box", "hysteria2"})
        self.assertEqual(body["defaults"]["prefix"], "pcc")

    def test_run_and_poll_returns_nodes_on_each_row(self):
        body = self._post("/api/nodes/run", {}).body
        self.assertTrue(body["ok"])
        run_id = body["run_id"]
        end = time.time() + 20
        snap = body["run"]
        while time.time() < end:
            snap = self._get(f"/api/nodes/run/{run_id}").body
            if snap["state"] != "running":
                break
            time.sleep(0.1)
        self.assertEqual(snap["state"], "succeeded", snap)
        k = snap["kernels"][0]
        self.assertEqual(k["state"], "succeeded")
        self.assertEqual(k["new_nodes"][0]["name"], "pcc-xray")
        self.assertEqual(k["new_nodes"][0]["port"], 30001)
        log = self._get(f"/api/nodes/run/{run_id}/log?kernel=xray").body
        self.assertIn("已创建 1 个节点", log["log"])
        self.assertIn("pcc-xray", log["log"])

    def test_run_rejects_client_role(self):
        from pcc.util import ApiError
        self.CONFIG.role = "client"
        with self.assertRaises(ApiError) as cm:
            self._post("/api/nodes/run", {})
        self.assertEqual(cm.exception.status, 403)

    def test_unknown_run_is_404(self):
        from pcc.util import ApiError
        with self.assertRaises(ApiError) as cm:
            self._get("/api/nodes/run/task-nope")
        self.assertEqual(cm.exception.status, 404)


if __name__ == "__main__":
    unittest.main()


class CertDomainPickerTests(unittest.TestCase):
    """用哪一张证书的**哪一个域名**必须能选（用户反馈"没让我选证书域名"）。

    以前「一键建节点」只有"自签 / 已有证书"两档：选了"已有证书"用的是
    `usable_certs()[0]`，用户既不知道是哪张、也换不了；多 SAN 证书更是只能碰运气。
    现在：
      * defaults 返回每张证书的域名 / SAN / 到期 / CA 是否可信 / 是否可用；
      * 读不到的证书单独列在 `certs_blocked`（带原因），不让用户点了才失败；
      * 提交的 `cert_domain` 既可以是证书主域名，也可以是它的某个 SAN；
      * 自签时 `cert_cn` 由用户填，HY2 用它自签（其它内核不接受外部域名，如实说明）。
    """

    def setUp(self):
        from pcc import batch, certs, node_run
        self.nr, self.certs, self.batch = node_run, certs, batch
        self._old_usable, self._old_blocked = certs.usable_certs, certs.blocked_certs
        self._old_sources = dict(batch.CERTS_SOURCES) if hasattr(batch, "CERTS_SOURCES") else None

    def tearDown(self):
        self.certs.usable_certs = self._old_usable
        self.certs.blocked_certs = self._old_blocked

    def _fake(self, *, sans=None, domain="node-b.example.com", trusted=True):
        fake = {
            "domain": domain, "sans": sans or [domain], "cn": domain,
            "cert_path": f"/home/web/certs/{domain}_cert.pem",
            "key_path": f"/home/web/certs/{domain}_key.pem",
            "issuer": "Let's Encrypt", "days_left": 89, "not_after": "Mar  7 2027",
            "trusted_ca": trusted, "self_signed": False, "usable": True, "reasons": [],
        }
        self.certs.usable_certs = lambda **kw: [fake]
        self.certs.blocked_certs = lambda **kw: []

    def _defaults_certs(self):
        from pcc import certs as cmod
        # defaults() 里直接调 usable_certs()/blocked_certs()，这里替换的是同一个模块属性
        return self.nr.defaults()

    def test_defaults_expose_domain_and_san(self):
        self._fake(sans=["node-b.example.com", "www.example.com"])
        d = self._defaults_certs()
        self.assertTrue(d["certs"], "默认值里要给出可用证书")
        c = d["certs"][0]
        for key in ("domain", "sans", "days_left", "trusted_ca", "cert_path", "usable"):
            self.assertIn(key, c)
        self.assertEqual(c["sans"], ["node-b.example.com", "www.example.com"])
        self.assertEqual(d["cert_domain"], "node-b.example.com")

    def test_blocked_certs_carry_the_reason(self):
        self.certs.usable_certs = lambda **kw: []
        self.certs.blocked_certs = lambda **kw: [
            {"domain": "web.example.com", "cert_path": "/home/web/certs/x.pem",
             "reason": "属主 web、权限 0700，PCC 读不到"}]
        d = self._defaults_certs()
        self.assertEqual(d["certs"], [])
        self.assertEqual(len(d["certs_blocked"]), 1)
        self.assertIn("PCC 读不到", d["certs_blocked"][0]["reason"])
        self.assertEqual(d["cert_mode"], "self", "没有可用证书时默认自签")

    def test_cert_domain_may_be_any_san(self):
        self._fake(sans=["node-b.example.com", "www.example.com"])
        got = self.nr._pick_cert({"cert_mode": "existing",
                                  "cert_domain": "www.example.com"})
        self.assertIsNotNone(got)
        self.assertEqual(got["domain"], "www.example.com",
                         "用户挑的 SAN 要成为本次对外用的域名")

    def test_unknown_domain_is_not_silently_substituted(self):
        self._fake()
        self.assertIsNone(self.nr._pick_cert({"cert_mode": "existing",
                                             "cert_domain": "nope.example.com"}))

    def test_self_signed_cn_is_carried_into_params(self):
        p = self.nr.make_params({"cert_mode": "self", "cert_cn": "hy2.example.com"})
        self.assertEqual(p["cert_cn"], "hy2.example.com")

    def test_plan_route_exists(self):
        """预览走 `POST /api/nodes/run/plan`（只算不改）。"""
        src = os.path.join(ROOT, "server", "pcc", "api_install.py")
        with open(src, encoding="utf-8") as fh:
            body = fh.read()
        self.assertIn('@router.post("/api/nodes/run/plan"', body)
        self.assertIn("node_run.plan(params)", body)


class NodeFormCertUiTests(unittest.TestCase):
    """前端：选"已有证书"时必须能选域名，且把选中的域名提交上去。"""

    def setUp(self):
        with open(os.path.join(WEB, "components", "NodeRun.tsx"), encoding="utf-8") as f:
            self.src = f.read()

    def test_domain_picker_exists(self):
        self.assertIn("对外域名", self.src)
        self.assertIn("certHost", self.src)
        self.assertIn(".sans", self.src)

    def test_selected_domain_is_submitted(self):
        self.assertIn("cert_domain:", self.src)

    def test_self_signed_domain_field(self):
        self.assertIn("自签域名 / CN", self.src)
        self.assertIn("cert_cn:", self.src)

    def test_dry_run_preview_present(self):
        self.assertIn("/api/nodes/run/plan", self.src)
        self.assertIn("预览", self.src)


class BatchDispatchTests(unittest.TestCase):
    """「一键建节点」必须派发到**批量非交互动作**，不能退化成单协议 create。

    2026-12-11 全新安装验收（run=task_xajdjanz08dgw1）：
      * xray 计划 5 协议、实际只建 1 个（走了 kctl server node create）；
      * mihomo 直接 failed（kctl 去安装目录找 src/conf/all.sh，而只有源码缓存有）。
    守的不变量：
      1. 组合里不止一个协议 → 一律走 manifest 的 `node.batch_create.batch`；
      2. 批量入口缺失/路径不存在 → **如实报错并指名缺哪个文件**，绝不静默降级；
      3. xray 的批量入口真的会产出多个节点（不是"跑完只多一个"）。
    """

    def setUp(self):
        from pcc import node_run, batch
        self.nr = node_run
        self.batch = batch
        self.tmp = tempfile.mkdtemp(prefix="pcc-nodes-batch-")
        self.kernels: dict[str, str] = {}
        self._envs: list[str] = []
        self.cache = os.path.join(self.tmp, "cache")
        os.makedirs(self.cache, exist_ok=True)
        self._set_env("PCC_SOURCE_CACHE", self.cache)
        self._set_env("PCC_ROLE", "server")
        from pcc.config import CONFIG
        self._cfg = (CONFIG.role, CONFIG.data_dir, CONFIG.state_dir)
        CONFIG.role = "server"
        CONFIG.data_dir = os.path.join(self.tmp, "data")
        CONFIG.state_dir = os.path.join(self.tmp, "state")
        batch._CAPS_CACHE.clear()

    def tearDown(self):
        from pcc.config import CONFIG
        CONFIG.role, CONFIG.data_dir, CONFIG.state_dir = self._cfg
        for k in self._envs:
            os.environ.pop(k, None)

    def _set_env(self, key: str, value: str) -> None:
        os.environ[key] = value
        self._envs.append(key)

    def _kernel(self, name: str, files: dict[str, str]) -> str:
        d = os.path.join(self.tmp, name)
        for rel, body in files.items():
            p = os.path.join(d, rel)
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "w", encoding="utf-8") as fh:
                fh.write(body)
            os.chmod(p, 0o755)
        os.makedirs(d, exist_ok=True)
        self._set_env(f"PCC_KERNEL_{name.upper().replace('-', '_')}_DIR", d)
        self.kernels[name] = d
        return d

    def _cache(self, kernel: str, rel: str, body: str) -> str:
        p = os.path.join(self.cache, kernel, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w", encoding="utf-8") as fh:
            fh.write(body)
        os.chmod(p, 0o755)
        return p

    # ------------------------------------------------------------ 派发判据
    def test_choose_dispatch_prefers_batch_for_multi_protocol(self):
        # 内核就算声明 server.node.create=supported，也不能代表 5 个协议
        mode, why = self.nr.choose_dispatch("xray", 5, True)
        self.assertEqual(mode, "batch")
        self.assertIn("5", why)
        self.assertEqual(self.nr.choose_dispatch("mihomo", 5, False)[0], "batch")
        self.assertEqual(self.nr.choose_dispatch("sing-box", 6, True)[0], "batch")

    def test_choose_dispatch_keeps_single_node_for_hy2(self):
        self.assertEqual(self.nr.choose_dispatch("hysteria2", 1, True)[0], "machine")

    def test_batch_action_comes_from_real_manifest(self):
        """批量动作挑选走**真实 manifest**，不是 PCC 自己编的清单。"""
        for kernel in ("xray", "mihomo", "sing-box"):
            act = self.nr.batch_manifest_action(kernel)
            self.assertIsInstance(act, dict, f"{kernel} 必须有 node.batch_create.batch")
            self.assertEqual(act["id"], self.nr.BATCH_ACTION_ID)
            self.assertIn(act["kind"], ("script", "builtin"))
        # HY2 没有批量动作（只有交互式 pty + 单节点 create）
        self.assertEqual(self.nr.batch_manifest_action("hysteria2"), {})

    def test_plan_multi_protocol_never_uses_machine_create(self):
        """plan 对三核必须给 batch 且 machine_call 为空（这是验收的 P0 根因）。"""
        self._cache("xray", "conf/batch.sh", "#!/bin/bash\nexit 0\n")
        self._cache("mihomo", "src/conf/all.sh", "#!/bin/bash\nexit 0\n")
        self._kernel("xray", {"conf/00-base.json": "{}"})
        self._kernel("mihomo", {"conf/config.yaml": "mixed-port: 7890\n"})
        from pcc import kernelcli
        with mock.patch.object(kernelcli, "capabilities", lambda k: {
                "commands": {"server.node.create": {"supported": True}}}):
            plan = self.nr.plan({"kernels": ["xray", "mihomo"], "prefix": "pcc",
                                 "port_mode": "auto", "fixed_port": None,
                                 "cert_mode": "self", "cert_cn": "example.com",
                                 "protocol": "default"})
        by = {k["kernel"]: k for k in plan["kernels"]}
        for kernel in ("xray", "mihomo"):
            self.assertTrue(by[kernel]["ok"], by[kernel].get("reason"))
            self.assertEqual(by[kernel]["dispatch"], "batch")
            self.assertEqual(by[kernel]["machine_call"], [])
            self.assertTrue(by[kernel]["argv"])
            self.assertTrue(by[kernel]["batch_script"].endswith(
                "batch.sh" if kernel == "xray" else "all.sh"))

    def test_missing_batch_entry_names_the_missing_file(self):
        """批量入口不存在 → 明确错误 + 指名缺哪个文件（不降级成单节点）。"""
        # 装好了（有 conf/），但没有 conf/batch.sh；缓存也空
        self._kernel("xray", {"conf/00-base.json": "{}"})
        plan = self.nr.plan({"kernels": ["xray"], "prefix": "pcc",
                             "port_mode": "auto", "fixed_port": None,
                             "cert_mode": "self", "cert_cn": "example.com",
                             "protocol": "default"})
        item = plan["kernels"][0]
        self.assertFalse(item["ok"])
        self.assertEqual(item.get("code"), "batch_entry_missing")
        self.assertIn("conf/batch.sh", item["reason"])
        self.assertIn("源码缓存", item["reason"])
        self.assertEqual(item.get("machine_call", []), [])
        self.assertEqual(plan.get("ok"), False)

    def test_missing_batch_entry_is_reported_at_execute_time(self):
        """计划生成后入口被删掉：执行时也必须报错，不偷偷改走单节点。"""
        d = self._kernel("mihomo", {"src/conf/all.sh": "#!/bin/bash\nexit 0\n"})
        run = self.nr.NodeRun.__new__(self.nr.NodeRun)
        run.logs = {}
        run.add_log = lambda kernel, line, stream="stdout": run.logs.setdefault(
            kernel, []).append(line)
        gone = os.path.join(d, "src", "conf", "all.sh")
        os.remove(gone)
        res = run._execute("mihomo", {"argv": ["bash", gone, "--quick"],
                                      "batch_script": gone})
        self.assertFalse(res["ok"])
        self.assertIn("all.sh", res["message"])

    def test_mihomo_entry_found_in_nested_cache_layout(self):
        """源码同步后的真实布局可能多一层：缓存子目录里的 src/conf/all.sh 也要认。"""
        p = self._cache("mihomo", "mihomo--core/src/conf/all.sh", "#!/bin/bash\nexit 0\n")
        self._kernel("mihomo", {"conf/config.yaml": "mixed-port: 7890\n"})
        det = self.batch.detect("mihomo")
        self.assertTrue(det["available"], det["reason"])
        self.assertEqual(det["script"], p)
        self.assertIn("mihomo--core/src/conf/all.sh", " ".join(det["notes"]))

    def test_entry_env_override_wins(self):
        """允许环境变量覆盖入口（布局对不上时唯一的逃生口）。"""
        self._kernel("mihomo", {"conf/config.yaml": "mixed-port: 7890\n"})
        p = os.path.join(self.tmp, "custom-all.sh")
        with open(p, "w", encoding="utf-8") as fh:
            fh.write("#!/bin/bash\nexit 0\n")
        os.chmod(p, 0o755)
        self._set_env("PCC_MIHOMO_ALL_SH", p)
        det = self.batch.detect("mihomo")
        self.assertTrue(det["available"])
        self.assertEqual(det["script"], p)
        self.assertEqual(det["source"], "env")

    def test_xray_batch_actually_produces_multiple_nodes(self):
        """xray 批量入口跑完必须**真的**多出多个节点（验收时只出 1 个）。

        ⚠ 目录里放了一个**桩内核二进制** `xrayls`：`readers.probe_xray_server()` 判
        “算不算装上了”的口径是 `conf 目录 **且** 内核二进制`，非 catmi 布局还会回退到
        宿主 `/usr/local/bin/xray`。开发机恰好装着 xray 所以用例绿，干净容器里没有 →
        清点出 0 个节点、假红。放桩之后这条只测“批量入口产出多个节点”，不再顺带测
        “宿主装没装 xray”（见 handoff/verify-2026-12-12/R5-T-test-portability.md）。
        """
        d = self._kernel("xray", {
            "conf/00-base.json": "{}",
            # 假的 catmi 服务端内核：probe 只会执行 `<binary> version` 取版本号
            "xrayls": "#!/bin/sh\necho 'Xray 1.8.24 (pcc-test stub)'\n",
        })
        script = os.path.join(d, "conf", "batch.sh")
        body = """#!/bin/bash
set -e
for i in 1 2 3 4; do
  cat > "$XRAY_BASE/conf/vless-0$i.json" <<EOF
{"inbounds":[{"port": $((36020+i)), "protocol": "vless", "tag": "vless-0$i",
 "streamSettings": {"network": "tcp", "security": "none"}}]}
EOF
done
cat > "$XRAY_BASE/conf/trojan-01.json" <<EOF
{"inbounds":[{"port": 36025, "protocol": "trojan", "tag": "trojan-01",
 "streamSettings": {"network": "tcp", "security": "tls"}}]}
EOF
exit 0
"""
        with open(script, "w", encoding="utf-8") as fh:
            fh.write(body)
        os.chmod(script, 0o755)
        from pcc import readers
        plan = self.nr.plan({"kernels": ["xray"], "prefix": "pcc",
                             "port_mode": "auto", "fixed_port": None,
                             "cert_mode": "self", "cert_cn": "example.com",
                             "protocol": "default"})
        item = plan["kernels"][0]
        self.assertTrue(item["ok"], item.get("reason"))
        self.assertEqual(item["dispatch"], "batch")
        run = self.nr.NodeRun.__new__(self.nr.NodeRun)
        run.logs = {}
        run.lock = __import__("threading").RLock()
        run.kernels = {"xray": {"progress": 0}}
        run.add_log = lambda kernel, line, stream="stdout": run.logs.setdefault(
            kernel, []).append(line)
        res = run._execute("xray", item)
        self.assertTrue(res["ok"], res)
        # 内核产物真的落盘了多个节点（不是"跑完只多一个"）
        made = sorted(n for n in os.listdir(os.path.join(d, "conf"))
                      if n.endswith(".json") and not n.startswith("00-"))
        self.assertEqual(len(made), 5, made)
        # 用 PCC 自己的节点清点再确认一次（同一套 readers）
        with mock.patch.object(readers, "XRAY_SERVER_DIRS", [d]):
            nodes = self.nr.probe_nodes("xray")
        self.assertEqual(len(nodes), 5, nodes)
        self.assertGreater(len(nodes), 1)


class ForceRebuildTests(BatchDispatchTests):
    """force（强制覆盖重建）→ 只传**内核自己文档化**的开关（RN 2026-12-11 P1-2）。

    现场：已铺过节点的机器上点「一键建节点」，xray/sing-box 产出 0，日志
    「已存在(跳过)」，而结果记成"4 内核 4 成功"。两个修法各测一半：
      * 0 新增 → `degraded`（见 `DegradedOnNoNewNodesTests`）；
      * 要重建 → `force=true` 把内核的覆盖开关传下去（本类）。
    """

    def _params(self, kernels, force=None):
        p = {"kernels": kernels, "prefix": "pcc", "port_mode": "auto",
             "fixed_port": None, "cert_mode": "self", "cert_cn": "example.com",
             "protocol": "default"}
        if force is not None:
            p["force"] = force
        return p

    def _plan_for(self, kernel, force):
        self._cache(kernel, "conf/batch.sh", "#!/bin/bash\nexit 0\n")
        self._cache(kernel, "src/conf/all.sh", "#!/bin/bash\nexit 0\n")
        self._kernel(kernel, {"conf/00-base.json": "{}"})
        return self.nr.plan(self._params([kernel], force=force))

    def test_singbox_force_sets_overwrite_env(self):
        plan = self._plan_for("sing-box", True)
        item = plan["kernels"][0]
        self.assertTrue(item["ok"], item.get("reason"))
        self.assertTrue(plan["force"])
        self.assertEqual(item["env"].get("SB_BATCH_OVERWRITE"), "1")
        self.assertTrue(item["force_supported"])
        self.assertTrue(any("强制覆盖" in n for n in item["notes"]), item["notes"])

    def test_mihomo_force_appends_flag(self):
        plan = self._plan_for("mihomo", True)
        item = plan["kernels"][0]
        self.assertTrue(item["ok"], item.get("reason"))
        self.assertIn("--force", item["argv"])
        self.assertIn("--force", item["entry"])
        self.assertTrue(item["force_supported"])

    def test_xray_force_is_honest_not_faked(self):
        """xray 的 `--auto` 没有覆盖开关：不许传没人认识的变量冒充"已强制"。"""
        plan = self._plan_for("xray", True)
        item = plan["kernels"][0]
        self.assertTrue(item["ok"], item.get("reason"))
        self.assertFalse(item["force_supported"])
        self.assertNotIn("--force", item["argv"])
        for key in item["env"]:
            self.assertNotIn("FORCE", key.upper())
        self.assertTrue(any("没有覆盖/重建开关" in n for n in item["notes"]),
                        item["notes"])

    def test_no_force_means_no_switch(self):
        plan = self._plan_for("sing-box", None)
        item = plan["kernels"][0]
        self.assertFalse(plan["force"])
        self.assertNotIn("SB_BATCH_OVERWRITE", item["env"])
        self.assertFalse(item["force"])

    def test_make_params_accepts_truthy_variants(self):
        for raw in (True, 1, "1", "true", "yes", "on"):
            self.assertTrue(self.nr.make_params({"force": raw})["force"], raw)
        for raw in (False, 0, "", None, "0", "no"):
            self.assertFalse(self.nr.make_params({"force": raw})["force"], raw)

    def test_defaults_expose_force_and_its_support(self):
        d = self.nr.defaults()
        self.assertFalse(d["force"])
        self.assertTrue(d["force_support"]["sing-box"])
        self.assertTrue(d["force_support"]["mihomo"])
        self.assertFalse(d["force_support"]["xray"])
        self.assertTrue(d["force_notes"]["xray"])

    def test_force_args_is_pure(self):
        self.assertEqual(self.nr.force_args("xray", False), ({}, [], ""))
        env, argv, note = self.nr.force_args("sing-box", True)
        self.assertEqual(env, {"SB_BATCH_OVERWRITE": "1"})
        self.assertEqual(argv, [])
        self.assertTrue(note)
        # 不返回内核的静态表对象（调用方改它不会污染下一次）
        env["SB_BATCH_OVERWRITE"] = "0"
        self.assertEqual(self.nr.force_args("sing-box", True)[0],
                         {"SB_BATCH_OVERWRITE": "1"})


class DegradedOnNoNewNodesTests(RunStateMachineTests):
    """0 新增 ≠ 成功：已存在的节点被跳过 → degraded，汇总不算成功（P1-2）。"""

    def test_zero_new_with_existing_nodes_is_degraded(self):
        self._plan(["xray", "mihomo"])
        existing = [{"name": "x-vless01", "protocol": "vless", "port": 30001},
                    {"name": "x-trojan01", "protocol": "trojan", "port": 30002}]

        def fake_exec(_self, kernel, item):
            return {"ok": True, "code": 0, "stdout": "已存在(跳过): vless trojan"}

        with mock.patch.object(self.nr.NodeRun, "_execute", fake_exec), \
                mock.patch.object(self.nr, "probe_nodes",
                                  lambda k, role="server": list(existing)), \
                mock.patch.object(self.nr.batch, "_validate",
                                  lambda *a, **kw: {"ok": True, "detail": ""}):
            run = self.nr.NodeRun("task-deg", self._plan(["xray"]), "tester")
            run.run()
        item = run.snapshot()["kernels"][0]
        self.assertEqual(item["state"], "degraded")
        self.assertEqual(item["new_nodes"], [])
        self.assertEqual(item["skipped_count"], 2)
        self.assertIn("已存在", item["message"])
        self.assertIn("2", item["message"])
        # 汇总：降级单独报，**不算成功**
        self.assertEqual(run.snapshot()["summary"]["ok"], 0)
        self.assertEqual(run.snapshot()["summary"]["degraded"], 1)
        self.assertIn("0 成功", run.snapshot()["summary"]["text"])
        self.assertIn("1 降级", run.snapshot()["summary"]["text"])
        self.assertEqual(run.snapshot()["state"], "degraded")

    def test_zero_new_points_at_force_when_kernel_supports_it(self):
        plan = self._plan(["sing-box"])
        plan["kernels"][0]["force_supported"] = True
        with mock.patch.object(self.nr.NodeRun, "_execute",
                               lambda _s, k, i: {"ok": True, "code": 0, "stdout": ""}), \
                mock.patch.object(self.nr, "probe_nodes",
                                  lambda k, role="server": [{"name": "sb-1"}]), \
                mock.patch.object(self.nr.batch, "_validate",
                                  lambda *a, **kw: {"ok": True, "detail": ""}):
            run = self.nr.NodeRun("task-force-hint", plan, "tester")
            run.run()
        msg = run.snapshot()["kernels"][0]["message"]
        self.assertIn("force=true", msg)

    def test_degraded_does_not_mask_a_real_failure(self):
        plan = self._plan(["xray", "sing-box"])
        def fake_exec(_self, kernel, item):
            if kernel == "sing-box":
                return {"ok": False, "code": 3, "stdout": "",
                        "message": "sing-box 入口退出码 3"}
            return {"ok": True, "code": 0, "stdout": ""}
        with mock.patch.object(self.nr.NodeRun, "_execute", fake_exec), \
                mock.patch.object(self.nr, "probe_nodes",
                                  lambda k, role="server": [{"name": f"{k}-1"}]), \
                mock.patch.object(self.nr.batch, "_validate",
                                  lambda *a, **kw: {"ok": True, "detail": ""}):
            run = self.nr.NodeRun("task-mix", plan, "tester")
            run.run()
        snap = run.snapshot()
        by = {k["kernel"]: k["state"] for k in snap["kernels"]}
        self.assertEqual(by["sing-box"], "failed")
        self.assertEqual(by["xray"], "degraded")
        self.assertEqual(snap["state"], "failed")     # 失败优先于降级
        self.assertEqual(snap["summary"]["ok"], 0)
        self.assertEqual(snap["summary"]["failed"], 1)
        self.assertEqual(snap["summary"]["degraded"], 1)


class MachineGateTests(unittest.TestCase):
    """plan 阶段的"派发前自检"门控（machine_entry_unusable）。

    背景：`machine_create_args()` 必须是**纯函数**（内核说 supported 就给 argv）。
    "能力表撒谎、实际文件不在"的判定放到 `plan()`：本机有 kctl 且
    `preflight.check(..., probe=False)` 判 unusable → 该内核本次直接
    失败（code=machine_entry_unusable），**不建必败任务**。
    """

    def setUp(self):
        from pcc import node_run
        self.nr = node_run
        self.tmp = tempfile.mkdtemp(prefix="pcc-nodes-gate-")

    def test_unusable_machine_entry_fails_plan_with_reason(self):
        from pcc import preflight
        hy2 = self.tmp
        for name in ("kctl.sh", "hy2-panel-b.sh"):
            with open(os.path.join(self.tmp, name), "w", encoding="utf-8") as fh:
                fh.write("#!/bin/bash\nexit 0\n")
        plan = [{"kernel": "hysteria2", "label": "Hysteria2", "ok": True}]
        with mock.patch.dict(os.environ, {"PCC_KERNEL_HYSTERIA2_DIR": hy2}), \
                mock.patch.object(preflight, "has_kctl", lambda k: True), \
                mock.patch.object(preflight, "check", lambda *a, **kw: {
                    "usable": False,
                    "reason": "kctl 的能力表声明 supported，但实际要用的文件不存在：/x/src/conf/all.sh"}):
            got = self.nr.machine_gate_reason("hysteria2", "hysteria2")
        self.assertIn("src/conf/all.sh", got)

    def test_gate_is_skipped_when_no_kctl(self):
        """没 kctl 的机器上不做这层判定：能力表本来就是空的，重复判只会漂移。"""
        from pcc import preflight
        with mock.patch.object(preflight, "has_kctl", lambda k: False):
            self.assertEqual(self.nr.machine_gate_reason("mihomo", "vless-ws"), "")

    def test_machine_create_args_stays_pure(self):
        """纯函数契约：能力表说 supported 就给 argv，不去读文件系统。"""
        from pcc import kernelcli
        with mock.patch.object(kernelcli, "capabilities", lambda k: {
                "commands": {"server.node.create": {"supported": True}}}), \
                mock.patch("pcc.preflight.check",
                           side_effect=AssertionError("纯函数里不许做派发自检")):
            self.assertEqual(
                self.nr.machine_create_args("mihomo", "vless-ws", 30001),
                ["server", "node", "create", "--proto", "vless-ws", "--port", "30001"])
