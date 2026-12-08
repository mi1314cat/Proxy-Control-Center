"""「出站与分流」可操作化的契约测试（PCC 2.1）。

用户原话："我不知道怎么去添加外部的节点…就是我给手动添加 SOCKS 和 HTTP 的节点。"
内核侧补了四条非交互写命令之后，Web 里才有了表单。这个文件钉死五件事：

  1. **出站名（tag）是硬约束**：`^[0-9A-Za-z_]{1,32}$`。带连字符 `-` 的名字必须
     被**前端和后端双重拒绝**，而且后端拒绝时**一次 kctl 都不调**（连 capabilities
     都不查）——真机事故就是这么来的：内核 ACL 只认 Go 的 `\\w`，`socks-01`
     会让 hysteria 启动 FATAL。
  2. **唯一写路径是 kctl**：四个端点的 argv 与 `kctl.sh` 的真实参数表**逐字**一致
     （假 kctl 把 argv 记到文件里，测试逐字断言，包括 `--json` 尾巴）。
  3. **口令不进 argv 回显**：`--pass` 的值在 `command` 里是 `***`，响应体里
     只有 `has_pass`（用 `json.dumps` 全文断言明文不出现）。
  4. **错误码映射**：CONFLICT→409、INVALID_ARGUMENT→400、NOT_FOUND→404、
     ROLLED_BACK→409（带 kernel_error）、ROLLBACK_FAILED→500（带备份路径 +
     手工命令）、kctl 缺失→503、client 角色→403。
  5. **写与应用分开**：三个写端点都回 `applied:false` + "尚未生效"提示；apply 是
     单独一次请求，成功才 `applied:true`。

假 kctl 只按 argv 输出写死的 JSON，并把每次调用的 argv 记进文件，
所以"有没有真的调 kctl""参数是什么"都是可断言的事实，不依赖本机环境。
"""
from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))

ENV_KCTL = "PCC_KERNEL_HYSTERIA2_KCTL"
ENV_REC = "PCC_TEST_HY2_REC"
ENV_DATA = "PCC_TEST_HY2_DATA"

FORM_TS = os.path.join(ROOT, "web", "src", "lib", "hy2ShuntForm.ts")
NODE = shutil.which("node")
_OLD_NODE = ("ERR_UNKNOWN_FILE_EXTENSION", "Unknown file extension",
             "ERR_UNSUPPORTED_ESM_URL_SCHEME", "Cannot use import statement")

#: 假 kctl 的 capabilities：四条写命令都声明 supported（真机同款键名）
CAPS_WRITE = {
    "schema": 1, "role": "server",
    "commands": {
        "server.nodes": {"supported": True},
        "server.shunt.show": {"supported": True},
        "server.shunt.outbound.add": {"supported": True, "options":
                                      ["--name", "--tag", "--type", "--addr", "--port",
                                       "--user", "--pass"]},
        "server.shunt.rule.add": {"supported": True, "options":
                                  ["--name", "--match", "--value", "--outbound"]},
        "server.shunt.rule.delete": {"supported": True, "options":
                                     ["--name", "--index", "--value"]},
        "server.shunt.apply": {"supported": True, "options": ["--name", "--backup"]},
    },
}

#: 老 kctl：只有 show（写命令还没有）→ 前端按钮该是灰的
CAPS_READONLY = {
    "schema": 1, "role": "server",
    "commands": {
        "server.nodes": {"supported": True},
        "server.shunt.show": {"supported": True},
        "server.shunt.add": {"supported": False,
                             "reason": "加出站/加规则要交互输入代理地址与用户名密码"},
    },
}

#: 与 `hy2_machine_shunt_outbound_add` 的成功 payload 同构（字段名逐字对齐）
OUTBOUND_OK = {
    "ok": True, "added": True, "name": "default", "tag": "socks01",
    "type": "socks5", "addr": "127.0.0.1", "port": "33934",
    "has_user": True, "has_pass": True,
    "file": "/etc/hysteria/config.yaml",
    "backup": "/tmp/hy2-shunt-bak/default-20260101-000000-1.yaml",
    "applied": False,
}

RULE_OK = {
    "ok": True, "added": True, "duplicate": False, "name": "default",
    "rule": "socks01(domain:gpt.com)", "match": "domain", "value": "gpt.com",
    "outbound": "socks01", "index": 1,
    "file": "/etc/hysteria/config.yaml",
    "backup": "/tmp/hy2-shunt-bak/default-20260101-000000-2.yaml",
    "applied": False,
}

RULE_DEL_OK = {
    "ok": True, "removed": True, "name": "default",
    "rule": "socks01(domain:gpt.com)", "index": 1, "remaining": 0,
    "file": "/etc/hysteria/config.yaml",
    "backup": "/tmp/hy2-shunt-bak/default-20260101-000000-3.yaml",
    "applied": False,
}

APPLY_OK = {
    "ok": True, "code": "OK", "message": "已重启并确认 hysteria-server@default.service 为 active (预检: ok)",
    "name": "default", "file": "/etc/hysteria/config.yaml",
    "unit": "hysteria-server@default.service",
    "validated": True, "preflight": "ok",
    "preflight_detail": "内核解析通过 (候选副本 listen :54321)",
    "restarted": True, "rolled_back": False, "rollback_verified": False,
    "rollback_restarted": False, "rollback_backup": "",
    "failed_config_backup": "", "unit_state": "active", "final_state": "active",
    "kernel_error": "", "errors": [], "log_tail": [],
}

APPLY_ROLLED_BACK = {
    "ok": False, "code": "ROLLED_BACK",
    "message": "重启后 hysteria-server@default.service 未进入 active (最后状态: failed); "
               "已用写前备份回滚并确认 active: /tmp/hy2-shunt-bak/default-x.yaml。"
               "内核原文: FATAL invalid config: acl: invalid syntax",
    "name": "default", "file": "/etc/hysteria/config.yaml",
    "unit": "hysteria-server@default.service",
    "validated": True, "preflight": "ok", "preflight_detail": "",
    "restarted": False, "rolled_back": True, "rollback_verified": True,
    "rollback_restarted": True,
    "rollback_backup": "/tmp/hy2-shunt-bak/default-x.yaml",
    "failed_config_backup": "/tmp/hy2-shunt-bak/default-failed-1.yaml",
    "unit_state": "failed", "final_state": "active",
    "kernel_error": "FATAL invalid config: acl: invalid syntax",
    "errors": ["FATAL invalid config: acl: invalid syntax"], "log_tail": [],
}

APPLY_ROLLBACK_FAILED = {
    "ok": False, "code": "ROLLBACK_FAILED",
    "message": "回滚到 /tmp/hy2-shunt-bak/default-x.yaml 后 hysteria-server@default.service 仍未 active",
    "name": "default", "file": "/etc/hysteria/config.yaml",
    "unit": "hysteria-server@default.service",
    "validated": True, "preflight": "skipped", "preflight_detail": "",
    "restarted": False, "rolled_back": True, "rollback_verified": False,
    "rollback_restarted": False,
    "rollback_backup": "/tmp/hy2-shunt-bak/default-x.yaml",
    "failed_config_backup": "",
    "unit_state": "failed", "final_state": "failed",
    "kernel_error": "FATAL invalid config: acl: invalid syntax",
    "errors": [], "log_tail": ["FATAL invalid config: acl: invalid syntax"],
}

#: 假 kctl：把每次调用的 argv 记进 `$PCC_TEST_HY2_REC`，再 `cat` 写死的 JSON。
#: 用 case 分派，是因为这里要断言"哪个端点调了哪条 kctl 命令"。
_FAKE_KCTL = """#!/bin/bash
rec="${PCC_TEST_HY2_REC:-}"
if [[ -n "$rec" ]]; then printf '%s\\n' "$*" >> "$rec"; fi
d="${PCC_TEST_HY2_DATA:-}"
case "$*" in
  *capabilities*) cat "$d/caps.json" ;;
  *"server shunt outbound add"*) cat "$d/outbound.json"; exit "$(cat "$d/outbound.rc")" ;;
  *"server shunt rule add"*) cat "$d/rule.json"; exit "$(cat "$d/rule.rc")" ;;
  *"server shunt rule delete"*) cat "$d/rule_del.json"; exit "$(cat "$d/rule_del.rc")" ;;
  *"server shunt apply"*) cat "$d/apply.json"; exit "$(cat "$d/apply.rc")" ;;
  *)
    printf '%s\\n' '{"ok":false,"code":"INVALID_ARGUMENT","message":"unknown","data":null,"meta":{"schema":1,"project":"hysteria2"}}'
    exit 2 ;;
esac
"""

_RUN_TS = (
    "import { pathToFileURL } from 'node:url'\n"
    "const m = await import(pathToFileURL(process.argv[2]).href)\n"
    "const out = (() => {\n" + "{BODY}" + "\n})()\n"
    "console.log(JSON.stringify(out))\n"
)


def run_ts(module_path: str, body: str):
    """在 node 里 import 一个 .ts 模块并跑一段表达式（Node ≥ 22 自带类型剥离）。"""
    driver = _RUN_TS.replace("{BODY}", body)
    tmp = tempfile.mkdtemp(prefix="pcc-shunt-ts-")
    path = os.path.join(tmp, "driver.mjs")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(driver)
    proc = subprocess.run([NODE, "--no-warnings", path, module_path],
                          capture_output=True, text=True, timeout=60)
    if proc.returncode != 0:
        if any(mark in proc.stderr for mark in _OLD_NODE):
            raise unittest.SkipTest(f"node 版本太旧，不支持直接 import .ts：{proc.stderr[:120]}")
        raise AssertionError(f"node 跑 {os.path.basename(module_path)} 失败：\n{proc.stderr}")
    return json.loads(proc.stdout.strip() or "null")


class _Base(unittest.TestCase):
    caps: dict | None = CAPS_WRITE
    outbound_mode = "ok"
    rule_mode = "ok"
    rule_del_mode = "ok"
    apply_mode = "ok"

    def setUp(self):
        from pcc import kernelcli
        from pcc.config import CONFIG
        self.tmp = tempfile.mkdtemp(prefix="pcc-hy2-shunt-")
        self.dir = os.path.join(self.tmp, "hy2")
        os.makedirs(self.dir, exist_ok=True)
        self.rec = os.path.join(self.tmp, "calls.txt")
        self.old_env = {k: os.environ.get(k) for k in (ENV_KCTL, ENV_REC, ENV_DATA)}
        # 源码缓存隔离（kctl 的第五条回退路径；见 kernelcli.find_kctl）：
        # 真机上 kctl.sh 就躺在源码缓存里，不隔离的话"没有 kctl"的用例会失败。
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
        shutil.rmtree(self.tmp, ignore_errors=True)

    # ---------------------------------------------------------------- 假 kctl
    def _docs(self) -> dict[str, tuple[dict, int]]:
        """每个子命令的 (JSON, 退出码)。mode 决定失败形态。"""
        if self.caps is None:
            caps_doc = {"ok": False, "code": "DEPENDENCY_MISSING",
                        "message": "kctl 不存在", "data": None,
                        "meta": {"schema": 1, "project": "hysteria2"}}
        elif self.caps is CAPS_READONLY:
            caps_doc = {"ok": True, "code": "OK", "message": "", "data": CAPS_READONLY,
                        "meta": {"schema": 1, "project": "hysteria2"}}
        else:
            caps_doc = {"ok": True, "code": "OK", "message": "", "data": self.caps,
                        "meta": {"schema": 1, "project": "hysteria2"}}

        def doc(ok: dict, code: str, rc: int, message: str = "", data=None):
            return ({"ok": rc == 0, "code": code, "message": message,
                     "data": ok if data is None else data,
                     "meta": {"schema": 1, "project": "hysteria2"}}, rc)

        modes = {
            "outbound": (OUTBOUND_OK, self.outbound_mode),
            "rule": (RULE_OK, self.rule_mode),
            "rule_del": (RULE_DEL_OK, self.rule_del_mode),
            "apply": (APPLY_OK, self.apply_mode),
        }
        out = {"caps": (caps_doc, 0)}
        for key, (payload, mode) in modes.items():
            if mode == "ok":
                out[key] = doc(payload, "OK", 0, "added")
            elif mode == "conflict":
                out[key] = doc({"name": "default", "tag": "socks01"}, "CONFLICT", 5,
                               "出站名已存在(大小写不敏感): 'socks01' 与已有的 'Socks01' 是同一个出站")
            elif mode == "invalid":
                out[key] = doc({"errors": ["出站名含非法字符 '-': 'socks-01'"]},
                               "INVALID_ARGUMENT", 2,
                               "出站名含非法字符 '-': 'socks-01'。允许的字符集 = 字母数字下划线（1-32 位）")
            elif mode == "not_found":
                out[key] = doc({"name": "ghost"}, "NOT_FOUND", 4,
                               "节点不存在: /etc/hysteria/ghost.yaml")
            elif mode == "rolled_back":
                out[key] = doc(APPLY_ROLLED_BACK, "ROLLED_BACK", 1, APPLY_ROLLED_BACK["message"])
            elif mode == "rollback_failed":
                out[key] = doc(APPLY_ROLLBACK_FAILED, "ROLLBACK_FAILED", 1,
                               APPLY_ROLLBACK_FAILED["message"])
            elif mode == "permission":
                out[key] = doc({"name": "default"}, "PERMISSION", 6,
                               "分流写命令需要 root 权限（节点配置在 /etc/hysteria）")
            else:                              # pragma: no cover - 防写错 mode
                raise AssertionError(f"unknown mode: {mode}")
        return out

    def write_kctl(self, caps) -> str:
        data = os.path.join(self.tmp, "data")
        os.makedirs(data, exist_ok=True)
        for key, (payload, rc) in self._docs().items():
            with open(os.path.join(data, f"{key}.json"), "w", encoding="utf-8") as fh:
                json.dump(payload, fh, ensure_ascii=False)
            with open(os.path.join(data, f"{key}.rc"), "w", encoding="utf-8") as fh:
                fh.write(str(rc))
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

    def write_calls(self) -> list[str]:
        """排除 capabilities 探测之后的**写命令**调用（逐字断言用这个）。"""
        return [c for c in self.calls() if "capabilities" not in c]

    def call(self, method: str, path: str, body=None):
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


# ===================================================================== tag 校验（后端）
class TagValidationTest(_Base):
    """出站名是**内核硬约束**：PCC 必须在发请求之前就拦住，且一次 kctl 都不调。"""

    def test_valid_tags(self):
        from pcc import hy2
        for tag in ("socks01", "pccs5", "pcc_s5_01", "A" * 32, "0", "_", "HTTP01"):
            self.assertEqual(hy2.tag_error(tag), "", tag)

    def test_hyphen_dot_at_colon_are_rejected(self):
        """真机事故复现：`-` `.` `@` `:` 空格 `/` `+` 中文全都会被内核 FATAL。"""
        from pcc import hy2
        for bad in ("socks-01", "socks.01", "user@host", "a:b", "socks 01",
                    "socks/01", "socks+01", "出口01"):
            msg = hy2.tag_error(bad)
            self.assertTrue(msg, f"{bad!r} 应该被拒")
            self.assertIn("非法字符", msg)
            # 错误文案必须说清"为什么"与"允许什么"（不是一句"不合法"）
            self.assertIn("字母数字下划线", msg)
            self.assertIn("1-32", msg)

    def test_length_and_builtin(self):
        from pcc import hy2
        self.assertIn("过长", hy2.tag_error("a" * 33))
        self.assertIn("内建名", hy2.tag_error("direct"))
        self.assertIn("内建名", hy2.tag_error("reject"))
        # 规则里的出口可以引用内建名（kctl 的 allow_builtin=1）
        self.assertEqual(hy2.tag_error("direct", allow_builtin=True), "")

    def test_tag_regex_is_the_documented_one(self):
        from pcc import hy2
        self.assertEqual(hy2.OUTBOUND_TAG_RE.pattern, r"^[0-9A-Za-z_]{1,32}$")
        self.assertEqual(hy2.SHUNT_OPS_CONSTRAINTS["tag_re"], r"^[0-9A-Za-z_]{1,32}$")
        self.assertEqual(hy2.SHUNT_OPS_CONSTRAINTS["tag_max"], 32)


class TagRejectedBeforeKctlTest(_Base):
    """带连字符的出站名 → 400，**零 kctl 调用**（连 capabilities 都不查）。"""

    def test_outbound_with_hyphen(self):
        status, body = self.call("POST", "/api/client/hysteria2/shunt/outbound", {
            "node": "default", "tag": "socks-01", "type": "socks5",
            "addr": "127.0.0.1", "port": 1080,
        })
        self.assertEqual(status, 400, body)
        self.assertEqual(body["code"], "bad_request")
        self.assertIn("非法字符", body["message"])
        self.assertIn("字母数字下划线", body["message"])
        self.assertEqual(self.calls(), [], "校验失败时一次都不该调 kctl")

    def test_rule_with_hyphen_outbound(self):
        status, body = self.call("POST", "/api/client/hysteria2/shunt/rule", {
            "node": "default", "match": "domain", "value": "gpt.com",
            "outbound": "socks-01",
        })
        self.assertEqual(status, 400, body)
        self.assertIn("非法字符", body["message"])
        self.assertEqual(self.calls(), [])

    def test_other_invalid_fields_are_all_reported_without_kctl(self):
        cases = [
            ({"node": "BOGUS", "tag": "socks01", "type": "socks5",
              "addr": "1.2.3.4", "port": 1080}, "节点名"),
            ({"node": "default", "tag": "direct", "type": "socks5",
              "addr": "1.2.3.4", "port": 1080}, "内建名"),
            ({"node": "default", "tag": "socks01", "type": "vmess",
              "addr": "1.2.3.4", "port": 1080}, "出站类型"),
            ({"node": "default", "tag": "socks01", "type": "socks5",
              "addr": "http://1.2.3.4", "port": 1080}, "协议前缀"),
            ({"node": "default", "tag": "socks01", "type": "socks5",
              "addr": "1.2.3.4", "port": 0}, "端口"),
            ({"node": "default", "tag": "socks01", "type": "socks5",
              "addr": "", "port": 1080}, "代理地址"),
        ]
        for body, needle in cases:
            status, resp = self.call("POST", "/api/client/hysteria2/shunt/outbound", body)
            self.assertEqual(status, 400, (needle, resp))
            self.assertIn(needle, resp["message"])
        self.assertEqual(self.calls(), [])


# ===================================================================== 假 kctl 契约
class OutboundEndpointTest(_Base):

    def test_argv_is_verbatim_and_password_is_redacted(self):
        status, body = self.call("POST", "/api/client/hysteria2/shunt/outbound", {
            "node": "default", "tag": "socks01", "type": "socks5",
            "addr": "127.0.0.1", "port": 33934, "user": "u1", "pass": "s3cret-pass",
        })
        self.assertEqual(status, 200, body)
        self.assertTrue(body["ok"])
        self.assertEqual(body["action"], "outbound_add")
        # ① 写与应用分开：写命令**没有**应用
        self.assertFalse(body["applied"])
        self.assertTrue(any("尚未生效" in n for n in body["notes"]), body["notes"])
        # ② argv 逐字正确（--json 由 kernelcli 追加）
        self.assertEqual(self.write_calls(), [
            "server shunt outbound add --name default --tag socks01 --type socks5 "
            "--addr 127.0.0.1 --port 33934 --user u1 --pass s3cret-pass --json"
        ])
        # ③ 口令不进回显：command 里是 ***，响应全文没有明文
        cmd = " ".join(body["command"])
        self.assertIn("--pass ***", cmd)
        self.assertNotIn("s3cret-pass", json.dumps(body, ensure_ascii=False))
        self.assertTrue(body["has_pass"])
        self.assertTrue(body["has_user"])
        self.assertEqual(body["backup"], OUTBOUND_OK["backup"])

    def test_optional_credentials_are_not_sent_at_all(self):
        status, body = self.call("POST", "/api/client/hysteria2/shunt/outbound", {
            "node": "default", "tag": "http01", "type": "http",
            "addr": "10.0.0.9", "port": 8080, "user": "", "pass": "",
        })
        self.assertEqual(status, 200, body)
        argv = self.write_calls()[0]
        self.assertNotIn("--user", argv)
        self.assertNotIn("--pass", argv)
        self.assertIn("--type http", argv)

    def test_conflict_is_409_with_kernel_message(self):
        self.outbound_mode = "conflict"
        self.write_kctl(CAPS_WRITE)
        status, body = self.call("POST", "/api/client/hysteria2/shunt/outbound", {
            "node": "default", "tag": "socks01", "type": "socks5",
            "addr": "127.0.0.1", "port": 33934,
        })
        self.assertEqual(status, 409, body)
        self.assertEqual(body["detail"]["kctl_code"], "CONFLICT")
        self.assertIn("已存在", body["message"])          # 内核原文，不换成"失败了"

    def test_invalid_argument_is_400(self):
        self.outbound_mode = "invalid"
        self.write_kctl(CAPS_WRITE)
        status, body = self.call("POST", "/api/client/hysteria2/shunt/outbound", {
            "node": "default", "tag": "socks01", "type": "socks5",
            "addr": "127.0.0.1", "port": 33934,
        })
        self.assertEqual(status, 400, body)
        self.assertEqual(body["detail"]["kctl_code"], "INVALID_ARGUMENT")
        self.assertIn("非法字符", body["message"])

    def test_not_found_is_404(self):
        self.outbound_mode = "not_found"
        self.write_kctl(CAPS_WRITE)
        status, body = self.call("POST", "/api/client/hysteria2/shunt/outbound", {
            "node": "default", "tag": "socks01", "type": "socks5",
            "addr": "127.0.0.1", "port": 33934,
        })
        self.assertEqual(status, 404, body)
        self.assertEqual(body["detail"]["kctl_code"], "NOT_FOUND")

    def test_permission_is_403(self):
        self.outbound_mode = "permission"
        self.write_kctl(CAPS_WRITE)
        status, body = self.call("POST", "/api/client/hysteria2/shunt/outbound", {
            "node": "default", "tag": "socks01", "type": "socks5",
            "addr": "127.0.0.1", "port": 33934,
        })
        self.assertEqual(status, 403, body)
        self.assertIn("root", body["message"])


class RuleEndpointTest(_Base):

    def test_rule_add_argv_is_verbatim(self):
        status, body = self.call("POST", "/api/client/hysteria2/shunt/rule", {
            "node": "default", "match": "domain", "value": "gpt.com",
            "outbound": "socks01",
        })
        self.assertEqual(status, 200, body)
        self.assertEqual(body["action"], "rule_add")
        self.assertTrue(body["added"])
        self.assertFalse(body["applied"])
        self.assertTrue(any("尚未生效" in n for n in body["notes"]))
        self.assertEqual(self.write_calls(), [
            "server shunt rule add --name default --match domain "
            "--value gpt.com --outbound socks01 --json"
        ])

    def test_rule_can_target_builtin_direct(self):
        status, body = self.call("POST", "/api/client/hysteria2/shunt/rule", {
            "node": "default", "match": "keyword", "value": "openai",
            "outbound": "direct",
        })
        self.assertEqual(status, 200, body)
        self.assertIn("--outbound direct", self.write_calls()[0])

    def test_duplicate_rule_is_reported_as_such(self):
        status, body = self.call("POST", "/api/client/hysteria2/shunt/rule", {
            "node": "default", "match": "domain", "value": "gpt.com",
            "outbound": "socks01",
        })
        self.assertEqual(status, 200, body)
        # 假 kctl 回 added:true（第一次）；这里只钉"字段被原样透出"
        self.assertIn("duplicate", body)
        self.assertEqual(body["rule"], "socks01(domain:gpt.com)")

    def test_bad_match_type_is_400_without_kctl(self):
        status, body = self.call("POST", "/api/client/hysteria2/shunt/rule", {
            "node": "default", "match": "suffix", "value": "gpt.com",
            "outbound": "socks01",
        })
        self.assertEqual(status, 400, body)
        self.assertIn("match", body["message"])
        self.assertEqual(self.calls(), [])

    def test_newline_in_value_is_rejected(self):
        status, body = self.call("POST", "/api/client/hysteria2/shunt/rule", {
            "node": "default", "match": "domain", "value": "a.com\nreject(all)",
            "outbound": "socks01",
        })
        self.assertEqual(status, 400, body)
        self.assertEqual(self.calls(), [])


class RuleDeleteEndpointTest(_Base):

    def test_delete_by_index_argv_is_verbatim(self):
        status, body = self.call("DELETE", "/api/client/hysteria2/shunt/rule",
                                 {"node": "default", "index": 1})
        self.assertEqual(status, 200, body)
        self.assertEqual(body["action"], "rule_delete")
        self.assertFalse(body["applied"])
        self.assertEqual(self.write_calls(), [
            "server shunt rule delete --name default --index 1 --json"
        ])

    def test_delete_by_value_argv_is_verbatim(self):
        status, body = self.call("DELETE", "/api/client/hysteria2/shunt/rule",
                                 {"node": "default", "value": "socks01(domain:gpt.com)"})
        self.assertEqual(status, 200, body)
        self.assertEqual(self.write_calls(), [
            "server shunt rule delete --name default "
            "--value socks01(domain:gpt.com) --json"
        ])

    def test_index_and_value_are_exclusive(self):
        status, body = self.call("DELETE", "/api/client/hysteria2/shunt/rule",
                                 {"node": "default", "index": 1,
                                  "value": "socks01(domain:gpt.com)"})
        self.assertEqual(status, 400, body)
        self.assertIn("只能给一个", body["message"])
        status, body = self.call("DELETE", "/api/client/hysteria2/shunt/rule",
                                 {"node": "default"})
        self.assertEqual(status, 400, body)
        self.assertEqual(self.calls(), [])

    def test_bad_index_is_400(self):
        for bad in (0, -1, "abc"):
            status, body = self.call("DELETE", "/api/client/hysteria2/shunt/rule",
                                     {"node": "default", "index": bad})
            self.assertEqual(status, 400, (bad, body))
        self.assertEqual(self.calls(), [])

    def test_not_found_is_404(self):
        self.rule_del_mode = "not_found"
        self.write_kctl(CAPS_WRITE)
        status, body = self.call("DELETE", "/api/client/hysteria2/shunt/rule",
                                 {"node": "default", "index": 9})
        self.assertEqual(status, 404, body)


class ApplyEndpointTest(_Base):

    def test_apply_argv_and_success_state(self):
        status, body = self.call("POST", "/api/client/hysteria2/shunt/apply",
                                 {"node": "default"})
        self.assertEqual(status, 200, body)
        self.assertEqual(body["action"], "apply")
        self.assertTrue(body["applied"])
        self.assertEqual(body["state"], "OK")
        self.assertEqual(body["state_label"], "已生效")
        self.assertTrue(body["restarted"])
        self.assertFalse(body["rolled_back"])
        self.assertEqual(body["unit"], "hysteria-server@default.service")
        self.assertEqual(self.write_calls(), [
            "server shunt apply --name default --json"
        ])

    def test_rolled_back_is_409_with_kernel_error(self):
        self.apply_mode = "rolled_back"
        self.write_kctl(CAPS_WRITE)
        status, body = self.call("POST", "/api/client/hysteria2/shunt/apply",
                                 {"node": "default"})
        self.assertEqual(status, 409, body)
        self.assertEqual(body["code"], "rolled_back")
        d = body["detail"]
        self.assertEqual(d["state"], "ROLLED_BACK")
        self.assertEqual(d["state_label"], "已回滚")
        # 内核原文原样带回（不换写成"失败了"），而且**只说一次**（不能同一句出现两遍）
        self.assertIn("FATAL invalid config", d["kernel_error"])
        self.assertIn("FATAL invalid config", body["message"])
        self.assertEqual(body["message"].count("FATAL invalid config"), 1, body["message"])
        self.assertTrue(d["rolled_back"])
        self.assertEqual(d["rollback_backup"], "/tmp/hy2-shunt-bak/default-x.yaml")
        # 回滚成功也给出手工命令（用户可能想再确认一次）
        self.assertIn("systemctl restart", d["manual_command"])

    def test_rollback_failed_is_500_with_backup_and_manual_command(self):
        self.apply_mode = "rollback_failed"
        self.write_kctl(CAPS_WRITE)
        status, body = self.call("POST", "/api/client/hysteria2/shunt/apply",
                                 {"node": "default"})
        self.assertEqual(status, 500, body)
        d = body["detail"]
        self.assertEqual(d["state"], "ROLLBACK_FAILED")
        self.assertEqual(d["state_label"], "回滚失败")
        self.assertEqual(d["rollback_backup"], "/tmp/hy2-shunt-bak/default-x.yaml")
        self.assertEqual(
            d["manual_command"],
            "cp /tmp/hy2-shunt-bak/default-x.yaml /etc/hysteria/config.yaml "
            "&& systemctl restart hysteria-server@default.service")
        self.assertIn("仍未 active", d["message"])

    def test_apply_rejects_bad_node_before_kctl(self):
        status, body = self.call("POST", "/api/client/hysteria2/shunt/apply",
                                 {"node": "Bad Node"})
        self.assertEqual(status, 400, body)
        self.assertEqual(self.calls(), [])


# ===================================================================== 不可用 / 越权
class ShuntUnavailableTest(_Base):
    caps = None      # 这台机器没有 kctl.sh

    def test_missing_kctl_is_503(self):
        status, body = self.call("POST", "/api/client/hysteria2/shunt/outbound", {
            "node": "default", "tag": "socks01", "type": "socks5",
            "addr": "127.0.0.1", "port": 1080,
        })
        self.assertEqual(status, 503, body)
        self.assertEqual(body["code"], "shunt_unavailable")
        self.assertIn("kctl", body["message"])
        self.assertIn("不会绕开内核", body["message"])
        self.assertEqual(self.calls(), [])

    def test_old_kctl_without_write_commands_is_409(self):
        self.caps = CAPS_READONLY
        self.write_kctl(CAPS_READONLY)
        status, body = self.call("POST", "/api/client/hysteria2/shunt/apply",
                                 {"node": "default"})
        self.assertEqual(status, 409, body)
        self.assertIn("缺少分流写命令", body["message"])
        self.assertEqual(self.write_calls(), [])

class ShuntAvailabilityBlockTest(_Base):
    """写能力块（`egress.ops`）：前端按钮亮不亮、灰着为什么，全看它。"""

    def test_availability_and_constraints(self):
        from pcc import hy2
        avail = hy2.shunt_write_availability()
        self.assertTrue(avail["available"], avail["reason"])
        self.assertEqual(avail["ops"], {"outbound_add": True, "rule_add": True,
                                        "rule_delete": True, "apply": True})
        self.assertEqual(avail["constraints"]["tag_re"], r"^[0-9A-Za-z_]{1,32}$")
        self.assertEqual(avail["constraints"]["match_types"],
                         ["domain", "keyword", "ip", "regexp"])
        # 三条"会发生什么"的预告必须写清楚（写不重启 / 有备份 / apply 会回滚）
        self.assertTrue(any("不重启" in n for n in avail["notes"]))
        self.assertTrue(any("备份" in n for n in avail["notes"]))
        self.assertIn("ROLLED_BACK", avail["apply_states"])

    def test_overview_puts_ops_into_egress(self):
        from pcc import hy2
        view = hy2.collect(role="server", node="default")
        eg = view["egress"]
        self.assertIn("ops", eg)
        self.assertTrue(eg["ops"]["available"], eg["ops"]["reason"])
        # 历史字段还在（旧前端不白屏），但运行期判断一律看 ops
        self.assertFalse(eg["write"]["available"])
        self.assertTrue(eg["write"].get("historical"))


class ShuntRoleGateTest(_Base):

    def test_client_role_is_denied_on_every_write_endpoint(self):
        from pcc.config import CONFIG
        CONFIG.role = "client"
        cases = [
            ("POST", "/api/client/hysteria2/shunt/outbound",
             {"node": "default", "tag": "socks01", "type": "socks5",
              "addr": "127.0.0.1", "port": 1080}),
            ("POST", "/api/client/hysteria2/shunt/rule",
             {"node": "default", "match": "domain", "value": "gpt.com",
              "outbound": "socks01"}),
            ("DELETE", "/api/client/hysteria2/shunt/rule",
             {"node": "default", "index": 1}),
            ("POST", "/api/client/hysteria2/shunt/apply", {"node": "default"}),
        ]
        for method, path, body in cases:
            status, resp = self.call(method, path, body)
            self.assertEqual(status, 403, (path, resp))
            self.assertEqual(resp["code"], "role_denied")
        self.assertEqual(self.calls(), [], "越权时一次都不该调 kctl")


# ===================================================================== 前端校验（真值）
@unittest.skipUnless(NODE, "本机没有 node，跳过前端纯函数真值测试")
class FrontendTagWallTest(unittest.TestCase):
    """前端必须**同样**拒绝带 `-` 的出站名（双重闸：前端实时拦 + 后端再拦）。"""

    def test_frontend_rejects_hyphen_and_explains(self):
        res = run_ts(FORM_TS, "return {\n"
                              "  hyphen: m.checkTag('socks-01'),\n"
                              "  ok: m.checkTag('socks01'),\n"
                              "  empty: m.checkTag(''),\n"
                              "  long: m.checkTag('a'.repeat(33)),\n"
                              "  builtin: m.checkTag('direct'),\n"
                              "  builtinRule: m.checkTag('direct', { allowBuiltin: true }),\n"
                              "  dot: m.checkTag('socks.01'),\n"
                              "}")
        self.assertFalse(res["hyphen"]["ok"])
        self.assertIn("非法字符", res["hyphen"]["reason"])
        self.assertIn("只认字母数字下划线", res["hyphen"]["reason"])
        self.assertIn("连字符会被拒", res["hyphen"]["reason"])
        self.assertTrue(res["ok"]["ok"])
        self.assertFalse(res["empty"]["ok"])
        self.assertFalse(res["long"]["ok"])
        self.assertFalse(res["builtin"]["ok"])
        self.assertTrue(res["builtinRule"]["ok"])
        self.assertFalse(res["dot"]["ok"])

    def test_frontend_regex_matches_the_backend(self):
        """前后端用的是**同一条正则**（任何一边改了都会红）。"""
        from pcc import hy2
        res = run_ts(FORM_TS,
                     "return { re: m.OUTBOUND_TAG_RE.source, max: m.OUTBOUND_TAG_MAX,\n"
                     "         desc: m.OUTBOUND_TAG_DESC,\n"
                     "         matches: ['socks01','pcc_s5','A1'].map((t) => m.OUTBOUND_TAG_RE.test(t)),\n"
                     "         rejects: ['socks-01','socks.01','a b','出口01'].map((t) => m.OUTBOUND_TAG_RE.test(t)) }")
        self.assertEqual(res["re"], hy2.OUTBOUND_TAG_RE.pattern)
        self.assertEqual(res["max"], hy2.OUTBOUND_TAG_MAX)
        self.assertEqual(res["desc"], hy2.OUTBOUND_TAG_DESC)
        self.assertEqual(res["matches"], [True, True, True])
        self.assertEqual(res["rejects"], [False, False, False, False])

    def test_frontend_form_validation_and_preview(self):
        res = run_ts(FORM_TS, "return {\n"
                              "  badForm: m.checkOutboundForm({ tag: 'socks-01', type: 'socks5',\n"
                              "      addr: 'http://1.2.3.4', port: '0', user: '', pass: '' }),\n"
                              "  goodForm: m.checkOutboundForm({ tag: 'socks01', type: 'socks5',\n"
                              "      addr: '127.0.0.1', port: '1080', user: 'u', pass: 'p' }),\n"
                              "  httpWarn: m.outboundWarnings({ tag: 'http01', type: 'http',\n"
                              "      addr: '1.2.3.4', port: '8080', user: '', pass: '' }),\n"
                              "  ruleText: m.buildRuleText({ match: 'domain', value: 'gpt.com', outbound: 'socks01' }),\n"
                              "  badRule: m.checkRuleForm({ match: 'suffix', value: '', outbound: 'bad-tag' }),\n"
                              "  options: m.outboundOptions(['socks01', 'direct'], ['direct', 'reject']),\n"
                              "  matchLabel: m.matchHelp('domain').label,\n"
                              "  delCheck: m.checkRuleDelete({ index: '0' }),\n"
                              "}")
        self.assertGreaterEqual(len(res["badForm"]), 3)      # tag / addr / port 各一条
        self.assertTrue(any("非法字符" in e for e in res["badForm"]))
        self.assertTrue(any("协议前缀" in e for e in res["badForm"]))
        self.assertEqual(res["goodForm"], [])
        self.assertTrue(any("不支持 UDP" in w for w in res["httpWarn"]))
        self.assertEqual(res["ruleText"], "socks01(domain:gpt.com)")
        self.assertGreaterEqual(len(res["badRule"]), 3)      # match / value / outbound
        # 内建出口只出现一次（去重），且排在出站清单前面
        self.assertEqual(res["options"], ["direct", "reject", "socks01"])
        self.assertIn("domain", res["matchLabel"])
        self.assertTrue(res["delCheck"])


# ===================================================================== 证书候选过滤
class CertificateCopyFilterTest(unittest.TestCase):
    """`/home/web/certs/*` 那种"属主不是 root、复制必然失败"的证书不能再当默认候选。

    用户报的现象：证书下拉里出现了 `/home/web/certs/...`，点了之后报"证书复制失败"。
    修法是把"当前进程读不到/复制不了"的证书**从候选里拿出来、放进 blocked[] 并写明原因**，
    而不是等用户点了才发现。
    """

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="pcc-cert-copy-")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _make_cert(self, name="example.com", private_key=True, mode=0o644):
        cert = os.path.join(self.tmp, f"{name}.crt")
        key = os.path.join(self.tmp, f"{name}.key")
        with open(cert, "w", encoding="utf-8") as fh:
            fh.write("-----BEGIN CERTIFICATE-----\n")
        with open(key, "w", encoding="utf-8") as fh:
            fh.write("-----BEGIN PRIVATE KEY-----\nabc\n" if private_key else "not a key\n")
        os.chmod(cert, mode)
        os.chmod(key, mode)
        return cert, key

    def test_readable_pair_has_no_blocker(self):
        from pcc import certs
        cert, key = self._make_cert()
        self.assertEqual(certs.copy_blocker(cert, key), "")

    def test_unreadable_cert_is_blocked_with_reason_and_owner(self):
        from pcc import certs
        cert, key = self._make_cert(mode=0o600)
        old = os.geteuid()
        # 用一个"当前进程一定读不到"的文件来模拟 web 属主的 700 证书：
        # root 例外（root 能读 000），所以只在非 root 下断言"读不到"这条分支；
        # 无论是不是 root，非普通文件/无 PRIVATE KEY 这两条都成立。
        if old != 0:
            self.assertIn("读不到", certs.copy_blocker(cert, key))
        reason = certs.copy_blocker(cert, os.path.join(self.tmp, "missing.key"))
        self.assertIn("不是普通文件", reason)

    def test_reason_is_human_readable(self):
        from pcc import certs
        cert = os.path.join(self.tmp, "gone.crt")
        reason = certs.copy_blocker(cert, "/nonexistent/x.key")
        self.assertIn("不是普通文件", reason)
        self.assertIn(cert, reason)

    def test_directory_blocker_is_reported(self):
        from pcc import certs
        cert, key = self._make_cert()
        nested = os.path.join(self.tmp, "locked")
        os.makedirs(nested)
        inner = os.path.join(nested, "a.crt")
        with open(inner, "w", encoding="utf-8") as fh:
            fh.write("x")
        os.chmod(nested, 0o600)
        try:
            reason = certs.copy_blocker(inner, key)
            if os.geteuid() != 0:
                self.assertIn("目录", reason)
        finally:
            os.chmod(nested, 0o755)

    def test_private_key_content_is_checked(self):
        from pcc import certs
        cert, key = self._make_cert(private_key=False)
        self.assertIn("PRIVATE KEY", certs.copy_blocker(cert, key))

    def test_usable_and_blocked_are_two_classes(self):
        """一次扫描分成"能用的候选"与"标灰的"：后者必须带 reason，前者不带。"""
        from pcc import certs

        class _C:
            def __init__(self, domain, cert, key):
                self.domain, self.cert_path, self.key_path = domain, cert, key
                self.days_left, self.trusted_ca, self.self_signed = 30, True, False
                self.expires_ts, self.usable, self.source_dir = 1e12, True, "/x"

        cert_ok, key_ok = self._make_cert("good.com")
        cert_bad, key_bad = self._make_cert("bad.com")
        items = [_C("good.com", cert_ok, key_ok),
                 _C("bad.com", cert_bad, "/nonexistent/privkey.pem")]
        old = certs.scan
        old_cache = dict(certs._SCAN_CACHE)
        certs._SCAN_CACHE.update(ts=0.0, items=None)
        certs.scan = lambda *a, **kw: items
        try:
            usable = certs.usable_certs()
            blocked = certs.blocked_certs()
        finally:
            certs.scan = old
            certs._SCAN_CACHE.clear()
            certs._SCAN_CACHE.update(old_cache)
        self.assertEqual([c.domain for c in usable], ["good.com"])
        self.assertEqual([b["domain"] for b in blocked], ["bad.com"])
        self.assertFalse(blocked[0]["copyable"])
        self.assertIn("不是普通文件", blocked[0]["reason"])
        # 候选字段与老前端兼容（不多不少）
        self.assertEqual(set(blocked[0]),
                         {"domain", "cert_path", "key_path", "days_left",
                          "trusted_ca", "self_signed", "source_dir",
                          "reason", "copyable"})

    def test_endpoint_splits_candidates_and_blocked(self):
        """证书接口：`candidates` 保持老字段集（旧前端不白屏），`blocked` 另列并带原因。"""
        from pcc import certs
        from pcc import api_hy2
        from pcc.util import ApiError
        from pcc.web import App, Request, Router

        class _C:
            def __init__(self, domain, cert_path, key_path):
                self.domain, self.cert_path, self.key_path = domain, cert_path, key_path
                self.days_left, self.trusted_ca, self.self_signed = 12, True, False
                self.source_dir = "/home/web/certs"

        cert_ok, key_ok = self._make_cert("good.com")
        old_usable, old_blocked = certs.usable_certs, certs.blocked_certs
        certs.usable_certs = lambda **kw: [_C("good.com", cert_ok, key_ok)]
        certs.blocked_certs = lambda **kw: [{
            "domain": "web.com", "cert_path": "/home/web/certs/web.com.crt",
            "key_path": "/home/web/certs/web.com.key", "days_left": 20,
            "trusted_ca": True, "self_signed": False, "source_dir": "/home/web/certs",
            "reason": "证书 /home/web/certs/web.com.crt 属主 web、权限 0600，PCC 进程读不到 → 复制必然失败",
            "copyable": False,
        }]

        class _Auth:
            def authenticate_user(self, req):
                req.ctx["user"] = {"id": 1, "username": "t", "role": "admin"}
                return req.ctx["user"]

            def check_csrf(self, req):
                return None

            def require_admin(self, req):
                return None

        try:
            ctx = type("Ctx", (), {"db": None, "hub": None, "reg": None,
                                   "cfg": None, "probes": {}})()
            router = Router()
            api_hy2.register(router, ctx)
            app = App(router, None)
            app.auth = _Auth()
            req = Request()
            req.method = "GET"
            req.path = "/api/client/hysteria2/node/certificates"
            req.query = {}
            req.body = b""
            req.headers = {}
            req.ctx = {"user": {"username": "t"}, "csrf": True}
            req.client_ip = "127.0.0.1"
            body = app.handle(req).body
        finally:
            certs.usable_certs, certs.blocked_certs = old_usable, old_blocked
        self.assertEqual(set(body["candidates"][0]),
                         {"domain", "cert_path", "key_path", "days_left",
                          "trusted_ca", "self_signed", "source_dir"})
        self.assertEqual(body["blocked"][0]["domain"], "web.com")
        self.assertFalse(body["blocked"][0]["copyable"])
        self.assertIn("属主 web", body["blocked"][0]["reason"])


if __name__ == "__main__":
    unittest.main()
