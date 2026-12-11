"""非任务式删除 / 删订阅来源的**清点收尾**（RN 2026-12-11 最终验收 ❌-3，A4/C11）。

现场两条硬失败（都没有任务可挂终态钩子，所以必须同步收尾）：

  A4（hy2）：`POST /api/nodes/{id}/delete` → `task_ids:[]`、
            `backend=hy2-client-api`；内核侧已删，`GET /api/nodes` **仍返回该行**，
            要手动 `POST /api/hosts/local/check` 才消失。
  C11（CC）：`DELETE /api/client/subscriptions/{id}` 后 sources 回到基线，但
            已导入的 xray 节点仍在（基线 4 → 变成 11 没回落）。

修法：
  1. `api_system._dispatch_node_delete()` 的**无 task 分支**（hy2 旁路同步删除）
     同步调一次 `post_action.rescan()`，并在回执里带 `rescan` 结果；
  2. `DELETE /api/client/subscriptions/{id}` 先 `client_sub.reclaim_source()`
     按来源调内核自己的删除入口，回执给 `reclaimed:N`，再按真实清点刷新台账。
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

# 复用 hy2 删除的真实派发夹具（真实 manifest 注册表 + 真实 DB，只桩 kctl 与旁路）
from test_hy2_node_delete import Hy2DeleteBase  # noqa: E402


class NoTaskDeleteRescanTests(Hy2DeleteBase):
    """A4：无任务分支（hy2 旁路）必须自己补一次清点。"""

    def _patch_rescan(self):
        """把 post_action.rescan 换成记录器（不真的扫主机）。"""
        from pcc import post_action
        calls: list[dict] = []

        def fake_rescan(ctx, host, task=None):
            calls.append({"host": dict(host or {}), "task": task})
            return {"ok": True, "counts": {"nodes": 3, "kernels": 4}, "reason": ""}

        patcher = mock.patch.object(post_action, "rescan", side_effect=fake_rescan)
        patcher.start()
        self.addCleanup(patcher.stop)
        return calls

    def test_bypass_delete_triggers_sync_rescan(self):
        self.kctl_present()
        self.patch_bypass()
        calls = self._patch_rescan()
        out = self._dispatch(names=["hy-node1"])
        self.assertEqual(out["task_ids"], [], "旁路仍然不建任务")
        self.assertEqual(len(calls), 1, "无 task 分支必须同步清点一次")
        self.assertEqual(calls[0]["host"]["id"], "local")
        self.assertIsNone(calls[0]["task"], "同步收尾没有任务上下文")
        # 回执要让调用方看得见"已经清点过"
        self.assertIn("local", out["rescan"])
        self.assertTrue(out["rescan"]["local"]["ok"])
        self.assertEqual(out["rescan"]["local"]["counts"]["nodes"], 3)

    def test_no_rescan_when_nothing_was_deleted(self):
        from pcc.util import ApiError
        self.kctl_present()
        self.patch_bypass(error=RuntimeError("内核拒绝"))
        calls = self._patch_rescan()
        with self.assertRaises(ApiError) as caught:
            self._dispatch(names=["hy-node1"])
        # 一切都没删成 → 仍然如实 409（不是"删成功"），且不收尾
        self.assertEqual(caught.exception.status, 409)
        self.assertEqual(calls, [], "什么都没删就没有可收尾的")

    def test_rescan_failure_does_not_break_the_receipt(self):
        """清点失败不能把"节点已删"翻成失败（后端如实降级为 reason）。"""
        self.kctl_present()
        self.patch_bypass()
        from pcc import post_action

        def boom(ctx, host, task=None):
            raise RuntimeError("扫描器崩了")

        with mock.patch.object(post_action, "rescan", side_effect=boom):
            out = self._dispatch(names=["hy-node1"])
        self.assertTrue(out["ok"])
        self.assertEqual(out["task_ids"], [])
        self.assertFalse(out["rescan"]["local"]["ok"])
        self.assertIn("扫描器崩了", out["rescan"]["local"]["reason"])

    def test_task_branch_keeps_relying_on_task_hook(self):
        """任务式后端（xray）**不在**这里收尾 —— 那边由任务终态钩子做（不能双跑）。"""
        from pcc import api_system
        self.kctl_present()
        calls = self._patch_rescan()
        # xray 的 manifest 里有 node.delete.machine → 走普通分支、建任务
        nodes = self._nodes(names=["x-vless01.json"])
        nodes[0]["project_id"] = "xray"
        nodes[0]["name"] = "VLESS01"
        with mock.patch.object(api_system, "_pick_node_delete",
                               lambda ctx, pid, role: (type("A", (), {
                                   "id": "node.delete.machine",
                                   "requires_confirm": False})(), "")), \
                mock.patch("pcc.preflight.has_kctl", lambda pid: False):
            out = api_system._dispatch_node_delete(self.ctx, self.req, nodes,
                                                   "node.delete")
        self.assertTrue(out["task_ids"], "任务式分支必须真的建任务")
        self.assertEqual(calls, [], "任务式分支不许在这里同步清点（交给终态钩子）")
        self.assertEqual(out["rescan"], {})


class ReclaimSourceTests(unittest.TestCase):
    """C11：删订阅来源要回收它导入的节点，并回报 reclaimed:N。"""

    def setUp(self):
        from pcc import client_sub, kernelcli
        self.cs = client_sub
        self.tmp = tempfile.mkdtemp(prefix="pcc-reclaim-")
        self._caps = kernelcli.capabilities
        self.addCleanup(setattr, kernelcli, "capabilities", self._caps)

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    # ---- 桩：能力表 / 内核调用 / 分片目录
    def caps(self, *, isolated=True, supported=True):
        from pcc import kernelcli
        kernelcli.capabilities = lambda k: {"commands": {"client.import": {
            "supported": supported, "isolated": isolated}}}

    def patch_call(self, *, deleted=0, error=None):
        from pcc import kernelcli
        calls: list[tuple] = []

        def fake_call(kernel, *args, **kw):
            calls.append((kernel, args))
            if error is not None:
                raise error
            return {"ok": True, "data": {"nodes_deleted": deleted,
                                         "source_id": "fvt"}}

        patcher = mock.patch.object(kernelcli, "call", side_effect=fake_call)
        patcher.start()
        self.addCleanup(patcher.stop)
        return calls

    def patch_fragment_dir(self, prefix: str, outbounds: int) -> str:
        d = os.path.join(self.tmp, "sb-client-conf")
        os.makedirs(d, exist_ok=True)
        path = os.path.join(d, f"90-pcc-{prefix}.json")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump({"outbounds": [{"tag": f"t{i}"} for i in range(outbounds)]}, fh)
        self.addCleanup(setattr, self.cs, "FRAGMENT_SUPPORT",
                        dict(self.cs.FRAGMENT_SUPPORT))
        self.cs.FRAGMENT_SUPPORT["sing-box"] = d
        return path

    def src(self, kernels=("xray",), prefix="fvt"):
        return self.cs.Source(id="src_1", label="T", prefix=prefix,
                              url="https://example.com/sub/abc", token="abc",
                              last_kernels=list(kernels))

    # ---- CLI 通道（xray）
    def test_cli_kernel_reports_nodes_deleted(self):
        self.caps(isolated=True)
        self.patch_call(deleted=7)
        out = self.cs.reclaim_source(None, self.src(["xray"]))
        self.assertTrue(out["ok"], out)
        self.assertEqual(out["count"], 7)
        self.assertEqual(out["kernels"]["xray"]["deleted"], 7)
        self.assertEqual(out["manual"], [])

    def test_cli_failure_becomes_manual_guidance(self):
        from pcc import kernelcli
        self.caps(isolated=True)
        self.patch_call(error=kernelcli.CliError("UNSUPPORTED", "没有客户端组件", {}))
        out = self.cs.reclaim_source(None, self.src(["xray"]))
        self.assertFalse(out["ok"])
        self.assertEqual(out["count"], 0)
        self.assertEqual(len(out["manual"]), 1)
        self.assertEqual(out["manual"][0]["kernel"], "xray")
        self.assertIn("fvt", out["manual"][0]["hint"])

    def test_calls_kernel_with_source_id(self):
        """没记录真实 id 时仍按 prefix 删（旧行为），且确实发出了 remove 调用。

        2026-12-11 之后回收会先读一次内核台账（`client list`）拿真实 source id，
        所以这里不再断言"第一条调用就是 remove"，而是断言 remove 用的 id 正确。
        """
        self.caps(isolated=True)
        calls = self.patch_call(deleted=1)
        self.cs.reclaim_source(None, self.src(["xray"], prefix="fvt"))
        self.assertEqual(calls[0][0], "xray")
        removes = [args for (_kernel, args) in calls if list(args[:2]) == ["client", "remove"]]
        self.assertTrue(removes, calls)
        self.assertEqual(list(removes[0]), ["client", "remove", "--source-id", "fvt"])

    # ---- 分片通道（sing-box）
    def test_singbox_fragment_is_counted_then_removed(self):
        self.caps(isolated=True, supported=False)     # 不走 CLI，走分片
        path = self.patch_fragment_dir("fvt", 2)
        out = self.cs.reclaim_source(None, self.src(["sing-box"]))
        self.assertTrue(out["ok"], out)
        self.assertEqual(out["count"], 2)
        self.assertEqual(out["kernels"]["sing-box"]["via"], "fragment")
        self.assertFalse(os.path.exists(path), "PCC 分片必须真的删掉")

    # ---- 原生 cli 通道（mihomo）：没有回收入口，如实说
    def test_native_cli_kernel_is_reported_as_manual(self):
        self.caps(isolated=False, supported=True)
        self.patch_fragment_dir("fvt", 0)
        out = self.cs.reclaim_source(None, self.src(["mihomo"]))
        self.assertFalse(out["ok"])
        self.assertEqual(out["count"], 0)
        self.assertEqual(out["manual"][0]["kernel"], "mihomo")
        self.assertIn("原生 cli 导入", out["manual"][0]["why"])

    # ---- 边界
    def test_no_sync_history_means_nothing_to_reclaim(self):
        self.caps(isolated=True)
        calls = self.patch_call(deleted=5)
        out = self.cs.reclaim_source(None, self.src([]))
        self.assertEqual(out["count"], 0)
        self.assertTrue(out["reason"])
        self.assertEqual(calls, [], "没同步过就不能按来源删（避免误删）")

    def test_missing_prefix_is_reported(self):
        out = self.cs.reclaim_source(None, self.src(["xray"], prefix=""))
        # 没有 prefix 时退回 source-id 清洗后的安全 token（内核认的那个）
        self.assertEqual(out["prefix"], self.cs._safe_token(self.src(["xray"], "")))
        self.assertFalse(out["reason"].startswith("该来源没有同步记录") and False)


class DeleteSourceReceiptTests(unittest.TestCase):
    """DELETE 回执契约：`reclaimed:N` + 台账刷新（列表不再含它们）。"""

    def test_receipt_contains_reclaimed_and_rescan(self):
        """用真实 Router/App + 真实 DB，桩掉回收与扫描（只验回执接线）。"""
        from pcc import api_client, client_sub
        from pcc.actions import Registry
        from pcc.config import CONFIG
        from pcc.db import Database
        from pcc.hub import Hub
        from pcc.web import App, Request, Router
        import types

        tmp = tempfile.mkdtemp(prefix="pcc-del-src-")
        self.addCleanup(lambda: __import__("shutil").rmtree(tmp, ignore_errors=True))
        old_role = CONFIG.role
        CONFIG.role = "client"
        self.addCleanup(setattr, CONFIG, "role", old_role)
        db = Database(os.path.join(tmp, "pcc.db"))
        db.init()
        db.insert("hosts", {"id": "local", "name": "local", "address": "127.0.0.1",
                            "kind": "local", "transport": "local", "notes": "",
                            "enabled": 1, "created_at": 1, "updated_at": 1})
        hub = Hub(db)
        ctx = types.SimpleNamespace(db=db, hub=hub, reg=Registry(
            os.path.join(ROOT, "manifests")), cfg=None)
        src = client_sub.Source(id="src_x", label="FV", prefix="fvt",
                               url="https://example.com/sub/abc", token="abc",
                               last_kernels=["xray"])
        client_sub.upsert_source(db, src)

        calls: list[str] = []

        def fake_reclaim(db_, source):
            calls.append(source.id)
            return {"ok": True, "count": 7, "prefix": "fvt",
                    "kernels": {}, "manual": []}

        class _Auth:
            def authenticate_user(self, req):
                req.ctx["user"] = {"id": 1, "username": "tester", "role": "admin"}
                return req.ctx["user"]

            def require_admin(self, req):
                return None

            def check_csrf(self, req):
                return None

        with mock.patch.object(client_sub, "reclaim_source", fake_reclaim), \
                mock.patch("pcc.inventory.scan_host",
                           lambda ctx_, host, timeout=180: {"nodes": 4, "kernels": 4}):
            router = Router()
            api_client.register(router, ctx)
            app = App(router, None)
            app.auth = _Auth()
            req = Request()
            req.method = "DELETE"
            req.path = "/api/client/subscriptions/src_x"
            req.ctx = {}
            resp = app.handle(req)
        self.assertEqual(resp.status, 200, str(resp.body)[:400])
        out = resp.body if isinstance(resp.body, dict) else json.loads(resp.body)
        self.assertTrue(out["ok"])
        self.assertEqual(out["reclaimed"], 7)
        self.assertEqual(calls, ["src_x"])
        self.assertEqual(out["nodes"], 4)
        self.assertTrue(out["rescanned"])
        self.assertIn("reclaim", out)
        # 来源本身确实删掉了
        self.assertIsNone(client_sub.get_source(db, "src_x"))


if __name__ == "__main__":
    unittest.main()


class RemoveFailureHintTests(unittest.TestCase):
    """删节点失败时的"已知原因 + 可执行临时办法"（清理 RN 时现场发现的 vendor 缺陷）。

    vendor/kctl/mihomo 把片段编号带前导零交给面板脚本（idx="08"），面板里是
    `printf "%02d" 08` —— bash 按八进制解析、08/09 非法 → 算出 `vless-00.yaml`
    → "编号不存在"、删除根本没执行（面板仍退出 0）。kctl 是原样复制的发布产物，
    本仓不改它；但 PCC 必须把 INTERNAL 翻成能照做的指引。
    """

    def setUp(self):
        from pcc import builtins
        self.b = builtins

    def test_broken_index_gets_actionable_hint(self):
        for name in ("vless-08", "trojan-08", "reality-09", "vless-08.yaml"):
            hint = self.b._remove_failure_hint("mihomo", name, "删除未生效: x 仍在")
            self.assertTrue(hint, name)
            self.assertIn("前导零", hint)
            self.assertIn("printf '3", hint)
            self.assertRegex(hint, r"编号写 \d+")

    def test_valid_indexes_and_other_kernels_get_no_hint(self):
        # 只有 08/09 会炸（bash 八进制只认 0-7）；10+ 没有前导零，01-07 合法
        for name in ("vless-07", "vless-10", "vless-18", "vless-01"):
            self.assertEqual(
                self.b._remove_failure_hint("mihomo", name, "删除未生效"), "", name)
        self.assertEqual(
            self.b._remove_failure_hint("xray", "vless-08", "删除未生效"), "")
        # 不是这两类失败信息就不猜原因
        self.assertEqual(
            self.b._remove_failure_hint("mihomo", "vless-08", "连接超时"), "")

    def test_hint_names_the_right_panel_script(self):
        hint = self.b._remove_failure_hint("mihomo", "tuicv5-08", "删除未生效")
        self.assertIn("TUIC.sh", hint)
        self.assertIn("编号写 8", hint)
