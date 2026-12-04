"""kernelcli（统一 CLI 消费端）的单元测试。

用假的 kctl.sh 覆盖契约的各个分支，不依赖任何真实内核安装。
"""
import json
import os
import stat
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))

from pcc import kernelcli  # noqa: E402


def _write_kctl(dir_: str, body: str) -> str:
    path = os.path.join(dir_, "kctl.sh")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("#!/usr/bin/env bash\nset -u\n" + body)
    os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR | stat.S_IEXEC)
    return path


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="pcc-kernelcli-")
        kernelcli.invalidate()

    def tearDown(self):
        for var in list(os.environ):
            if var.startswith("PCC_KERNEL_"):
                del os.environ[var]
        kernelcli.invalidate()


class DiscoveryTests(Base):
    def test_find_via_dir_env(self):
        d = os.path.join(self.tmp, "sb")
        os.makedirs(d)
        _write_kctl(d, 'echo "{}"\n')
        os.environ["PCC_KERNEL_SING_BOX_DIR"] = d
        self.assertTrue(kernelcli.find_kctl("sing-box").endswith("kctl.sh"))
        self.assertTrue(kernelcli.available("sing-box"))

    def test_find_via_kctl_env(self):
        _write_kctl(self.tmp, 'echo "{}"\n')
        os.environ["PCC_KERNEL_SING_BOX_KCTL"] = os.path.join(self.tmp, "kctl.sh")
        self.assertTrue(kernelcli.available("sing-box"))

    def test_missing_returns_empty(self):
        os.environ["PCC_KERNEL_XRAY_DIR"] = os.path.join(self.tmp, "nope")
        self.assertEqual(kernelcli.find_kctl("xray"), "")
        self.assertFalse(kernelcli.available("xray"))
        self.assertIsNone(kernelcli.capabilities("xray"))


class CallTests(Base):
    def _setup(self, body: str):
        _write_kctl(self.tmp, body)
        os.environ["PCC_KERNEL_SING_BOX_DIR"] = self.tmp

    def test_success_returns_doc(self):
        self._setup("""echo '{"ok":true,"code":"OK","message":"ok","data":{"n":1},"meta":{"schema":1}}'
""")
        doc = kernelcli.call("sing-box", "version")
        self.assertTrue(doc["ok"])
        self.assertEqual(doc["data"]["n"], 1)
        self.assertIn("_duration_ms", doc)

    def test_unsupported_raises(self):
        self._setup("""echo '{"ok":false,"code":"UNSUPPORTED","message":"nope","data":null,"meta":{"schema":1}}'
exit 3
""")
        with self.assertRaises(kernelcli.CliError) as cm:
            kernelcli.call("sing-box", "client", "import")
        self.assertEqual(cm.exception.code, "UNSUPPORTED")
        self.assertTrue(cm.exception.unsupported)

    def test_bad_json_raises_internal(self):
        self._setup('echo "这不是 JSON"\nexit 1\n')
        with self.assertRaises(kernelcli.CliError) as cm:
            kernelcli.call("sing-box", "version")
        self.assertEqual(cm.exception.code, "INTERNAL")

    def test_missing_kctl_raises_dependency(self):
        os.environ["PCC_KERNEL_MIHOMO_DIR"] = os.path.join(self.tmp, "nope")
        with self.assertRaises(kernelcli.CliError) as cm:
            kernelcli.call("mihomo", "version")
        self.assertEqual(cm.exception.code, "DEPENDENCY_MISSING")

    def test_schema_too_new_rejected(self):
        self._setup("""echo '{"ok":true,"code":"OK","data":{},"meta":{"schema":99}}'
""")
        with self.assertRaises(kernelcli.CliError) as cm:
            kernelcli.call("sing-box", "version")
        self.assertIn("接口版本", cm.exception.message)

    def test_ok_but_nonzero_exit_is_error(self):
        self._setup("""echo '{"ok":true,"code":"OK","data":{},"meta":{"schema":1}}'
exit 2
""")
        with self.assertRaises(kernelcli.CliError):
            kernelcli.call("sing-box", "version")

    def test_json_after_log_lines_is_parsed(self):
        """契约要求 stdout 只有 JSON，但容忍前面混入的日志（取最后一个可解析行）。"""
        self._setup("""echo "[warn] something"
echo '{"ok":true,"code":"OK","data":{"x":2},"meta":{"schema":1}}'
""")
        doc = kernelcli.call("sing-box", "status")
        self.assertEqual(doc["data"]["x"], 2)


class CapabilityTests(Base):
    def _caps(self, cmds_json: str):
        _write_kctl(self.tmp, f"""echo '{{"ok":true,"code":"OK","data":{{"role":"client","commands":{cmds_json}}},"meta":{{"schema":1}}}}'
""")
        os.environ["PCC_KERNEL_SING_BOX_DIR"] = self.tmp

    def test_supports_declared_command(self):
        self._caps('{"client.import":{"supported":true},"server.nodes":{"supported":false}}')
        self.assertTrue(kernelcli.supports("sing-box", "client.import"))
        self.assertFalse(kernelcli.supports("sing-box", "server.nodes"))
        self.assertFalse(kernelcli.supports("sing-box", "nope"))

    def test_capabilities_cached(self):
        self._caps('{"client.import":{"supported":true}}')
        first = kernelcli.capabilities("sing-box")
        self.assertTrue(kernelcli.supports("sing-box", "client.import"))
        second = kernelcli.capabilities("sing-box")
        self.assertIs(first, second, "应命中缓存，避免每次调用都 fork 子进程")

    def test_invalidate_forces_refresh(self):
        self._caps('{"client.import":{"supported":true}}')
        kernelcli.capabilities("sing-box")
        kernelcli.invalidate("sing-box")
        self.assertIsNone(kernelcli._caps_cache.get("sing-box"))


class StatusAllTests(Base):
    def test_status_all_shape(self):
        _write_kctl(self.tmp, """echo '{"ok":true,"code":"OK","data":{"role":"client","commands":{"client.import":{"supported":true}}},"meta":{"schema":1}}'
""")
        os.environ["PCC_KERNEL_SING_BOX_DIR"] = self.tmp
        st = kernelcli.status_all()
        self.assertEqual(set(st), set(kernelcli.PROJECTS))
        self.assertTrue(st["sing-box"]["available"])
        self.assertIn("client.import", st["sing-box"]["supported"])
        self.assertFalse(st["xray"]["available"])


class ClientSubIntegrationTests(Base):
    """client_sub 应优先走 CLI，并把结果标记为 via=cli。"""

    def test_cli_import_requires_isolated_flag(self):
        """只有声明 isolated:true 才允许走 CLI。

        真机教训：sing-box 的 add 对原生 JSON 不加前缀，多来源会互相覆盖，
        还会和 PCC 自己的片段并存导致 duplicate tag。所以默认不允许。
        """
        _write_kctl(self.tmp, """echo '{"ok":true,"code":"OK","data":{"role":"client","commands":{"client.import":{"supported":true}}},"meta":{"schema":1}}'
""")
        os.environ["PCC_KERNEL_SING_BOX_DIR"] = self.tmp
        from pcc import client_sub
        kernelcli.invalidate()
        self.assertFalse(client_sub.cli_import_supported("sing-box"),
                         "未声明 isolated 时不得走 CLI")

    def test_cli_import_supported_when_isolated(self):
        _write_kctl(self.tmp, """echo '{"ok":true,"code":"OK","data":{"role":"client","commands":{"client.import":{"supported":true,"isolated":true}}},"meta":{"schema":1}}'
""")
        os.environ["PCC_KERNEL_SING_BOX_DIR"] = self.tmp
        from pcc import client_sub
        kernelcli.invalidate()
        self.assertTrue(client_sub.cli_import_supported("sing-box"))

    def test_cli_import_supported_false_without_kctl(self):
        os.environ["PCC_KERNEL_SING_BOX_DIR"] = os.path.join(self.tmp, "nope")
        from pcc import client_sub
        self.assertFalse(client_sub.cli_import_supported("sing-box"))


if __name__ == "__main__":
    unittest.main()
