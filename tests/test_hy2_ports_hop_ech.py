"""端口跳跃「填个数自动挑」/ 端口自动挑选 / ECH 默认值 / 旧 kctl 降级的契约测试。

需求原话（用户）：
  1. "端口跳跃那边还是没有我那个需求，我填个数，比如 10，它能帮我随机找这 10 个
     连续空档的端口，**最好是五位数以上**。"
  2. "我自己手动填写端口，它也会有各种问题。"
  3. "ECH 这边没有合理的默认值。"

对应内核侧（hysteria2-core `a57c9fe`）：
  * `kctl.sh server ports free --count N [--min 10000] [--max 65000] [--proto udp|tcp|both]`
    ——只读探测，`data{range,start,end,count,scanned_ms,skipped[],methods[]}`；
  * `--hop-count` 默认 base 改 10000-65000；`server nodes` 每节点多出
    `hop{enabled,range,first_port,range_length}`；
  * `--ech-mode off|own|public` + `--ech-public-name`（实测 `hysteria ech` 唯一必填是幌子域名，
    所以 own 可以"现生成"，这就是 PCC 把 ECH 默认值定成 own 的依据）。

这里钉死 PCC 侧的契约：
  1. 提交时**优先传 `hop_count`**（填个数），只有手工高级区间才传 `hop`，二者互斥；
  2. 「自动挑选」端点真的调 `kctl server ports free`，参数是 `--count N --min 10000`
     （五位数以上），并把内核的 range/skipped 透给前端；**还会避开已有节点占用的区间**；
  3. 端口校验：范围、与已有节点区间冲突、与实际占用冲突、与跳跃起点联动，都给
     人话原因 + 建议值；
  4. ECH 默认 own（仅当这台 kctl 有 `--ech-mode` + `--ech-public-name`），请求体带
     `ech_mode`/`ech_public_name`，内核回的 `ech_config_list` 原样透出（给前端一键复制）；
  5. 旧 kctl（没有 `--hop-count` / `server ports free` / `--ech-mode`）→ 字段 supported=false
     + 原因、端口端点 409、提交这些值 409 **且一次 create 都不调**（不静默丢弃）。

假 kctl 只按 argv 输出写死 JSON，并把每次调用记进文件，所以"有没有调 / 调了什么"都可断言。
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
ENV_REC = "PCC_TEST_HY2P_REC"
ENV_DATA = "PCC_TEST_HY2P_DATA"
ENV_MODE = "PCC_TEST_HY2P_MODE"
ENV_NODES = "PCC_TEST_HY2P_NODES"

#: 新 kctl 的 capabilities（逐字照抄 hysteria2-core a57c9fe 的 server.ports.free 与
#: server.node.create 段；只保留本测试要断言的字段）
CAPS_NEW = {
    "schema": 1, "role": "server",
    "commands": {
        "server.nodes": {"supported": True},
        "server.ports.free": {
            "supported": True, "since": 6, "isolated": False,
            "options": ["--count", "--min", "--max", "--proto"],
            "readonly": True, "root_required": False,
            "defaults": {"count": "必填(1-100)", "min": "10000", "max": "65000",
                         "proto": "both"},
            "note": "只读探测连续 N 个空闲端口…默认 --min 10000",
        },
        "server.node.create": {
            "supported": True, "since": 2, "isolated": False,
            "options": ["--name", "--domain", "--cert", "--key", "--port",
                        "--obfs", "--bandwidth", "--hop", "--hop-count", "--hop-base",
                        "--listen-host", "--ech", "--ech-mode", "--ech-domain",
                        "--ech-public-name", "--congestion", "--bbr-profile",
                        "--cert-mode"],
            "defaults": {"cert_mode": "auto", "ech": "off", "ech_mode": "off",
                         "congestion": "未设置(内核默认)",
                         "bbr_profile": "未设置(内核按 standard)",
                         "hop": "未开启(单端口)", "hop_base": "10000-65000"},
            "note": ("--hop 起始-结束: 1024≤起≤止≤65535 且跨度≤10000, 起点即主监听端口; "
                     "--hop-count N (1-100) 与 --hop 互斥: 只填个数, 默认在 10000 以上找; "
                     "--ech on|off: 需 ≥2.12.3; "
                     "--ech-mode off|own|public: own = 现生成; "
                     "--congestion bbr|reno + --bbr-profile standard|aggressive|conservative"),
        },
    },
}

#: 旧 kctl：只有升级前那 7 个开关，也没有 server.ports.free
CAPS_OLD = {
    "schema": 1, "role": "server",
    "commands": {
        "server.nodes": {"supported": True},
        "server.node.create": {
            "supported": True, "since": 2, "isolated": False,
            "options": ["--name", "--domain", "--cert", "--key", "--port",
                        "--obfs", "--bandwidth"],
        },
    },
}

#: 中间版本 kctl：有 `--hop`（手工区间），但没有 `--hop-count` / `--ech-mode` /
#: `server.ports.free` —— 用来验证"只降级缺的那一半，不把 --hop 也一起关掉"
CAPS_MID = {
    "schema": 1, "role": "server",
    "commands": {
        "server.nodes": {"supported": True},
        "server.node.create": {
            "supported": True, "since": 2, "isolated": False,
            "options": ["--name", "--domain", "--cert", "--key", "--port",
                        "--obfs", "--bandwidth", "--hop", "--ech", "--ech-domain",
                        "--congestion", "--bbr-profile"],
            "defaults": {"ech": "off", "hop": "未开启(单端口)",
                         "congestion": "未设置(内核默认)",
                         "bbr_profile": "未设置(内核按 standard)"},
            "note": ("--hop 起始-结束: 1024≤起≤止≤65535 且跨度≤10000, 起点即主监听端口; "
                     "--ech on|off: 需 ≥2.12.3; "
                     "--congestion bbr|reno + --bbr-profile standard|aggressive|conservative"),
        },
    },
}

#: 建节点成功的 payload（与面板 __node_create 同构；本次多带 ech_mode/ech_config_list/hop_pick）
CREATED_OK = {
    "ok": True, "created": True, "started": False, "name": "pcc-test1",
    "file": "/etc/hysteria/pcc-test1.yaml",
    "cert": "/etc/hysteria/server-pcc-test1.crt",
    "key": "/etc/hysteria/server-pcc-test1.key", "sni": "bing.com", "port": 10003,
    "listen": ":10003-10012", "hop": "10003-10012",
    "obfs": False, "bandwidth": "", "unit": "hysteria-server@pcc-test1.service",
    "unit_template": True, "validated": True,
    "ech": True, "ech_mode": "own", "ech_public_name": "bing.com",
    "ech_config_list": "ADv+DQA3YwAgACDDQbALAn5ZNRPpQ7p6VrRDsqcNYTd4iMJ1UbZp2JWGLAA==",
    "hop_pick": {"range": "10003-10012", "scanned_ms": 19, "skipped_count": 0},
    "client_yaml": "/root/catmi/hy2/nodes/pcc-test1/client.yaml",
}

#: 一条已有节点（占用 10000-10009），用来验证「避开已有节点区间」与端口冲突校验
NODES = {
    "count": 1,
    "nodes": [{
        "name": "old-hop", "file": "/etc/hysteria/old-hop.yaml",
        "listen": ":10000-10009", "sni": "bing.com", "state": "inactive",
        "active": False, "unit": "hysteria-server@old-hop.service",
        "protocol": "hysteria2",
        "hop": {"enabled": True, "range": "10000-10009",
                "first_port": 10000, "range_length": 10},
    }],
}

_FAKE_KCTL = """#!/bin/bash
rec="${PCC_TEST_HY2P_REC:-}"
if [[ -n "$rec" ]]; then printf '%s\\n' "$*" >> "$rec"; fi
d="${PCC_TEST_HY2P_DATA:-}"
case "$*" in
  *"capabilities"*) cat "$d/caps.json" ;;
  *"server ports free"*) python3 "$d/free.py" "$@" ;;
  *"server nodes"*) cat "$d/${PCC_TEST_HY2P_NODES:-nodes}.json" ;;
  *"server node create"*) cat "$d/create.json" ;;
  *)
    printf '%s\\n' '{"ok":true,"code":"OK","message":"","data":{},"meta":{"schema":1,"project":"hysteria2"}}' ;;
esac
"""

#: 假的端口探测：按 PCC_TEST_HY2P_MODE 决定返回什么
#:   plain    —— 从 --min 起连续 count 个（默认）
#:   avoid    —— 不管 --min 都从 10000 开始（模拟"内核先挑到已有节点区间"），
#:               PCC 必须把 --min 抬到 10010 再问一次
#:   occupied —— count=1 时把 start 报成 min+5（模拟"这个端口被占，建议下一个"）
_FREE_PY = r'''import json, sys, os
args = sys.argv[1:]
def val(flag, default=None):
    return args[args.index(flag) + 1] if flag in args else default
count = int(val("--count", "1"))
lo = int(val("--min", "10000"))
hi = int(val("--max", "65000"))
proto = val("--proto", "both")
mode = os.environ.get("PCC_TEST_HY2P_MODE", "plain")
if mode == "avoid":
    start = 10000 if lo <= 10000 else lo
elif mode == "occupied":
    start = lo + 5 if count == 1 else lo
else:
    start = lo
end = start + count - 1
if end > hi:
    print(json.dumps({"ok": False, "code": "CONFLICT",
                      "message": "在基准区间 %d-%d 里找不到连续 %d 个" % (lo, hi, count),
                      "data": {"suggestion": "提高 --min / 减小 --count",
                               "skipped": [], "skipped_count": 0},
                      "meta": {"schema": 1, "project": "hysteria2"}}))
    sys.exit(5)
doc = {"ok": True, "code": "OK", "message": "",
       "data": {"range": "%d-%d" % (start, end), "start": start, "end": end,
                "count": count, "base": [lo, hi], "proto": proto, "scanned_ms": 19,
                "skipped": [{"start": 9999, "range": "9999-10007", "blocked_count": 1,
                             "blocked": [{"port": 9999, "why": "example"}]}],
                "skipped_count": 1,
                "methods": ["ss -lun/-ltn", "TCP+UDP bind (0.0.0.0 & [::])",
                            "/etc/hysteria/*.yaml listen 区间"]},
       "meta": {"schema": 1, "project": "hysteria2"}}
print(json.dumps(doc))
'''


class _Base(unittest.TestCase):
    caps = CAPS_NEW

    def setUp(self):
        from pcc import kernelcli
        from pcc.config import CONFIG
        self.tmp = tempfile.mkdtemp(prefix="pcc-hy2ports-")
        self.dir = os.path.join(self.tmp, "hy2")
        os.makedirs(self.dir, exist_ok=True)
        self.data = os.path.join(self.tmp, "data")
        os.makedirs(self.data, exist_ok=True)
        self.rec = os.path.join(self.tmp, "calls.txt")
        self.old_env = {k: os.environ.get(k)
                        for k in (ENV_KCTL, ENV_REC, ENV_DATA, ENV_MODE, ENV_NODES)}
        os.environ[ENV_REC] = self.rec
        os.environ[ENV_DATA] = self.data
        os.environ[ENV_MODE] = "plain"
        os.environ.pop(ENV_NODES, None)
        kernelcli.invalidate()
        self.old_role = CONFIG.role
        CONFIG.role = "server"
        self._write_kctl(self.caps)

    def tearDown(self):
        from pcc import kernelcli
        from pcc.config import CONFIG
        CONFIG.role = self.old_role
        kernelcli.invalidate()
        for k, v in self.old_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def _doc(self, data):
        return {"ok": True, "code": "OK", "message": "", "data": data,
                "meta": {"schema": 1, "project": "hysteria2"}}

    def _write_kctl(self, caps) -> None:
        for name, data in (("caps.json", caps), ("nodes.json", NODES),
                           ("nodes-empty.json", {"count": 0, "nodes": []}),
                           ("create.json", CREATED_OK)):
            with open(os.path.join(self.data, name), "w", encoding="utf-8") as fh:
                json.dump(self._doc(data), fh, ensure_ascii=False)
        with open(os.path.join(self.data, "free.py"), "w", encoding="utf-8") as fh:
            fh.write(_FREE_PY)
        path = os.path.join(self.dir, "kctl.sh")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(_FAKE_KCTL)
        os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR | stat.S_IRUSR)
        os.environ[ENV_KCTL] = self.dir

    # ---------------------------------------------------------------- helpers
    def calls(self) -> list[str]:
        if not os.path.exists(self.rec):
            return []
        with open(self.rec, encoding="utf-8") as fh:
            return [ln.rstrip("\n") for ln in fh if ln.strip()]

    def _app(self):
        from pcc import api_hy2
        from pcc.web import App, Router

        class _Auth:
            def authenticate_user(self, req):
                req.ctx["user"] = {"id": 1, "username": "t", "role": "admin"}
                return req.ctx["user"]

            def check_csrf(self, req):
                return None

            def require_admin(self, req):
                return None

        ctx = type("Ctx", (), {"db": None, "hub": None, "reg": None,
                               "cfg": None, "probes": {}})()
        router = Router()
        api_hy2.register(router, ctx)
        app = App(router, None)
        app.auth = _Auth()
        return app

    def call(self, body, method="POST", path="/api/client/hysteria2/node"):
        from pcc.util import ApiError
        from pcc.web import Request
        req = Request()
        req.method = method
        req.path = path
        req.query = {}
        req.body = b"" if body is None else json.dumps(body).encode("utf-8")
        req.headers = {"content-type": "application/json"}
        req.ctx = {"user": {"username": "t"}, "csrf": True}
        req.client_ip = "127.0.0.1"
        app = self._app()
        try:
            resp = app.handle(req)
        except ApiError as e:
            return e.status, {"code": e.code, "message": e.message, "detail": e.detail}
        return getattr(resp, "status", 200), resp.body

    def overview(self) -> dict:
        status, body = self.call(None, method="GET",
                                 path="/api/client/hysteria2/overview")
        self.assertEqual(status, 200, body)
        return body


# ===================================================================== 1) hop-count
class HopCountRequestTest(_Base):
    """「填个数」= 请求体 `hop_count`，提交时优先 `--hop-count`（与 --hop 二选一）。"""

    def test_request_model_exposes_hop_count_default(self):
        create = self.overview()["create"]
        self.assertEqual(create["defaults"]["hop_count"], 10)
        self.assertEqual(create["defaults"]["hop_count_min"], 1)
        self.assertEqual(create["defaults"]["hop_count_max"], 100)
        # 「五位数以上」：自动挑选的扫描下限是 10000
        self.assertEqual(create["defaults"]["free_port_min"], 10000)
        hop = create["fields"]["hop"]
        self.assertTrue(hop["count"]["supported"], hop["count"])
        self.assertEqual(hop["count"]["default"], 10)
        self.assertEqual(hop["count"]["free_min"], 10000)
        self.assertEqual(hop["count"]["flag"], "--hop-count")

    def test_hop_count_reaches_kctl_as_hop_count(self):
        status, body = self.call({
            "name": "pcc-test1", "port": 10003, "domain": "bing.com",
            "hop_count": 10,
        })
        self.assertEqual(status, 200, body)
        create = [c for c in self.calls() if "server node create" in c]
        self.assertEqual(len(create), 1, self.calls())
        argv = create[0]
        self.assertIn("--hop-count 10", argv)
        self.assertNotIn("--hop ", argv)          # 优先 hop-count，不能再带手工区间
        self.assertEqual(body["node"]["hop_count"], 10)
        self.assertEqual(body["node"]["hop_pick"]["range"], "10003-10012")

    def test_hop_and_hop_count_are_mutually_exclusive(self):
        status, body = self.call({
            "name": "pcc-test1", "port": 10003, "domain": "bing.com",
            "hop": "10003-10012", "hop_count": 10,
        })
        self.assertEqual(status, 400, body)
        self.assertIn("二选一", body["message"])   # 说明怎么改，不是机器报错
        self.assertEqual([c for c in self.calls()
                          if "server node create" in c], [])

    def test_hop_count_out_of_range(self):
        for bad in (0, 101, -1):
            status, body = self.call({
                "name": "pcc-test1", "port": 10003, "domain": "bing.com",
                "hop_count": bad,
            })
            self.assertEqual(status, 400, (bad, body))
            self.assertIn("1-100", body["message"])
        self.assertEqual([c for c in self.calls()
                          if "server node create" in c], [])


# ===================================================================== 2) 端口自动挑选
class PortsFreeTest(_Base):
    """「自动挑选」端点：调 kctl server ports free --count N --min 10000，并避开已有节点区间。"""

    def test_ports_free_calls_kctl_with_five_digit_min(self):
        os.environ[ENV_NODES] = "nodes-empty"       # 本机没有已有节点：一次就够
        try:
            status, body = self.call({"count": 10},
                                     path="/api/client/hysteria2/ports/free")
        finally:
            os.environ.pop(ENV_NODES, None)
        self.assertEqual(status, 200, body)
        self.assertTrue(body["ok"], body)
        calls = [c for c in self.calls() if "server ports free" in c]
        self.assertEqual(len(calls), 1, self.calls())
        argv = calls[0]
        self.assertIn("--count 10", argv)
        self.assertIn("--min 10000", argv)        # 用户要的"五位数以上"
        self.assertIn("--max 65000", argv)
        self.assertIn("--proto both", argv)
        self.assertEqual(body["range"], "10000-10009")
        self.assertEqual((body["start"], body["end"]), (10000, 10009))
        self.assertEqual(body["count"], 10)
        self.assertEqual(body["scanned_ms"], 19)
        self.assertEqual(body["skipped_count"], 1)   # 内核的 skipped 原样透出
        self.assertIn("methods", body)

    def test_ports_free_avoids_existing_node_ranges(self):
        """内核先挑到已有节点占用的 10000-10009 → PCC 抬 --min 重试，最终给 10010-10019。"""
        os.environ[ENV_MODE] = "avoid"
        status, body = self.call({"count": 10},
                                 path="/api/client/hysteria2/ports/free")
        self.assertEqual(status, 200, body)
        self.assertEqual(body["range"], "10010-10019", body)
        self.assertEqual(body["attempts"], 2, body)
        self.assertEqual([r["node"] for r in body["avoided_node_ranges"]], ["old-hop"])
        mins = [c for c in self.calls() if "server ports free" in c]
        self.assertIn("--min 10010", mins[-1], mins)

    def test_ports_free_count_validation(self):
        for bad in (0, 101):
            status, body = self.call({"count": bad},
                                     path="/api/client/hysteria2/ports/free")
            self.assertEqual(status, 400, (bad, body))
            self.assertIn("1-100", body["message"])
        self.assertEqual([c for c in self.calls() if "server ports free" in c], [])

    def test_ports_free_conflict_is_409_with_kernel_message(self):
        os.environ[ENV_MODE] = "occupied"
        status, body = self.call({"count": 1, "min": 65000, "max": 65000},
                                 path="/api/client/hysteria2/ports/free")
        # 65500+5 越过 --max 65535 → 假 kctl 回 CONFLICT
        self.assertEqual(status, 409, body)
        self.assertEqual(body["code"], "conflict")
        self.assertEqual(body["detail"]["kctl_code"], "CONFLICT")


# ===================================================================== 3) 端口校验
class PortCheckTest(_Base):
    """端口字段的实时校验：范围 / 与已有节点区间 / 与真实占用 / 跳跃起点联动。"""

    def test_port_inside_existing_node_range(self):
        status, body = self.call({"port": 10005},
                                 path="/api/client/hysteria2/ports/check")
        self.assertEqual(status, 200, body)
        self.assertFalse(body["ok"])
        kinds = [r["kind"] for r in body["reasons"]]
        self.assertIn("node_range", kinds, body)
        self.assertIn("old-hop", json.dumps(body, ensure_ascii=False))
        self.assertIn("10000-10009", json.dumps(body, ensure_ascii=False))
        self.assertIn("old-hop", body["checked_against"][0])

    def test_occupied_port_gives_suggestion(self):
        os.environ[ENV_MODE] = "occupied"
        status, body = self.call({"port": 20000},
                                 path="/api/client/hysteria2/ports/check")
        self.assertEqual(status, 200, body)
        self.assertFalse(body["ok"])
        self.assertIn("occupied", [r["kind"] for r in body["reasons"]])
        self.assertEqual(body["suggestion"], 20005)   # 建议值来自内核探测，不是编的
        self.assertIn("20005", json.dumps(body["reasons"], ensure_ascii=False))

    def test_hop_start_must_equal_port(self):
        status, body = self.call({"port": 30000, "hop_start": 30001, "hop_end": 30009},
                                 path="/api/client/hysteria2/ports/check")
        self.assertEqual(status, 200, body)
        self.assertFalse(body["ok"])
        self.assertIn("hop_start", [r["kind"] for r in body["reasons"]])
        self.assertIn("起点", json.dumps(body["reasons"], ensure_ascii=False))

    def test_free_port_passes(self):
        status, body = self.call({"port": 30000, "hop_start": 30000, "hop_end": 30009},
                                 path="/api/client/hysteria2/ports/check")
        self.assertEqual(status, 200, body)
        self.assertTrue(body["ok"], body)
        self.assertEqual(body["reasons"], [])

    def test_port_out_of_range(self):
        status, body = self.call({"port": 70000},
                                 path="/api/client/hysteria2/ports/check")
        self.assertEqual(status, 200, body)
        self.assertFalse(body["ok"])
        self.assertIn("65535", json.dumps(body["reasons"], ensure_ascii=False))


# ===================================================================== 4) ECH 默认值
class EchDefaultTest(_Base):
    """ECH 默认值：实测内核能"现生成"→ 默认 own + 预填幌子域名 + 回传 configList。"""

    def test_default_is_own_when_kernel_can_generate(self):
        create = self.overview()["create"]
        ech = create["fields"]["ech"]
        self.assertEqual(ech["default_mode"], "own", ech)
        self.assertTrue(ech["mode_supported"])
        self.assertTrue(ech["public_name_supported"])
        self.assertEqual(ech["modes"], ["off", "own", "public"])
        self.assertIn("hysteria ech --public-name", ech["mode_note"])
        # "不开 ECH 也能连 / SNI 仍决定证书校验" 这两句必须在解释里（用户要求）
        self.assertIn("不开 ECH 也能连", ech["mode_note"])
        self.assertIn("内层 SNI", ech["mode_note"])

    def test_own_mode_request_body_and_config_list(self):
        status, body = self.call({
            "name": "pcc-test1", "port": 10003, "domain": "bing.com",
            "ech_mode": "own",          # 幌子域名不填 → 后端用伪装域名兜底
        })
        self.assertEqual(status, 200, body)
        argv = [c for c in self.calls() if "server node create" in c][0]
        self.assertIn("--ech-mode own", argv)
        self.assertIn("--ech-public-name bing.com", argv)
        # ⭐ 客户端要的 configList 必须透出来（前端一键复制）
        self.assertEqual(body["node"]["ech_config_list"], CREATED_OK["ech_config_list"])
        self.assertEqual(body["node"]["ech_mode"], "own")

    def test_public_mode_requires_domain(self):
        status, body = self.call({
            "name": "pcc-test1", "port": 10003, "domain": "bing.com",
            "ech_mode": "public",
        })
        self.assertEqual(status, 400, body)
        self.assertIn("发布域名", body["message"])
        self.assertEqual([c for c in self.calls()
                          if "server node create" in c], [])


# ===================================================================== 5) 旧 kctl 降级
class MidKctlDegradeTest(_Base):
    """中间版本 kctl：有 --hop 但没有 --hop-count / --ech-mode / server ports free。"""

    caps = CAPS_MID

    def test_only_the_missing_half_is_disabled(self):
        create = self.overview()["create"]
        hop = create["fields"]["hop"]
        # 手工区间还能用 → supported=True；但"填个数"置灰
        self.assertTrue(hop["supported"], hop)
        self.assertFalse(hop["count"]["supported"], hop["count"])
        self.assertIn("--hop-count", hop["count"]["reason"])
        ech = create["fields"]["ech"]
        self.assertTrue(ech["supported"])                 # 旧 on|off 还认
        self.assertFalse(ech["mode_supported"])
        self.assertEqual(ech["default_mode"], "off")      # 不能假装默认 own
        self.assertIn("--ech-mode", ech["mode_reason"])
        self.assertFalse(create["ports_free"]["supported"])
        self.assertIn("server ports free", create["ports_free"]["reason"])


class OldKctlDegradeTest(_Base):
    """老 kctl：一个可选开关都没有 → 四项全"不可设置"，且端口端点 409、提交不静默丢弃。"""

    caps = CAPS_OLD

    def test_fields_degrade_with_reason(self):
        create = self.overview()["create"]
        hop = create["fields"]["hop"]
        self.assertFalse(hop["supported"])
        self.assertFalse(hop["count"]["supported"])
        self.assertIn("--hop-count", hop["count"]["reason"])
        ech = create["fields"]["ech"]
        self.assertFalse(ech["supported"])
        self.assertFalse(ech["mode_supported"])
        self.assertEqual(ech["default_mode"], "off")      # 不能假装默认 own
        self.assertFalse(create["ports_free"]["supported"])
        self.assertIn("server ports free", create["ports_free"]["reason"])
        self.assertIn("port_hopping", create["constraints"]["unsupported_fields"])

    def test_ports_free_endpoint_is_409_on_old_kctl(self):
        status, body = self.call({"count": 10},
                                 path="/api/client/hysteria2/ports/free")
        self.assertEqual(status, 409, body)
        self.assertEqual(body["code"], "unsupported")
        self.assertIn("server ports free", body["message"])
        self.assertEqual([c for c in self.calls() if "server ports free" in c], [])

    def test_hop_count_request_is_rejected_not_dropped(self):
        status, body = self.call({
            "name": "pcc-test1", "port": 10003, "domain": "bing.com",
            "hop_count": 10,
        })
        self.assertEqual(status, 409, body)
        self.assertEqual(body["code"], "option_unsupported")
        self.assertIn("--hop-count", body["message"])
        # ★ 绝不静默丢弃：根本没有发 create
        self.assertEqual([c for c in self.calls()
                          if "server node create" in c], [])

    def test_ech_mode_request_is_rejected_not_dropped(self):
        status, body = self.call({
            "name": "pcc-test1", "port": 10003, "domain": "bing.com",
            "ech_mode": "own",
        })
        self.assertEqual(status, 409, body)
        self.assertEqual(body["code"], "option_unsupported")
        self.assertIn("--ech-mode", body["message"])
        self.assertEqual([c for c in self.calls()
                          if "server node create" in c], [])


if __name__ == "__main__":
    unittest.main()
