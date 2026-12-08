"""分享抽屉「两步流程」+ 订阅范围（单节点 / 全节点）的契约测试。

用户原话（2026-12）：
  "第一步只问：分享给谁（四选，可多选）与范围（单节点 / 全节点）；其余全部给合理默认
   并收进「高级选项」；结果直接给：订阅链接 + 配置片段 + 一行'这串包含凭据，别外发'。"

后端新增的只有一件事：`scope=all` 时**逐节点导出 + 只拼接**（mihomo 的 proxies 条目 /
sing-box 的 outbounds 数组），hysteria/xray 如实不给。PCC 仍然不生成任何代理配置。

数据全部来自假 kctl.sh（按 argv 输出写死 JSON + 记录 argv），分享服务用 monkeypatch 假装，
不碰本机任何文件、不发任何网络请求。
"""
from __future__ import annotations

import json
import os
import stat
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))

ENV_KCTL = "PCC_KERNEL_HYSTERIA2_KCTL"
ENV_DATA = "PCC_TEST_ALLNODES_DATA"
ENV_REC = "PCC_TEST_ALLNODES_REC"
WEB = os.path.join(ROOT, "web", "src")

CAPS = {
    "schema": 1, "role": "server",
    "commands": {
        "server.nodes": {"supported": True},
        "server.node.export": {"supported": True, "readonly": True},
    },
}

NODES = {
    "nodes": [
        {"name": "node-a", "listen": ":10000-10009", "active": True, "state": "active",
         "enabled": "enabled", "unit": "hysteria-server@node-a.service", "sni": "a.example.org"},
        {"name": "node-b", "listen": ":20000", "active": True, "state": "active",
         "enabled": "enabled", "unit": "hysteria-server@node-b.service", "sni": "b.example.org"},
    ],
    "count": 2,
}


def _export(name: str) -> dict:
    """一份内核导出的最小形状（mihomo / sing-box / hysteria / xray 各一份）。"""
    return {
        "name": name, "host": "1.2.3.4", "port": 10000,
        "port_spec": "10000-10009",
        "formats": {
            "hysteria": {"supported": True, "config": f"server: 1.2.3.4:10000 # {name}\n"},
            "mihomo": {"supported": True,
                       "config": f"proxies:\n  - name: {name}\n    type: hysteria2\n"},
            "sing-box": {"supported": True,
                         "config": json.dumps(
                             {"outbounds": [{"tag": f"hy2-{name}", "type": "hysteria2"}]},
                             ensure_ascii=False) + "\n"},
            "xray": {"supported": True, "config": '{"outbounds": []}' + "\n"},
        },
        "share_url": "hysteria2://x@1.2.3.4:10000/",
        "contains_credentials": True, "masked": False,
        "warnings": [], "notes": [],
    }


DUP_TAG_EXPORT = {
    "name": "node-b", "host": "1.2.3.4", "port": 20000, "port_spec": "20000",
    "formats": {"sing-box": {"supported": True,
                             "config": json.dumps(
                                 {"outbounds": [{"tag": "hy2-node-a"}]}) + "\n"}},
    "share_url": "", "contains_credentials": True, "masked": False,
    "warnings": [], "notes": [],
}


def _doc(data: dict) -> dict:
    return {"ok": True, "code": "OK", "message": "ok", "data": data,
            "meta": {"schema": 1, "project": "hysteria2"}}


_FAKE_KCTL = r"""#!/bin/bash
rec="${PCC_TEST_ALLNODES_REC:-}"
if [[ -n "$rec" ]]; then printf '%s\n' "$*" >> "$rec"; fi
d="${PCC_TEST_ALLNODES_DATA:-}"
args=""
for a in "$@"; do
  case "$a" in --json) ;; *) args="${args:+$args }$a" ;; esac
done
key="${args# }"
case "$key" in
  capabilities) cat "$d/caps.json" ;;
  "server nodes") cat "$d/nodes.json" ;;
  "server node export --name node-a --format mihomo --reveal") cat "$d/export_a_mihomo.json" ;;
  "server node export --name node-b --format mihomo --reveal") cat "$d/export_b_mihomo.json" ;;
  "server node export --name node-a --format sing-box --reveal") cat "$d/export_a_singbox.json" ;;
  "server node export --name node-b --format sing-box --reveal") cat "$d/export_b_singbox.json" ;;
  "server node export --name node-a --format hysteria --reveal") cat "$d/export_a_hysteria.json" ;;
  "server node export --name node-a --format all --reveal") cat "$d/export_a_all.json" ;;
  "server node export --name "*)
    printf '%s\n' '{"ok":false,"code":"INVALID_ARGUMENT","message":"unknown","data":null,"meta":{"schema":1,"project":"hysteria2"}}'
    exit 2 ;;
  *)
    printf '%s\n' '{"ok":false,"code":"INVALID_ARGUMENT","message":"unknown","data":null,"meta":{"schema":1,"project":"hysteria2"}}'
    exit 2 ;;
esac
"""


def _read(*parts: str) -> str:
    with open(os.path.join(*parts), encoding="utf-8") as fh:
        return fh.read()


class _Base(unittest.TestCase):
    dup_tag = False

    def setUp(self):
        from pcc import kernelcli
        from pcc.config import CONFIG
        self.tmp = tempfile.mkdtemp(prefix="pcc-allnodes-")
        self.dir = os.path.join(self.tmp, "hy2")
        os.makedirs(self.dir, exist_ok=True)
        self.rec = os.path.join(self.tmp, "calls.txt")
        self.old_env = {k: os.environ.get(k) for k in (ENV_KCTL, ENV_DATA, ENV_REC)}
        self.old_role = CONFIG.role
        CONFIG.role = "server"
        kernelcli.invalidate()
        self.write_kctl()
        os.environ[ENV_REC] = self.rec

        self.shares: list[dict] = []
        self.created: list[dict] = []
        self._patchers: list = []
        self._patch_share()

        class _Db:
            def audit(self, *a, **k):
                return None

        self.db = _Db()
        self._patchers = []

    def tearDown(self):
        from pcc import kernelcli
        from pcc.config import CONFIG
        for p in getattr(self, "_patchers", []):
            p.stop()
        CONFIG.role = self.old_role
        kernelcli.invalidate()
        for k, v in self.old_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def _patch_share(self) -> None:
        from pcc import hy2

        state = {"ok": True, "port": "9443", "reason": ""}
        p1 = mock.patch.object(hy2, "share_service_state", lambda: dict(state))
        p1.start(); self._patchers.append(p1)

        def fake_call(method, path, body=None, timeout=20):
            if method == "GET" and path.startswith("/api/v1/shares"):
                return 200, {"shares": [dict(s) for s in self.shares]}
            if method == "POST" and path == "/api/v1/shares":
                self.created.append(body or {})
                token = "tok%02d" % (len(self.created) + len(self.shares))
                rec = {"token": token, "enabled": True, "meta": (body or {}).get("meta") or {},
                       "content_bytes": len(str((body or {}).get("content") or "")),
                       "max_uses": (body or {}).get("max_uses") or 0, "used_count": 0,
                       "expires_at": None}
                self.shares.append(rec)
                return 201, {"token": token}
            return 404, {"error": "not found"}

        p2 = mock.patch("pcc.builtins._share_call", fake_call)
        p2.start(); self._patchers.append(p2)
        p3 = mock.patch("pcc.builtins._share_env",
                        lambda: {"port": "9443", "token": "t", "data_dir": "/tmp"})
        p3.start(); self._patchers.append(p3)

    def write_kctl(self) -> None:
        data = os.path.join(self.tmp, "data")
        os.makedirs(data, exist_ok=True)
        files = {
            "caps.json": _doc(CAPS),
            "nodes.json": _doc(NODES),
            "export_a_mihomo.json": _doc(_export("node-a")),
            "export_b_mihomo.json": _doc(_export("node-b")),
            "export_a_singbox.json": _doc(_export("node-a")),
            "export_b_singbox.json": _doc(DUP_TAG_EXPORT if self.dup_tag else _export("node-b")),
            "export_a_hysteria.json": _doc(_export("node-a")),
            "export_a_all.json": _doc(_export("node-a")),
        }
        for name, doc in files.items():
            with open(os.path.join(data, name), "w", encoding="utf-8") as fh:
                json.dump(doc, fh, ensure_ascii=False)
        os.environ[ENV_DATA] = data
        path = os.path.join(self.dir, "kctl.sh")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(_FAKE_KCTL)
        os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR | stat.S_IRUSR)
        os.environ[ENV_KCTL] = self.dir

    def calls(self) -> list[str]:
        if not os.path.exists(self.rec):
            return []
        with open(self.rec, encoding="utf-8") as fh:
            return [ln.rstrip("\n").replace(" --json", "").strip()
                    for ln in fh if ln.strip()]

    def call(self, body, path="/api/client/hysteria2/node/export"):
        from pcc import api_hy2
        from pcc.util import ApiError
        from pcc.web import App, Request, Router

        class _Auth:
            def authenticate_user(self, req):
                req.ctx["user"] = {"username": "t", "role": "admin"}
                return req.ctx["user"]

            def check_csrf(self, req):
                return None

            def require_admin(self, req):
                return None

        auth = _Auth()
        ctx = type("Ctx", (), {"db": self.db, "auth": auth, "hub": None, "reg": None,
                               "cfg": None, "probes": {}})()
        router = Router()
        api_hy2.register(router, ctx)
        app = App(router, None)
        app.auth = auth
        req = Request()
        req.method = "POST"
        req.path = path
        req.query = {}
        req.body = json.dumps(body).encode("utf-8")
        req.headers = {"content-type": "application/json"}
        req.ctx = {"user": {"username": "t", "role": "admin"}, "csrf": True}
        req.client_ip = "127.0.0.1"
        try:
            resp = app.handle(req)
        except ApiError as e:
            return e.status, {"code": e.code, "message": e.message, "detail": e.detail}
        return getattr(resp, "status", 200), resp.body


class AllNodesSubscriptionTest(_Base):
    """scope=all：逐节点导出 + 只拼接；hysteria/xray 如实不给。"""

    def submit(self, **over):
        body = {"node": "node-a", "scope": "all", "ttl_hours": 24, "max_uses": 10,
                "formats": ["mihomo", "sing-box"]}
        body.update(over)
        return self.call(body)

    def test_exports_every_node_and_merges_mihomo_proxies(self):
        status, body = self.submit()
        self.assertEqual(status, 200, body)
        self.assertEqual(body["scope"], "all-nodes")
        exports = [c for c in self.calls() if c.startswith("server node export")]
        self.assertIn("server node export --name node-a --format mihomo --reveal", exports)
        self.assertIn("server node export --name node-b --format mihomo --reveal", exports)
        content = next(c["content"] for c in self.created
                       if (c.get("meta") or {}).get("format") == "mihomo")
        # 顶层只有一个 proxies:（两个会让 YAML 非法/后者覆盖前者）
        self.assertEqual(content.count("\nproxies:") + content.startswith("proxies:"), 1)
        self.assertTrue(content.startswith("proxies:\n"), content)
        self.assertIn("name: node-a", content)
        self.assertIn("name: node-b", content)
        self.assertIn(body["formats"]["mihomo"]["url"], ("/share/tok01", "/share/tok02"))

    def test_merges_singbox_outbounds_and_requires_unique_tags(self):
        status, body = self.submit(formats=["sing-box"])
        self.assertEqual(status, 200, body)
        content = next(c["content"] for c in self.created
                       if (c.get("meta") or {}).get("format") == "sing-box")
        doc = json.loads(content)
        tags = [o["tag"] for o in doc["outbounds"]]
        self.assertEqual(tags, ["hy2-node-a", "hy2-node-b"])

    def test_share_meta_marks_the_all_nodes_scope(self):
        status, body = self.submit()
        self.assertEqual(status, 200, body)
        metas = [(c.get("meta") or {}) for c in self.created]
        self.assertTrue(all(m.get("node") == "all-nodes" for m in metas), metas)
        self.assertTrue(all(m.get("source") == "kctl-node-export" for m in metas), metas)
        # 范围也进 meta：节点名允许叫 all-nodes，只按 node 匹配会把两条认成同一条
        self.assertTrue(all(m.get("scope") == "all-nodes" for m in metas), metas)
        self.assertTrue(all(m.get("format") in ("mihomo", "sing-box") for m in metas), metas)

    def test_idempotent_second_publish_reuses_the_link(self):
        _, first = self.submit()
        _, second = self.submit()
        self.assertEqual(second["created"], 0)
        self.assertEqual(second["formats"]["mihomo"]["url"], first["formats"]["mihomo"]["url"])
        self.assertFalse(second["formats"]["mihomo"]["created"])

    def test_hysteria_and_xray_are_honestly_unsupported_for_all_nodes(self):
        status, body = self.submit(formats=["hysteria", "xray"])
        self.assertEqual(status, 200, body)
        for fmt in ("hysteria", "xray"):
            self.assertFalse(body["formats"][fmt]["supported"], fmt)
            self.assertIn("mihomo / sing-box", body["formats"][fmt]["reason"])
        self.assertEqual(self.created, [])

    def test_single_scope_is_unchanged_and_marked(self):
        status, body = self.submit(scope="single", formats=["mihomo"])
        self.assertEqual(status, 200, body)
        self.assertEqual(body["scope"], "single-node")
        self.assertEqual(body["formats"]["mihomo"]["scope"], "single-node")
        metas = [(c.get("meta") or {}) for c in self.created]
        self.assertEqual([m.get("node") for m in metas], ["node-a"])
        self.assertEqual([m.get("scope") for m in metas], ["single-node"])

    def test_bad_scope_is_400_and_calls_nothing(self):
        status, body = self.submit(scope="everything")
        self.assertEqual(status, 400, body)
        self.assertIn("scope", body["message"])
        self.assertEqual(self.calls(), [])

    def test_no_nodes_yet_is_an_honest_unsupported(self):
        from pcc import kernelcli                       # noqa: F401  (确保模块已加载)
        path = os.path.join(self.tmp, "data", "nodes.json")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(_doc({"nodes": [], "count": 0}), fh)
        status, body = self.submit()
        self.assertEqual(status, 200, body)
        self.assertFalse(body["available"])
        self.assertIn("还没有节点", body["reason"])
        self.assertEqual(self.created, [])


class DuplicateTagTest(_Base):
    """两个节点的 sing-box outbound tag 撞车 → 不给假配置（tag 必须唯一）。"""

    dup_tag = True

    def test_duplicate_tag_is_reported_not_merged_silently(self):
        status, body = self.call({"node": "node-a", "scope": "all", "ttl_hours": 24,
                                  "max_uses": 10, "formats": ["sing-box"]})
        self.assertEqual(status, 200, body)
        self.assertFalse(body["formats"]["sing-box"]["supported"])
        self.assertIn("tag", body["formats"]["sing-box"]["reason"])
        self.assertEqual(self.created, [])


class ShareDrawerTwoStepTest(unittest.TestCase):
    """前端契约（源码断言）：两步流程、默认值、高级折叠、一行警告。"""

    def setUp(self):
        self.src = _read(WEB, "components", "Hy2ShareDrawer.tsx")

    def test_two_steps_are_explicit(self):
        self.assertIn("第 1 步 / 2", self.src)
        self.assertIn("第 2 步 / 2", self.src)
        self.assertIn("type Step = 1 | 2", self.src)
        self.assertIn("setStep(2)", self.src)          # 生成 → 进结果
        self.assertIn("← 改选择", self.src)             # 结果 → 回第 1 步

    def test_step_one_only_asks_who_and_scope(self):
        self.assertIn("① 分享给谁", self.src)
        self.assertIn("② 范围", self.src)
        self.assertIn("分享给谁", self.src)
        for label in ("单节点", "全节点"):
            self.assertIn(label, self.src, label)
        # 第一步里不许再出现 reveal / ttl / host 这些"不知道是什么"的填空
        step1 = self.src[self.src.index("第 1 步：只问两件事"):
                         self.src.index("第 2 步：结果")]
        for word in ("显示完整凭据", "有效期", "最多领取", "对外地址"):
            self.assertIn(word, step1)          # ……它们都在「高级选项」折叠区里
        self.assertIn("高级选项（不填也能用）", step1)   # 标题不再写"默认隐藏"：折叠由 <details> 本身表达

    def test_advanced_options_are_collapsed_by_default(self):
        self.assertIn("<details", self.src)
        self.assertIn("高级选项（不填也能用", self.src)
        # 没有 defaultOpen / open 属性（原生 details 默认折叠）
        self.assertNotIn("<details open", self.src)
        self.assertNotIn("open={advOpen}", self.src)

    def test_defaults_are_explicit(self):
        self.assertIn("ADVANCED_DEFAULTS", self.src)
        self.assertIn("ttl: '24h'", self.src)
        self.assertIn("uses: '10'", self.src)
        self.assertIn("reveal: false", self.src)
        # 默认脱敏仍是硬约束：首帧 load(false)，reveal 只能显式勾
        self.assertIn("void load(false)", self.src)
        self.assertIn("if (withReveal) q.set('reveal', '1')", self.src)
        self.assertIn("useState(false)", self.src)

    def test_results_show_subscription_and_snippet_and_the_one_line_warning(self):
        self.assertIn("订阅链接", self.src)
        self.assertIn("节点配置", self.src)
        self.assertIn("这串包含凭据，别外发", self.src)
        self.assertIn("分享链接与订阅链接含凭据，请勿公开发布", self.src)

    def test_ech_badge_and_xray_note_are_kept(self):
        self.assertIn("ECH 已开启", self.src)
        self.assertIn("ECH 已下发", self.src)
        self.assertIn("不是\"访问控制\"", self.src.replace("**", ""))
        self.assertIn("xray ≥26.x（协议名 hysteria）", self.src)
        self.assertIn("xray 核心本身没有订阅", self.src)

    def test_old_mode_toggle_is_gone(self):
        # 旧版的「节点配置 / 订阅链接」二段式切换被两步流程取代（不再需要 Segmented）
        self.assertNotIn("function Segmented(", self.src)
        self.assertIn("const chosen = CARD_IDS.filter(id => picked[id])", self.src)

    def test_post_carries_scope_and_selected_formats(self):
        self.assertIn("scope, ttl_hours: ttl.ttl_hours, max_uses: uses.max_uses", self.src)
        self.assertIn("formats: subCapable", self.src)
        # 只对 mihomo/sing-box 发订阅（其余格式本来就没有订阅机制）
        self.assertIn("const subCapable = chosen.filter(", self.src)

    def test_export_endpoint_is_still_the_only_data_source(self):
        self.assertIn("/api/client/hysteria2/node/export", self.src)
        self.assertNotIn("proxies:\n", self.src)       # 前端不拼配置


if __name__ == "__main__":       # pragma: no cover
    unittest.main()
