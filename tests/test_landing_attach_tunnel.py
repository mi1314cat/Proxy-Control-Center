"""landing → Argo ingress：`POST /api/landing/attach-tunnel`（RN 2026-12-10，任务 R1）。

文档一直写 `ingress: / → http://127.0.0.1:18080`，但 Argo 侧从来没人生成这条
入口，PCC 也没调用。这次补上两层：

  1. manifest 便捷动作 `argo/tunnel.route.static`（argv：
     `kctl.sh route add --name default --host <域名> --origin-port <端口> --json`）；
  2. PCC API `POST /api/landing/attach-tunnel {host, tunnel?}`：
     landing 没在跑 → 409（提示先启动）；argo 未装 / 没声明 `tunnel.route`
     → 409 + 原因；正常 → 调 argo `route add`，把根路径绑到 landing 的**实际**
     端口（默认 18080），回 `{ok, host, origin, tunnel}`；同 host+path 重复绑
     = argo 覆盖写（幂等），旧 origin 回 `replaced`。

不碰真实 argo / 不起 landing 服务：landing 的"在跑"状态用进程内全局量伪造，
argo 的 `kctl.sh` 用 `tunnel._call` / `capabilities` / `installed` 桩替换。
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import types
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))
MANIFESTS = os.path.join(ROOT, "manifests")


class _Auth:
    """最小 admin 认证桩（`/api/landing/*` 声明 `auth="admin"`）。"""

    def authenticate_user(self, req):
        req.ctx["user"] = {"id": 1, "username": "tester", "role": "admin"}
        return req.ctx["user"]

    def require_admin(self, req):
        return None

    def check_csrf(self, req):
        return None


class AttachTunnelBase(unittest.TestCase):
    def setUp(self):
        from pcc import landing
        from pcc.config import CONFIG
        from pcc.db import Database

        self.landing = landing
        self.CONFIG = CONFIG
        self._old_data_dir = CONFIG.data_dir
        self._old_role = CONFIG.role
        self.tmp = tempfile.mkdtemp(prefix="pcc-landing-tunnel-")
        CONFIG.data_dir = self.tmp
        CONFIG.role = "server"
        self.db = Database(os.path.join(self.tmp, "pcc.db"))
        self.db.init()
        landing.reset()
        self.addCleanup(landing.reset)

        # ---- 假 argo：记录每次 argv，并维护一张"当前路由表"（模拟幂等覆盖）
        self.calls: list[list[str]] = []
        self.routes: list[dict] = []
        self.argo_installed = True
        self.route_supported = True

    def tearDown(self):
        self.CONFIG.data_dir = self._old_data_dir
        self.CONFIG.role = self._old_role

    # ---------------------------------------------------------------- landing 状态
    def fake_landing_running(self, port: int = 18080):
        """让 `landing.status()` 相信服务在跑（不真的 bind 端口）。"""
        self.landing._srv = object()          # status 只判 is not None
        self.landing._port = int(port)
        self.landing._port_meta = {"requested": int(port), "bound": int(port),
                                   "fallback_used": False, "occupied_by": None,
                                   "port_source": "settings"}

    # ---------------------------------------------------------------- argo 桩
    def patch_argo(self):
        from pcc import tunnel

        def _caps(*, timeout=15):
            return {
                "ok": True, "_error": "", "_rc": 0,
                "commands": ({"tunnel.route": {"supported": True, "since": 2}}
                             if self.route_supported else {}),
              }

        def _call(args, *, timeout=15, env=None):
            argv = ["/opt/argo/kctl.sh", *args, "--json"]
            self.calls.append(list(args))
            if args[:2] == ["route", "list"]:
                name = args[args.index("--name") + 1] if "--name" in args else "default"
                return {"ok": True, "code": "OK", "message": "routes", "rc": 0,
                        "_argv": argv,
                        "data": {"tunnel": name, "count": len(self.routes),
                                 "routes": [dict(r) for r in self.routes],
                                 "config": "/var/lib/argo/ingress.yaml",
                                 "ingress_managed": True}}
            if args[:2] == ["route", "add"]:
                host = args[args.index("--host") + 1]
                path = args[args.index("--path") + 1] if "--path" in args else "/"
                port = int(args[args.index("--origin-port") + 1])
                name = args[args.index("--name") + 1] if "--name" in args else "default"
                origin = {"proto": "http", "host": "127.0.0.1",
                          "port": port, "url": f"http://127.0.0.1:{port}"}
                # 同 host+path 覆盖（argo 的真实语义），不产生重复行
                self.routes = [r for r in self.routes
                               if not (r.get("host") == host
                                       and r.get("path") == path)]
                self.routes.append({"host": host, "path": path,
                                    "origin_port": port, "origin": origin})
                return {"ok": True, "code": "OK", "message": "route added", "rc": 0,
                        "_argv": argv,
                        "data": {"added": True, "tunnel": name, "host": host,
                                 "path": path, "origin_port": port,
                                 "config": "/var/lib/argo/ingress.yaml",
                                 "ingress_managed": True}}
            return {"ok": False, "code": "UNSUPPORTED", "message": "stub",
                    "rc": 3, "_argv": argv, "data": {}}

        for name, value in (
            ("installed", lambda: self.argo_installed),
            ("capabilities", _caps),
            ("_call", _call),
        ):
            patcher = mock.patch.object(tunnel, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    # ---------------------------------------------------------------- 调用
    def add_calls(self) -> list[list[str]]:
        return [c for c in self.calls if c[:2] == ["route", "add"]]

    def attach(self, host: str = "landing.example.com", tunnel_name: str = "") -> dict:
        return self.landing.attach_tunnel(self.db, host=host,
                                          tunnel_name=tunnel_name)

    def _app(self):
        from pcc.web import App, Router
        router = Router()
        self.landing.register(router, types.SimpleNamespace(db=self.db))
        app = App(router, None)
        app.auth = _Auth()
        return app

    def post(self, path: str, body: dict):
        from pcc.util import ApiError
        from pcc.web import Request
        req = Request()
        req.method = "POST"
        req.path = path
        req.body = json.dumps(body).encode()
        req.ctx = {"user": {"username": "tester", "role": "admin"}, "csrf": True}
        req.client_ip = "127.0.0.1"
        try:
            resp = self._app().handle(req)
        except ApiError as e:
            return e.status, {"code": e.code, "message": e.message,
                              "detail": getattr(e, "detail", None)}
        payload = getattr(resp, "body", b"") or b""
        data = json.loads(payload.decode() or "{}") if isinstance(payload, bytes) else payload
        return getattr(resp, "status", 200), data


class LandingNotRunningTests(AttachTunnelBase):
    def test_not_running_is_409_and_tells_you_to_start_it(self):
        from pcc.util import ApiError
        self.patch_argo()
        self.landing.reset()
        with self.assertRaises(ApiError) as caught:
            self.attach()
        err = caught.exception
        self.assertEqual(err.status, 409, err.message)
        self.assertEqual((err.detail or {}).get("reason"), "landing_not_running")
        self.assertIn("没在跑", err.message)
        self.assertIn("启动", err.message)
        self.assertEqual(self.calls, [], "landing 没起来时一次 argo 调用都不该有")

    def test_route_api_is_409_when_landing_is_stopped(self):
        self.patch_argo()
        self.landing.reset()
        status, out = self.post("/api/landing/attach-tunnel",
                                {"host": "landing.example.com"})
        self.assertEqual(status, 409, out)
        self.assertEqual((out.get("detail") or {}).get("reason"),
                         "landing_not_running")


class ArgoNotInstalledTests(AttachTunnelBase):
    def test_argo_missing_is_409_with_reason(self):
        from pcc.util import ApiError
        self.patch_argo()
        self.fake_landing_running()
        self.argo_installed = False
        with self.assertRaises(ApiError) as caught:
            self.attach()
        err = caught.exception
        self.assertEqual(err.status, 409, err.message)
        self.assertIn("Argo 未安装", err.message)
        self.assertEqual(err.code, "not_installed")
        self.assertEqual(self.calls, [], "argo 没装就没有 kctl 可调")

    def test_route_capability_missing_is_409(self):
        from pcc.util import ApiError
        self.patch_argo()
        self.fake_landing_running()
        self.route_supported = False
        with self.assertRaises(ApiError) as caught:
            self.attach()
        err = caught.exception
        self.assertEqual(err.status, 409, err.message)
        self.assertIn("tunnel.route", err.message)


class DispatchTests(AttachTunnelBase):
    def test_dispatches_route_add_with_landing_port(self):
        self.patch_argo()
        self.fake_landing_running()
        out = self.attach()
        self.assertTrue(out["ok"])
        self.assertEqual(out["host"], "landing.example.com")
        self.assertEqual(out["origin"], "127.0.0.1:18080")
        self.assertEqual(out["tunnel"], "default")
        # 真派发的 argv：route add，根路径，origin 就是 landing 端口
        self.assertEqual(self.add_calls(), [[
            "route", "add", "--name", "default",
            "--host", "landing.example.com", "--path", "/",
            "--origin-port", "18080", "--origin-host", "127.0.0.1",
            "--origin-proto", "http",
        ]])
        # 绑定结果落在 argo 的路由表里（PCC 自己不写 ingress 文件）
        self.assertEqual(len(self.routes), 1)
        self.assertEqual(self.routes[0]["origin"]["port"], 18080)

    def test_origin_follows_the_actual_landing_port(self):
        """landing 被占用时端口会回避（18081）：绑的是实际端口，不是硬编码 18080。"""
        self.patch_argo()
        self.fake_landing_running(port=18081)
        out = self.attach()
        self.assertEqual(out["origin"], "127.0.0.1:18081")
        add = self.add_calls()[0]
        self.assertIn("--origin-port", add)
        self.assertEqual(add[add.index("--origin-port") + 1], "18081")

    def test_tunnel_name_is_passed_through(self):
        self.patch_argo()
        self.fake_landing_running()
        out = self.attach(tunnel_name="edge")
        self.assertEqual(out["tunnel"], "edge")
        self.assertEqual(self.add_calls()[0][self.add_calls()[0].index("--name") + 1],
                         "edge")

    def test_host_is_normalized_and_validated(self):
        from pcc.util import ApiError
        self.patch_argo()
        self.fake_landing_running()
        out = self.attach(host="Landing.Example.COM.")
        self.assertEqual(out["host"], "landing.example.com")
        with self.assertRaises(ApiError) as caught:
            self.attach(host="not a host")
        self.assertEqual(caught.exception.status, 400)


class IdempotentRebindTests(AttachTunnelBase):
    def test_repeat_bind_reports_replaced(self):
        self.patch_argo()
        self.fake_landing_running()
        first = self.attach()
        self.assertEqual(first["replaced"], "", "第一次绑没有旧入口")
        second = self.attach()
        self.assertTrue(second["replaced"], "重复绑必须回 replaced")
        self.assertEqual(second["replaced"], "127.0.0.1:18080")
        # 覆盖写 = 路由表里仍然只有一条（argo 的幂等语义）
        self.assertEqual(len(self.routes), 1)
        # 两次 add 都真的发出去了（幂等不等于跳过写）
        self.assertEqual(sum(1 for c in self.calls if c[:2] == ["route", "add"]), 2)

    def test_route_api_returns_replaced_on_repeat(self):
        self.patch_argo()
        self.fake_landing_running()
        status, first = self.post("/api/landing/attach-tunnel",
                                  {"host": "landing.example.com"})
        self.assertEqual(status, 200, first)
        self.assertEqual(first["origin"], "127.0.0.1:18080")
        self.assertEqual(first["tunnel"], "default")
        status, second = self.post("/api/landing/attach-tunnel",
                                   {"host": "landing.example.com"})
        self.assertEqual(status, 200, second)
        self.assertEqual(second["replaced"], "127.0.0.1:18080")


class ManifestActionTests(unittest.TestCase):
    """便捷动作 `argo/tunnel.route.static` 的形状（argv 直调 kctl route add）。"""

    @classmethod
    def setUpClass(cls):
        from pcc.actions import Registry
        cls.reg = Registry(MANIFESTS)
        cls.act = cls.reg.project("argo").action("tunnel.route.static")
        if cls.act is None:
            raise AssertionError("argo 清单里缺 tunnel.route.static")

    def test_argv_is_route_add_with_json(self):
        ex = self.act.exec
        self.assertEqual(ex["kind"], "argv")
        self.assertEqual(ex["program"], "{_install_dir}/kctl.sh")
        self.assertEqual(ex["args"], ["route", "add", "--name", "default",
                                      "--host", "{host}",
                                      "--origin-port", "{port}", "--json"])

    def test_params(self):
        host = self.act.params["host"]
        self.assertTrue(host.get("required"))
        self.assertEqual(host.get("kind"), "string")
        self.assertEqual(self.act.params["port"]["kind"], "port")
        self.assertEqual(self.act.params["port"]["default"], 18080)

    def test_risk_is_not_silently_critical(self):
        self.assertIn(self.act.risk, ("low", "medium"))
        self.assertFalse(self.act.requires_confirm)


if __name__ == "__main__":
    unittest.main()
