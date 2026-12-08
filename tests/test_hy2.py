"""Hysteria2 只读聚合（`pcc.hy2`）与 `GET /api/client/hysteria2/overview` 的回归测试。

覆盖需求 B 要求的三条状态，外加"不伪造"与"不泄露"：
  1. **kctl 可用**：节点 / 中继 / 分流三块都解析出来，计数正确，凭据只报"有没有"。
  2. **kctl 不可用**（文件不存在 / 命令全 UNSUPPORTED）：`available=false` +
     明确 `reason`，绝不返回空列表假装"没有节点"。
  3. **部分字段缺失**（kctl 返回的数据缺 sni/unit/mappings）：`partial=true` +
     `partial_fields`，缺的留空，不编一个值出来。

数据全部来自临时目录里的**假 kctl.sh**（只输出写死的 JSON），
不依赖本机是否装了 hysteria2，也不执行任何内核脚本 —— 与本项目既有测试口径一致。
"""
from __future__ import annotations

import json
import os
import stat
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))

ENV_KCTL = "PCC_KERNEL_HYSTERIA2_KCTL"

NODES_OK = {
    "count": 2,
    "nodes": [
        {"name": "default", "file": "/etc/hysteria/config.yaml", "listen": ":443",
         "sni": "bing.com", "protocol": "hysteria2", "state": "active",
         "active": True, "unit": "hysteria-server.service"},
        {"name": "tokyo", "file": "/etc/hysteria/tokyo.yaml", "listen": ":8443",
         "sni": "example.org", "protocol": "hysteria2", "state": "inactive",
         "active": False, "unit": "hysteria-server@tokyo.service"},
    ],
}

RELAY_OK = {
    "install_dir": "/root/catmi/hy2",
    "relay": {"conf_file": "/root/catmi/hy2/relay.conf", "present": True, "count": 2,
              "mappings": [
                  {"index": 1, "line": 1, "proto": "tcp",
                   "listen": "127.0.0.1:8080", "remote": "10.0.0.6:80"},
                  {"index": 2, "line": 2, "proto": "udp",
                   "listen": "127.0.0.1:5353", "remote": "10.0.0.6:53"},
              ]},
    "server": {"file": "/root/catmi/hy2/relay-server.conf", "present": True,
               "source": "relay-server.conf", "addr": "203.0.113.7:443",
               "auth_set": True, "sni": "bing.com"},
    "client_config": {"file": "/root/catmi/hy2/client-relay.yaml", "present": True,
                      "tcp_forwarding": 1, "udp_forwarding": 1, "has_socks5": True},
    "service": {"unit": "hysteria-relayclient.service",
                "unit_file": "/etc/systemd/system/hysteria-relayclient.service",
                "unit_file_present": True, "active": "active", "enabled": "enabled"},
    "ready": True,
}

SHUNT_OK = {
    "name": "default",
    "file": "/etc/hysteria/config.yaml",
    "listen": ":443",
    "mode": "acl+outbounds",
    "shunted": True,
    "acl": {"present": True, "syntax": "inline", "count": 2,
            "rules": ["reject(geoip:cn)", "socks01(suffix:example.com)"],
            "file": "", "rules_file": ""},
    "outbounds": {"present": True, "count": 1, "default": "socks01",
                  "items": [{"name": "socks01", "type": "socks5",
                             "addr": "127.0.0.1:33934", "url": "",
                             "has_username": True, "has_password": True}]},
    "note": "ACL 规则自上而下命中第一条",
}


def _kctl_script() -> str:
    """一个**只**按 argv 输出写死 JSON 的假 kctl（不碰任何系统状态）。"""
    payload = {
        "server nodes": NODES_OK,
        "server relay list": RELAY_OK,
        "server shunt show --name default": SHUNT_OK,
    }
    branches = []
    for key, data in payload.items():
        doc = {"ok": True, "code": "OK", "message": "", "data": data,
               "meta": {"schema": 1, "project": "hysteria2"}}
        line = json.dumps(doc, ensure_ascii=False).replace("'", "'\\''")
        branches.append(f"  '{key}') printf '%s\\n' '{line}' ;;")
    body = "\n".join(branches)
    return f"""#!/bin/bash
# 假 kctl.sh：只用于 PCC 侧聚合测试，输出写死的 JSON
args=""
for a in "$@"; do
  case "$a" in
    --json) ;;
    *) args="${{args:+$args }}$a" ;;
  esac
done
key="${{args# }}"
case "$key" in
{body}
  *)
    printf '%s\\n' '{{"ok":false,"code":"INVALID_ARGUMENT","message":"unknown","data":null,"meta":{{"schema":1,"project":"hysteria2"}}}}'
    exit 2 ;;
esac
"""


def _set_role(value: str) -> str:
    from pcc.config import CONFIG
    old = CONFIG.role
    CONFIG.role = value
    return old


def _restore_role(old: str) -> None:
    from pcc.config import CONFIG
    CONFIG.role = old


class _KctlBase(unittest.TestCase):
    """临时目录 + 假 kctl；每个用例结束后清理环境变量。"""

    script: str = ""

    def setUp(self):
        from pcc import kernelcli
        self.tmp = tempfile.mkdtemp(prefix="pcc-hy2-")
        self.dir = os.path.join(self.tmp, "hy2")
        os.makedirs(self.dir, exist_ok=True)
        # 源码缓存也要隔离：kernelcli.find_kctl 现在会回退到
        # <PCC_SOURCE_CACHE>/hysteria2/kctl.sh（真机上 kctl.sh 就在这里）。
        # 不隔离的话"这台机器没有 kctl"的用例会在装了内核的机器上失败。
        self.old_cache = os.environ.get("PCC_SOURCE_CACHE")
        os.environ["PCC_SOURCE_CACHE"] = os.path.join(self.tmp, "cache")
        self.old_env = os.environ.get(ENV_KCTL)
        kernelcli.invalidate()
        if self.script:
            self.write_kctl(self.script)
        self.old_role = _set_role("server")

    def tearDown(self):
        from pcc import kernelcli
        _restore_role(self.old_role)
        kernelcli.invalidate()
        if getattr(self, "old_cache", None) is None:
            os.environ.pop("PCC_SOURCE_CACHE", None)
        else:
            os.environ["PCC_SOURCE_CACHE"] = self.old_cache
        if self.old_env is None:
            os.environ.pop(ENV_KCTL, None)
        else:
            os.environ[ENV_KCTL] = self.old_env

    def write_kctl(self, text: str) -> str:
        path = os.path.join(self.dir, "kctl.sh")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR | stat.S_IRUSR)
        os.environ[ENV_KCTL] = self.dir
        return path


class KctlAvailableTest(_KctlBase):
    """状态 1：kctl 可用，三块数据都解析出来。"""

    script = _kctl_script()

    def test_view_is_available(self):
        from pcc import hy2
        view = hy2.collect()
        self.assertTrue(view["available"], view)
        self.assertEqual(view["state"], "ok", view)
        self.assertFalse(view["partial"], view["partial_fields"])
        self.assertTrue(view["kctl"].endswith("kctl.sh"))

    def test_nodes_and_counts(self):
        from pcc import hy2
        view = hy2.collect()
        self.assertEqual([n["name"] for n in view["nodes"]], ["default", "tokyo"])
        self.assertEqual(view["nodes"][0]["listen"], ":443")
        self.assertEqual(view["nodes"][0]["sni"], "bing.com")
        self.assertTrue(view["nodes"][0]["active"])
        self.assertFalse(view["nodes"][1]["active"])
        self.assertEqual(view["nodes"][1]["unit"], "hysteria-server@tokyo.service")
        self.assertEqual(view["counts"], {"nodes": 2, "nodes_active": 1,
                                          # PCC 2.1：多一个"从未启动过"的计数
                                          # （「已停止」与「未启用」是两回事，徽标要用）
                                          "nodes_never_started": 1,
                                          "relay_mappings": 2})

    def test_relay_ready_and_files(self):
        from pcc import hy2
        relay = hy2.collect()["relay"]
        self.assertTrue(relay["available"])
        self.assertTrue(relay["ready"])
        self.assertEqual([m["proto"] for m in relay["mappings"]], ["tcp", "udp"])
        self.assertEqual(relay["mappings"][1]["remote"], "10.0.0.6:53")
        self.assertTrue(relay["files"]["relay_conf"]["present"])
        self.assertTrue(relay["files"]["unit"]["present"])
        self.assertEqual(relay["files"]["unit"]["active"], "active")
        self.assertEqual(relay["files"]["client_config"]["tcp_forwarding"], 1)

    def test_shunt_defaults_to_first_node(self):
        from pcc import hy2
        shunt = hy2.collect()["shunt"]
        self.assertTrue(shunt["available"], shunt)
        self.assertEqual(shunt["node"], "default")
        self.assertEqual(shunt["mode"], "acl+outbounds")
        self.assertEqual(shunt["acl_count"], 2)
        self.assertEqual(shunt["default_outbound"], "socks01")
        self.assertEqual(shunt["rules"][0], "reject(geoip:cn)")

    def test_explicit_node_is_used(self):
        from pcc import hy2
        # 假 kctl 只认 default，别名的请求会走 INVALID_ARGUMENT 分支：
        # 期望"如实报读不到"，而不是静默回退到 default 的结果。
        view = hy2.collect(node="tokyo")
        self.assertEqual(view["shunt"]["node"], "tokyo")
        self.assertFalse(view["shunt"]["available"])
        self.assertIn("读不到", view["shunt"]["reason"] or "")

    def test_credentials_are_never_echoed(self):
        from pcc import hy2
        view = hy2.collect()
        blob = json.dumps(view, ensure_ascii=False)
        # 只允许出现"有没有"的布尔，不允许出现任何真实口令字段
        self.assertNotIn('"password":', blob)
        self.assertNotIn('"auth":', blob)
        self.assertTrue(view["relay"]["server"]["auth_set"])
        self.assertTrue(view["shunt"]["outbounds"][0]["has_password"])
        # relay 的 raw 行也不该被透出（可能带凭据）
        self.assertNotIn("raw", json.dumps(view["relay"], ensure_ascii=False))

    def test_summarize_has_no_secrets(self):
        from pcc import hy2
        text = hy2.summarize(hy2.collect())
        self.assertIn("available=True", text)
        self.assertIn("nodes=2", text)


class KctlMissingTest(_KctlBase):
    """状态 2：没有 kctl（或目录里没有 kctl.sh）→ 如实不可用。"""

    script = ""

    def test_unavailable_with_reason(self):
        from pcc import hy2
        view = hy2.collect()
        self.assertFalse(view["available"])
        self.assertEqual(view["state"], "kctl_missing")
        self.assertIn("未找到", view["reason"])
        self.assertEqual(view["nodes"], [])
        self.assertEqual(view["relay"]["mappings"], [])
        # 空列表必须配一个 reason，不能让界面看起来像"这台机器没有节点"
        self.assertIn(view["reason"], view["relay"]["reason"])
        self.assertIn(view["reason"], view["shunt"]["reason"])


class KctlUnsupportedTest(_KctlBase):
    """状态 2b：kctl 存在但版本旧（relay/shunt 返回 UNSUPPORTED）。"""

    script = """#!/bin/bash
case "$*" in
  *"server nodes"*)
    printf '%s\\n' '{"ok":true,"code":"OK","data":{"count":1,"nodes":[{"name":"default","file":"/etc/hysteria/config.yaml","listen":":443","sni":"bing.com","protocol":"hysteria2","state":"active","active":true,"unit":"hysteria-server.service"}]},"meta":{"schema":1,"project":"hysteria2"}}' ;;
  *)
    printf '%s\\n' '{"ok":false,"code":"UNSUPPORTED","message":"HY2 由 SSH 手工管理, PCC 仅只读","data":null,"meta":{"schema":1,"project":"hysteria2"}}'
    exit 3 ;;
esac
"""

    def test_old_kctl_reports_version_hint(self):
        from pcc import hy2
        view = hy2.collect()
        # 节点读到了 → 整体仍 available，但必须是 partial，且把"版本旧"说出来
        self.assertTrue(view["available"], view)
        self.assertEqual(view["state"], "partial", view)
        self.assertIn("版本较旧", view["relay"]["reason"])
        self.assertIn("版本较旧", view["shunt"]["reason"])
        self.assertIn("relay: UNSUPPORTED", view["partial_fields"])


class KctlPartialFieldsTest(_KctlBase):
    """状态 3：kctl 返回的数据缺字段 → partial + 留空，绝不编值。"""

    script = """#!/bin/bash
case "$*" in
  *"server nodes"*)
    printf '%s\\n' '{"ok":true,"code":"OK","data":{"nodes":[{"name":"default","listen":":443"},{"file":"/etc/hysteria/x.yaml"}]},"meta":{"schema":1,"project":"hysteria2"}}' ;;
  *"server relay"*)
    printf '%s\\n' '{"ok":true,"code":"OK","data":{"relay":{"present":true,"count":0},"server":{"auth_set":false},"client_config":{"present":false},"service":{"unit_file_present":false},"ready":false},"meta":{"schema":1,"project":"hysteria2"}}' ;;
  *"server shunt"*)
    printf '%s\\n' '{"ok":true,"code":"OK","data":{"name":"default","mode":"direct"},"meta":{"schema":1,"project":"hysteria2"}}' ;;
  *)
    printf '%s\\n' '{"ok":false,"code":"INVALID_ARGUMENT","message":"unknown","data":null,"meta":{"schema":1,"project":"hysteria2"}}'; exit 2 ;;
esac
"""

    def test_partial_is_flagged(self):
        from pcc import hy2
        view = hy2.collect()
        self.assertTrue(view["available"])
        self.assertEqual(view["state"], "partial")
        self.assertTrue(view["partial"])
        self.assertIn("nodes.count: 缺失", view["partial_fields"])

    def test_missing_fields_stay_empty(self):
        from pcc import hy2
        view = hy2.collect()
        # 只有 name 的记录保留下来，缺的 listen/sni/unit 留空（不是 "/" 也不是编造）
        self.assertEqual(len(view["nodes"]), 1)
        node = view["nodes"][0]
        self.assertEqual(node["name"], "default")
        self.assertEqual(node["listen"], ":443")
        self.assertEqual(node["sni"], "")
        self.assertEqual(node["unit"], "")
        # 没有 name 的记录无法指认：丢弃并记一条，而不是给它编个名字
        joined = " ".join(view["partial_fields"])
        self.assertIn("nodes[].name", joined)

    def test_missing_relay_mappings_is_not_an_empty_success(self):
        from pcc import hy2
        relay = hy2.collect()["relay"]
        self.assertEqual(relay["mappings"], [])
        self.assertIn("relay.mappings: 缺失", " ".join(hy2.collect()["partial_fields"]))
        self.assertFalse(relay["ready"])

    def test_direct_mode_is_explained(self):
        from pcc import hy2
        shunt = hy2.collect()["shunt"]
        self.assertTrue(shunt["available"])
        self.assertEqual(shunt["mode"], "direct")
        self.assertIn("直连", shunt["reason"] or "")


class RoleTest(_KctlBase):
    """分流只存在于服务端节点配置：client 角色必须明说，而不是显示"没有分流"。"""

    script = _kctl_script()

    def test_client_role_explains_shunt_is_server_only(self):
        from pcc import hy2
        _restore_role(self.old_role)
        self.old_role = _set_role("client")
        view = hy2.collect()
        self.assertFalse(view["shunt"]["available"])
        self.assertIn("客户端", view["shunt"]["reason"])
        self.assertIn("acl/outbounds", view["shunt"]["reason"])
        # 节点/中继仍然可用（它们就在本机）
        self.assertTrue(view["available"])
        self.assertTrue(any("client 角色" in n for n in view["notes"]))

    def test_bad_node_name_is_refused_not_passed_through(self):
        from pcc import hy2
        view = hy2.collect(node="../../etc/passwd")
        self.assertFalse(view["shunt"]["available"])
        self.assertIn("不合法", view["shunt"]["reason"])


class OverviewEndpointTest(_KctlBase):
    """`GET /api/client/hysteria2/overview`：两种角色都能读（只读本机数据）。"""

    script = _kctl_script()

    def _call(self, path="/api/client/hysteria2/overview", query=None):
        from pcc import api_hy2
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

        ctx = type("Ctx", (), {"db": None, "hub": None, "reg": None, "cfg": None})()
        router = Router()
        api_hy2.register(router, ctx)
        app = App(router, None)
        app.auth = _Auth()
        req = Request()
        req.method = "GET"
        req.path = path
        req.query = {k: [v] for k, v in (query or {}).items()}
        req.body = b""
        req.ctx = {"user": {"username": "t"}, "csrf": True}
        req.client_ip = "127.0.0.1"
        from pcc.util import ApiError
        try:
            resp = app.handle(req)
        except ApiError as e:
            return e.status, {"code": e.code, "message": e.message}
        return getattr(resp, "status", 200), resp.body

    def test_server_role_can_read(self):
        status, body = self._call()
        self.assertEqual(status, 200, body)
        self.assertTrue(body["available"], body)
        self.assertEqual(body["role"], "server")
        self.assertEqual(len(body["nodes"]), 2)

    def test_client_role_can_read_too(self):
        _restore_role(self.old_role)
        self.old_role = _set_role("client")
        status, body = self._call()
        self.assertEqual(status, 200, body)
        self.assertEqual(body["role"], "client")

    def test_node_query_is_validated(self):
        status, body = self._call(query={"node": "A" * 40})
        self.assertEqual(status, 400, body)
        self.assertEqual(body["code"], "bad_request")

    def test_node_query_is_honoured(self):
        status, body = self._call(query={"node": "default"})
        self.assertEqual(status, 200, body)
        self.assertEqual(body["shunt"]["node"], "default")


class NoWriteGuaranteeTest(_KctlBase):
    """本模块是只读聚合：跑一轮 collect 不能改动任何文件。"""

    script = _kctl_script()

    def test_kernel_files_untouched(self):
        from pcc import hy2
        kctl = os.path.join(self.dir, "kctl.sh")
        before = os.stat(kctl).st_mtime_ns
        snapshot = sorted(os.listdir(self.dir))
        hy2.collect()
        self.assertEqual(os.stat(kctl).st_mtime_ns, before)
        self.assertEqual(sorted(os.listdir(self.dir)), snapshot)

    def test_single_protocol_kernel_id(self):
        from pcc import hy2
        self.assertEqual(hy2.KERNEL, "hysteria2")
        # 节点名契约与 kctl.sh 同源（防止把任意字符串递进子进程）
        self.assertTrue(hy2.NODE_NAME_RE.match("default"))
        self.assertFalse(hy2.NODE_NAME_RE.match("Default"))
        self.assertFalse(hy2.NODE_NAME_RE.match("a" * 25))


if __name__ == "__main__":
    unittest.main()
