"""局域网端口**三种来源的优先级** + 未安装态的回归测试。

用户问题（原话）：

    "SB 和 M 做得不错，我能看见局域网设备连接的端口，但 HY2 和 X 看不见；
     X 我到它的专有面板上可以看见。**你是通过读它的客户端配置文件获取端口吗？**"

诚实回答：以前是 —— 只看配置文件，于是

  * xray 的配置路径被 `xrayls.service` 的 `-confdir` 解析到 **空目录**
    （/root/catmi/xray/conf），页面显示"没有找到 xray 配置"，可进程正在
    192.0.2.178:1080/10809 上监听（CC 实测，见 docs/15-...）；
  * HY2 客户端根本没装（/root/catmi/hy2_client 不存在），但机器上有 hysteria
    二进制，老逻辑判成"已安装"。

现在钉死优先级：**真实监听（ss）> 配置文件兜底 > 未安装（如实说 + 给入口）**，
并且"这条监听凭什么算这个内核的"必须有可判定的证据（cgroup > 安装路径 > 进程名+单元存在）。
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

from pcc import lan, readers  # noqa: E402

ENV_KEYS = ("PCC_LAN_IP", "PCC_UNIT_DIR", "PCC_SINGBOX_CONF_DIR",
            "PCC_XRAY_CONF_DIR", "PCC_KERNEL_HYSTERIA2_DIR", "PCC_KERNEL_MIHOMO_DIR",
            "PCC_KERNEL_SING_BOX_DIR", "PCC_KERNEL_XRAY_DIR", "PCC_SS_CMD")

XRAY_CONF = json.dumps({"inbounds": [
    {"protocol": "socks", "listen": "127.0.0.1", "port": 1080},
    {"protocol": "http", "listen": "127.0.0.1", "port": 10808},
    {"protocol": "http", "listen": "192.0.2.178", "port": 10809},
    {"protocol": "dokodemo-door", "listen": "127.0.0.1", "port": 18085},
]})


def _listener(port, host="192.0.2.178", process="xray", pid=4242,
              cgroup="", exe=""):
    return {"host": host, "port": port, "process": process, "pid": pid,
            "wildcard": host in ("0.0.0.0", "*", "::"), "local": f"{host}:{port}",
            "exe": exe, "cmdline": exe, "cgroup": cgroup}


class _Base(unittest.TestCase):
    LAN_IP = "192.0.2.178"

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="pcc-lanlive-")
        self._old = {k: os.environ.get(k) for k in ENV_KEYS}
        os.environ["PCC_LAN_IP"] = self.LAN_IP
        os.environ["PCC_UNIT_DIR"] = os.path.join(self.tmp, "systemd")
        os.makedirs(os.environ["PCC_UNIT_DIR"], exist_ok=True)
        self._listener_patcher = None
        self._patchers = [
            mock.patch.object(lan, "_has_binary", return_value=False),
            mock.patch.object(lan, "tcp_probe", return_value=True),
        ]
        for p in self._patchers:
            p.start()
        self.set_listeners([])

    def tearDown(self):
        if self._listener_patcher is not None:
            self._listener_patcher.stop()
        for p in reversed(self._patchers):
            p.stop()
        for k, v in self._old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    # -- 造内核目录 / 单元 ---------------------------------------------------
    def kernel_dir(self, kernel: str, files: dict) -> str:
        key = f"PCC_KERNEL_{kernel.upper().replace('-', '_')}_DIR"
        d = os.path.join(self.tmp, kernel)
        for rel, content in files.items():
            path = os.path.join(d, rel)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(content)
        os.makedirs(d, exist_ok=True)
        os.environ[key] = d
        return d

    def unit(self, name: str, body: str = "[Service]\nExecStart=/bin/true\n") -> str:
        path = os.path.join(os.environ["PCC_UNIT_DIR"], name)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(body)
        return path

    def set_listeners(self, rows: list[dict]):
        """替换"真实监听"（ss）的读数；默认空表示这台机器没有内核在听。"""
        if self._listener_patcher is not None:
            self._listener_patcher.stop()
        self._listener_patcher = mock.patch.object(readers, "listeners",
                                                  return_value=list(rows))
        self._listener_patcher.start()


# =========================================================================== 归属判定
class OwnershipTest(_Base):
    def test_cgroup_wins(self):
        row = _listener(1080, cgroup="0::/system.slice/xray-client.service")
        owner = readers.proc_owner(row, "xray", ["xray-client.service"],
                                   unit_present=True)
        self.assertEqual(owner, "cgroup:xray-client.service")

    def test_install_path_is_evidence(self):
        row = _listener(10809, cgroup="",
                        exe="/opt/xray-browser-dialer/bin/xray")
        owner = readers.proc_owner(row, "xray", ["xray-client.service"],
                                   unit_present=False)
        self.assertEqual(owner, "path:/opt/xray-browser-dialer")

    def test_name_without_unit_is_not_claimed(self):
        """没有单元时**不认领**：宁可显示配置，也不把别人的 xray 算进来。"""
        row = _listener(1080, process="xray", cgroup="", exe="/usr/bin/xray")
        self.assertEqual(readers.proc_owner(row, "xray", ["xray.service"],
                                            unit_present=False), "")
        self.assertTrue(readers.proc_owner(row, "xray", ["xray.service"],
                                           unit_present=True))

    def test_cgroup_substring_is_not_a_match(self):
        """`sb-client.service` 是 `sb-client-sub.service` 的前缀 —— 不能算同一个。

        CC 实测：SB 的局域网订阅服务（9293）挂在 sb-client-sub.service 下，
        用子串判定会被当成 sing-box 的代理入口。
        """
        row = _listener(9293, process="python3",
                        cgroup="0::/system.slice/sb-client-sub.service")
        self.assertEqual(readers.proc_owner(row, "sing-box",
                                            ["sb-client.service"],
                                            unit_present=True), "")
        row2 = _listener(2080, process="sing-box",
                         cgroup="0::/system.slice/sb-client.service")
        self.assertEqual(readers.proc_owner(row2, "sing-box", ["sb-client.service"],
                                            unit_present=True),
                         "cgroup:sb-client.service")

    def test_python3_script_inside_install_dir_is_not_a_proxy_inbound(self):
        """cmdline 里带安装目录的 python3 面板进程不是代理入口（CC 实测 18090/18190）。"""
        row = _listener(18090, process="python3", cgroup="",
                        exe="/usr/bin/python3.12")
        row["cmdline"] = "/usr/bin/python3.12 /opt/xray-browser-dialer/xbd-share.py"
        self.assertEqual(readers.proc_owner(row, "xray",
                                            ["xbd-share.service"],
                                            unit_present=False), "")

    def test_unrelated_process_not_claimed(self):
        row = _listener(8080, process="python3", cgroup="0::/system.slice/xray.service")
        # cgroup 里出现单元名就算该内核的（python 只是代理子进程的情况也有）
        self.assertTrue(readers.proc_owner(row, "xray", ["xray.service"],
                                           unit_present=True))
        row2 = _listener(8080, process="nginx", cgroup="0::/system.slice/nginx.service")
        self.assertEqual(readers.proc_owner(row2, "xray", ["xray.service"],
                                            unit_present=True), "")


# =========================================================================== 三种来源
class PriorityTest(_Base):
    def _xray_setup(self):
        d = self.kernel_dir("xray", {"conf/in.json": XRAY_CONF})
        os.environ["PCC_XRAY_CONF_DIR"] = os.path.join(d, "conf")
        self.unit("xray-client.service",
                  "[Service]\nExecStart=/opt/xray-browser-dialer/bin/xray run\n")
        return d

    def test_live_listener_beats_config(self):
        """配置文件说 127.0.0.1:1080，真实监听是 192.0.2.178:1080 → 信 ss。"""
        self._xray_setup()
        self.set_listeners([
            _listener(1080, cgroup="0::/system.slice/xray-client.service"),
            _listener(10809, cgroup="0::/system.slice/xray-client.service"),
        ])
        e = lan.entry("xray")
        self.assertEqual(e["port_source"], "live")
        by_port = {i["bind_port"]: i for i in e["inbounds"]}
        self.assertEqual(by_port[1080]["bind_host"], self.LAN_IP)   # 实测地址
        self.assertEqual(by_port[1080]["scope"], "lan")
        self.assertTrue(by_port[1080]["live"])
        self.assertEqual(by_port[1080]["source"].split(":")[0], "ss")
        self.assertIn(f"http://{self.LAN_IP}:10809", e["lan_urls"])
        # 配置里有、但没在听的那条要标出来（不骗人）
        self.assertFalse(by_port[10808]["live"])
        self.assertIn("没有在监听", by_port[10808]["note"])

    def test_config_fallback_when_no_listener(self):
        self._xray_setup()
        self.set_listeners([])
        e = lan.entry("xray")
        self.assertEqual(e["port_source"], "config")
        self.assertTrue(e["inbounds"])
        for ib in e["inbounds"]:
            self.assertEqual(ib["port_source"], "config")
            self.assertFalse(ib.get("live"))
        self.assertIn("why", e["listener_check"])

    def test_no_unit_means_no_claim(self):
        """没有 systemd 单元时不认领监听（容器/手工启动的场景）。"""
        d = self.kernel_dir("xray", {"conf/in.json": XRAY_CONF})
        os.environ["PCC_XRAY_CONF_DIR"] = os.path.join(d, "conf")
        self.set_listeners([_listener(1080, cgroup="0::/system.slice/xray.service")])
        e = lan.entry("xray")
        self.assertEqual(e["port_source"], "config")
        self.assertFalse(e["listener_check"]["checked"])
        self.assertIn("单元", e["listener_check"]["why"])

    def test_non_proxy_control_port_is_excluded(self):
        """18085 是 xray 的 api(dokodemo-door)，绝不能当局域网代理入口。"""
        self._xray_setup()
        self.set_listeners([
            _listener(18085, host="127.0.0.1",
                      cgroup="0::/system.slice/xray-client.service"),
            _listener(10809, cgroup="0::/system.slice/xray-client.service"),
        ])
        e = lan.entry("xray")
        ports = [i["bind_port"] for i in e["inbounds"] if i.get("live")]
        self.assertNotIn(18085, ports)
        self.assertIn(10809, ports)

    def test_unknown_scheme_from_live_only(self):
        self._xray_setup()
        self.set_listeners([_listener(29999)])
        e = lan.entry("xray")
        live = [i for i in e["inbounds"] if i.get("live")]
        self.assertEqual(live[0]["scheme"], "unknown")
        self.assertIn("配置里没有对应入站", live[0]["note"])
        self.assertFalse([u for u in e["lan_urls"] if "29999" in u])

    def test_primary_unit_is_preferred(self):
        """同一个内核的"另一个实例"不该抢镜：只显示主单元的监听，其余如实注明。"""
        self._xray_setup()
        self.set_listeners([
            _listener(10809, cgroup="0::/system.slice/xray-client.service"),
            _listener(10998, host="127.0.0.1", pid=99,
                      cgroup="0::/user.slice/session-1.scope",
                      exe="/opt/xray-browser-dialer/bin/xray"),
        ])
        e = lan.entry("xray")
        ports = [i["bind_port"] for i in e["inbounds"] if i.get("live")]
        self.assertEqual(ports, [10809])
        self.assertIn("已只显示主单元", e["listener_check"]["why"])
        self.assertIn("10998", " ".join(e["listener_check"]["ignored"]))

    def test_mihomo_dns_port_is_excluded(self):
        self.kernel_dir("mihomo", {"conf/config.yaml": (
            "mixed-port: 7890\nallow-lan: true\nbind-address: '*'\n"
            "external-controller: 0.0.0.0:9090\n"
            "dns:\n  enable: true\n  listen: 0.0.0.0:1053\n")})
        self.unit("mihomo-client.service",
                  "[Service]\nExecStart=/root/catmi/mihomo-client/mihomo -d conf\n")
        self.set_listeners([
            _listener(7890, host="0.0.0.0", process="mihomo",
                      cgroup="0::/system.slice/mihomo-client.service"),
            _listener(1053, host="0.0.0.0", process="mihomo",
                      cgroup="0::/system.slice/mihomo-client.service"),
            _listener(9090, host="127.0.0.1", process="mihomo",
                      cgroup="0::/system.slice/mihomo-client.service"),
        ])
        e = lan.entry("mihomo")
        ports = [i["bind_port"] for i in e["inbounds"] if i.get("live")]
        self.assertEqual(ports, [7890])
        self.assertIn("http://192.0.2.178:7890", e["lan_urls"])

    def test_singbox_clash_api_port_is_excluded(self):
        """CC 实测：clash_api.external_controller=0.0.0.0:19090 不是代理入口。"""
        d = self.kernel_dir("sing-box", {
            "conf/00-mixed.json": json.dumps({"inbounds": [
                {"type": "mixed", "listen": "0.0.0.0", "listen_port": 2080}]}),
            "conf/01-clash.json": json.dumps({"experimental": {"clash_api": {
                "external_controller": "0.0.0.0:19090"}}}),
        })
        os.environ["PCC_SINGBOX_CONF_DIR"] = os.path.join(d, "conf")
        self.unit("sb-client.service",
                  "[Service]\nExecStart=/opt/sb-client/core/sing-box run\n")
        self.set_listeners([
            _listener(2080, host="0.0.0.0", process="sing-box",
                      cgroup="0::/system.slice/sb-client.service"),
            _listener(19090, host="0.0.0.0", process="sing-box",
                      cgroup="0::/system.slice/sb-client.service"),
        ])
        e = lan.entry("sing-box")
        ports = [i["bind_port"] for i in e["inbounds"] if i.get("live")]
        self.assertEqual(ports, [2080])
        self.assertIn("socks5://192.0.2.178:2080", e["lan_urls"])

    def test_header_is_documented(self):
        self._xray_setup()
        self.set_listeners([])
        e = lan.entry("xray")
        self.assertIn("listener_check", e)
        self.assertIn("port_source", e)
        self.assertIn("live_ports", e["installed_evidence"])


# =========================================================================== 未安装态
class NotInstalledTest(_Base):
    def test_hy2_not_installed_is_honest(self):
        """CC 实况：/root/catmi/hy2_client 不存在，只有 hysteria 二进制。"""
        with mock.patch.object(lan.egress, "kernel_dir", return_value=""), \
             mock.patch.object(lan, "_has_binary", return_value=True):
            e = lan.entry("hysteria2")
        self.assertFalse(e["installed"])
        self.assertTrue(e["install"]["needed"])
        self.assertIn("未安装", e["install"]["hint"])
        self.assertEqual(e["install"]["entry"], "/cores/hysteria2")
        self.assertIn("二进制", e["install"]["note"])
        self.assertEqual(e["inbounds"], [])
        self.assertFalse(e["lan_open"])
        self.assertTrue(any("未安装" in n for n in e["notes"]))

    def test_installed_when_config_present(self):
        self.kernel_dir("hysteria2", {"current.yaml":
                                      "socks5:\n  listen: 0.0.0.0:26542\n"})
        self.set_listeners([])
        e = lan.entry("hysteria2")
        self.assertTrue(e["installed"])
        self.assertFalse(e["install"]["needed"])

    def test_empty_dir_is_not_installed(self):
        """目录在但没有任何配置/单元/监听 → 不算装好（旧逻辑只看目录存在）。"""
        d = os.path.join(self.tmp, "empty-hy2")
        os.makedirs(d, exist_ok=True)
        os.environ["PCC_KERNEL_HYSTERIA2_DIR"] = d
        self.set_listeners([])
        e = lan.entry("hysteria2")
        self.assertFalse(e["installed"])
        self.assertTrue(e["install"]["needed"])


# =========================================================================== 角色边界
class RoleBoundaryTest(_Base):
    """服务端角色不该把"对外协议端口"当局域网代理入口显示。"""

    def setUp(self):
        super().setUp()
        from pcc.config import CONFIG
        from pcc.db import Database
        self._orig = CONFIG.role
        self.db = Database(os.path.join(self.tmp, "pcc.db"))
        self.db.init()

    def tearDown(self):
        from pcc.config import CONFIG
        CONFIG.role = self._orig
        super().tearDown()

    def _call(self):
        import json as _json
        from pcc import api_system
        from pcc.web import App, Request, Router

        class _Auth:
            def authenticate_user(self, req):
                return req.ctx.get("user")

            def require_admin(self, req):
                return None

            def check_csrf(self, req):
                return None

        class _Ctx:
            def __init__(self, db):
                self.db = db
                self.auth = _Auth()

        router = Router()
        api_system.register(router, _Ctx(self.db))
        app = App(router, None)
        app.auth = _Auth()
        req = Request()
        req.method = "GET"
        req.path = "/api/kernels/lan"
        req.raw_path = req.path
        req.query = {}
        req.ctx = {"user": {"id": 1, "username": "t", "role": "admin"}, "csrf": True}
        req.client_ip = "127.0.0.1"
        resp = app.handle(req)
        payload = resp.body
        if isinstance(payload, (bytes, bytearray)):
            payload = payload.decode()
        if isinstance(payload, str):
            payload = _json.loads(payload)
        return payload

    def test_server_role_hides_lan_entries(self):
        from pcc.config import CONFIG
        CONFIG.role = "server"
        body = self._call()
        self.assertEqual(body["role"], "server")
        self.assertFalse(body["applicable"])
        self.assertEqual(body["entries"], [])
        self.assertIn("客户端", body["note"])

    def test_client_role_returns_entries(self):
        from pcc.config import CONFIG
        CONFIG.role = "client"
        self.kernel_dir("hysteria2", {"current.yaml":
                                      "socks5:\n  listen: 0.0.0.0:26542\n"})
        self.set_listeners([])
        body = self._call()
        self.assertTrue(body["applicable"])
        self.assertEqual(len(body["entries"]), 4)


# =========================================================================== 视图
class ViewTest(_Base):
    def test_view_has_all_four_with_source(self):
        self.kernel_dir("hysteria2", {"current.yaml":
                                      "socks5:\n  listen: 0.0.0.0:26542\n"})
        self.set_listeners([])
        view = lan.view()
        self.assertEqual([e["kernel"] for e in view["entries"]],
                         ["mihomo", "sing-box", "xray", "hysteria2"])
        for entry in view["entries"]:
            self.assertIn(entry["port_source"], ("live", "config", "none"))
            self.assertIn("install", entry)


if __name__ == "__main__":
    unittest.main()
