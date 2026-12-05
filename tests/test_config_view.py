"""配置原文只读查看（configs.py）的回归测试。

锁定三件事：
1. 白名单：只读 manifest 声明目录下的文件，越界（`..`、绝对路径跳出）必须拒绝。
2. 默认脱敏：口令类字段被替换成 ***，显式 redact=0 才给原值。
3. 角色严格分离：server 实例不得读 client 配置。
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))


def _set_role(value: str) -> str:
    from pcc.config import CONFIG
    old = CONFIG.role
    CONFIG.role = value
    return old


def _restore_role(old: str) -> None:
    from pcc.config import CONFIG
    CONFIG.role = old


class _Proj:
    def __init__(self, config_path):
        self.roles = {"server": {"config_path": config_path},
                      "client": {"config_path": config_path}}


class _Reg:
    def __init__(self, config_path):
        self._p = _Proj(config_path)

    def project(self, pid):
        return self._p


class _Ctx:
    def __init__(self, config_path):
        self.reg = _Reg(config_path)
        self.cfg = None


class ConfigViewBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="pcc-cfgview-")
        self.conf = os.path.join(self.tmp, "conf")
        os.makedirs(os.path.join(self.conf, "sub"), exist_ok=True)
        with open(os.path.join(self.conf, "01-node.json"), "w", encoding="utf-8") as fh:
            json.dump({"type": "vless", "password": "s3cr3t-value",
                       "uuid": "11111111-2222-3333-4444-555555555555"}, fh)
        with open(os.path.join(self.conf, "sub", "02-extra.yaml"), "w", encoding="utf-8") as fh:
            fh.write("password: topsecret\nlisten: 443\n")
        with open(os.path.join(self.conf, "server.key"), "w", encoding="utf-8") as fh:
            fh.write("private material")
        with open(os.path.join(self.conf, "notes.md"), "w", encoding="utf-8") as fh:
            fh.write("not a config")
        self._old = _set_role("server")

    def tearDown(self):
        _restore_role(self._old)

    def _ctx(self):
        return _Ctx(self.conf)

    def _host(self):
        return {"id": "local", "name": "local", "kind": "local",
                "transport": "local", "address": "127.0.0.1", "enabled": 1}


class ListTest(ConfigViewBase):
    def test_lists_only_config_extensions_and_depth(self):
        from pcc import configs
        out = configs.list_configs(self._ctx(), self._host(), "xray", "server")
        names = sorted(f["name"] for f in out["files"])
        self.assertIn("01-node.json", names)
        self.assertIn("02-extra.yaml", names)          # 子目录（深度 2）可见
        self.assertNotIn("server.key", names)          # 扩展名不在白名单
        self.assertNotIn("notes.md", names)
        self.assertEqual(out["roots"], [self.conf])

    def test_missing_config_path_is_reported_not_faked(self):
        from pcc import configs
        ctx = _Ctx("")
        out = configs.list_configs(ctx, self._host(), "xray", "server")
        self.assertEqual(out["files"], [])
        self.assertIn("reason", out)


class ReadTest(ConfigViewBase):
    def test_read_redacts_by_default(self):
        from pcc import configs
        path = os.path.join(self.conf, "01-node.json")
        out = configs.read_config(self._ctx(), self._host(), "xray", "server", path)
        self.assertTrue(out["redacted"])
        self.assertNotIn("s3cr3t-value", out["text"])
        self.assertNotIn("11111111-2222-3333-4444-555555555555", out["text"])
        self.assertIn("vless", out["text"])            # 非敏感字段保留

    def test_read_can_return_raw_when_asked(self):
        from pcc import configs
        path = os.path.join(self.conf, "01-node.json")
        out = configs.read_config(self._ctx(), self._host(), "xray", "server",
                                  path, redact=False)
        self.assertFalse(out["redacted"])
        self.assertIn("s3cr3t-value", out["text"])

    def test_yaml_password_is_redacted(self):
        from pcc import configs
        path = os.path.join(self.conf, "sub", "02-extra.yaml")
        out = configs.read_config(self._ctx(), self._host(), "xray", "server", path)
        self.assertNotIn("topsecret", out["text"])
        self.assertIn("listen: 443", out["text"])

    def test_traversal_is_rejected(self):
        from pcc import configs
        with self.assertRaises(Exception) as cm:
            configs.read_config(self._ctx(), self._host(), "xray", "server",
                                os.path.join(self.conf, "..", "outside.json"))
        self.assertEqual(getattr(cm.exception, "status", None), 400)

    def test_absolute_escape_is_rejected(self):
        from pcc import configs
        with self.assertRaises(Exception) as cm:
            configs.read_config(self._ctx(), self._host(), "xray", "server", "/etc/passwd")
        self.assertEqual(getattr(cm.exception, "status", None), 400)

    def test_missing_file_404(self):
        from pcc import configs
        with self.assertRaises(Exception) as cm:
            configs.read_config(self._ctx(), self._host(), "xray", "server",
                                os.path.join(self.conf, "nope.json"))
        self.assertEqual(getattr(cm.exception, "status", None), 404)


class RoleSeparationTest(ConfigViewBase):
    def test_server_instance_cannot_read_client_configs(self):
        from pcc import configs
        with self.assertRaises(Exception) as cm:
            configs.ensure_role_matches("client")
        self.assertEqual(getattr(cm.exception, "status", None), 403)

    def test_default_role_is_current(self):
        from pcc import configs
        self.assertEqual(configs.ensure_role_matches(None), "server")

    def test_invalid_role_400(self):
        from pcc import configs
        with self.assertRaises(Exception) as cm:
            configs.ensure_role_matches("router")
        self.assertEqual(getattr(cm.exception, "status", None), 400)


class ListEscapeTest(ConfigViewBase):
    """审核发现 A1：list 阶段不逐个 inside() → 符号链接逃逸会先泄露存在性/大小。"""

    def setUp(self):
        super().setUp()
        self.outside = os.path.join(self.tmp, "outside")
        os.makedirs(self.outside, exist_ok=True)
        self.secret = os.path.join(self.outside, "secret.json")
        with open(self.secret, "w", encoding="utf-8") as fh:
            fh.write('{"password": "leaked-by-size"}' * 20)
        self.escape = os.path.join(self.conf, "escape.json")
        os.symlink(self.secret, self.escape)
        # 指向根内的链接是合法的，必须仍然可见
        self.inside_target = os.path.join(self.conf, "01-node.json")
        self.alias = os.path.join(self.conf, "alias.json")
        os.symlink(self.inside_target, self.alias)

    def test_symlink_escape_is_not_listed(self):
        from pcc import configs
        out = configs.list_configs(self._ctx(), self._host(), "xray", "server")
        names = [f["name"] for f in out["files"]]
        self.assertNotIn("escape.json", names)
        # 也不能通过任何别名把根外文件的大小带出来
        for f in out["files"]:
            self.assertTrue(os.path.realpath(f["path"]).startswith(
                os.path.realpath(self.conf) + os.sep), f["path"])

    def test_symlink_escape_still_unreadable(self):
        from pcc import configs
        with self.assertRaises(Exception) as cm:
            configs.read_config(self._ctx(), self._host(), "xray", "server", self.escape)
        self.assertEqual(getattr(cm.exception, "status", None), 400)

    def test_symlink_inside_root_is_still_listed(self):
        from pcc import configs
        names = [f["name"] for f in
                 configs.list_configs(self._ctx(), self._host(), "xray", "server")["files"]]
        self.assertIn("alias.json", names)


class RootPathBoundaryTest(unittest.TestCase):
    """审核发现 A2：`inside()` 在 root="/" 时 `root + os.sep` == "//" → 全部不命中。"""

    def setUp(self):
        self._old = _set_role("server")

    def tearDown(self):
        _restore_role(self._old)

    def _ctx(self, config_path):
        return _Ctx(config_path)

    def _host(self):
        return {"id": "local", "name": "local", "kind": "local",
                "transport": "local", "address": "127.0.0.1", "enabled": 1}

    def test_root_slash_reads_file_under_it(self):
        from pcc import configs
        out = configs.read_config(self._ctx("/"), self._host(), "xray", "server",
                                  "/etc/hostname", redact=False)
        self.assertTrue(os.path.basename(out["path"]) == "hostname")
        self.assertTrue(out["text"])

    def test_sibling_prefix_is_still_rejected(self):
        """根修复不能退化成"前缀匹配"：/tmp/x 不得放行 /tmp/xX。"""
        from pcc import configs
        tmp = tempfile.mkdtemp(prefix="pcc-rootfix-")
        root = os.path.join(tmp, "conf")
        sibling = os.path.join(tmp, "confX")
        os.makedirs(root, exist_ok=True)
        os.makedirs(sibling, exist_ok=True)
        target = os.path.join(sibling, "s.json")
        with open(target, "w", encoding="utf-8") as fh:
            fh.write('{"a": 1}')
        with self.assertRaises(Exception) as cm:
            configs.read_config(self._ctx(root), self._host(), "xray", "server", target)
        self.assertEqual(getattr(cm.exception, "status", None), 400)


class RedactTextTest(unittest.TestCase):
    def test_json_yaml_uri_forms(self):
        from pcc import configs
        src = ('{"password":"a","nested":{"secret":"b"},"keep":"c"}\n'
               'password: d\n'
               'vless://uuid@host:443?password=e&security=tls\n'
               'PASSWORD=f\n')
        out = configs.redact_text(src)
        for leaked in ("a", "b", "d", "e", "f"):
            self.assertNotIn(f'"{leaked}"', out)
        self.assertIn("keep", out)
        self.assertIn("security=tls", out)


if __name__ == "__main__":
    unittest.main()


class RedactHardeningTests(unittest.TestCase):
    """审核发现的脱敏缺陷：转义引号会破坏 JSON、若干密钥形态漏遮。"""

    def test_escaped_quote_does_not_break_json(self):
        from pcc import configs
        src = '{"password": "a\\"b", "keep": "ok", "port": 443}'
        out = configs.redact_text(src)
        doc = json.loads(out)                    # 必须仍是合法 JSON
        self.assertEqual(doc["keep"], "ok")
        self.assertEqual(doc["port"], 443)
        self.assertNotIn('a\\"b', out)

    def test_underscore_and_hash_keys(self):
        from pcc import configs
        src = '{"api_key":"k1","password_hash":"h1","pwd":"p1","keep":2}'
        out = configs.redact_text(src)
        self.assertNotIn("k1", out)
        self.assertNotIn("h1", out)
        self.assertNotIn("p1", out)
        self.assertEqual(json.loads(out)["keep"], 2)

    def test_url_userinfo_password(self):
        from pcc import configs
        out = configs.redact_text("https://user:S3cret@example.com/path")
        self.assertNotIn("S3cret", out)
        self.assertIn("user:", out)              # 用户名保留

    def test_yaml_list_item(self):
        from pcc import configs
        out = configs.redact_text("- password: topsecret\n- port: 443\n")
        self.assertNotIn("topsecret", out)
        self.assertIn("443", out)
