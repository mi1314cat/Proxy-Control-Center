"""自定义建节点：内核字段表（schema）+ 带参数创建（create --params）。

钉住四条（对应 `handoff/design-2026-12-09/NODE-SCHEMA-CONTRACT.md`）：

  1. 内核没实现 → `supported:false` + `reason`，`fields` 为空：**PCC 不编字段**；
  2. 内核给了 → 字段/预置/联动条件**原样透传**（枚举与默认值不另存一份）；
  3. PCC 只做提前拦截：未知键 / 必填缺失 / 类型越界在**调内核之前**就拒，
     文案指名道姓（错误回执带 `field`）；
  4. `create` 透传给内核的 argv 必须就是
     `server node create --proto <p> --params '<json>'`，且密钥字段不回显。

全部用 monkeypatch 打桩，不连真机、不碰宿主 kctl。
"""
from __future__ import annotations

import copy
import json
import os
import shutil
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))

from pcc import kernelcli, node_schema, util  # noqa: E402

#: 一份"像内核会返回的"字段表（xray vless，形状照契约，含联动/密钥/派生）
SCHEMA_DATA = {
    "kernel": "xray",
    "proto": "vless",
    "protocol_label": "VLESS",
    # 真实内核（xray）会把它也列进 fields；协议是命令级参数，PCC 不重复要求
    "protocols": ["vless", "trojan", "vmess"],
    "presets": [
        {"id": "1", "label": "① 隐匿优先", "tier": "core",
         "params": {"transport": "ws", "cert_mode": "reality"},
         "note": "不需要域名和证书"},
    ],
    "fields": [
        {"name": "proto", "label": "协议", "type": "enum",
         "values": ["vless", "trojan", "vmess"], "default": None, "required": True,
         "group": "basic", "help": "建节点的协议"},
        {"name": "preset", "label": "预置档", "type": "enum", "values": ["1", "2"],
         "default": "1", "group": "preset", "value_labels": {"1": "① 隐匿优先"}},
        {"name": "port", "label": "端口", "type": "port", "default": None,
         "group": "basic"},
        {"name": "tier", "label": "接入方式", "type": "enum", "values": ["cdn", "nginx"],
         "default": "cdn", "group": "basic"},
        {"name": "transport", "label": "传输", "type": "enum", "values": ["raw", "ws"],
         "default": "raw", "group": "transport"},
        {"name": "path", "label": "路径", "type": "path", "default": "/auto",
         "show_if": {"transport": ["ws", "http"]}, "group": "transport"},
        {"name": "cert_mode", "label": "证书", "type": "enum",
         "values": ["reality", "self"], "default": "reality", "group": "security"},
        {"name": "sni", "label": "SNI/域名", "type": "domain", "required": True,
         "show_if": {"cert_mode": ["reality"]}, "group": "security"},
        {"name": "uuid", "label": "UUID", "type": "secret", "default": None,
         "group": "auth", "secret": True, "help": "留空自动生成"},
        {"name": "ech", "label": "ECH", "type": "bool", "default": False,
         "group": "advanced", "advanced": True, "show_if": {"tier": ["cdn"]}},
        {"name": "flow", "label": "Flow", "type": "enum", "values": ["vision", "none"],
         "default": "vision", "group": "advanced", "derived": True},
    ],
    "meta": {"schema_version": 1, "kernel_version": "26.3.27"},
}

#: 能力表：这两条是新契约里的（since:2）
CAPS_OK = {"commands": {
    "server.node.schema": {"supported": True},
    "server.node.create.params": {"supported": True},
}}


def _schema_doc(data=None, ok="ok"):
    return {"ok": True, "code": "OK", "message": ok,
            "data": copy.deepcopy(SCHEMA_DATA if data is None else data)}


def _created_doc(extra=None):
    data = {"kernel": "xray", "node": "x-vless01-reality", "protocol": "vless",
            "port": 30001, "transport": "raw", "security": "reality",
            "flow": "xtls-rprx-vision",
            "used_defaults": ["port", "uuid", "reality_keypair"],
            "effective": {"transport": "raw"}}
    data.update(extra or {})
    return {"ok": True, "code": "OK", "message": "created", "data": data}


def _calls_of(calls, verb):
    return [c for c in calls if verb in c[1]]


class _SchemaCase(unittest.TestCase):
    """公共打桩：capabilities + call，并清掉 schema 缓存。"""

    def setUp(self):
        self.calls = []
        self._call = kernelcli.call
        self._caps = kernelcli.capabilities
        node_schema.invalidate()
        kernelcli.capabilities = lambda project: copy.deepcopy(CAPS_OK)

    def tearDown(self):
        kernelcli.call = self._call
        kernelcli.capabilities = self._caps
        node_schema.invalidate()

    def stub(self, schema_doc=None, created_doc=None, schema_error=None,
             create_error=None):
        """装一个"假内核"：schema 与 create 各回各的（argv 全记下来）。"""

        def fake(project, *args, **kw):
            self.calls.append((project, tuple(args), kw))
            if "schema" in args:
                if schema_error is not None:
                    raise schema_error
                return copy.deepcopy(schema_doc if schema_doc is not None
                                     else _schema_doc())
            if create_error is not None:
                raise create_error
            return copy.deepcopy(created_doc if created_doc is not None
                                 else _created_doc())

        kernelcli.call = fake
        return fake


# ============================================================ schema：如实、透传
class SchemaGetTests(_SchemaCase):
    def test_unsupported_is_reported_truthfully_without_fields(self):
        self.stub(schema_error=kernelcli.CliError(
            "xray", "UNSUPPORTED", "协议 vmess 不支持自定义建站（内核无问答应层）"))
        doc = node_schema.get("xray", "vmess")
        self.assertFalse(doc["supported"])
        self.assertEqual(doc["fields"], [], "内核没实现就不能编字段")
        self.assertEqual(doc["presets"], [])
        self.assertEqual(doc["code"], "UNSUPPORTED")
        self.assertIn("无问答应层", doc["reason"])

    def test_capability_declared_unsupported_skips_the_call(self):
        kernelcli.capabilities = lambda project: {"commands": {
            "server.node.schema": {"supported": False, "reason": "内核侧还没加 schema 子命令"}}}
        self.stub()
        doc = node_schema.get("xray", "vless")
        self.assertFalse(doc["supported"])
        self.assertIn("schema 子命令", doc["reason"])
        self.assertEqual(self.calls, [], "能力表已说不支持，就不该再去跑命令")

    def test_missing_kctl_is_reported_not_crashed(self):
        self.stub(schema_error=kernelcli.CliError(
            "xray", "DEPENDENCY_MISSING", "未找到 xray 的 kctl.sh"))
        doc = node_schema.get("xray", "vless")
        self.assertFalse(doc["supported"])
        self.assertEqual(doc["code"], "DEPENDENCY_MISSING")
        self.assertIn("kctl.sh", doc["reason"])

    def test_malformed_payload_becomes_unsupported(self):
        self.stub(schema_doc={"ok": True, "code": "OK", "message": "ok",
                              "data": {"kernel": "xray", "proto": "vless"}})
        doc = node_schema.get("xray", "vless")
        self.assertFalse(doc["supported"])
        self.assertIn("字段表为空或形状不对", doc["reason"])

    def test_fields_and_presets_pass_through_verbatim(self):
        self.stub()
        doc = node_schema.get("xray", "vless")
        self.assertTrue(doc["supported"])
        self.assertEqual(doc["reason"], "")
        self.assertEqual(doc["kernel"], "xray")
        self.assertEqual(doc["protocol_label"], "VLESS")
        # 字段表逐项原样（含 show_if / required / secret / derived / values）
        self.assertEqual(doc["fields"], SCHEMA_DATA["fields"])
        self.assertEqual(doc["presets"], SCHEMA_DATA["presets"])
        self.assertEqual(doc["meta"], SCHEMA_DATA["meta"])
        self.assertEqual(doc["protocols"], SCHEMA_DATA["protocols"])
        # 调用的 argv 就是契约里的那条只读命令
        self.assertEqual(self.calls[0][1],
                         ("server", "node", "schema", "--proto", "vless"))
        self.assertEqual(self.calls[0][2].get("timeout"), 60)

    def test_cache_is_invalidatable_and_refreshable(self):
        self.stub()
        node_schema.get("xray", "vless")
        node_schema.get("xray", "vless")
        self.assertEqual(len(self.calls), 1, "60s 内同一 (project, proto) 只探一次")
        node_schema.get("xray", "vless", refresh=True)
        self.assertEqual(len(self.calls), 2)
        node_schema.invalidate("xray")
        node_schema.get("xray", "vless")
        self.assertEqual(len(self.calls), 3)

    def test_bad_project_or_proto_is_a_400(self):
        self.stub()
        with self.assertRaises(util.ApiError) as cm:
            node_schema.get("nginx", "vless")
        self.assertEqual(cm.exception.status, 400)
        with self.assertRaises(util.ApiError):
            node_schema.get("xray", "  ")


# ============================================================ 校验：提前拦截
class ValidateTests(_SchemaCase):
    def setUp(self):
        super().setUp()
        self.stub()
        self.doc = node_schema.get("xray", "vless")

    def test_unknown_key_is_rejected_and_names_the_field(self):
        _clean, errors = node_schema.validate(
            self.doc, {"nope": 1, "sni": "a.example.com"})
        self.assertEqual(len(errors), 1)
        self.assertEqual(errors[0]["field"], "nope")
        self.assertIn("未知参数", errors[0]["message"])
        self.assertIn("transport", errors[0]["message"])   # 顺带把可用字段说清

    def test_required_missing_is_rejected(self):
        _clean, errors = node_schema.validate(self.doc, {})
        self.assertEqual([e["field"] for e in errors], ["sni"])
        self.assertIn("缺少必填项", errors[0]["message"])

    def test_required_follows_show_if(self):
        # cert_mode=self → SNI 在字段表里被 show_if 隐藏，就不该要求填
        clean, errors = node_schema.validate(self.doc, {"cert_mode": "self"})
        self.assertEqual(errors, [])
        self.assertEqual(clean["cert_mode"], "self")

    def test_required_if_condition(self):
        doc = {"supported": True, "proto": "vless", "fields": [
            {"name": "security", "type": "enum", "values": ["tls", "none"],
             "default": "none"},
            {"name": "domain", "type": "domain",
             "required_if": {"security": ["tls"]}},
        ]}
        self.assertEqual(node_schema.validate(doc, {})[1], [])
        _clean, errors = node_schema.validate(doc, {"security": "tls"})
        self.assertEqual([e["field"] for e in errors], ["domain"])

    def test_port_range_and_numeric_strings(self):
        _clean, errors = node_schema.validate(
            self.doc, {"sni": "a.example.com", "port": 70000})
        self.assertIn("1-65535", errors[0]["message"])
        _clean, errors = node_schema.validate(
            self.doc, {"sni": "a.example.com", "port": "abc"})
        self.assertIn("必须是整数", errors[0]["message"])
        clean, errors = node_schema.validate(
            self.doc, {"sni": "a.example.com", "port": "30001"})
        self.assertEqual(errors, [])
        self.assertEqual(clean["port"], 30001, "数字字符串要规范化成 int 再发给内核")

    def test_enum_values_come_from_the_schema(self):
        _clean, errors = node_schema.validate(
            self.doc, {"sni": "a.example.com", "transport": "kcp"})
        self.assertEqual(errors[0]["field"], "transport")
        self.assertIn("raw / ws", errors[0]["message"])
        self.assertIn("只能是", errors[0]["message"])

    def test_bool_and_domain_and_path_types(self):
        _clean, errors = node_schema.validate(
            self.doc, {"sni": "a.example.com", "ech": "yes"})
        self.assertIn("true / false", errors[0]["message"])
        _clean, errors = node_schema.validate(
            self.doc, {"sni": "http://a.example.com"})
        self.assertIn("不合法", errors[0]["message"])
        _clean, errors = node_schema.validate(
            self.doc, {"sni": "a.example.com", "transport": "ws", "path": "pcc-x"})
        self.assertIn("必须以 / 开头", errors[0]["message"])

    def test_hidden_field_is_dropped_not_sent(self):
        clean, errors = node_schema.validate(
            self.doc, {"sni": "a.example.com", "transport": "raw", "path": "/pcc-x"})
        self.assertEqual(errors, [])
        self.assertNotIn("path", clean, "transport=raw 时内核不看 path")

    def test_derived_field_is_ignored_not_rejected(self):
        clean, errors = node_schema.validate(
            self.doc, {"sni": "a.example.com", "flow": "none"})
        self.assertEqual(errors, [])
        self.assertNotIn("flow", clean)

    def test_empty_values_are_left_to_the_kernel(self):
        clean, errors = node_schema.validate(
            self.doc, {"sni": "a.example.com", "path": "", "port": None})
        self.assertEqual(errors, [])
        self.assertEqual(clean, {"sni": "a.example.com"})


# ============================================================ 协议：命令级参数
class CommandFieldTests(_SchemaCase):
    """`proto` 是 `--proto` 给的；schema 里即使有它（xray 就有），也不该再要求一遍。"""

    def test_proto_field_is_not_a_form_requirement(self):
        doc = {"supported": True, "proto": "vless", "fields": [
            {"name": "proto", "type": "enum", "values": ["vless", "trojan"],
             "required": True, "default": None},
            {"name": "port", "type": "port", "default": None},
        ]}
        clean, errors = node_schema.validate(doc, {})
        self.assertEqual(errors, [])
        self.assertNotIn("proto", clean)
        self.assertEqual(node_schema.effective_values(doc, {}).get("proto"), "vless")

    def test_proto_in_params_is_dropped_not_forwarded(self):
        self.stub()
        doc = node_schema.get("xray", "vless")
        self.calls.clear()
        node_schema.create("xray", "vless",
                           {"proto": "trojan", "port": 30001,
                            "sni": "a.example.com"}, schema=doc)
        self.assertEqual(self.calls[0][1], (
            "server", "node", "create", "--proto", "vless", "--params",
            '{"port": 30001, "sni": "a.example.com"}'),
            "协议只从 --proto 走，params 里不留第二份")


# ============================================================ create：argv 透传
class CreateTests(_SchemaCase):
    def setUp(self):
        super().setUp()
        self.doc = None

    def _doc(self):
        if self.doc is None:
            self.stub()
            self.doc = node_schema.get("xray", "vless")
            self.calls.clear()
        return self.doc

    def test_argv_is_proto_plus_params_json(self):
        doc = self._doc()
        params = {"transport": "ws", "path": "/pcc-x", "sni": "a.example.com"}
        res = node_schema.create("xray", "vless", params, schema=doc)
        self.assertEqual(len(self.calls), 1, "给了 schema 就不该再探一次")
        self.assertEqual(self.calls[0][1], (
            "server", "node", "create", "--proto", "vless", "--params",
            '{"transport": "ws", "path": "/pcc-x", "sni": "a.example.com"}'))
        self.assertEqual(self.calls[0][2].get("timeout"), 180)
        self.assertTrue(res["ok"])
        self.assertEqual(res["node"], "x-vless01-reality")
        self.assertEqual(res["port"], 30001)
        self.assertEqual(res["used_defaults"], ["port", "uuid", "reality_keypair"])
        self.assertEqual(res["submitted"], ["path", "sni", "transport"])

    def test_secret_values_are_never_echoed(self):
        doc = self._doc()
        res = node_schema.create("xray", "vless",
                                 {"sni": "a.example.com", "uuid": "uuid-secret-123"},
                                 schema=doc)
        self.assertIn("uuid-secret-123", self.calls[0][1][-1])  # 用户真填了 → 交给内核
        dumped = json.dumps(res, ensure_ascii=False)
        self.assertNotIn("uuid-secret-123", dumped, "密钥不回显")

    def test_derived_values_come_from_effective_when_top_level_is_missing(self):
        doc = self._doc()
        self.stub(created_doc=_created_doc({
            "transport": None, "security": None,
            "effective": {"transport": "ws", "security": "reality"}}))
        res = node_schema.create("xray", "vless",
                                 {"sni": "a.example.com", "transport": "ws"},
                                 schema=doc)
        self.assertEqual(res["transport"], "ws")
        self.assertEqual(res["security"], "reality")

    def test_unknown_key_never_reaches_the_kernel(self):
        doc = self._doc()
        with self.assertRaises(node_schema.ParamsError) as cm:
            node_schema.create("xray", "vless", {"sni": "a.example.com", "nope": 1},
                               schema=doc)
        self.assertEqual(cm.exception.errors[0]["field"], "nope")
        self.assertEqual(self.calls, [], "提前拦截就不该调内核")

    def test_required_missing_never_reaches_the_kernel(self):
        doc = self._doc()
        with self.assertRaises(node_schema.ParamsError):
            node_schema.create("xray", "vless", {"port": 30001}, schema=doc)
        self.assertEqual(self.calls, [])

    def test_unsupported_schema_raises_unsupported(self):
        with self.assertRaises(node_schema.Unsupported) as cm:
            node_schema.create("xray", "vmess", {}, schema={
                "supported": False, "project": "xray", "proto": "vmess",
                "fields": [], "reason": "协议 vmess 没有问答应层",
                "code": "UNSUPPORTED"})
        self.assertIn("问答应层", cm.exception.reason)

    def test_legacy_kctl_without_params_is_refused(self):
        kernelcli.capabilities = lambda project: {"commands": {
            "server.node.create": {"supported": True}}}
        doc = self._doc()
        with self.assertRaises(node_schema.Unsupported) as cm:
            node_schema.create("xray", "vless", {"sni": "a.example.com"}, schema=doc)
        self.assertIn("server node create --params", cm.exception.reason)
        self.assertEqual(self.calls, [], "旧 kctl 会静默丢参数，所以不许把参数交给它")

    def test_kernel_refusal_propagates_as_cli_error(self):
        doc = self._doc()
        self.stub(create_error=kernelcli.CliError(
            "xray", "INVALID_ARGUMENT", "transport=kcp 不在白名单"))
        with self.assertRaises(kernelcli.CliError) as cm:
            node_schema.create("xray", "vless", {"sni": "a.example.com"}, schema=doc)
        self.assertEqual(cm.exception.code, "INVALID_ARGUMENT")

    def test_only_one_create_at_a_time(self):
        with node_schema.exclusive(project="xray", proto="vless", actor="tester"):
            with self.assertRaises(util.ApiError) as cm:
                with node_schema.exclusive(project="xray", proto="vless"):
                    pass
        self.assertEqual(cm.exception.status, 409)
        self.assertEqual(cm.exception.detail["active"]["project"], "xray")
        # 锁释放后立刻可以再建
        with node_schema.exclusive(project="xray", proto="vless"):
            pass


# ============================================================ API：权限/审计/并发
class ApiTests(unittest.TestCase):
    """真路由 + 真 session + 假内核（不连真机）。"""

    def setUp(self):
        from pcc.config import CONFIG
        self.CONFIG = CONFIG
        self.tmp = tempfile.mkdtemp(prefix="pcc-node-schema-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self._saved = {k: getattr(CONFIG, k) for k in
                       ("role", "data_dir", "etc_dir", "state_dir")}
        for k, v in self._saved.items():
            self.addCleanup(setattr, CONFIG, k, v)
        CONFIG.role = "server"
        CONFIG.data_dir = os.path.join(self.tmp, "data")
        CONFIG.etc_dir = os.path.join(self.tmp, "etc")
        CONFIG.state_dir = os.path.join(self.tmp, "data", "state")
        CONFIG.ensure_dirs()

        from pcc import api_install
        from pcc.auth import AuthManager
        from pcc.context import Ctx
        from pcc.db import Database
        from pcc.hub import Hub
        from pcc.web import App, Router
        self.db = Database(CONFIG.db_path)
        self.db.init()
        self.db.insert("hosts", {"id": "local", "name": "local", "address": "127.0.0.1",
                                 "kind": "local", "transport": "local", "notes": "",
                                 "enabled": 1, "created_at": 1, "updated_at": 1})
        self.auth = AuthManager(self.db)
        self.auth.create_user("admin", "Admin-Pass-2026!x", role="admin")
        self.auth.create_user("viewer", "Viewer-Pass-2026!x", role="viewer")
        self.ctx = Ctx(db=self.db, auth=self.auth, hub=Hub(self.db), reg=None,
                       cfg=CONFIG)
        router = Router()
        api_install.register(router, self.ctx)
        self.app = App(router, self.auth)
        admin_sess = self.auth.login("admin", "Admin-Pass-2026!x", "127.0.0.1", "test")
        viewer_sess = self.auth.login("viewer", "Viewer-Pass-2026!x", "127.0.0.1", "test")
        self.sid, self.csrf = admin_sess["session"], admin_sess["csrf"]
        self.viewer_sid, self.viewer_csrf = (viewer_sess["session"],
                                             viewer_sess["csrf"])

        # 假内核：schema 返回契约形状，create 返回成功回执
        self.calls = []
        self._call = kernelcli.call
        self._caps = kernelcli.capabilities
        node_schema.invalidate()
        kernelcli.capabilities = lambda project: copy.deepcopy(CAPS_OK)

        def fake(project, *args, **kw):
            self.calls.append((project, tuple(args), kw))
            if "schema" in args:
                return _schema_doc()
            return _created_doc()

        kernelcli.call = fake

    def tearDown(self):
        kernelcli.call = self._call
        kernelcli.capabilities = self._caps
        node_schema.invalidate()

    # ---- 请求辅助
    def _request(self, method, path, body=None, sid=None, csrf=None):
        import urllib.parse
        from pcc.web import Request, parse_cookies_into
        parsed = urllib.parse.urlsplit(path)
        req = Request()
        req.method = method
        req.path = parsed.path
        req.raw_path = path
        req.query = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
        req.client_ip = "127.0.0.1"
        headers = {}
        if sid:
            headers["cookie"] = f"pcc_session_v2={sid}"
            parse_cookies_into(req, headers["cookie"])
        if body is not None:
            headers["content-type"] = "application/json"
            if csrf:
                headers["x-csrf-token"] = csrf
            req.body = json.dumps(body).encode()
        req.headers = headers
        return self.app.handle(req)

    def _get(self, path, sid=None):
        return self._request("GET", path, sid=sid or self.sid)

    def _post(self, path, body, sid=None, csrf=None):
        return self._request("POST", path, body=body, sid=sid or self.sid,
                             csrf=csrf or self.csrf)

    # ---- GET /api/node-schema
    def test_schema_requires_login(self):
        with self.assertRaises(util.ApiError) as cm:
            self._request("GET", "/api/node-schema?project=xray&proto=vless")
        self.assertEqual(cm.exception.status, 401)

    def test_schema_is_readable_by_any_logged_in_user(self):
        body = self._get("/api/node-schema?project=xray&proto=vless").body
        self.assertTrue(body["supported"])
        self.assertEqual(len(body["fields"]), len(SCHEMA_DATA["fields"]))
        self.assertEqual(body["presets"], SCHEMA_DATA["presets"])
        # 非 admin 也能读（只读、无副作用）
        other = self._get("/api/node-schema?project=xray&proto=vless",
                          sid=self.viewer_sid).body
        self.assertTrue(other["supported"])

    def test_schema_rejects_unknown_project(self):
        with self.assertRaises(util.ApiError) as cm:
            self._get("/api/node-schema?project=nginx&proto=vless")
        self.assertEqual(cm.exception.status, 400)

    # ---- POST /api/nodes/create
    def test_create_requires_admin(self):
        with self.assertRaises(util.ApiError) as cm:
            self._post("/api/nodes/create",
                       {"project": "xray", "proto": "vless", "params": {}},
                       sid=self.viewer_sid, csrf=self.viewer_csrf)
        self.assertEqual(cm.exception.status, 403)
        # 权限闸门有两道（路由 auth=admin + 处理函数里的 _require_admin），哪道先拒都算对
        self.assertIn(cm.exception.code, ("admin_required", "forbidden"))

    def test_create_only_on_server_role(self):
        self.CONFIG.role = "client"
        with self.assertRaises(util.ApiError) as cm:
            self._post("/api/nodes/create",
                       {"project": "xray", "proto": "vless", "params": {}})
        self.assertEqual(cm.exception.status, 403)

    def test_create_success_writes_audit(self):
        res = self._post("/api/nodes/create", {
            "project": "xray", "proto": "vless",
            "params": {"transport": "ws", "path": "/pcc-x",
                       "sni": "a.example.com"}}).body
        self.assertTrue(res["ok"])
        self.assertEqual(res["node"], "x-vless01-reality")
        self.assertEqual(res["port"], 30001)
        self.assertEqual(res["used_defaults"], ["port", "uuid", "reality_keypair"])
        # 内核收到的 argv 正确
        create_calls = _calls_of(self.calls, "create")
        self.assertEqual(len(create_calls), 1)
        self.assertEqual(create_calls[0][1], (
            "server", "node", "create", "--proto", "vless", "--params",
            '{"transport": "ws", "path": "/pcc-x", "sni": "a.example.com"}'))
        # 审计：动作、结果、参数都在
        row = self.db.q1("SELECT * FROM audit WHERE action='nodes.custom.create'")
        self.assertIsNotNone(row)
        self.assertEqual(row["result"], "ok")
        self.assertEqual(row["target"], "xray/vless")
        detail = json.loads(row["detail"])
        self.assertEqual(detail["params"]["path"], "/pcc-x")
        self.assertEqual(detail["node"], "x-vless01-reality")

    def test_create_masks_secret_fields_in_audit(self):
        self._post("/api/nodes/create", {
            "project": "xray", "proto": "vless",
            "params": {"sni": "a.example.com", "uuid": "uuid-secret-123"}})
        row = self.db.q1("SELECT * FROM audit WHERE action='nodes.custom.create'")
        self.assertIn('"***"', row["detail"])
        self.assertNotIn("uuid-secret-123", row["detail"], "密钥不许写进审计")

    def test_create_unknown_key_is_400_with_field(self):
        with self.assertRaises(util.ApiError) as cm:
            self._post("/api/nodes/create", {
                "project": "xray", "proto": "vless",
                "params": {"sni": "a.example.com", "nope": 1}})
        self.assertEqual(cm.exception.status, 400)
        self.assertEqual(cm.exception.code, "invalid_argument")
        self.assertEqual(cm.exception.detail["errors"][0]["field"], "nope")
        self.assertEqual(_calls_of(self.calls, "create"), [],
                         "被 PCC 提前拦下的请求不该到达内核")
        # 失败也要留审计
        row = self.db.q1("SELECT * FROM audit WHERE action='nodes.custom.create'")
        self.assertEqual(row["result"], "error")

    def test_create_unsupported_is_409(self):
        kernelcli.call = lambda project, *args, **kw: (_ for _ in ()).throw(
            kernelcli.CliError("xray", "UNSUPPORTED", "这个协议没有字段表"))
        with self.assertRaises(util.ApiError) as cm:
            self._post("/api/nodes/create", {
                "project": "xray", "proto": "vmess", "params": {}})
        self.assertEqual(cm.exception.status, 409)
        self.assertEqual(cm.exception.code, "unsupported")

    def test_create_kernel_refusal_maps_to_400(self):
        def fake(project, *args, **kw):
            if "schema" in args:
                return _schema_doc()
            raise kernelcli.CliError("xray", "INVALID_ARGUMENT",
                                     "参数 transport 只允许 raw/ws")
        kernelcli.call = fake
        with self.assertRaises(util.ApiError) as cm:
            self._post("/api/nodes/create", {
                "project": "xray", "proto": "vless",
                "params": {"sni": "a.example.com"}})
        self.assertEqual(cm.exception.status, 400)
        self.assertIn("INVALID_ARGUMENT", cm.exception.message)

    def test_second_create_while_busy_is_409(self):
        with node_schema.exclusive(project="xray", proto="vless", actor="tester"):
            with self.assertRaises(util.ApiError) as cm:
                self._post("/api/nodes/create", {
                    "project": "xray", "proto": "vless",
                    "params": {"sni": "a.example.com"}})
        self.assertEqual(cm.exception.status, 409)
        self.assertEqual(cm.exception.code, "conflict")


class FieldLabelTests(unittest.TestCase):
    """字段名在用户可见文案里**只出现一次**。

    为什么值得单测：内核的 `label` 本来就常自带字段名（R2-3 契约里
    `fallbacks` 的 label 就写作 `回落 (fallbacks)`）。`_label()` 再拼一次
    就成了「回落 (fallbacks)（fallbacks） 必须是合法 JSON」——字段名出现两遍，
    报错看着像程序拼接漏了。这条规则曾经没有测试，改一次就可能悄悄复发。
    """

    def test_label_containing_name_is_not_duplicated(self):
        for name, label in (
            ("fallbacks", "回落 (fallbacks)"),
            ("port", "端口 (port)"),
            ("ech", "ECH (加密 ClientHello)"),
        ):
            got = node_schema._label({"name": name, "label": label})
            self.assertEqual(got, label,
                             f"{name}: label 已含字段名，不许再拼一次（得到 {got!r}）")

    def test_label_without_name_still_gets_name(self):
        for name, label, want in (
            ("port", "监听端口", "监听端口（port）"),
            ("tr_path", "路径 (transport)", "路径 (transport)（tr_path）"),
            ("qr", "二维码", "二维码（qr）"),
        ):
            got = node_schema._label({"name": name, "label": label})
            self.assertEqual(got, want, f"{name}: {got!r}")

    def test_bare_label_falls_back_to_name(self):
        self.assertEqual(node_schema._label({"name": "uuid", "label": ""}), "uuid")
        self.assertEqual(node_schema._label({"name": "uuid", "label": "uuid"}), "uuid")

    def test_json_error_text_shows_name_once(self):
        _, err = node_schema._check_type(
            {"name": "fallbacks", "label": "回落 (fallbacks)", "type": "json"}, "{bad")
        self.assertIn("必须是合法 JSON", err)
        self.assertEqual(err.count("fallbacks"), 1, f"字段名出现了不止一次：{err!r}")


class GenAliasPassthroughTests(unittest.TestCase):
    """内核声明的 `gen` / `proto_alias` 必须原样透传到面板。

    mihomo 的 `--proto` 既认协议名（`vless`）也认 gen 档位（`vless-ws`），
    真正落盘的是 gen。PCC 不透传，用户就会"选 vless、建出来是 vless-ws"而毫不知情。
    真源仍在内核：PCC 不推导映射，只搬运它给的两个键。
    """

    def _fake(self, data):
        return lambda *a, **kw: {"ok": True, "code": "OK", "message": "ok",
                                "data": data, "_duration_ms": 1}

    def test_gen_and_alias_are_passed_through(self):
        data = {"kernel": "mihomo", "priority": 1,
                "fields": [{"name": "port", "label": "端口", "type": "port",
                            "range": True, "default": None}],
                "gen": "vless-ws", "proto_alias": True}
        orig = kernelcli.call
        kernelcli.call = self._fake(data)
        try:
            doc = node_schema.get("mihomo", "vless")
        finally:
            kernelcli.call = orig
        self.assertTrue(doc["supported"])
        self.assertEqual(doc.get("gen"), "vless-ws")
        self.assertIs(doc.get("proto_alias"), True)

    def test_absent_gen_is_not_invented(self):
        data = {"kernel": "xray",
                "fields": [{"name": "port", "label": "端口", "type": "port",
                            "default": None}]}
        orig = kernelcli.call
        kernelcli.call = self._fake(data)
        try:
            doc = node_schema.get("xray", "vless")
        finally:
            kernelcli.call = orig
        self.assertNotIn("gen", doc, "内核没给 gen，PCC 不许自己编一个")
        self.assertNotIn("proto_alias", doc)


if __name__ == "__main__":
    unittest.main()
