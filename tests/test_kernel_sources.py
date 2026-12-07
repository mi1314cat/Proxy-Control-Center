"""内核侧订阅来源只读聚合（kernel_sources.collect）的回归测试。

覆盖（对应队列 2 的验收要求）：
  1. 正常两组：prefix / 节点数（内核 nodes/ 实际文件）/ 最近同步 / PCC 片段是否存在。
  2. 来源已登记但内核里 0 个节点（导入失败 / 手工删过）。
  3. 客户端目录缺失 → available=false + reason（不能假装"没有来源"）。
  4. 角色为 server → 不展示（state=role_not_client）。
另加：台账缺失 / JSON 损坏 / 只读（不改任何文件）/ API 字段与角色闸门。

数据全部来自伪造的 sing-box 客户端目录（`nodes/` + `subscriptions.json` +
`90-pcc-*.json`），不依赖本机真实安装 —— 真实 CC 布局在本机不存在。
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))

ENV_KEY = "PCC_KERNEL_SING_BOX_DIR"


def _set_role(value: str) -> str:
    from pcc.config import CONFIG
    old = CONFIG.role
    CONFIG.role = value
    return old


def _restore_role(old: str) -> None:
    from pcc.config import CONFIG
    CONFIG.role = old


class KernelSourcesBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="pcc-ksrc-")
        self.root = os.path.join(self.tmp, "sb-client")
        self.conf = os.path.join(self.root, "conf")
        self.nodes = os.path.join(self.root, "nodes")
        os.makedirs(self.conf)
        os.makedirs(self.nodes)
        with open(os.path.join(self.conf, "00-mixed.json"), "w", encoding="utf-8") as fh:
            json.dump({"inbounds": []}, fh)
        self._old_role = _set_role("client")
        self._old_env = os.environ.get(ENV_KEY)
        os.environ[ENV_KEY] = self.root

    def tearDown(self):
        _restore_role(self._old_role)
        if self._old_env is None:
            os.environ.pop(ENV_KEY, None)
        else:
            os.environ[ENV_KEY] = self._old_env

    # ---------------------------------------------------------------- fixtures
    def ledger(self, subs):
        with open(os.path.join(self.root, "subscriptions.json"), "w",
                  encoding="utf-8") as fh:
            json.dump({"subs": subs}, fh)

    def node(self, tag):
        path = os.path.join(self.nodes, f"node-{tag}.json")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump({"outbounds": [{"type": "vless", "tag": tag}]}, fh)
        return path

    def fragment(self, prefix, size=64):
        path = os.path.join(self.conf, f"90-pcc-{prefix}.json")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("x" * size)
        return path


class NormalTwoSourcesTest(KernelSourcesBase):
    """正常两组：一个来源带 2 个节点 + PCC 片段，另一个带 1 个节点、无片段。"""

    def setUp(self):
        super().setUp()
        self.ledger([
            {"id": "aaa111", "name": "RN 主订阅", "prefix": "srv1",
             "url": "https://rn.example.com/sub/tok_secret", "kind": "external",
             "nodes": 2, "added_at": "2026-12-01T10:00:00+08:00",
             "last_ok": "2026-12-03T09:30:00+08:00"},
            {"id": "bbb222", "name": "HK", "prefix": "srv2",
             "url": "https://hk.example.com/sub/tok2", "kind": "self",
             "nodes": 1, "added_at": "2026-12-02T10:00:00+08:00"},
        ])
        self.node("srv1-vless01-TLS")
        self.node("srv1-anytls01-TLS")
        self.node("srv2-trojan01-TLS")
        self.fragment("srv1")

    def test_per_source_grouping(self):
        from pcc import kernel_sources
        view = kernel_sources.collect()
        self.assertTrue(view["available"], view)
        self.assertEqual(view["state"], "ok")
        by_prefix = {s["prefix"]: s for s in view["sources"]}
        self.assertEqual(sorted(by_prefix), ["srv1", "srv2"])
        s1 = by_prefix["srv1"]
        self.assertEqual(s1["name"], "RN 主订阅")
        self.assertEqual(s1["nodes"], 2)              # 内核 nodes/ 实际文件数
        self.assertEqual(s1["nodes_declared"], 2)     # 台账登记值
        self.assertTrue(s1["fragment"]["exists"])
        self.assertEqual(s1["fragment"]["name"], "90-pcc-srv1.json")
        self.assertGreater(s1["fragment"]["size"], 0)
        s2 = by_prefix["srv2"]
        self.assertEqual(s2["nodes"], 1)
        self.assertFalse(s2["fragment"]["exists"])
        self.assertEqual(s2["fragment"]["name"], "90-pcc-srv2.json")

    def test_totals(self):
        from pcc import kernel_sources
        t = kernel_sources.collect()["totals"]
        self.assertEqual(t, {"sources": 2, "nodes": 3, "nodes_declared": 3,
                             "fragments": 1})

    def test_last_result_from_kernel_ledger(self):
        from pcc import kernel_sources
        s1 = {s["prefix"]: s for s in kernel_sources.collect()["sources"]}["srv1"]
        self.assertEqual(s1["last_result"]["at"], "2026-12-03T09:30:00+08:00")
        self.assertEqual(s1["last_result"]["from"], "kernel:last_ok")
        s2 = {s["prefix"]: s for s in kernel_sources.collect()["sources"]}["srv2"]
        self.assertIsNone(s2["last_result"])          # 内核没记就说没有，不编

    def test_url_token_is_never_exposed(self):
        from pcc import kernel_sources
        blob = json.dumps(kernel_sources.collect(), ensure_ascii=False)
        self.assertNotIn("tok_secret", blob)
        self.assertNotIn("tok2", blob)
        self.assertIn("rn.example.com", blob)         # 主机名可以给

    def test_does_not_modify_kernel_files(self):
        from pcc import kernel_sources

        def snapshot():
            out = {}
            for base in (self.root, self.conf, self.nodes):
                for name in sorted(os.listdir(base)):
                    p = os.path.join(base, name)
                    if os.path.isfile(p):
                        with open(p, "rb") as fh:
                            out[p] = fh.read()
            return out

        before = snapshot()
        kernel_sources.collect()
        kernel_sources.collect()
        self.assertEqual(before, snapshot())


class ZeroNodeSourceTest(KernelSourcesBase):
    """来源登记了但内核里一个节点都没有（导入失败/被手删）。"""

    def test_zero_nodes_is_reported_not_hidden(self):
        from pcc import kernel_sources
        self.ledger([{"id": "c1", "name": "空来源", "prefix": "srv9",
                      "url": "https://x.example.com/sub/t", "kind": "external",
                      "nodes": 5, "added_at": "2026-12-01T00:00:00Z"}])
        view = kernel_sources.collect()
        self.assertTrue(view["available"], view)
        src = view["sources"][0]
        self.assertEqual(src["nodes"], 0)
        self.assertEqual(src["nodes_declared"], 5)    # 台账声称 5，实际 0 —— 差异要能看见
        self.assertFalse(src["fragment"]["exists"])
        self.assertEqual(view["totals"]["nodes"], 0)

    def test_prefix_is_matched_with_separator(self):
        """node-srv1x-* 不能被算成 srv1 的节点（前缀边界）。"""
        from pcc import kernel_sources
        self.ledger([{"id": "c1", "name": "srv1", "prefix": "srv1",
                      "nodes": 0, "kind": "external"}])
        self.node("srv1x-vless01-TLS")
        view = kernel_sources.collect()
        self.assertEqual(view["sources"][0]["nodes"], 0)


class MissingDirTest(KernelSourcesBase):
    def test_missing_client_dir(self):
        from pcc import kernel_sources
        os.environ[ENV_KEY] = os.path.join(self.tmp, "nope")
        view = kernel_sources.collect()
        self.assertFalse(view["available"])
        self.assertFalse(view["installed"])
        self.assertEqual(view["state"], "not_installed")
        self.assertTrue(view["reason"])
        self.assertEqual(view["sources"], [])

    def test_server_only_layout_is_not_accepted(self):
        """服务端根也有 subscriptions.json / nodes/，不能当客户端根。"""
        from pcc import kernel_sources
        server = os.path.join(self.tmp, "sb-server")
        os.makedirs(os.path.join(server, "config"))
        os.makedirs(os.path.join(server, "nodes"))
        with open(os.path.join(server, "subscriptions.json"), "w") as fh:
            json.dump({"subs": []}, fh)
        self.assertFalse(kernel_sources._is_client_layout(server))
        os.environ[ENV_KEY] = server
        view = kernel_sources.collect()
        self.assertFalse(view["available"])


class RoleGateTest(KernelSourcesBase):
    def test_server_role_does_not_show_kernel_view(self):
        from pcc import kernel_sources
        self.ledger([{"id": "x", "prefix": "srv1", "nodes": 1}])
        self.node("srv1-a")
        _restore_role(self._old_role)
        self._old_role = _set_role("server")
        view = kernel_sources.collect()
        self.assertFalse(view["available"])
        self.assertEqual(view["state"], "role_not_client")
        self.assertEqual(view["sources"], [])
        self.assertIn("client", view["reason"])

    def test_client_role_shows_it(self):
        from pcc import kernel_sources
        self.ledger([{"id": "x", "prefix": "srv1", "nodes": 1}])
        self.node("srv1-a")
        self.assertTrue(kernel_sources.collect()["available"])


class LedgerStatesTest(KernelSourcesBase):
    def test_ledger_missing_is_not_installed_but_distinct(self):
        from pcc import kernel_sources
        view = kernel_sources.collect()
        self.assertFalse(view["available"])
        self.assertTrue(view["installed"])            # 目录在
        self.assertEqual(view["state"], "ledger_missing")
        self.assertIn("subscriptions.json", view["reason"])

    def test_ledger_empty_is_available_but_empty(self):
        from pcc import kernel_sources
        self.ledger([])
        view = kernel_sources.collect()
        self.assertTrue(view["available"])
        self.assertEqual(view["state"], "empty")
        self.assertEqual(view["sources"], [])
        self.assertTrue(view["reason"])

    def test_corrupt_ledger_reports_invalid(self):
        from pcc import kernel_sources
        with open(os.path.join(self.root, "subscriptions.json"), "w",
                  encoding="utf-8") as fh:
            fh.write("{not json")
        view = kernel_sources.collect()
        self.assertFalse(view["available"])
        self.assertEqual(view["state"], "ledger_invalid")
        self.assertTrue(view["reason"])


class PccCrossReferenceTest(KernelSourcesBase):
    """PCC 台账 ↔ 内核台账按 prefix 对齐：两边都看得见才算"一致"。"""

    def setUp(self):
        super().setUp()
        from pcc.db import Database
        from pcc import client_sub
        self.db = Database(os.path.join(self.tmp, "pcc.db"))
        self.db.init()
        client_sub.upsert_source(self.db, client_sub.Source(
            id="src_aaaa", label="RN", prefix="srv1", url="https://rn/sub/t",
            token="t", last_sync=1000.0, last_result="ok"))
        client_sub.upsert_source(self.db, client_sub.Source(
            id="src_bbbb", label="已删来源", prefix="gone", url="https://x/sub/t",
            token="t"))
        self.ledger([{"id": "aaa", "name": "RN 主订阅", "prefix": "srv1",
                      "nodes": 1, "kind": "external"}])
        self.node("srv1-a")

    def test_matched_pcc_source(self):
        from pcc import kernel_sources
        src = kernel_sources.collect(self.db)["sources"][0]
        self.assertEqual(src["pcc"]["source_id"], "src_aaaa")
        self.assertEqual(src["pcc"]["label"], "RN")
        self.assertEqual(src["pcc"]["last_sync"], 1000.0)
        self.assertEqual(src["pcc"]["last_result"], "ok")

    def test_pcc_only_sources_are_listed(self):
        from pcc import kernel_sources
        view = kernel_sources.collect(self.db)
        self.assertEqual([s["source_id"] for s in view["pcc_only"]], ["src_bbbb"])


class ApiFieldTest(KernelSourcesBase):
    """GET /api/client/subscriptions 必须带 kernel_sources，且 server 角色被拒。"""

    def _call(self):
        from pcc import api_client
        from pcc.db import Database
        from pcc.web import App, Request, Router

        class _Auth:
            def authenticate_user(self, req):
                req.ctx["user"] = {"id": 1, "username": "t", "role": "admin"}
                return req.ctx["user"]

            def require_admin(self, req):
                user = req.ctx.get("user") or {}
                if user.get("role") != "admin":
                    from pcc.util import ApiError
                    raise ApiError(403, "forbidden", "admin required")

            def check_csrf(self, req):
                return None

        db = Database(os.path.join(self.tmp, "api.db"))
        db.init()
        ctx = type("Ctx", (), {"db": db, "hub": None, "reg": None, "cfg": None})()
        router = Router()
        api_client.register(router, ctx)
        app = App(router, None)
        app.auth = _Auth()
        req = Request()
        req.method = "GET"
        req.path = "/api/client/subscriptions"
        req.body = b""
        req.ctx = {"user": {"username": "t"}, "csrf": True}
        req.client_ip = "127.0.0.1"
        from pcc.util import ApiError
        try:
            resp = app.handle(req)
        except ApiError as e:
            return e.status, {"code": e.code}
        return getattr(resp, "status", 200), resp.body

    def test_api_returns_kernel_sources_for_client(self):
        self.ledger([{"id": "a", "prefix": "srv1", "nodes": 1, "kind": "external"}])
        self.node("srv1-a")
        self.fragment("srv1")
        status, body = self._call()
        self.assertEqual(status, 200)
        self.assertIn("kernel_sources", body)
        view = body["kernel_sources"]
        self.assertTrue(view["available"], view)
        self.assertEqual(view["sources"][0]["prefix"], "srv1")
        self.assertTrue(view["sources"][0]["fragment"]["exists"])

    def test_api_refuses_server_role(self):
        _restore_role(self._old_role)
        self._old_role = _set_role("server")
        status, body = self._call()
        self.assertEqual(status, 403, body)
        self.assertEqual(body["code"], "role_mismatch")


if __name__ == "__main__":
    unittest.main()
