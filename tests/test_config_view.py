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
    """审核发现 A2：`inside()` 在 root="/" 时 `root + os.sep` == "//" → 全部不命中。

    注意（复核 R-4 后的行为反转）：本类原来的
    `test_root_slash_reads_file_under_it` 断言 root="/" **可以**读到
    `/etc/hostname`，那正是"root 退化 = 放行整机"的固化。现在根 "/" 必须被拒绝
    （控制端 `roots_for()` 第一道闸 + `_VIEW_PY.inside()` 第二道闸），
    该断言随之反转为 400，测试相应改名为 `test_root_slash_is_rejected`。
    """

    def setUp(self):
        self._old = _set_role("server")

    def tearDown(self):
        _restore_role(self._old)

    def _ctx(self, config_path):
        return _Ctx(config_path)

    def _host(self):
        return {"id": "local", "name": "local", "kind": "local",
                "transport": "local", "address": "127.0.0.1", "enabled": 1}

    def test_root_slash_is_rejected(self):
        """root="/" 不再放行整机：读 /etc/hostname 必须 400 root_not_allowed。"""
        from pcc import configs
        with self.assertRaises(Exception) as cm:
            configs.read_config(self._ctx("/"), self._host(), "xray", "server",
                                "/etc/hostname", redact=False)
        self.assertEqual(getattr(cm.exception, "status", None), 400)
        self.assertEqual(getattr(cm.exception, "code", None), "root_not_allowed")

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


class RootDepthGuardTest(unittest.TestCase):
    """复核 R-4：`roots_for()` 必须拒绝过浅/系统级的根（深度 < 2）。

    `inside()` 在 root="/" 时"一切绝对路径都算在根内"——当前 manifest 没有 "/"，
    但少了一道校验就是少了一道防线：manifest 是外部数据，写错/被改就放行整机。
    这里锁定两层：控制端 `roots_for()` 拒绝，`_VIEW_PY.inside()` 也不放行。
    """

    def setUp(self):
        self._old = _set_role("server")

    def tearDown(self):
        _restore_role(self._old)

    def _host(self):
        return {"id": "local", "name": "local", "kind": "local",
                "transport": "local", "address": "127.0.0.1", "enabled": 1}

    def _roots(self, config_path):
        from pcc import configs
        return configs.roots_for(_Reg(config_path), "xray", "server")

    def test_rejects_shallow_and_system_roots(self):
        """"/"、"/etc"、"" 以及同类过浅的系统级根一律拒绝。"""
        for bad in ("/", "/etc", "", "/usr", "/root", "/home", "/var", "/opt", "/tmp",
                    "/etc/", "/tmp/", "//", "conf/app"):
            self.assertEqual(self._roots(bad), [], bad)

    def test_accepts_normal_manifest_roots(self):
        """既有 manifest 的根（含单文件形态）必须全部仍然通过。"""
        for good in ("/etc/hysteria",
                     "/root/catmi/hysteria2-client",
                     "/root/catmi/hy2_client/current.yaml",   # 单文件形态
                     "/root/catmi/mihomo/conf",
                     "/root/catmi/mihomo-client/conf",
                     "/root/catmi/sing-box/config",
                     "/root/catmi/xray/conf",
                     "/opt/sb-client/conf",
                     "/opt/xray-browser-dialer/nodes",
                     "/etc/proxy-share-service/env",          # 单文件形态
                     "/etc/hysteria/",                        # 尾斜杠归一
                     "/etc/../etc/hysteria"):                 # 归一后深度 2
            self.assertEqual(self._roots(good), [good], good)

    def test_path_depth_scale(self):
        """深度口径："/"=0、"/etc"=1、"/etc/hysteria"=2、单文件深度 4。"""
        from pcc import configs
        self.assertEqual(configs.path_depth("/"), 0)
        self.assertEqual(configs.path_depth("/etc"), 1)
        self.assertEqual(configs.path_depth("/etc/hysteria"), 2)
        self.assertEqual(configs.path_depth("/etc/hysteria/"), 2)
        self.assertEqual(configs.path_depth("/root/catmi/hy2_client/current.yaml"), 4)
        self.assertEqual(configs.path_depth("relative/app"), -1)
        self.assertEqual(configs.path_depth(""), -1)

    def test_list_configs_reports_shallow_root(self):
        """list 阶段：files 空 + 固定原因，不能伪装成"未声明"。"""
        from pcc import configs
        out = configs.list_configs(_Ctx("/"), self._host(), "xray", "server")
        self.assertEqual(out["files"], [])
        self.assertEqual(out["reason"], "根路径不合规（过浅），已拒绝")
        # 未声明与不合规必须可区分
        out2 = configs.list_configs(_Ctx(""), self._host(), "xray", "server")
        self.assertEqual(out2["files"], [])
        self.assertNotEqual(out2["reason"], out["reason"])

    def test_read_config_raises_400_root_not_allowed(self):
        """read 阶段：根为 "/" 时抛 400 root_not_allowed（不是 path_not_allowed）。"""
        from pcc import configs
        for root in ("/", "/etc", "/tmp"):
            with self.assertRaises(Exception) as cm:
                configs.read_config(_Ctx(root), self._host(), "xray", "server",
                                    os.path.join(root, "hostname"), redact=False)
            self.assertEqual(getattr(cm.exception, "status", None), 400, root)
            self.assertEqual(getattr(cm.exception, "code", None), "root_not_allowed", root)

    def test_reader_inside_rejects_root_slash(self):
        """第二道闸：即使绕过 roots_for()，reader 的 inside() 也不放行 "/"。"""
        import subprocess
        from pcc import configs
        ref = "/etc/hostname" if os.path.isfile("/etc/hostname") else "/etc/passwd"
        proc = subprocess.run(
            [sys.executable, "-c", configs._VIEW_PY, "read", json.dumps(["/"]),
             ref, "4096"],
            capture_output=True, text=True, timeout=30)
        self.assertEqual(proc.returncode, 0, proc.stderr[:300])
        out = json.loads(proc.stdout.strip().splitlines()[-1])
        self.assertEqual(out.get("error"), "path_not_allowed")
        self.assertNotIn("text", out)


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
