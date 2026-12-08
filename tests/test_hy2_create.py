"""建节点（`POST /api/client/hysteria2/node`）的契约测试。

三件事必须钉死，否则"Web 里建节点"就会退化成"PCC 自己拼配置"：

  1. **唯一写路径是 kctl**：请求最终必须变成 `kctl.sh server node create ...`，
     参数与 `kctl.sh`/`hy2-panel-b.sh` 真实支持的 7 个开关一一对应；
     留空的字段**一个都不传**（让内核用自己的默认值），不传就自己编。
  2. **填错不发请求**：名字/端口/证书路径/obfs/带宽不合法时返回 400，
     并且**一次都没有调用 kctl**（用假 kctl 的 argv 记录文件断言）。
  3. **不吞内核的报错**：kctl 回 5（已存在）/ VALIDATION_FAILED 时，
     原样把 code + message + errors 透出来；kctl 缺失/太旧时按钮就该是灰的。

假 kctl 只按 argv 输出写死的 JSON，并且把每次调用的 argv 记到文件里，
所以"有没有真的调 kctl""调用了什么参数"都是可断言的事实，不依赖本机环境。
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
ENV_REC = "PCC_TEST_HY2_REC"
ENV_DATA = "PCC_TEST_HY2_DATA"

#: 与面板 hy2-panel-b.sh:3777-3781 的成功 payload 同构（字段名逐字对齐）
CREATED_OK = {
    "ok": True, "created": True, "started": False, "name": "tokyo",
    "file": "/etc/hysteria/tokyo.yaml",
    "cert": "/etc/hysteria/server-tokyo.crt",
    "key": "/etc/hysteria/server-tokyo.key",
    "sni": "bing.com", "port": 18443, "obfs": False, "bandwidth": "",
    "unit": "hysteria-server@tokyo.service", "unit_template": True,
    "validated": True, "client_yaml": "/root/catmi/hy2/nodes/tokyo/client.yaml",
}

CAPS_OK = {
    "schema": 1, "role": "server",
    "entrypoints": {"menu": "hy2-panel-b.sh", "server": "hy2-panel-b.sh server"},
    "commands": {
        "server.nodes": {"supported": True},
        "server.node.create": {
            "supported": True, "since": 2, "isolated": False,
            "options": ["--name", "--domain", "--cert", "--key", "--port",
                        "--obfs", "--bandwidth"],
        },
    },
}


def _fake_kctl(caps: dict | None = CAPS_OK, create=None) -> str:
    """假 kctl：记录 argv + `cat` 写死的 JSON（不碰任何系统状态）。

    JSON 放进 data 目录由 shell `cat` 出来，避免在生成的脚本里做引号转义
    （转义最容易把"假 kctl"本身写成被测对象的一部分）。
    """
    create = create or {"mode": "ok"}
    if create["mode"] == "no_caps":
        caps_doc = {"ok": False, "code": "UNSUPPORTED", "message": "HY2 由 SSH 手工管理",
                    "data": None, "meta": {"schema": 1, "project": "hysteria2"}}
    else:
        caps_doc = {"ok": True, "code": "OK", "message": "", "data": caps,
                    "meta": {"schema": 1, "project": "hysteria2"}}
    if create["mode"] == "conflict":
        create_doc = {"ok": False, "code": "CONFLICT",
                      "message": "节点已存在: /etc/hysteria/tokyo.yaml",
                      "data": {"name": "tokyo", "errors": []},
                      "meta": {"schema": 1, "project": "hysteria2"}}
        rc = 5
    elif create["mode"] == "validation":
        create_doc = {"ok": False, "code": "VALIDATION_FAILED",
                      "message": "配置预检未通过, 已回滚本次新建 (节点未创建)",
                      "data": {"name": "tokyo", "errors": [
                          "端口冲突: 18443 已被 hysteria-server@tokyo 监听",
                          "证书与私钥不匹配"]},
                      "meta": {"schema": 1, "project": "hysteria2"}}
        rc = 1
    else:
        create_doc = {"ok": True, "code": "OK", "message": "created",
                      "data": CREATED_OK, "meta": {"schema": 1, "project": "hysteria2"}}
        rc = 0
    return {"caps": caps_doc, "create": create_doc, "rc": rc}


_FAKE_KCTL = """#!/bin/bash
rec="${PCC_TEST_HY2_REC:-}"
if [[ -n "$rec" ]]; then printf '%s\\n' "$*" >> "$rec"; fi
d="${PCC_TEST_HY2_DATA:-}"
case "$*" in
  *"capabilities"*) cat "$d/caps.json" ;;
  *"server node create"*) cat "$d/create.json"; exit "$(cat "$d/create.rc")" ;;
  *)
    printf '%s\\n' '{"ok":false,"code":"INVALID_ARGUMENT","message":"unknown","data":null,"meta":{"schema":1,"project":"hysteria2"}}'
    exit 2 ;;
esac
"""


class _Base(unittest.TestCase):
    create_mode = "ok"
    caps = CAPS_OK

    def setUp(self):
        from pcc import kernelcli
        from pcc.config import CONFIG
        self.tmp = tempfile.mkdtemp(prefix="pcc-hy2-create-")
        self.dir = os.path.join(self.tmp, "hy2")
        os.makedirs(self.dir, exist_ok=True)
        self.rec = os.path.join(self.tmp, "calls.txt")
        self.old_env = {k: os.environ.get(k) for k in (ENV_KCTL, ENV_REC, ENV_DATA)}
        # 源码缓存隔离（kctl 的第五条回退路径；见 kernelcli.find_kctl）
        self.old_cache = os.environ.get("PCC_SOURCE_CACHE")
        os.environ["PCC_SOURCE_CACHE"] = os.path.join(self.tmp, "cache")
        os.environ[ENV_REC] = self.rec
        kernelcli.invalidate()
        self.old_role = CONFIG.role
        CONFIG.role = "server"
        if self.caps is not None:
            self.write_kctl(self.caps)

    def tearDown(self):
        from pcc import kernelcli
        from pcc.config import CONFIG
        CONFIG.role = self.old_role
        kernelcli.invalidate()
        if getattr(self, "old_cache", None) is None:
            os.environ.pop("PCC_SOURCE_CACHE", None)
        else:
            os.environ["PCC_SOURCE_CACHE"] = self.old_cache
        for k, v in self.old_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def write_kctl(self, caps) -> str:
        files = _fake_kctl(caps, {"mode": self.create_mode})
        data = os.path.join(self.tmp, "data")
        os.makedirs(data, exist_ok=True)
        for name, doc in (("caps.json", files["caps"]), ("create.json", files["create"])):
            with open(os.path.join(data, name), "w", encoding="utf-8") as fh:
                json.dump(doc, fh, ensure_ascii=False)
        with open(os.path.join(data, "create.rc"), "w", encoding="utf-8") as fh:
            fh.write(str(files["rc"]))
        os.environ[ENV_DATA] = data
        path = os.path.join(self.dir, "kctl.sh")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(_FAKE_KCTL)
        os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR | stat.S_IRUSR)
        os.environ[ENV_KCTL] = self.dir
        return path

    # ---------------------------------------------------------------- helpers
    def calls(self) -> list[str]:
        if not os.path.exists(self.rec):
            return []
        with open(self.rec, encoding="utf-8") as fh:
            return [ln.rstrip("\n") for ln in fh if ln.strip()]

    def call(self, body, method="POST", path="/api/client/hysteria2/node"):
        """打真实路由（不 mock handler），返回 (status, body)。"""
        from pcc import api_hy2
        from pcc.util import ApiError
        from pcc.web import App, Request, Router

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
        req = Request()
        req.method = method
        req.path = path
        req.query = {}
        req.body = b"" if body is None else json.dumps(body).encode("utf-8")
        req.headers = {"content-type": "application/json"}
        req.ctx = {"user": {"username": "t"}, "csrf": True}
        req.client_ip = "127.0.0.1"
        try:
            resp = app.handle(req)
        except ApiError as e:
            return e.status, {"code": e.code, "message": e.message, "detail": e.detail}
        return getattr(resp, "status", 200), resp.body


# ===================================================================== 默认值
class DefaultsMatchPanelTest(unittest.TestCase):
    """表单默认值必须与内核面板 hy2-panel-b.sh 里"直接回车"的默认一致。

    断言的就是 `pcc.hy2.CREATE_DEFAULTS` 这一份常量（前端从接口取，不自己写死），
    注释里的 file:line 是核对依据。面板改默认值时这组断言要跟着改 —— 这正是
    我们想要的效果：两套默认值不允许悄悄漂移。
    """

    def test_values_come_from_the_panel(self):
        from pcc import hy2
        d = hy2.CREATE_DEFAULTS
        self.assertEqual(d["name_template"], "hnode{hhmm}")   # :1315
        self.assertEqual((d["port_min"], d["port_max"]), (10000, 20000))  # :204
        self.assertEqual(d["hop_range"], "30000-31000")       # :540
        self.assertFalse(d["obfs"])                           # :558 默认否
        self.assertFalse(d["ech"])                            # :587 默认否
        self.assertEqual(d["bandwidth"], "")                  # :690 默认不写
        self.assertEqual(d["congestion"], "default")          # :676 选项 1
        self.assertEqual(d["bbr_profile"], "standard")        # :683
        self.assertEqual(d["masq_domains"],
                         ["bing.com", "cloudflare.com", "microsoft.com", "apple.com"])  # :150

    def test_defaults_are_exposed_for_the_form(self):
        from pcc import hy2
        avail = hy2.create_availability()
        self.assertIn("defaults", avail)
        self.assertIn("constraints", avail)
        c = avail["constraints"]
        self.assertEqual(c["name_re"], r"^[a-z0-9][a-z0-9_-]{0,23}$")
        self.assertEqual((c["port_min"], c["port_max"]), (1, 65535))
        self.assertIn("default", c["reserved_names"])
        # kctl 不接受的字段必须如实标出来，不能让表单假装能填
        self.assertIn("port_hopping", c["unsupported_fields"])
        self.assertIn("congestion", c["unsupported_fields"])

    def test_defaults_are_documented_on_the_backend(self):
        """`--json` 的用法说明与 kctl.sh:30 的用法行同源（参数表不许自己发明）。"""
        from pcc import hy2
        args = hy2.create_args({"name": "tokyo", "port": 18443, "domain": "bing.com",
                                "cert": "", "key": "", "obfs": "", "bandwidth": ""})
        self.assertEqual(args, ["server", "node", "create",
                                "--name", "tokyo", "--port", "18443",
                                "--domain", "bing.com"])


# ===================================================================== 成功路径
class CreateSuccessTest(_Base):

    def test_creates_through_kctl_and_passes_options(self):
        status, body = self.call({
            "name": "tokyo", "port": 18443, "domain": "bing.com",
            "obfs": "s3cret-obfs", "bandwidth_up": "100", "bandwidth_down": "200 mbps",
        })
        self.assertEqual(status, 200, body)
        self.assertTrue(body["ok"])
        self.assertEqual(body["node"]["name"], "tokyo")
        self.assertEqual(body["node"]["port"], 18443)
        self.assertEqual(body["node"]["unit"], "hysteria-server@tokyo.service")
        self.assertFalse(body["node"]["started"])
        self.assertTrue(any("没有启动" in n for n in body["notes"]))
        # 内核的 argv 真的被调起来了，且参数顺序/内容可核对
        calls = self.calls()
        create = [c for c in calls if "server node create" in c]
        self.assertEqual(len(create), 1, calls)
        self.assertIn("--name tokyo", create[0])
        self.assertIn("--port 18443", create[0])
        self.assertIn("--domain bing.com", create[0])
        self.assertIn("--obfs s3cret-obfs", create[0])
        self.assertIn("--bandwidth 100:200 mbps", create[0])
        # 回显给前端的命令里 obfs 口令必须打码（它是口令）
        self.assertIn("***", body["command"])
        self.assertNotIn("s3cret-obfs", json.dumps(body["command"]))

    def test_blank_optional_fields_are_not_sent_at_all(self):
        """① 只填必填项、其余留空 → 请求体/argv 里不含未填字段（让内核用默认）。"""
        status, body = self.call({
            "name": "tokyo", "port": 18443, "domain": "bing.com",
            "cert": "", "key": "", "obfs": "", "bandwidth": "",
            "bandwidth_up": "", "bandwidth_down": "",
        })
        self.assertEqual(status, 200, body)
        argv = " ".join(body["command"])
        for flag in ("--obfs", "--bandwidth", "--cert", "--key"):
            self.assertNotIn(flag, argv)
        calls = [c for c in self.calls() if "server node create" in c]
        self.assertEqual(len(calls), 1)
        for flag in ("--obfs", "--bandwidth", "--cert", "--key"):
            self.assertNotIn(flag, calls[0])

    def test_only_name_is_rejected_before_any_kctl_call(self):
        """名字之外什么都不传：kctl 没有这些默认值 → 400，且不调 kctl。"""
        status, body = self.call({"name": "tokyo"})
        self.assertEqual(status, 400, body)
        joined = body["message"]
        self.assertIn("端口", joined)
        self.assertIn("域名", joined)
        self.assertEqual(self.calls(), [])

    def test_empty_strings_mean_not_provided(self):
        """显式空串 = 没填：不许变成空参数递给内核（也不许用 0 当端口）。"""
        status, body = self.call({
            "name": "tokyo", "port": "", "domain": "",
            "cert": "", "key": "", "obfs": "", "bandwidth": "",
            "bandwidth_up": "", "bandwidth_down": "",
        })
        self.assertEqual(status, 400, body)
        self.assertEqual(self.calls(), [])

    def test_port_zero_and_bool_are_rejected(self):
        for bad in (0, True, 65536):
            status, resp = self.call({"name": "tokyo", "port": bad,
                                      "domain": "bing.com"})
            self.assertEqual(status, 400, resp)
            self.assertIn("端口", resp["message"])
        self.assertEqual(self.calls(), [])

    def test_certificate_paths_are_passed_through(self):
        crt = os.path.join(self.tmp, "server.crt")
        key = os.path.join(self.tmp, "server.key")
        for p in (crt, key):
            with open(p, "w", encoding="utf-8") as fh:
                fh.write("x")
        status, body = self.call({"name": "tokyo", "port": 18443,
                                  "cert": crt, "key": key})
        self.assertEqual(status, 200, body)
        calls = [c for c in self.calls() if "server node create" in c]
        self.assertIn(f"--cert {crt} --key {key}", calls[0])
        # 证书与域名二选一：没填域名就不该冒出一个 --domain
        self.assertNotIn("--domain", calls[0])


# ===================================================================== 校验（不调 kctl）
class CreateValidationTest(_Base):

    def _reject(self, body, *needles):
        status, resp = self.call(body)
        self.assertEqual(status, 400, resp)
        self.assertEqual(resp["code"], "bad_request")
        for n in needles:
            self.assertIn(n, resp["message"])
        self.assertEqual(self.calls(), [], "校验失败时一次都不该调 kctl")
        return resp

    def test_bad_name(self):
        self._reject({"name": "Tokyo", "port": 18443, "domain": "bing.com"}, "节点名")
        self._reject({"name": "a" * 25, "port": 18443, "domain": "bing.com"}, "节点名")

    def test_reserved_name(self):
        self._reject({"name": "default", "port": 18443, "domain": "bing.com"}, "保留名")

    def test_port_out_of_range(self):
        for port in (0, 65536, "abc", -1):
            resp = self._reject({"name": "tokyo", "port": port,
                                 "domain": "bing.com"}, "端口")
            self.assertIn("端口", resp["message"])

    def test_missing_certificate_file(self):
        self._reject({"name": "tokyo", "port": 18443,
                      "cert": "/nonexistent/a.crt", "key": "/nonexistent/a.key"},
                     "不存在")

    def test_cert_and_key_must_come_together(self):
        crt = os.path.join(self.tmp, "server.crt")
        with open(crt, "w", encoding="utf-8") as fh:
            fh.write("x")
        self._reject({"name": "tokyo", "port": 18443, "cert": crt}, "同时提供")

    def test_domain_and_cert_are_exclusive(self):
        crt = os.path.join(self.tmp, "server.crt")
        key = os.path.join(self.tmp, "server.key")
        for p in (crt, key):
            with open(p, "w", encoding="utf-8") as fh:
                fh.write("x")
        self._reject({"name": "tokyo", "port": 18443, "domain": "bing.com",
                      "cert": crt, "key": key}, "二选一")

    def test_bad_domain(self):
        self._reject({"name": "tokyo", "port": 18443, "domain": "bi ng.com"}, "域名")

    def test_bad_obfs_charset(self):
        self._reject({"name": "tokyo", "port": 18443, "domain": "bing.com",
                      "obfs": "带空格 的密码"}, "obfs")

    def test_bandwidth_must_be_a_pair(self):
        self._reject({"name": "tokyo", "port": 18443, "domain": "bing.com",
                      "bandwidth_up": "100"}, "上下行")

    def test_bad_bandwidth_unit(self):
        self._reject({"name": "tokyo", "port": 18443, "domain": "bing.com",
                      "bandwidth_up": "100", "bandwidth_down": "200 parsecs"}, "下行带宽")


# ===================================================================== 内核回错透出
class CreateKernelErrorsTest(_Base):
    create_mode = "conflict"

    def test_conflict_is_surfaced_verbatim(self):
        status, body = self.call({"name": "tokyo", "port": 18443,
                                  "domain": "bing.com"})
        self.assertEqual(status, 409, body)          # 5 冲突 → 409
        self.assertEqual(body["code"], "conflict")
        self.assertIn("节点已存在", body["message"])   # 内核原文，不换成"失败了"
        self.assertEqual(body["detail"]["kctl_code"], "CONFLICT")
        self.assertIn("节点已存在", body["detail"]["kctl_message"])


class CreateValidationFailedTest(_Base):
    create_mode = "validation"

    def test_kernel_validation_errors_are_surfaced(self):
        status, body = self.call({"name": "tokyo", "port": 18443,
                                  "domain": "bing.com"})
        self.assertEqual(status, 400, body)
        self.assertEqual(body["code"], "validation_failed")
        self.assertIn("预检未通过", body["message"])
        self.assertIn("端口冲突", body["message"])
        self.assertEqual(len(body["detail"]["errors"]), 2)
        self.assertIn("证书与私钥不匹配", " ".join(body["detail"]["errors"]))


# ===================================================================== 不可用 / 越权
class CreateUnavailableTest(_Base):
    caps = None      # 不写 kctl.sh

    def test_missing_kctl_is_503_with_reason(self):
        status, body = self.call({"name": "tokyo", "port": 18443,
                                  "domain": "bing.com"})
        self.assertEqual(status, 503, body)
        self.assertEqual(body["code"], "create_unavailable")
        self.assertIn("kctl", body["message"])
        self.assertIn("不会自己去写", body["message"])


class CreateOldKctlTest(_Base):
    create_mode = "no_caps"

    def test_old_kctl_is_reported_not_guessed(self):
        status, body = self.call({"name": "tokyo", "port": 18443,
                                  "domain": "bing.com"})
        self.assertEqual(status, 409, body)
        self.assertEqual(body["code"], "create_unavailable")
        self.assertIn("能力清单", body["message"])
        self.assertIn("server node create", body["message"])
        # 能力不支持时也不能真去建
        self.assertEqual([c for c in self.calls() if "server node create" in c], [])

    def test_overview_marks_create_unavailable(self):
        from pcc import hy2
        avail = hy2.create_availability()
        self.assertFalse(avail["available"])
        self.assertTrue(avail["reason"])


class CreateRoleGateTest(_Base):

    def test_client_role_is_denied(self):
        from pcc.config import CONFIG
        CONFIG.role = "client"
        status, body = self.call({"name": "tokyo", "port": 18443,
                                  "domain": "bing.com"})
        self.assertEqual(status, 403, body)
        self.assertEqual(body["code"], "role_denied")
        self.assertEqual(self.calls(), [])


# ===================================================================== 证书候选
class CertificateCandidatesTest(_Base):

    def test_candidates_are_readonly_and_explained(self):
        from pcc import certs
        old = certs.usable_certs
        certs.usable_certs = lambda **kw: [
            certs.CertInfo(domain="example.com", cert_path="/etc/x/fullchain.pem",
                           key_path="/etc/x/privkey.pem", days_left=42,
                           trusted_ca=True, usable=True)]
        try:
            status, body = self.call(None, method="GET",
                                     path="/api/client/hysteria2/node/certificates")
        finally:
            certs.usable_certs = old
        self.assertEqual(status, 200, body)
        self.assertEqual(body["candidates"][0]["domain"], "example.com")
        self.assertEqual(body["candidates"][0]["days_left"], 42)
        # 只读：只回路径与天数，不回私钥内容
        self.assertEqual(set(body["candidates"][0]),
                         {"domain", "cert_path", "key_path", "days_left",
                          "trusted_ca", "self_signed", "source_dir"})

    def test_empty_scan_explains_self_signed(self):
        from pcc import certs
        old = certs.usable_certs
        certs.usable_certs = lambda **kw: []
        try:
            status, body = self.call(None, method="GET",
                                     path="/api/client/hysteria2/node/certificates")
        finally:
            certs.usable_certs = old
        self.assertEqual(status, 200, body)
        self.assertEqual(body["candidates"], [])
        self.assertIn("自签", body["reason"])


if __name__ == "__main__":
    unittest.main()
