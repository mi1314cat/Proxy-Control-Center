"""订阅端点对齐行业标准（UA 自适应单端点 + 五个标准订阅头）。

验收依据是 ``docs/30-subscription-endpoints.md`` 的「行为矩阵」。这里锁定的行为：

  * ``GET /sub/{token}`` 带**可识别 UA** → 直接下发该客户端能导入的配置
    （clash 系 → YAML，sing-box 系 → JSON，v2ray/xray 系 → URI 列表）；
  * UA 识别不出来（浏览器 / curl / 空 UA）→ 仍然返回清单 manifest JSON（老行为不回归）；
  * 认出了客户端但本次订阅没有它能吃的通道 → 退回 manifest JSON，绝不硬塞格式；
  * 五个标准头只在**有真值**时出现（``Subscription-Userinfo`` 缺数据时整条不出，
    绝不填 0）；``Profile-Title`` 非 ASCII 走 ``base64:``；
  * 鉴权口径不变：通道仍要 ticket，HEAD 仍只校验不扣额度，``Cache-Control: no-store`` 仍在。

所有地址一律示例值（``example.com`` / ``198.51.100.10``），泄漏门禁必须通过。
"""
from __future__ import annotations

import base64
import json
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))

try:                                  # mihomo 聚合通道要解析/生成 YAML
    import yaml  # noqa: E402
except ImportError:                   # pragma: no cover
    yaml = None                       # type: ignore[assignment]

from pcc import sub_content  # noqa: E402

ENV_KEYS = ("PCC_CONTENT_XRAY_DIR", "PCC_CONTENT_MIHOMO_DIR",
            "PCC_CONTENT_SING_BOX_DIR", "PCC_CONTENT_HYSTERIA2_NODES")

#: 测试里统一的对外地址（绝对 URL，顺带让 ``resolve_public_base`` 不去探测本机网卡）
PUBLIC_BASE = "https://cc.example.com"

#: 明文可读、非 ASCII 的订阅名（验证 base64 分支）
CJK_LABEL = "我的订阅"

# ---------------------------------------------------------------- 假产物
XRAY_SHARE = (
    "vless://11111111-1111-1111-1111-111111111111@198.51.100.10:443"
    "?encryption=none&security=reality&sni=example.com&type=tcp#xray-vless\n"
)

MIHOMO_CLIENT = """proxies:
  - name: mi-vmess
    type: vmess
    server: 198.51.100.10
    port: 443
    uuid: 22222222-2222-2222-2222-222222222222
    alterId: 0
    cipher: auto
"""

SINGBOX_CLIENT = json.dumps({
    "outbounds": [
        {"type": "vmess", "tag": "sb-vmess", "server": "198.51.100.10",
         "server_port": 443, "uuid": "33333333-3333-3333-3333-333333333333"},
    ]
}, ensure_ascii=False, indent=2)

#: 浏览器 UA（识别不出来 → 必须走 manifest 老路径）
#: 浏览器版本号故意不写满四段数字：那种写法会被泄漏门禁当成公网 IPv4 命中（历史踩坑）。
BROWSER_UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/120 Safari/537.36")


class Base(unittest.TestCase):
    """公共夹具：临时候选目录 + 临时 DB + 真实 Router/App。"""

    def setUp(self):
        from pcc.config import CONFIG

        self.tmp = tempfile.mkdtemp(prefix="pcc-sub-ua-")
        self._env_backup = {k: os.environ.pop(k, None) for k in ENV_KEYS}
        self._cfg_backup = {"base_path": CONFIG.base_path,
                            "public_base_url": CONFIG.public_base_url}
        # 固定对外地址：headers 里的 Profile-Web-Page-Url 不依赖本机网卡探测
        CONFIG.public_base_url = PUBLIC_BASE
        sub_content._cache.clear()

    def tearDown(self):
        from pcc.config import CONFIG

        sub_content._cache.clear()
        for key, val in self._env_backup.items():
            if val is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = val
        for key, val in self._cfg_backup.items():
            setattr(CONFIG, key, val)
        # 清掉临时目录（本目录由本测试自己创建，删的是自己）
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    # ---- 造产物 ------------------------------------------------------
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

    def kernels(self):
        """造出 xray / mihomo / sing-box 三份**可下发**的产物。"""
        self.roots()
        self.write("xray/out/share-01.txt", XRAY_SHARE)
        self.write("mihomo/out/m_client-01.yaml", MIHOMO_CLIENT)
        self.write("sing-box/out/sb_client-all.json", SINGBOX_CLIENT)

    # ---- 装配 App ----------------------------------------------------
    def app(self, usage_provider=None):
        from pcc import api_sub, web
        from pcc.db import Database
        from pcc.subscriptions import SubscriptionManager

        db = Database(os.path.join(self.tmp, "pcc.db"))
        db.init()
        mgr = SubscriptionManager(db, sub_content.content_for,
                                  usage_provider=usage_provider)

        class _Ctx:
            pass

        ctx = _Ctx()
        ctx.db = db
        ctx.subscriptions = mgr
        router = web.Router()
        api_sub.register(router, ctx)
        return web.App(router, None, ws_routes=[]), mgr, db

    # ---- 断言小工具 --------------------------------------------------
    @staticmethod
    def body_text(resp) -> str:
        body = resp.body
        return body.decode() if isinstance(body, bytes) else str(body)

    @staticmethod
    def body_json(resp):
        body = resp.body
        if isinstance(body, (dict, list)):     # App.handle 层还没序列化
            return body
        return json.loads(body.decode() if isinstance(body, bytes) else body)

    @staticmethod
    def header_map(resp) -> dict[str, str]:
        return {k.lower(): v for k, v in (resp.headers or [])}


def _mk_req(path, *, ua=None, method="GET", authorization=""):
    """独立构造 Request（不依赖某个 app 实例）。"""
    from pcc import web

    req = web.Request()
    req.method = method
    req.path = path
    req.raw_path = path
    req.client_ip = "198.51.100.10"
    req.ctx = {}
    if ua is not None:
        req.headers["user-agent"] = ua
    if authorization:
        req.headers["authorization"] = authorization
    return req


class UaDispatchTests(Base):
    """UA 自适应：同一路径按客户端下发不同格式；识别不出来保持 manifest。"""

    def test_clash_ua_gets_yaml(self):
        self.kernels()
        app, mgr, _db = self.app()
        sub = mgr.create(label="clash-user", kernels=["mihomo"])

        resp = app.handle(_mk_req(f"/sub/{sub['token']}",
                                  ua="ClashMetaForAndroid/2.11.5.Meta"))
        self.assertEqual(resp.status, 200)
        self.assertTrue(str(resp.content_type).startswith("text/yaml"), resp.content_type)
        text = self.body_text(resp)
        self.assertIn("proxies:", text)
        self.assertEqual(self.header_map(resp)["x-pcc-channel"], "mihomo")
        # 不是清单：manifest 里一定有 sync_ticket 字段
        self.assertNotIn("sync_ticket", text)

    def test_mihomo_ua_gets_yaml(self):
        self.kernels()
        app, mgr, _db = self.app()
        sub = mgr.create(label="mihomo-user", kernels=["mihomo"])
        resp = app.handle(_mk_req(f"/sub/{sub['token']}", ua="mihomo/1.19.0"))
        self.assertEqual(resp.status, 200)
        self.assertTrue(str(resp.content_type).startswith("text/yaml"))

    @unittest.skipUnless(yaml is not None, "缺 PyYAML：聚合通道要解析/生成 YAML")
    def test_clash_ua_prefers_full_aggregate_config(self):
        """clash 系优先拿**完整**配置（proxies + proxy-groups + rules）。"""
        self.kernels()
        app, mgr, _db = self.app()
        sub = mgr.create(label="clash-agg", kernels=["mihomo", "mihomo-all"])

        resp = app.handle(_mk_req(f"/sub/{sub['token']}", ua="mihomo/1.19.0"))
        self.assertEqual(resp.status, 200)
        self.assertEqual(self.header_map(resp)["x-pcc-channel"], "mihomo-all")
        doc = yaml.safe_load(self.body_text(resp))
        self.assertIn("proxy-groups", doc, "聚合通道是完整配置，不是 proxies 片段")
        self.assertIn("rules", doc)

    def test_singbox_ua_gets_json(self):
        self.kernels()
        app, mgr, _db = self.app()
        for ua in ("SFA/1.11.0 (sing-box 1.11.0)", "sing-box 1.11.0", "NekoBox/1.3.2"):
            with self.subTest(ua=ua):
                sub = mgr.create(label="sb-user", kernels=["sing-box"])
                resp = app.handle(_mk_req(f"/sub/{sub['token']}", ua=ua))
                self.assertEqual(resp.status, 200)
                self.assertTrue(str(resp.content_type).startswith("application/json"),
                                resp.content_type)
                doc = self.body_json(resp)
                self.assertIn("outbounds", doc)
                self.assertEqual(self.header_map(resp)["x-pcc-channel"], "sing-box")

    def test_v2ray_ua_gets_uri_list(self):
        self.kernels()
        app, mgr, _db = self.app()
        for ua in ("v2rayNG/1.9.16", "v2rayN/6.42", "Shadowrocket/2.2.29",
                   "NekoRay/2.0.1", "xray/1.8.24"):
            with self.subTest(ua=ua):
                sub = mgr.create(label="uri-user", kernels=["xray"])
                resp = app.handle(_mk_req(f"/sub/{sub['token']}", ua=ua))
                self.assertEqual(resp.status, 200)
                self.assertTrue(str(resp.content_type).startswith("text/plain"),
                                resp.content_type)
                self.assertIn("vless://", self.body_text(resp))

    def test_browser_ua_keeps_manifest(self):
        """浏览器点开订阅链接：必须还是那份清单 JSON（老行为不回归）。"""
        self.kernels()
        app, mgr, _db = self.app()
        sub = mgr.create(label="browser", kernels=["xray", "mihomo"])

        resp = app.handle(_mk_req(f"/sub/{sub['token']}", ua=BROWSER_UA))
        self.assertEqual(resp.status, 200)
        self.assertTrue(str(resp.content_type).startswith("application/json"))
        doc = self.body_json(resp)
        self.assertIn("sync_ticket", doc)
        self.assertEqual([k["id"] for k in doc["kernels"]], ["xray", "mihomo"])
        self.assertTrue(doc["kernels"][0]["url"].endswith(f"/sub/{sub['token']}/xray"))
        self.assertNotIn("x-pcc-channel", self.header_map(resp))

    def test_curl_and_empty_ua_keep_manifest(self):
        self.kernels()
        app, mgr, _db = self.app()
        for ua in ("curl/8.5.0", "", "python-requests/2.31.0"):
            with self.subTest(ua=ua):
                sub = mgr.create(label="script", kernels=["xray"])
                resp = app.handle(_mk_req(f"/sub/{sub['token']}", ua=ua))
                self.assertEqual(resp.status, 200)
                doc = self.body_json(resp)
                self.assertIn("sync_ticket", doc)

    def test_no_ua_header_at_all_keeps_manifest(self):
        self.kernels()
        app, mgr, _db = self.app()
        sub = mgr.create(label="no-ua", kernels=["xray"])
        resp = app.handle(_mk_req(f"/sub/{sub['token']}"))
        self.assertIn("sync_ticket", self.body_json(resp))

    def test_recognized_ua_without_matching_channel_falls_back_to_manifest(self):
        """clash UA 但订阅只有 xray → 不硬塞 URI 列表，退回清单。"""
        self.kernels()
        app, mgr, _db = self.app()
        sub = mgr.create(label="xray-only", kernels=["xray"])

        resp = app.handle(_mk_req(f"/sub/{sub['token']}",
                                  ua="ClashMetaForAndroid/2.11.5.Meta"))
        self.assertEqual(resp.status, 200)
        self.assertIn("sync_ticket", self.body_json(resp))
        self.assertNotIn("x-pcc-channel", self.header_map(resp))

    def test_recognized_ua_with_unavailable_channel_falls_back_to_manifest(self):
        """订阅只有聚合通道、但四核都没产物 → 通道 503，退回清单而不是报错。"""
        self.roots()                      # 目录在，产物为空
        app, mgr, _db = self.app()
        sub = mgr.create(label="agg-empty", kernels=["mihomo-all"])

        resp = app.handle(_mk_req(f"/sub/{sub['token']}", ua="mihomo/1.19.0"))
        self.assertEqual(resp.status, 200)
        self.assertIn("sync_ticket", self.body_json(resp))

    def test_ua_table_is_the_single_source(self):
        """映射表本身：通道名必须都是真实通道，关键词必须小写（避免漏匹配）。"""
        from pcc import api_sub

        self.assertTrue(api_sub.UA_CHANNEL_TABLE, "UA 表不许为空")
        for tokens, channels in api_sub.UA_CHANNEL_TABLE:
            for tok in tokens:
                self.assertEqual(tok, tok.lower(), f"关键词必须小写: {tok}")
            for chan in channels:
                self.assertIn(chan, api_sub.CHANNELS, f"表里出现未知通道: {chan}")

    def test_ua_channels_priority_and_filtering(self):
        from pcc import api_sub

        uc = api_sub._ua_channels
        self.assertEqual(uc("ClashMetaForAndroid/2.11", ["mihomo", "mihomo-all"]),
                         ["mihomo-all", "mihomo"])
        self.assertEqual(uc("mihomo/1.19.0", ["mihomo"]), ["mihomo"])
        self.assertEqual(uc("Hiddify/2.5.7", ["xray", "sing-box"]), ["sing-box", "xray"])
        self.assertEqual(uc("v2rayNG/1.9.16", ["xray", "mihomo"]), ["xray"])
        self.assertEqual(uc(BROWSER_UA, ["xray", "mihomo"]), [])
        self.assertEqual(uc("", ["xray"]), [])
        # 认出了客户端但这套订阅没有它能吃的通道 → 空
        self.assertEqual(uc("ClashMetaForAndroid/2.11", ["xray"]), [])


class HeaderTests(Base):
    """五个标准订阅头：值从哪来、缺数据时不出头。"""

    def _expire(self, mgr, token) -> float:
        sub = mgr.resolve(token)
        return float(sub["ttl_expires_at"])

    def test_five_headers_with_real_data(self):
        self.kernels()
        usage = {"upload": 1000, "download": 2000, "total": 10000, "expire": 1893456000}
        app, mgr, _db = self.app(usage_provider=lambda _sub: dict(usage))
        sub = mgr.create(label="PCC Test", kernels=["mihomo"])

        resp = app.handle(_mk_req(f"/sub/{sub['token']}", ua="mihomo/1.19.0"))
        headers = self.header_map(resp)
        self.assertEqual(headers["subscription-userinfo"],
                         "upload=1000; download=2000; total=10000; expire=1893456000")
        self.assertEqual(headers["profile-title"], "PCC Test")
        self.assertEqual(headers["profile-update-interval"], "12")
        self.assertEqual(headers["profile-web-page-url"], PUBLIC_BASE)
        self.assertEqual(headers["support-url"],
                         "https://github.com/mi1314cat/Proxy-Control-Center")

    def test_userinfo_absent_when_no_data_instead_of_zero(self):
        self.kernels()
        app, mgr, _db = self.app()
        sub = mgr.create(label="no-usage", kernels=["mihomo"])   # 无 ttl、无 usage_provider

        resp = app.handle(_mk_req(f"/sub/{sub['token']}", ua="mihomo/1.19.0"))
        headers = self.header_map(resp)
        self.assertNotIn("subscription-userinfo", headers,
                         "没有真实数据就必须整条不发，填 0 会被客户端读成'已用 0/已耗尽'")

    def test_userinfo_expire_only_from_ttl(self):
        """只有 expire 有真值时就只发 expire，不补 upload/download/total。"""
        self.kernels()
        app, mgr, _db = self.app()
        sub = mgr.create(label="ttl-only", kernels=["mihomo"], ttl_seconds=3600)
        self.assertIsNotNone(self._expire(mgr, sub["token"]))

        resp = app.handle(_mk_req(f"/sub/{sub['token']}", ua="mihomo/1.19.0"))
        value = self.header_map(resp)["subscription-userinfo"]
        self.assertTrue(value.startswith("expire="), value)
        for absent in ("upload=", "download=", "total="):
            self.assertNotIn(absent, value)

    def test_profile_title_base64_for_non_ascii(self):
        self.kernels()
        app, mgr, _db = self.app()
        sub = mgr.create(label=CJK_LABEL, kernels=["mihomo"])

        resp = app.handle(_mk_req(f"/sub/{sub['token']}", ua="mihomo/1.19.0"))
        title = self.header_map(resp)["profile-title"]
        self.assertTrue(title.startswith("base64:"), title)
        decoded = base64.b64decode(title[len("base64:"):]).decode("utf-8")
        self.assertEqual(decoded, CJK_LABEL)

    def test_profile_title_ascii_stays_readable(self):
        self.kernels()
        app, mgr, _db = self.app()
        sub = mgr.create(label="PCC Test", kernels=["mihomo"])
        resp = app.handle(_mk_req(f"/sub/{sub['token']}", ua="mihomo/1.19.0"))
        self.assertEqual(self.header_map(resp)["profile-title"], "PCC Test")

    def test_headers_present_on_manifest_and_channel_too(self):
        """清单与通道响应用同一套头（客户端两种拉法都能读到用量）。"""
        self.kernels()
        app, mgr, _db = self.app(
            usage_provider=lambda _s: {"upload": 5, "download": 6, "total": 7})
        sub = mgr.create(label="both", kernels=["mihomo"])

        man = app.handle(_mk_req(f"/sub/{sub['token']}", ua=BROWSER_UA))
        hman = self.header_map(man)
        self.assertEqual(hman["subscription-userinfo"], "upload=5; download=6; total=7")
        self.assertEqual(hman["profile-update-interval"], "12")
        self.assertEqual(hman["support-url"],
                         "https://github.com/mi1314cat/Proxy-Control-Center")

        ticket = self.body_json(man)["sync_ticket"]
        chan = app.handle(_mk_req(f"/sub/{sub['token']}/mihomo",
                                  ua="mihomo/1.19.0",
                                  authorization=f"Bearer {ticket}"))
        hchan = self.header_map(chan)
        self.assertEqual(hchan["subscription-userinfo"], "upload=5; download=6; total=7")
        self.assertEqual(hchan["profile-title"], "both")

    def test_mount_prefix_kept_in_manifest_and_panel_url(self):
        """子路径挂载：清单地址带前缀，Profile-Web-Page-Url 也带前缀（不重复拼）。"""
        from pcc.config import CONFIG

        self.kernels()
        CONFIG.base_path = "/pcc"          # mount_path 是只读 property，真源是 base_path
        app, mgr, _db = self.app()
        sub = mgr.create(label="mounted", kernels=["mihomo"])

        resp = app.handle(_mk_req(f"/sub/{sub['token']}", ua=BROWSER_UA))
        doc = self.body_json(resp)
        self.assertTrue(doc["kernels"][0]["url"].startswith("/pcc/sub/"),
                        doc["kernels"][0]["url"])
        self.assertEqual(self.header_map(resp)["profile-web-page-url"],
                         PUBLIC_BASE + "/pcc")


class CompatibilityTests(Base):
    """鉴权 / HEAD / 缓存头 / 额度：改造前后必须一致。"""

    def test_head_ok_without_content_and_without_charging(self):
        self.kernels()
        app, mgr, db = self.app()
        sub = mgr.create(label="head", kernels=["mihomo"])

        resp = app.handle(_mk_req(f"/sub/{sub['token']}",
                                  ua="mihomo/1.19.0", method="HEAD"))
        self.assertEqual(resp.status, 200)
        self.assertEqual(self.body_text(resp), "")
        self.assertEqual(self.header_map(resp)["cache-control"], "no-store")
        self.assertEqual(int(db.scalar("SELECT sync_count FROM subscriptions WHERE id=?",
                                       (sub["id"],)) or 0), 0)

    def test_cache_control_on_every_path(self):
        self.kernels()
        app, mgr, _db = self.app()
        sub = mgr.create(label="cc", kernels=["mihomo"])

        man = app.handle(_mk_req(f"/sub/{sub['token']}", ua=BROWSER_UA))
        self.assertEqual(self.header_map(man)["cache-control"], "no-store")
        direct = app.handle(_mk_req(f"/sub/{sub['token']}", ua="mihomo/1.19.0"))
        self.assertEqual(self.header_map(direct)["cache-control"], "no-store")

    def test_channel_still_requires_ticket(self):
        from pcc.util import ApiError

        self.kernels()
        app, mgr, _db = self.app()
        sub = mgr.create(label="ticket", kernels=["mihomo"])

        with self.assertRaises(ApiError) as ctx:
            app.handle(_mk_req(f"/sub/{sub['token']}/mihomo", ua="mihomo/1.19.0"))
        self.assertEqual(ctx.exception.status, 401)

    def test_channel_with_ticket_serves_yaml(self):
        self.kernels()
        app, mgr, _db = self.app()
        sub = mgr.create(label="ticket2", kernels=["mihomo"])

        man = self.body_json(app.handle(_mk_req(f"/sub/{sub['token']}", ua=BROWSER_UA)))
        resp = app.handle(_mk_req(f"/sub/{sub['token']}/mihomo",
                                  ua="mihomo/1.19.0",
                                  authorization=f"Bearer {man['sync_ticket']}"))
        self.assertEqual(resp.status, 200)
        self.assertIn("proxies:", self.body_text(resp))
        self.assertEqual(self.header_map(resp)["cache-control"], "no-store")

    def test_direct_mode_consumes_exactly_one_sync(self):
        """UA 直连也是"一次同步"：额度语义不变，第二次就 429。"""
        from pcc.util import ApiError

        self.kernels()
        app, mgr, db = self.app()
        sub = mgr.create(label="quota", kernels=["mihomo"], max_syncs=1)

        first = app.handle(_mk_req(f"/sub/{sub['token']}", ua="mihomo/1.19.0"))
        self.assertEqual(first.status, 200)
        self.assertEqual(int(db.scalar("SELECT sync_count FROM subscriptions WHERE id=?",
                                       (sub["id"],)) or 0), 1)

        with self.assertRaises(ApiError) as ctx:
            app.handle(_mk_req(f"/sub/{sub['token']}", ua="mihomo/1.19.0"))
        self.assertEqual(ctx.exception.status, 429)

    def test_invalid_token_404(self):
        from pcc.util import ApiError

        self.kernels()
        app, _mgr, _db = self.app()
        with self.assertRaises(ApiError) as ctx:
            app.handle(_mk_req("/sub/nope-token", ua="mihomo/1.19.0"))
        self.assertEqual(ctx.exception.status, 404)

    def test_revoked_sub_is_still_410(self):
        from pcc.util import ApiError

        self.kernels()
        app, mgr, _db = self.app()
        sub = mgr.create(label="revoked", kernels=["mihomo"])
        mgr.revoke(sub["id"])
        with self.assertRaises(ApiError) as ctx:
            app.handle(_mk_req(f"/sub/{sub['token']}", ua="mihomo/1.19.0"))
        self.assertEqual(ctx.exception.status, 410)


if __name__ == "__main__":
    unittest.main()
