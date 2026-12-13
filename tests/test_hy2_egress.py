"""HY2「出站与分流」的展示模型（`pcc.hy2.shunt_display`）+ 出站协议调研结论的回归测试。

用户的原话有两层：
  1. "出口那一块，我们没有添加出口的东西。这个内核支持什么协议出口？"
  2. "我 gpt.com 想从指定节点出口出来，有没有方法？最好能直观看见。"

所以这里钉四件事：
  * **四种 fixture**（无出站 / 有 socks5 / 有 http 认证 / 有域名规则）都被收敛成
    前端能直接画的结构，且结论严格照抄内核语义（第一条命中；都不命中走出站第一项）；
  * **协议能力清单**：只有 direct / socks5 / http，明确没有 VMess/VLESS/Trojan/…
    （数据来源是 `hy2-panel-b.sh:2999-3000 / 3054-3105` 与 `FEATURES.zh.md §3.16`，
    测试也直接去内核源码里核对同一批事实，避免"文档写一套、代码另一套"）；
  * **写入口如实不可用**：`write.available == False`，并给出内核侧缺什么；
  * 调研结论**落进了文档**（`docs/engineering-knowledge/cores/hysteria2.md`）。

数据全部是写死的字典型 fixture（形状与 `kctl server shunt show --json` 一致），
不依赖本机是否装了 hysteria2，也不执行任何内核脚本。
"""
from __future__ import annotations

import json
import os
import re
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))

def _kernel_root() -> str:
    """hysteria2 内核源码树的位置（**不许再写死某台机器的绝对路径**）。

    顺序：① `PCC_KERNEL_PROJECTS` / `KERNEL_PROJECTS`（容器跑法显式给的）；
    ② 与仓库相邻的 `kernel-projects/`（容器里 `/ws/pcc` 与 `/ws/kernel-projects` 同级，
    开发机是 `<workspace>/pcc/proxy-control-center` 与 `<workspace>/kernel-projects`）。
    都找不到 → 空串，用例按"内核仓库不在本机"跳过（原语义）。
    """
    cands: list[str] = []
    for key in ("PCC_KERNEL_PROJECTS", "KERNEL_PROJECTS"):
        val = os.environ.get(key)
        if val:
            cands.append(os.path.join(val, "hysteria2-core"))
    here = os.path.dirname(ROOT)                     # …/pcc
    for up in (here, os.path.dirname(here), os.path.dirname(os.path.dirname(here))):
        cands.append(os.path.join(up, "kernel-projects", "hysteria2-core"))
    for cand in cands:
        if os.path.isdir(cand):
            return cand
    return ""


KERNEL_ROOT = _kernel_root()
KERNEL_PANEL = os.path.join(KERNEL_ROOT, "hy2-panel-b.sh") if KERNEL_ROOT else ""
KERNEL_KCTL = os.path.join(KERNEL_ROOT, "kctl.sh") if KERNEL_ROOT else ""
KERNEL_FEATURES = (os.path.join(KERNEL_ROOT, "docs", "FEATURES.zh.md")
                   if KERNEL_ROOT else "")
PCC_DOC = os.path.join(ROOT, "docs", "engineering-knowledge", "cores", "hysteria2.md")

CJK = re.compile(r"[\u4e00-\u9fff]")

# ---------------------------------------------------------------- fixtures
#: ① 一个还没有任何出站/规则的节点（mode=direct，全直连）
SHUNT_NO_OUTBOUND = {
    "name": "default", "file": "/etc/hysteria/config.yaml", "listen": ":443",
    "mode": "direct", "shunted": False,
    "acl": {"present": False, "syntax": "none", "count": 0, "rules": []},
    "outbounds": {"present": False, "count": 0, "default": "", "items": []},
    "note": "ACL 规则自上而下命中第一条",
}

#: ② 一个 socks5 出站（带账号密码）
SHUNT_SOCKS5 = {
    "name": "default", "file": "/etc/hysteria/config.yaml", "listen": ":443",
    "mode": "outbounds", "shunted": True,
    "acl": {"present": False, "syntax": "none", "count": 0, "rules": []},
    "outbounds": {"present": True, "count": 1, "default": "socks01",
                  "items": [{"name": "socks01", "type": "socks5",
                             "addr": "127.0.0.1:33934", "url": "",
                             "has_username": True, "has_password": True}]},
    "note": "ACL 规则自上而下命中第一条",
}

#: ③ 一个 http 出站（账号密码写在 url 里，kctl 已脱敏成 ***@）
SHUNT_HTTP = {
    "name": "tokyo", "file": "/etc/hysteria/tokyo.yaml", "listen": ":8443",
    "mode": "outbounds", "shunted": True,
    "acl": {"present": False, "syntax": "none", "count": 0, "rules": []},
    "outbounds": {"present": True, "count": 1, "default": "http01",
                  "items": [{"name": "http01", "type": "http", "addr": "",
                             "url": "http://***@1.2.3.4:8080",
                             "has_username": True, "has_password": True}]},
    "note": "ACL 规则自上而下命中第一条",
}

#: ④ 域名规则 + 内置出口 + 一个"出口名写错"的规则（内核校验不出来，重启才炸）
SHUNT_DOMAIN_RULES = {
    "name": "default", "file": "/etc/hysteria/config.yaml", "listen": ":443",
    "mode": "acl+outbounds", "shunted": True,
    "acl": {"present": True, "syntax": "inline", "count": 4,
            "rules": ["reject(geoip:cn)",
                      "socks01(suffix:gpt.com)",
                      "socks99(suffix:example.com)",
                      "direct(all)"],
            "file": "", "rules_file": ""},
    "outbounds": {"present": True, "count": 1, "default": "socks01",
                  "items": [{"name": "socks01", "type": "socks5",
                             "addr": "127.0.0.1:33934", "url": "",
                             "has_username": False, "has_password": False}]},
    "note": "ACL 规则自上而下命中第一条; 都不命中时走 outbounds 第一项(default)",
}


def _read(path: str) -> str:
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def aggregated(raw: dict) -> dict:
    """走一遍真实链路：kctl 原始 JSON → `_norm_shunt` 收敛 → `shunt_display` 展示模型。

    直接喂原始 kctl 形状（而不是自己编一份归一化结果），这样测试同时钉住两段聚合。
    """
    from pcc import hy2
    norm, _missing = hy2._norm_shunt(raw, raw.get("name", ""))
    return hy2.shunt_display(norm)


class NoOutboundTest(unittest.TestCase):
    """① 没有出站：不是"空表格"，要有明确空态 + "只有 socks5/http"的说明。"""

    def setUp(self):
        from pcc import hy2
        self.m = aggregated(SHUNT_NO_OUTBOUND)

    def test_empty_state_is_explicit(self):
        self.assertTrue(self.m["available"])
        self.assertTrue(self.m["empty"])
        self.assertEqual(self.m["counts"], {"outbounds": 0, "rules": 0})
        self.assertEqual(self.m["default_kind"], "direct")
        self.assertEqual(self.m["default_outbound"], "")
        # 空态文案是中文、说清"全直连"以及"只能加 socks5 / http"
        self.assertTrue(CJK.search(self.m["empty_reason"]), self.m["empty_reason"])
        self.assertIn("直连", self.m["empty_reason"])
        self.assertIn("socks5", self.m["empty_reason"])
        self.assertIn("http", self.m["empty_reason"])

    def test_capabilities_are_always_exposed(self):
        """没有出站时也要能回答"这个内核支持什么出口"（用户就是在这时问的）。"""
        self.assertEqual(self.m["supported_types"], ["direct", "socks5", "http"])
        self.assertEqual(self.m["writable_types"], ["socks5", "http"])
        self.assertIn("VMess", self.m["capability_note"])
        self.assertIn("socks5", self.m["capability_note"])

    def test_reading_nothing_is_not_reported_as_empty(self):
        """读不到 ≠ 没有出站：`available=False` 时不许被判成"空态"。"""
        from pcc import hy2
        m = hy2.shunt_display({"available": False, "reason": "读不到节点 default 的分流：UNSUPPORTED"})
        self.assertFalse(m["available"])
        self.assertFalse(m["empty"])
        self.assertIn("读不到", m["unavailable_reason"])


class Socks5Test(unittest.TestCase):
    """② 有 socks5 出站：第一项 = 默认出口；只报"有没有凭据"。"""

    def setUp(self):
        from pcc import hy2
        self.m = aggregated(SHUNT_SOCKS5)

    def test_outbound_row(self):
        self.assertFalse(self.m["empty"])
        self.assertEqual(self.m["default_outbound"], "socks01")
        self.assertEqual(self.m["default_kind"], "outbound")
        row = self.m["outbounds"][0]
        self.assertEqual(row["type"], "socks5")
        self.assertEqual(row["addr"], "127.0.0.1:33934")
        self.assertTrue(row["is_default"])
        self.assertTrue(row["supported"])
        self.assertTrue(row["has_credentials"])
        self.assertIn("SOCKS5", row["type_label"])

    def test_secrets_are_not_echoed(self):
        blob = json.dumps(self.m, ensure_ascii=False)
        self.assertNotIn('"password":', blob)
        self.assertNotIn('"username":', blob)
        self.assertNotIn("33934@", blob)


class HttpOutboundTest(unittest.TestCase):
    """③ http 出站：账号密码写在 url 里，只能看到"有没有"，看不到明文。"""

    def setUp(self):
        from pcc import hy2
        self.m = aggregated(SHUNT_HTTP)

    def test_credentials_flag_without_plaintext(self):
        row = self.m["outbounds"][0]
        self.assertEqual(row["type"], "http")
        self.assertTrue(row["has_username"])
        self.assertTrue(row["has_password"])
        self.assertEqual(row["addr"], "http://***@1.2.3.4:8080")
        self.assertIsNone(re.search(r"//[^*/]*:[^*/]*@", row["addr"]),
                          "url 里看起来还有明文 user:pass")
        self.assertIn("不支持 UDP", row["type_label"])

    def test_http_outbound_without_auth_is_reported_as_such(self):
        from pcc import hy2
        data = json.loads(json.dumps(SHUNT_HTTP))
        data["outbounds"]["items"][0].update(
            {"url": "http://1.2.3.4:8080", "has_username": False, "has_password": False})
        row = aggregated(data)["outbounds"][0]
        self.assertFalse(row["has_credentials"])
        self.assertEqual(row["addr"], "http://1.2.3.4:8080")


class DomainRuleTest(unittest.TestCase):
    """④ 域名规则：条件 → 出口，并标出内置出口 / 清单里没有的出口名。"""

    def setUp(self):
        from pcc import hy2
        self.m = aggregated(SHUNT_DOMAIN_RULES)
        self.by_raw = {r["raw"]: r for r in self.m["rules"]}

    def test_rule_order_and_mapping(self):
        self.assertEqual([r["index"] for r in self.m["rules"]], [1, 2, 3, 4])
        self.assertEqual([r["raw"] for r in self.m["rules"]], SHUNT_DOMAIN_RULES["acl"]["rules"])

    def test_domain_rule_is_classified_as_domain(self):
        r = self.by_raw["socks01(suffix:gpt.com)"]
        self.assertEqual(r["outbound"], "socks01")
        self.assertEqual(r["match"], "suffix:gpt.com")
        self.assertEqual(r["kind"], "domain")
        self.assertEqual(r["kind_label"], "域名")
        self.assertFalse(r["malformed"])
        self.assertTrue(r["outbound_in_list"])

    def test_geoip_and_all_rules(self):
        geo = self.by_raw["reject(geoip:cn)"]
        self.assertEqual(geo["kind"], "ip")
        self.assertTrue(geo["outbound_builtin"])
        allr = self.by_raw["direct(all)"]
        self.assertEqual(allr["kind"], "all")
        self.assertTrue(allr["outbound_builtin"])

    def test_unknown_outbound_name_is_flagged(self):
        """出口名写错是内核校验**不出来**的问题，界面必须报警而不是静默。"""
        r = self.by_raw["socks99(suffix:example.com)"]
        self.assertTrue(r["outbound_in_list"] is False)
        self.assertFalse(r["outbound_builtin"])

    def test_malformed_rule_is_kept_verbatim(self):
        from pcc import hy2
        data = json.loads(json.dumps(SHUNT_DOMAIN_RULES))
        data["acl"]["rules"].append("这不是一条规则")
        r = aggregated(data)["rules"][-1]
        self.assertTrue(r["malformed"])
        self.assertEqual(r["raw"], "这不是一条规则")
        self.assertEqual(r["outbound"], "")


class WriteIsNotAvailableTest(unittest.TestCase):
    """写入口第一期不做，但必须**如实说明为什么**、以及内核侧缺什么。"""

    def test_write_block_is_honest(self):
        from pcc import hy2
        w = aggregated(SHUNT_SOCKS5)["write"]
        self.assertFalse(w["available"])
        self.assertTrue(CJK.search(w["reason"]), w["reason"])
        self.assertIn("实测" if False else "kctl", w["reason"])
        self.assertIn("shunt_add_outbound", w["reason"])
        self.assertGreaterEqual(len(w["blocked_by"]), 2)
        # 一句话说清内核侧要补什么
        self.assertIn("kctl server shunt", w["kernel_requirement"])
        self.assertIn("add-outbound", w["kernel_requirement"])


class KernelEvidenceTest(unittest.TestCase):
    """调研结论不能只写在 PCC 里：直接去内核源码核对同一批事实。"""

    def test_panel_only_writes_socks5_and_http_outbounds(self):
        if not os.path.isfile(KERNEL_PANEL):
            self.skipTest("内核仓库不在本机")
        src = _read(KERNEL_PANEL)
        # 菜单里只有这两条写入口
        self.assertIn('2) shunt_add_outbound "$nf" socks5 ;;', src)
        self.assertIn('3) shunt_add_outbound "$nf" http ;;', src)
        # 注释里的官方出站清单
        self.assertIn("出站类型: direct / socks5 / http", src)
        # 没有 VMess/VLESS/Trojan 出站的写法（YAML 里不会出现这些 type:）
        for bad in ("vmess", "vless", "trojan", "shadowsocks"):
            self.assertNotRegex(src.lower(), rf"type:\s*{bad}")

    def test_features_doc_says_the_same_thing(self):
        if not os.path.isfile(KERNEL_FEATURES):
            self.skipTest("内核仓库不在本机")
        src = _read(KERNEL_FEATURES)
        self.assertIn("`socks5`", src)
        self.assertIn("`http`", src)
        self.assertIn("没有 HY2 原生出站", src)

    def test_kctl_has_no_shunt_write_command(self):
        if not os.path.isfile(KERNEL_KCTL):
            self.skipTest("内核仓库不在本机")
        src = _read(KERNEL_KCTL)
        self.assertIn("server shunt show", src)
        # 只有 show：写操作明确回 INVALID_ARGUMENT
        self.assertNotIn("shunt add-outbound", src)
        self.assertIn("未知操作: server shunt $op", src)

    def test_capability_constants_match_the_kernel(self):
        from pcc import hy2
        self.assertEqual(hy2.SHUNT_OUTBOUND_TYPES, ("direct", "socks5", "http"))
        self.assertEqual(hy2.SHUNT_WRITABLE_TYPES, ("socks5", "http"))
        for bad in ("vmess", "vless", "trojan", "shadowsocks", "hysteria2"):
            self.assertIn(bad, hy2.SHUNT_UNSUPPORTED_TYPES)


class DocTest(unittest.TestCase):
    """调研结论必须落进 PCC 自己的技术档案（用户要求"先写进文档"）。"""

    def setUp(self):
        self.src = _read(PCC_DOC)

    def _has(self, needle: str) -> bool:
        """断言消息里**不塞整篇文档**（失败时否则刷屏几百行）。"""
        return needle in self.src

    def test_doc_has_a_shunt_outbound_section(self):
        self.assertTrue(self._has("## 15. 出站（outbounds）"), "档案里没有「出站」这一节")
        self.assertTrue(self._has("socks5") and self._has("http"), "档案没写支持哪两种出站")
        self.assertTrue(self._has("不支持什么"), "档案没写「不支持什么」")

    def test_doc_states_supported_and_unsupported(self):
        self.assertTrue(self._has("VMess"), "没写不支持 VMess")
        self.assertTrue(self._has("VLESS"), "没写不支持 VLESS")
        self.assertTrue(self._has("Trojan"), "没写不支持 Trojan")
        self.assertTrue(self._has("没有 HY2 原生出站") or self._has("链式出站"),
                        "没写「没有 HY2 原生出站」")
        # 取证必须写清文件与行号，不是"我记得"
        self.assertTrue(self._has("hy2-panel-b.sh"), "没有代码出处")
        self.assertTrue(self._has("3054"), "没有行号")

    def test_doc_explains_why_the_web_has_no_write_entry(self):
        self.assertTrue(self._has("shunt_add_outbound"), "没给写入口的技术原因")
        self.assertTrue(self._has("kctl"), "没提 kctl 没有写命令")
        self.assertTrue(self._has("一个域名想走指定出口"), "没回答「分域名走指定出口」")
        self.assertTrue(self._has("add-outbound"), "没写内核侧需要补什么")


class OverviewIntegrationTest(unittest.TestCase):
    """`collect()` 里必须真的挂上 egress（前端只读它，不自己解析）。"""

    def test_collect_exposes_egress_even_without_kctl(self):
        from pcc import hy2
        view = hy2.collect(role="server", node="default")
        self.assertIn("egress", view)
        eg = view["egress"]
        self.assertIn("outbounds", eg)
        self.assertIn("rules", eg)
        self.assertFalse(eg["write"]["available"])
        self.assertEqual(eg["supported_types"], ["direct", "socks5", "http"])

    def test_display_model_survives_a_garbage_shunt_payload(self):
        from pcc import hy2
        m = hy2.shunt_display({"available": True, "outbounds": "不是列表", "rules": None})
        self.assertEqual(m["outbounds"], [])
        self.assertEqual(m["rules"], [])
        self.assertTrue(m["empty"])


if __name__ == "__main__":
    unittest.main()
