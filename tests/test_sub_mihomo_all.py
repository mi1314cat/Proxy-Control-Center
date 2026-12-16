"""聚合通道 ``mihomo-all`` 的回归测试。

产品需求（用户原话）："我主要用 M（mihomo）内核，它支持的协议最多。我希望四个内核的
客户端文件能**聚在一起**给 mihomo 用。"

关键约束（2026-12-09 用户澄清）：
  * **不做任何协议转换**。四个内核生成节点时就已经各写了一份 mihomo 兼容的客户端
    YAML —— 那是唯一真源，聚合通道只读、只合并。
  * 保留原 name；只有**重名**时才加来源后缀（``name (sing-box)``）。
  * 解析不了 / ``proxies`` 为空的产物、缺 name 的节点 → ``skipped[{kernel,file,node,reason}]``，
    **绝不静默丢弃**。
  * 四个内核都没有可用产物 → ``available=False + reason``，绝不返回空 YAML。
  * 幂等：同样的产物两次拉取得到逐字节相同的配置。
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))

try:
    import yaml  # noqa: E402
except ImportError:  # pragma: no cover —— 镜像（tests/Dockerfile）保证有
    yaml = None  # type: ignore[assignment]

from pcc import sub_content  # noqa: E402

ENV_KEYS = ("PCC_CONTENT_XRAY_DIR", "PCC_CONTENT_MIHOMO_DIR",
            "PCC_CONTENT_SING_BOX_DIR", "PCC_CONTENT_HYSTERIA2_NODES")


def setUpModule():
    """没有 YAML 解析器就跑不了这个模块（聚合通道解析/生成的都是 YAML）。

    用 setUpModule 而不是模块级 raise：模块级异常会被 discover 记成 import error（红），
    这里要的是**明确的跳过 + 原因**（缺工具，不是这里老失败）。
    """
    if yaml is None:
        raise unittest.SkipTest(
            "缺 PyYAML：聚合通道要解析/生成 YAML 配置（镜像 tests/Dockerfile 里已装 PyYAML）")


# ---------------------------------------------------------------- 假产物（全部用
# 198.51.100.10 / example.com，不出现任何真实地址）
XRAY_YAML = """# mihomo (Clash.Meta) 客户端配置 —— 由 X 面板生成
proxies:
  - name: xray-vless
    type: vless
    server: 198.51.100.10
    port: 443
    uuid: 11111111-1111-1111-1111-111111111111
    tls: true
    servername: example.com
  - name: dup-node
    type: trojan
    server: 198.51.100.10
    port: 443
    password: xray-pw
"""

MIHOMO_YAML = """proxies:
  - name: mi-vmess
    type: vmess
    server: 198.51.100.10
    port: 443
    uuid: 22222222-2222-2222-2222-222222222222
    alterId: 0
    cipher: auto
"""

SINGBOX_YAML = """# 由 conf/to_mihomo.py 生成 (sing-box outbound -> mihomo)
proxies:
  - name: dup-node
    type: hysteria2
    server: 198.51.100.10
    port: 8443
    password: sb-pw
    sni: example.com
  - name: sb-anytls
    type: anytls
    server: 198.51.100.10
    port: 9443
    password: sb-anytls-pw
    sni: example.com
"""

# sing-box 的坏产物：YAML 语法错误（半截 flow 序列）
SM_BAD_YAML = "proxies: [oops\n"

# sing-box 的空产物：proxies 为空
SM_EMPTY_YAML = "proxies: []\n"

# sing-box 的残废产物：节点没有 name（mihomo 会拒收整份配置）
SM_NONAME_YAML = "proxies:\n  - name: ''\n    type: ss\n    server: 198.51.100.10\n    port: 1\n"

HY2_CLIENT = """# ============================================================
# HY2 节点 [node1] 客户端配置
# ============================================================

# ---------- mihomo / Clash.Meta 用这一段 ----------
proxies:
  - name: hy-node1
    server: 198.51.100.10
    port: 59860
    type: hysteria2
    sni: example.com
    password: hy-pw
    ports: 59860-59875
    hop-interval: 10

# ---------- 官方 hysteria 内核客户端 ----------
server: 198.51.100.10:59860-59875
auth: hy-pw

tls:
  sni: example.com
  insecure: false
"""


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="pcc-mihomo-all-")
        self._env_backup = {k: os.environ.pop(k, None) for k in ENV_KEYS}
        sub_content._cache.clear()

    def tearDown(self):
        sub_content._cache.clear()
        for key, val in self._env_backup.items():
            if val is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = val

    # ---- 造目录/文件 ----
    def roots(self) -> dict[str, str]:
        dirs = {
            "xray": os.path.join(self.tmp, "xray"),
            "mihomo": os.path.join(self.tmp, "mihomo"),
            "sing-box": os.path.join(self.tmp, "sing-box"),
            "hysteria2": os.path.join(self.tmp, "hy2"),
        }
        for d in dirs.values():
            os.makedirs(d, exist_ok=True)
        os.makedirs(os.path.join(dirs["hysteria2"], "nodes"), exist_ok=True)
        os.environ["PCC_CONTENT_XRAY_DIR"] = dirs["xray"]
        os.environ["PCC_CONTENT_MIHOMO_DIR"] = dirs["mihomo"]
        os.environ["PCC_CONTENT_SING_BOX_DIR"] = dirs["sing-box"]
        os.environ["PCC_CONTENT_HYSTERIA2_NODES"] = os.path.join(dirs["hysteria2"], "nodes")
        return dirs

    def write(self, rel: str, content: str) -> str:
        path = os.path.join(self.tmp, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(content)
        return path

    def four_kernels(self):
        """四个内核都造一份 mihomo 兼容产物（含坏文件/空文件/重名/无名节点）。"""
        self.roots()
        self.write("xray/out/xray-client-01.yaml", XRAY_YAML)
        self.write("mihomo/out/x_client-01.yaml", MIHOMO_YAML)
        self.write("sing-box/out/sb_client-01.yaml", SINGBOX_YAML)
        self.write("sing-box/out/sb_client-02.yaml", SM_BAD_YAML)
        self.write("sing-box/out/sb_client-03.yaml", SM_EMPTY_YAML)
        self.write("sing-box/out/sb_client-04.yaml", SM_NONAME_YAML)
        self.write("hy2/nodes/node1/client.yaml", HY2_CLIENT)

    # ---- 断言小工具 ----
    def doc(self, res) -> dict:
        return yaml.safe_load(res["content"])

    def names(self, res) -> list[str]:
        return [p["name"] for p in self.doc(res)["proxies"]]


class MergeTests(Base):
    def test_merges_four_kernels_into_one_config(self):
        self.four_kernels()
        res = sub_content.content_for("mihomo-all")

        self.assertTrue(res["available"], res.get("reason"))
        self.assertEqual(res["format"], "mihomo-config-yaml")
        self.assertEqual(res["count"], 6, "2 xray + 1 mihomo + 2 sing-box + 1 hy2")
        self.assertEqual(res["sources"], ["xray", "mihomo", "sing-box", "hysteria2"])

        names = self.names(res)
        self.assertEqual(len(names), 6)
        # 保留原 name（用户澄清：不加前缀，只有重名才加来源后缀）
        for expected in ("xray-vless", "dup-node", "mi-vmess",
                         "sb-anytls", "hy-node1", "dup-node (sing-box)"):
            self.assertIn(expected, names)
        # 重名节点被显式记录，且原 name 没被吞掉
        self.assertEqual(len(res["renamed"]), 1)
        self.assertEqual(res["renamed"][0]["node"], "dup-node")
        self.assertEqual(res["renamed"][0]["kernel"], "sing-box")

    def test_full_client_config_shape(self):
        self.four_kernels()
        res = sub_content.content_for("mihomo-all")
        doc = self.doc(res)

        self.assertEqual(sorted(doc), ["proxies", "proxy-groups", "rules"])
        groups = doc["proxy-groups"]
        self.assertEqual(len(groups), 1)
        self.assertEqual(groups[0]["name"], "🚀 节点选择")
        self.assertEqual(groups[0]["type"], "select")
        self.assertEqual(groups[0]["proxies"], [p["name"] for p in doc["proxies"]])
        self.assertEqual(doc["rules"], ["MATCH,🚀 节点选择"])
        # 节点字段原样带过来（不重新推导任何协议字段）
        by_name = {p["name"]: p for p in doc["proxies"]}
        self.assertEqual(by_name["xray-vless"]["type"], "vless")
        self.assertEqual(by_name["xray-vless"]["servername"], "example.com")
        self.assertEqual(by_name["hy-node1"]["ports"], "59860-59875")
        self.assertEqual(by_name["hy-node1"]["hop-interval"], 10)
        self.assertEqual(by_name["sb-anytls"]["type"], "anytls")

    def test_skipped_files_are_reported_with_reason(self):
        self.four_kernels()
        res = sub_content.content_for("mihomo-all")
        skipped = res["skipped"]

        self.assertEqual(len(skipped), 3, skipped)
        for item in skipped:
            self.assertEqual(set(item), {"kernel", "file", "node", "reason"})
            self.assertEqual(item["kernel"], "sing-box")
            self.assertTrue(item["reason"], "跳过项必须给原因")
        files = {item["file"] for item in skipped}
        self.assertEqual(files, {"sb_client-02.yaml", "sb_client-03.yaml", "sb_client-04.yaml"})
        reasons = " ".join(item["reason"] for item in skipped)
        self.assertIn("YAML 解析失败", reasons)
        self.assertIn("proxies 为空", reasons)
        self.assertIn("缺少 name", reasons)

    def test_share_template_is_not_aggregated(self):
        """分享模板（*_subscribe.yaml）不是客户端产物，不在候选里。"""
        self.roots()
        self.write("mihomo/out/a_subscribe.yaml",
                   "proxies:\n  - name: \n    type: anytls\n")
        res = sub_content.content_for("mihomo-all")
        self.assertFalse(res["available"])
        self.assertNotIn("a_subscribe.yaml", res["content"])

    def test_idempotent(self):
        self.four_kernels()
        first = sub_content.content_for("mihomo-all")
        second = sub_content.content_for("mihomo-all")
        self.assertEqual(first["content"], second["content"])
        self.assertEqual(first["count"], second["count"])

        # 绕过缓存再算一遍：结果必须逐字节一致（顺序不能随 dict 迭代漂移）
        sub_content._cache.clear()
        third = sub_content.content_for("mihomo-all")
        self.assertEqual(first["content"], third["content"])
        self.assertEqual(first["skipped"], third["skipped"])

    def test_partial_kernels(self):
        self.roots()
        self.write("xray/out/xray-client-01.yaml", XRAY_YAML)
        res = sub_content.content_for("mihomo-all")
        self.assertTrue(res["available"])
        self.assertEqual(res["sources"], ["xray"])
        self.assertEqual(res["count"], 2)
        self.assertEqual(res["skipped"], [])


class UnavailableTests(Base):
    def test_no_artifacts_is_unavailable_not_empty_yaml(self):
        self.roots()  # 四个目录都在，但一份产物都没有
        res = sub_content.content_for("mihomo-all")

        self.assertFalse(res["available"])
        self.assertEqual(res["content"], "", "不可用时绝不能返回空 YAML")
        self.assertEqual(res["count"], 0)
        self.assertTrue(res["reason"])
        for kernel in ("xray", "mihomo", "sing-box", "hysteria2"):
            self.assertIn(kernel, res["reason"], "reason 要说明每个内核的情况")

    def test_all_artifacts_broken_is_unavailable(self):
        self.roots()
        self.write("sing-box/out/sb_client-01.yaml", SM_BAD_YAML)
        res = sub_content.content_for("mihomo-all")
        self.assertFalse(res["available"])
        self.assertEqual(res["content"], "")
        self.assertIn("可聚合", res["reason"])
        self.assertTrue(res["skipped"], "坏产物必须出现在 skipped 里")

    def test_unknown_channel_still_rejected(self):
        self.assertFalse(sub_content.content_for("nope")["available"])


class SubscriptionIssueTests(Base):
    """订阅侧：mihomo-all 必须能像四个内核通道一样签发，拉下来就是那份 YAML。"""

    def setUp(self):
        super().setUp()
        self._db_env = {k: os.environ.get(k) for k in
                        ("PCC_ROLE", "PCC_ETC_DIR", "PCC_DATA_DIR")}
        os.environ["PCC_ROLE"] = "server"
        os.environ["PCC_ETC_DIR"] = os.path.join(self.tmp, "etc")
        os.environ["PCC_DATA_DIR"] = os.path.join(self.tmp, "data")
        for name in [m for m in list(sys.modules)
                     if m in ("main", "pcc") or m.startswith("pcc.")]:
            del sys.modules[name]

    def tearDown(self):
        for key, val in self._db_env.items():
            if val is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = val
        for name in [m for m in list(sys.modules)
                     if m in ("main", "pcc") or m.startswith("pcc.")]:
            del sys.modules[name]
        super().tearDown()

    def test_issue_and_fetch(self):
        from pcc import sub_content as sc
        from pcc.db import Database
        from pcc.subscriptions import SubscriptionManager

        self.four_kernels()
        db = Database(os.path.join(self.tmp, "pcc.db"))
        db.init()
        mgr = SubscriptionManager(db, sc.content_for)
        sub = mgr.create(label="mihomo-only", kernels=["mihomo-all"], max_syncs=0)

        man = mgr.manifest(sub["token"])
        self.assertEqual([k["id"] for k in man["kernels"]], ["mihomo-all"])
        chan = man["kernels"][0]
        self.assertTrue(chan["available"], chan.get("reason"))
        self.assertEqual(chan["format"], "mihomo-config-yaml")
        self.assertEqual(chan["count"], 6)
        self.assertTrue(chan["url"].endswith("/sub/%s/mihomo-all" % sub["token"]))

        fetched = mgr.fetch_channel(sub["token"], "mihomo-all", ticket=man["sync_ticket"])
        self.assertEqual(fetched["content_type"], "text/yaml; charset=utf-8")
        self.assertTrue(fetched["content"].startswith("# PCC mihomo 聚合订阅"))
        doc = yaml.safe_load(fetched["content"])
        self.assertEqual(len(doc["proxies"]), 6)
        self.assertEqual(doc["rules"], ["MATCH,🚀 节点选择"])

    def test_four_kernel_subscription_still_works(self):
        """默认/四内核订阅不该被聚合通道改变。"""
        from pcc import sub_content as sc
        from pcc.db import Database
        from pcc.subscriptions import SubscriptionManager

        self.roots()
        self.write("xray/out/xray-client-01.yaml", XRAY_YAML)
        db = Database(os.path.join(self.tmp, "pcc.db"))
        db.init()
        mgr = SubscriptionManager(db, sc.content_for)
        sub = mgr.create(label="four", kernels=None)
        self.assertEqual(sub["kernels"], ["xray", "mihomo", "sing-box", "hysteria2"])

        man = mgr.manifest(sub["token"])
        ids = [k["id"] for k in man["kernels"]]
        self.assertEqual(ids, ["xray", "mihomo", "sing-box", "hysteria2"])
        self.assertNotIn("mihomo-all", ids)


class HttpRouteTests(Base):
    """走真实 Router/App：`/sub/<token>` 签发的链接拉下来就是那份 YAML。

    （manager 层已经在上面覆盖了；这里补的是路由白名单 / ticket 头 / Content-Type
    这三处只有 HTTP 层才会暴露的东西。）
    """

    def _app(self):
        from pcc import api_sub, sub_content as sc, web
        from pcc.db import Database
        from pcc.subscriptions import SubscriptionManager

        db = Database(os.path.join(self.tmp, "pcc.db"))
        db.init()
        mgr = SubscriptionManager(db, sc.content_for)

        class _Ctx:
            pass

        ctx = _Ctx()
        ctx.db = db
        ctx.subscriptions = mgr
        ctx.content_provider = sc.content_for
        router = web.Router()
        api_sub.register(router, ctx)
        return web.App(router, None, ws_routes=[]), mgr

    def _get(self, path, authorization=""):
        from pcc import web

        req = web.Request()
        req.method = "GET"
        req.path = path
        req.raw_path = path
        req.client_ip = "198.51.100.10"
        if authorization:
            req.headers["authorization"] = authorization
        return req

    def test_link_downloads_the_yaml(self):
        self.four_kernels()
        app, mgr = self._app()
        sub = mgr.create(label="mihomo-only", kernels=["mihomo-all"])

        man = app.handle(self._get(f"/sub/{sub['token']}"))
        self.assertEqual(man.status, 200)
        body = man.body
        if isinstance(body, bytes):
            body = json.loads(body.decode())
        self.assertEqual([k["id"] for k in body["kernels"]], ["mihomo-all"])
        chan = body["kernels"][0]
        self.assertTrue(chan["available"], chan.get("reason"))
        self.assertEqual(chan["format"], "mihomo-config-yaml")
        self.assertEqual(chan["count"], 6)
        ticket = body["sync_ticket"]

        resp = app.handle(self._get(f"/sub/{sub['token']}/mihomo-all",
                                    authorization=f"Bearer {ticket}"))
        self.assertEqual(resp.status, 200)
        self.assertEqual(resp.content_type, "text/yaml; charset=utf-8")
        raw = resp.body.decode() if isinstance(resp.body, bytes) else resp.body
        self.assertTrue(raw.startswith("# PCC mihomo 聚合订阅"))
        doc = yaml.safe_load(raw)
        self.assertEqual(len(doc["proxies"]), 6)
        self.assertEqual(doc["rules"], ["MATCH,🚀 节点选择"])

    def test_channel_without_ticket_is_rejected(self):
        self.four_kernels()
        app, mgr = self._app()
        sub = mgr.create(label="m", kernels=["mihomo-all"])
        app.handle(self._get(f"/sub/{sub['token']}"))
        from pcc.web import error_response
        from pcc.util import ApiError

        try:
            resp = app.handle(self._get(f"/sub/{sub['token']}/mihomo-all"))
        except ApiError as e:                   # App 未走 socket 时可能直接抛
            resp = error_response(e.status, e.code, e.message, e.detail)
        self.assertEqual(resp.status, 401)


class StatusMetadataTests(Base):
    """`GET /api/subscriptions` 的 channels 状态要能支撑「显示来源内核 / 节点数 / 最近更新」。"""

    def test_status_reports_sources_missing_and_updated_at(self):
        self.four_kernels()
        st = sub_content.dump_status()["mihomo-all"]
        self.assertTrue(st["available"])
        self.assertEqual(st["sources"], ["xray", "mihomo", "sing-box", "hysteria2"])
        self.assertEqual(st["missing_kernels"], [])
        self.assertEqual(st["count"], 6)
        self.assertGreater(st["updated_at"] or 0, 0,
                           "updated_at 应是产物文件 mtime，不是 0")

    def test_partial_status_lists_missing_kernels(self):
        self.roots()
        self.write("xray/out/xray-client-01.yaml", XRAY_YAML)
        st = sub_content.dump_status()["mihomo-all"]
        self.assertTrue(st["available"])
        self.assertEqual(st["sources"], ["xray"])
        self.assertEqual(st["missing_kernels"], ["mihomo", "sing-box", "hysteria2"])


if __name__ == "__main__":
    unittest.main()
