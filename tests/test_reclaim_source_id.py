"""RV263 ④：CC 删订阅源要真的回收节点（source id 对齐 + 不假成功）。

真机现场（2026-12-11，见 handoff/verify-2026-12-11/RV263.md ④）：

  * CC 基线 xray 11 个节点；导入新源（前缀 `rv263`）后 11→12；
  * `DELETE /api/client/subscriptions/<id>` 回
    `{ok:true, reclaimed:0, removed:true, nodes_deleted:0}`，xray 停在 12；
  * 根因：内核 `xbd` 对**重复前缀**会另起一条带后缀的条目
    （`rv263` → `rv263-2` → `rv263-3`，连 sync 两次得 `rvt9` + `rvt9-2`），
    节点记在带后缀的那条里；而 `remove_via_cli()` 拿**未加后缀**的 prefix 去删，
    内核回 `removed:false, nodes_deleted:0, reason="source not found (idempotent)"`；
  * PCC 只看 `ok` 就回 `reclaimed:0`（把失败当成功）。

本文件用**假内核状态机**（行为照抄真机：同前缀再登记 → 另起 `-2`）验证修法：

  ① 内核回 `rv263-2` → PCC 记 `kernel_source_id="rv263-2"`，删除时用它，`reclaimed>0`；
  ② 内核回 `removed:false` → PCC 回 `ok:false` + `reason` + 可执行指引（不再假成功）；
  ③ 重复导入同前缀 → 复用/稳定 id（不再产生 `-2`）；
  ④（加测）前缀被别的 PCC 来源占着 → 改用稳定前缀 `pcc-<source.id>`；
  ⑤（加测）回收后节点数没回落基线 → 回执如实标 `verified=false` 并给差值；
  ⑥（加测）`DELETE` 回执接线：`ok=false` / `partial=true` / `reason` / `manual`。

不碰真实内核：`kernelcli.call` 全程被假内核替换，节点都是假的。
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


class FakeKernel:
    """模拟内核 kctl 的 `client import/list/remove` 三个动作。

    `register()` 照抄真机行为：**同前缀再次登记时另起 `prefix-2/3`**。
    """

    def __init__(self, node_count: int = 11):
        self.subs: list[dict] = []
        self.node_count = int(node_count)
        self.calls: list[tuple] = []
        self.remove_hits: list[str] = []
        #: 下几次 import 内核"实际"用的 id（模拟真机撞名后内核自己加后缀）
        self.pending_actual: list[str] = []
        #: True = 内核永远答 removed:false（模拟"登记根本不存在"）
        self.always_missing = False
        #: True = 登记删了但节点数不回落（模拟"节点挂在别处/没删干净"）
        self.stuck_nodes = False

    # ---- 内核内部：登记一条订阅
    def register(self, wanted: str, nodes: int) -> str:
        if self.pending_actual:
            actual = self.pending_actual.pop(0)
        else:
            actual = wanted
            if any(s["prefix"] == wanted for s in self.subs):
                n = 2
                while any(s["prefix"] == f"{wanted}-{n}" for s in self.subs):
                    n += 1
                actual = f"{wanted}-{n}"
        self.subs.append({"source_id": actual, "prefix": actual,
                          "nodes": int(nodes), "url_set": True})
        self.node_count += int(nodes)
        return actual

    # ---- 假内核：kernelcli.call
    def __call__(self, kernel, *args, timeout=120.0, **kw):
        args = tuple(args)
        self.calls.append((kernel, args))
        verb = args[:2]
        if verb == ("client", "import"):
            sid = args[args.index("--source-id") + 1]
            before = self.node_count
            actual = self.register(sid, 1)
            return {"ok": True, "data": {
                "source_id": actual, "node_count_before": before,
                "node_count_after": self.node_count}}
        if verb == ("client", "list"):
            return {"ok": True, "data": {
                "node_count": self.node_count,
                "subscriptions": [
                    {**s, "nodes_declared": s["nodes"], "nodes_found": s["nodes"]}
                    for s in self.subs]}}
        if verb == ("client", "remove"):
            sid = args[args.index("--source-id") + 1]
            self.remove_hits.append(sid)
            hit = next((s for s in self.subs if s["source_id"] == sid), None)
            if hit is None or self.always_missing:
                return {"ok": True, "data": {
                    "source_id": sid, "removed": False, "nodes_deleted": 0,
                    "reason": "source not found (idempotent)"}}
            self.subs.remove(hit)
            if not self.stuck_nodes:
                self.node_count -= int(hit["nodes"])
            return {"ok": True, "data": {
                "source_id": sid, "removed": True,
                "nodes_deleted": int(hit["nodes"]), "nodes_missing": 0,
                "log_tail": "已按 subs.json 的 nodes[] 精确删除"}}
        raise AssertionError(f"假内核不认识：{args}")


class _Base(unittest.TestCase):
    """替换能力表与 kernelcli.call，别的都走真实代码。"""

    def setUp(self):
        from pcc import client_sub, kernelcli
        self.cs = client_sub
        self.kernelcli = kernelcli
        self.tmp = tempfile.mkdtemp(prefix="pcc-sid-")
        self.kernel = FakeKernel()
        p = mock.patch.object(kernelcli, "capabilities", lambda k: {
            "commands": {"client.import": {"supported": True, "isolated": True}}})
        p.start()
        self.addCleanup(p.stop)
        q = mock.patch.object(kernelcli, "call", side_effect=self.kernel)
        q.start()
        self.addCleanup(q.stop)

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def src(self, sid: str = "src_rv263", prefix: str = "rv263",
            kernels=("xray",), **kw):
        return self.cs.Source(id=sid, label="RV", prefix=prefix,
                              url="https://example.com/sub/tok", token="tok",
                              last_kernels=list(kernels), **kw)

    def import_once(self, source, siblings=None):
        # 内容随意：走回环中继时只用它的字节数，不解析
        return self.cs._apply_via_cli(source, "xray", '{"nodes": []}',
                                      "application/json", siblings=siblings)


class RealSourceIdRecordedTests(_Base):
    """① 内核回 `rv263-2` → 记下来，删除用它，reclaimed>0。"""

    def test_import_reads_back_suffixed_source_id(self):
        self.kernel.node_count = 11
        self.kernel.pending_actual = ["rv263-2"]      # 内核自己另起了 -2
        src = self.src()
        r = self.import_once(src)
        self.assertTrue(r["ok"], r)
        self.assertEqual(src.kernel_source_id.get("xray"), "rv263-2")
        self.assertEqual(r["detail"]["kernel_source_id"], "rv263-2")
        self.assertIn("rv263-2", r["message"])
        # 导入前基线（11）也记下来了，供回收后校验
        self.assertEqual(src.kernel_baseline.get("xray"), 11)
        self.assertEqual(self.kernel.node_count, 12)

    def test_delete_uses_recorded_id_and_reclaims(self):
        self.kernel.node_count = 11
        self.kernel.pending_actual = ["rv263-2"]
        src = self.src()
        self.assertTrue(self.import_once(src)["ok"])
        out = self.cs.reclaim_source(None, src)
        self.assertTrue(out["ok"], out)
        self.assertEqual(out["count"], 1)
        self.assertIn("rv263-2", self.kernel.remove_hits,
                      "必须用回读到的真实 id 去删，不是未加后缀的 rv263")
        self.assertNotIn("rv263", self.kernel.remove_hits)
        self.assertEqual(self.kernel.subs, [])
        self.assertEqual(self.kernel.node_count, 11)
        # 回收后校验：真的回落到导入前基线
        self.assertEqual(out["nodes_after"], 11)
        self.assertEqual(out["expected_baseline"], 11)
        self.assertEqual(out["delta"], 0)
        self.assertTrue(out["verified"])

    def test_receipt_is_not_fake_success_after_alignment(self):
        """同一现场在 API 回执里看：ok=true 且 reclaimed>0（不是 ok=true/0）。"""
        src = self.src()
        self.kernel.pending_actual = ["rv263-2"]
        self.assertTrue(self.import_once(src)["ok"])
        out = self.cs.reclaim_source(None, src)
        self.assertEqual(out["count"], 1)
        self.assertTrue(out["ok"])


class RemovedFalseIsFailureTests(_Base):
    """② 内核回 removed:false → ok:false + reason + 可执行指引。"""

    def test_removed_false_is_not_success(self):
        # 现场复刻：内核里登记的是 rv263-3，而 PCC 只知道 rv263（旧状态）
        self.kernel.register("rv263-3", 1)
        self.kernel.node_count = 12
        self.kernel.always_missing = True
        src = self.src(kernel_source_id={"xray": "rv263"})
        out = self.cs.reclaim_source(None, src)
        self.assertFalse(out["ok"], out)
        self.assertEqual(out["count"], 0)
        self.assertFalse(out["kernels"]["xray"]["ok"])
        self.assertIs(out["kernels"]["xray"]["removed"], False)
        self.assertIn("source not found", out["reason"])
        self.assertTrue(out["manual"], out)
        hint = out["manual"][0]["hint"]
        self.assertIn("client remove --source-id", hint)
        self.assertIn("客户端面板", hint)
        self.assertIn("rv263", hint)
        # 声明没删到，就不能说 verified
        self.assertIsNone(out["kernels"]["xray"]["verified"])

    def test_removed_true_but_zero_nodes_is_failure(self):
        """`removed:true, nodes_deleted:0` 也是"没回收"，不许报成功。"""
        self.kernel.register("rv263", 0)     # 登记在案但 0 个节点
        src = self.src(kernel_source_id={"xray": "rv263"})
        out = self.cs.reclaim_source(None, src)
        self.assertFalse(out["ok"], out)
        self.assertEqual(out["count"], 0)
        self.assertTrue(out["kernels"]["xray"].get("partial"))
        self.assertIn("nodes_deleted=0", out["reason"])
        self.assertTrue(out["manual"][0]["hint"])


class RepeatedImportIdempotentTests(_Base):
    """③ 重复导入同前缀 → 复用同一个 id，不产生 `-2`。"""

    def test_second_import_reuses_same_id(self):
        src = self.src()
        self.kernel.node_count = 11
        self.assertTrue(self.import_once(src)["ok"])
        first = src.kernel_source_id.get("xray")
        self.assertEqual(first, "rv263")
        self.assertEqual([s["prefix"] for s in self.kernel.subs], ["rv263"])
        self.assertTrue(self.import_once(src)["ok"])
        second = src.kernel_source_id.get("xray")
        self.assertEqual(second, first, "重复导入必须复用同一个 source id")
        self.assertEqual([s["prefix"] for s in self.kernel.subs], ["rv263"],
                         "不许再增生 rv263-2")
        self.assertEqual(self.kernel.node_count, 12, "节点数不该翻倍")

    def test_legacy_suffixed_entries_are_collapsed(self):
        """旧版本留下的 rv263 / rv263-2 / rv263-3 → 下次导入收敛成一个。"""
        self.kernel.register("rv263", 0)
        self.kernel.register("rv263", 1)         # → rv263-2
        self.kernel.register("rv263", 1)         # → rv263-3
        src = self.src()                          # 没记录 id，但同步过 xray
        self.kernel.node_count = 13
        self.assertTrue(self.import_once(src)["ok"])
        self.assertEqual([s["prefix"] for s in self.kernel.subs], ["rv263"])
        self.assertEqual(src.kernel_source_id.get("xray"), "rv263")
        # 清掉的正是旧版本留下的那三条
        self.assertEqual(sorted(self.kernel.remove_hits),
                         ["rv263", "rv263-2", "rv263-3"])


class ForeignPrefixTests(_Base):
    """④ 前缀归别的 PCC 来源 → 改用稳定前缀 pcc-<source.id>。"""

    def test_foreign_prefix_switches_to_stable_id(self):
        other = self.src(sid="src_other", kernel_source_id={"xray": "rv263"})
        self.kernel.register("rv263", 1)          # 已被 src_other 登记
        self.kernel.node_count = 12
        mine = self.src(sid="src_mine")
        r = self.import_once(mine, siblings=[other, mine])
        self.assertTrue(r["ok"], r)
        self.assertEqual(mine.kernel_source_id.get("xray"), "pcc-src_mine")
        self.assertIn("pcc-src_mine", r["message"])
        self.assertTrue(r["detail"]["prefix_aligned"])
        # 别人的登记一条都没动
        self.assertEqual([s["prefix"] for s in self.kernel.subs], ["rv263", "pcc-src_mine"])

    def test_owned_suffix_also_yields_when_bare_prefix_is_foreign(self):
        """我们历史上占了 `rv263-2`，但 `rv263` 已归别人 → 也要换稳定前缀。"""
        other = self.src(sid="src_other", kernel_source_id={"xray": "rv263"})
        self.kernel.register("rv263", 1)          # src_other 的
        self.kernel.register("rv263", 1)          # rv263-2，历史上是"我们"的
        self.kernel.node_count = 13
        mine = self.src(sid="src_mine", kernel_source_id={"xray": "rv263-2"})
        r = self.import_once(mine, siblings=[other, mine])
        self.assertTrue(r["ok"], r)
        self.assertEqual(mine.kernel_source_id.get("xray"), "pcc-src_mine")
        self.assertEqual([s["prefix"] for s in self.kernel.subs],
                         ["rv263", "rv263-2", "pcc-src_mine"])


class BaselineVerificationTests(_Base):
    """⑤ 回收后节点数没回落基线 → 如实标 verified=false 并给差值。"""

    def test_nodes_not_back_to_baseline_is_reported(self):
        self.kernel.node_count = 11
        self.kernel.pending_actual = ["rv263-2"]
        src = self.src()
        self.assertTrue(self.import_once(src)["ok"])
        self.kernel.stuck_nodes = True            # 登记删了，节点数却不掉
        out = self.cs.reclaim_source(None, src)
        self.assertFalse(out["ok"], out)
        self.assertEqual(out["count"], 1)
        self.assertFalse(out["verified"])
        self.assertEqual(out["nodes_after"], 12)
        self.assertEqual(out["expected_baseline"], 11)
        self.assertEqual(out["delta"], 1)
        self.assertTrue(any("基线" in w for w in out.get("warnings") or []), out)


class DeleteReceiptTests(_Base):
    """⑥ DELETE 回执：ok=false / partial=true / reason / manual / 节点对比。"""

    def _router_call(self, db, ctx, path="../"):
        from pcc import api_client
        from pcc.web import App, Request, Router
        import types

        class _Auth:
            def authenticate_user(self, req):
                req.ctx["user"] = {"id": 1, "username": "tester", "role": "admin"}
                return req.ctx["user"]

            def require_admin(self, req):
                return None

            def check_csrf(self, req):
                return None

        router = Router()
        api_client.register(router, ctx)
        app = App(router, None)
        app.auth = _Auth()
        req = Request()
        req.method = "DELETE"
        req.path = path
        req.query = {}
        req.ctx = {}
        resp = app.handle(req)
        body = resp.body if isinstance(resp.body, dict) else json.loads(resp.body)
        return resp.status, body

    def _ctx(self):
        from pcc.actions import Registry
        from pcc.config import CONFIG
        from pcc.db import Database
        from pcc.hub import Hub
        import types
        db = Database(os.path.join(self.tmp, "pcc.db"))
        db.init()
        db.insert("hosts", {"id": "local", "name": "local", "address": "127.0.0.1",
                            "kind": "local", "transport": "local", "notes": "",
                            "enabled": 1, "created_at": 1, "updated_at": 1})
        return db, types.SimpleNamespace(db=db, hub=Hub(db), reg=Registry(
            os.path.join(ROOT, "manifests")), cfg=None)

    def _run_delete(self, src, *, scan_nodes):
        from pcc import inventory
        from pcc.config import CONFIG
        old_role = CONFIG.role
        CONFIG.role = "client"
        self.addCleanup(setattr, CONFIG, "role", old_role)
        db, ctx = self._ctx()
        self.cs.upsert_source(db, src)
        with mock.patch.object(inventory, "scan_host",
                               lambda ctx_, host, timeout=180: {"nodes": scan_nodes,
                                                                "kernels": 1}):
            return (db, *self._router_call(
                db, ctx, path=f"/api/client/subscriptions/{src.id}"))

    def test_failed_reclaim_returns_ok_false_with_guidance(self):
        self.kernel.register("rv263-3", 1)
        self.kernel.node_count = 12
        self.kernel.always_missing = True
        src = self.src(sid="src_bad", kernel_source_id={"xray": "rv263"})
        db, status, out = self._run_delete(src, scan_nodes=12)
        self.assertEqual(status, 200, out)
        self.assertFalse(out["ok"], out)
        self.assertTrue(out["source_removed"])
        self.assertTrue(out["partial"])
        self.assertEqual(out["reclaimed"], 0)
        self.assertIn("source not found", out["reason"])
        self.assertTrue(out["manual"])
        self.assertIn("client remove --source-id", out["manual"][0]["hint"])
        self.assertEqual(out["nodes_after"], 12)
        # 来源本身确实删了（两件事要分得开）
        self.assertIsNone(self.cs.get_source(db, "src_bad"))

    def test_successful_reclaim_reports_baseline(self):
        self.kernel.node_count = 11
        self.kernel.pending_actual = ["rv263-2"]
        src = self.src(sid="src_ok")
        self.assertTrue(self.import_once(src)["ok"])
        db, status, out = self._run_delete(src, scan_nodes=11)
        self.assertEqual(status, 200, out)
        self.assertTrue(out["ok"], out)
        self.assertEqual(out["reclaimed"], 1)
        self.assertFalse(out["partial"])
        self.assertEqual(out["nodes_after"], 11)
        self.assertEqual(out["expected_baseline"], 11)
        self.assertEqual(out["delta"], 0)
        self.assertTrue(out["verified"])


if __name__ == "__main__":
    unittest.main()
