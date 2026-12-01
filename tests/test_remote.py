"""远端 builtin 投递测试：目标机不需要安装任何东西。

回归：取消常驻 Agent 后，service.*/config.*/project.sync 这些 builtin 必须在
**目标主机**执行，否则 SSH 主机除了 argv 动作什么都做不了。
"""
import os
import subprocess
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))

from pcc import remote  # noqa: E402


class PayloadTests(unittest.TestCase):
    def test_payload_contains_needed_modules(self):
        blob = remote.payload_modules(os.path.join(ROOT, "server", "pcc"))
        self.assertGreater(len(blob), 1000)
        import base64
        import io
        import tarfile
        with tarfile.open(fileobj=io.BytesIO(base64.b64decode(blob)), mode="r:gz") as tf:
            names = set(tf.getnames())
        for need in ("pcc/__init__.py", "pcc/builtins.py", "pcc/readers.py",
                     "pcc/proc.py", "pcc/spec.py", "pcc/exec/base.py"):
            self.assertIn(need, names)

    def test_script_is_self_contained(self):
        script = remote.build_script("system.ping", {"_project": "xray"})
        self.assertIn("TAR = \"\"\"", script)
        self.assertIn("from pcc import builtins", script)
        self.assertNotIn("import requests", script)

    def test_parse_output_markers(self):
        text = "\x01L\x01meta\x01hello world\nplain line\n\x01P\x0140\x01cloning\n\x01R\x01{\"ok\": true}"
        result, error, lines, progress = remote.parse_output(text)
        self.assertEqual(result, {"ok": True})
        self.assertEqual(error, "")
        self.assertIn(("meta", "hello world"), lines)
        self.assertIn(("stdout", "plain line"), lines)
        self.assertEqual(progress, 40)

    def test_parse_output_error(self):
        result, error, _lines, _p = remote.parse_output("\x01E\x01Traceback: boom\n")
        self.assertIsNone(result)
        self.assertIn("boom", error)

    def test_payload_runs_a_real_builtin(self):
        """真的把 payload 当 stdin 脚本跑一遍（等价于 ssh 远端 python3 -）。"""
        script = remote.build_script("system.ping", {})
        p = subprocess.run([sys.executable, "-"], input=script, text=True,
                           capture_output=True, timeout=120)
        self.assertEqual(p.returncode, 0, p.stderr[-2000:])
        result, error, _lines, _prog = remote.parse_output(p.stdout)
        self.assertEqual(error, "")
        self.assertIsNotNone(result)
        self.assertTrue(result.get("ok"))
        self.assertTrue(result.get("hostname"))


if __name__ == "__main__":
    unittest.main()


class ProjectsDirTests(unittest.TestCase):
    """源码缓存根目录必须每次从环境变量读（本机/远端语义一致）。"""

    def test_env_override(self):
        import os
        from pcc import builtins as bi
        old = os.environ.get("PCC_PROJECTS_DIR")
        try:
            os.environ["PCC_PROJECTS_DIR"] = "/tmp/pcc-projects-test"
            self.assertEqual(bi.projects_dir(), "/tmp/pcc-projects-test")
            self.assertEqual(bi.project_cache_dir("xray"),
                             "/tmp/pcc-projects-test/xray")
        finally:
            if old is None:
                os.environ.pop("PCC_PROJECTS_DIR", None)
            else:
                os.environ["PCC_PROJECTS_DIR"] = old

    def test_default_without_env(self):
        import os
        from pcc import builtins as bi
        saved = {k: os.environ.pop(k, None)
                 for k in ("PCC_PROJECTS_DIR", "PCC_LOCAL_SCRIPTS_BASE")}
        try:
            self.assertEqual(bi.projects_dir(), "/var/lib/proxy-control-center/projects")
        finally:
            for k, v in saved.items():
                if v is not None:
                    os.environ[k] = v
