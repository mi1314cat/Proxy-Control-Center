import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))

from pcc.client_apply import (ApplyResult, ClientApplier, CommandRunner,  # noqa: E402
                              redact)


class FakeRunner:
    def __init__(self, results=None):
        self.results = list(results or [])
        self.calls = []

    def run(self, argv, timeout=60):
        self.calls.append((list(argv), timeout))
        if self.results:
            r = self.results.pop(0)
            return (r[0], r[1], r[2])
        return (0, "active\n", "")


class TestClientApply(unittest.TestCase):
    def make_paths(self, tmp, kernel="xray"):
        if kernel == "hysteria2":
            nodes = os.path.join(tmp, "nodes")
            os.makedirs(nodes, exist_ok=True)
            return {
                "hysteria2": {
                    "install_dir": tmp,
                    "config": os.path.join(tmp, "current.yaml"),
                    "nodes_dir": nodes,
                    "unit": "hysteria-client.service",
                }
            }
        if kernel == "mihomo":
            return {
                "mihomo": {
                    "install_dir": tmp,
                    "config": os.path.join(tmp, "config.yaml"),
                    "unit": "mihomo-client.service",
                }
            }
        if kernel == "sing-box":
            confdir = os.path.join(tmp, "conf")
            os.makedirs(confdir, exist_ok=True)
            return {
                "sing-box": {
                    "install_dir": tmp,
                    "config": os.path.join(confdir, "config.json"),
                    "unit": "sb-client.service",
                }
            }
        confdir = os.path.join(tmp, "conf")
        os.makedirs(confdir, exist_ok=True)
        return {
            "xray": {
                "install_dir": tmp,
                "config": os.path.join(confdir, "config.json"),
                "unit": "xrayls.service",
            }
        }

    def test_success_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = self.make_paths(tmp, "xray")
            cfg = paths["xray"]["config"]
            os.makedirs(os.path.dirname(cfg), exist_ok=True)
            with open(cfg, "w") as f:
                f.write('{"old":true}')
            runner = FakeRunner()
            ap = ClientApplier(runner, paths, backup_root=os.path.join(tmp, "bak"),
                               wait_seconds=0)
            res = ap.apply("xray", '{"new":true}')
            self.assertTrue(res.ok, res.message)
            self.assertEqual(res.stage, "done")
            with open(cfg) as f:
                self.assertIn("new", f.read())
            self.assertTrue(res.backup_path and os.path.exists(res.backup_path))
            restarts = [c for c in runner.calls if c[0][:2] == ["systemctl", "restart"]]
            self.assertTrue(restarts)

    def test_validate_fail_does_not_touch_production(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = self.make_paths(tmp, "xray")
            cfg = paths["xray"]["config"]
            os.makedirs(os.path.dirname(cfg), exist_ok=True)
            original = '{"old":true}'
            with open(cfg, "w") as f:
                f.write(original)
            runner = FakeRunner(results=[(1, "", "bad config")])
            ap = ClientApplier(runner, paths, backup_root=os.path.join(tmp, "bak"),
                               wait_seconds=0)
            res = ap.apply("xray", '{not json')
            self.assertFalse(res.ok)
            with open(cfg) as f:
                self.assertEqual(f.read(), original)
            self.assertFalse(res.rolled_back)

    def test_restart_fail_rolls_back(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = self.make_paths(tmp, "mihomo")
            cfg = paths["mihomo"]["config"]
            original = "port: 7890\n"
            with open(cfg, "w") as f:
                f.write(original)
            runner = FakeRunner(results=[
                (0, "ok", ""),
                (1, "", "restart failed"),
                (0, "active\n", ""),
            ])
            ap = ClientApplier(runner, paths, backup_root=os.path.join(tmp, "bak"),
                               wait_seconds=0)
            res = ap.apply("mihomo", "port: 9999\n")
            self.assertFalse(res.ok)
            self.assertTrue(res.rolled_back)
            with open(cfg) as f:
                self.assertEqual(f.read(), original)

    def test_hy2_uri_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = self.make_paths(tmp, "hysteria2")
            runner = FakeRunner()
            ap = ClientApplier(runner, paths, backup_root=os.path.join(tmp, "bak"),
                               wait_seconds=0)
            res = ap.apply("hysteria2", "hysteria2://example.com:443?auth=secret")
            self.assertFalse(res.ok)
            self.assertIn("完整 client.yaml", res.message)

    def test_hy2_full_yaml_split(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = self.make_paths(tmp, "hysteria2")
            cfg = paths["hysteria2"]["config"]
            content = (
                "proxies:\n"
                "  - name: n1\n"
                "    type: hysteria2\n"
                "server: 1.2.3.4:443\n"
                "auth: secret\n"
                "tls:\n"
                "  sni: example.com\n"
            )
            runner = FakeRunner()
            ap = ClientApplier(runner, paths, backup_root=os.path.join(tmp, "bak"),
                               wait_seconds=0)
            res = ap.apply("hysteria2", content)
            self.assertTrue(res.ok, res.message)
            nodes = paths["hysteria2"]["nodes_dir"]
            mihomo_files = [f for f in os.listdir(nodes) if f.endswith(".mihomo.yaml")]
            hy_files = [f for f in os.listdir(nodes) if f.endswith(".hysteria.yaml")]
            self.assertTrue(mihomo_files)
            self.assertTrue(hy_files)
            with open(cfg) as f:
                cur = f.read()
            self.assertNotIn("proxies:", cur)

    def test_hy2_static_validate(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = self.make_paths(tmp, "hysteria2")
            runner = FakeRunner()
            ap = ClientApplier(runner, paths, backup_root=os.path.join(tmp, "bak"),
                               wait_seconds=0)
            content = "server: 1.2.3.4:443\ntls:\n  sni: x.com\n"
            res = ap.validate("hysteria2", content)
            self.assertFalse(res.ok)
            self.assertIn("内核不支持", res.validation.get("detail", ""))
            content2 = "auth: secret\ntls:\n  sni: x.com\n"
            res2 = ap.validate("hysteria2", content2)
            self.assertFalse(res2.ok)

    def test_argv_are_lists(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = self.make_paths(tmp, "xray")
            cfg = paths["xray"]["config"]
            os.makedirs(os.path.dirname(cfg), exist_ok=True)
            with open(cfg, "w") as f:
                f.write('{"old":true}')
            runner = FakeRunner()
            ap = ClientApplier(runner, paths, backup_root=os.path.join(tmp, "bak"),
                               wait_seconds=0)
            ap.apply("xray", '{"new":true}')
            for argv, timeout in runner.calls:
                self.assertIsInstance(argv, list)
                self.assertTrue(all(isinstance(a, str) for a in argv))

    def test_redact(self):
        text = "auth: secret\npassword: p\npinSHA256: abc\n"
        out = redact(text)
        self.assertNotIn("secret", out)
        self.assertIn("***", out)

    def test_backup_perm_0600(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = self.make_paths(tmp, "xray")
            cfg = paths["xray"]["config"]
            os.makedirs(os.path.dirname(cfg), exist_ok=True)
            with open(cfg, "w") as f:
                f.write('{"old":true}')
            runner = FakeRunner()
            ap = ClientApplier(runner, paths, backup_root=os.path.join(tmp, "bak"),
                               wait_seconds=0)
            res = ap.apply("xray", '{"new":true}')
            self.assertTrue(res.backup_path)
            mode = os.stat(res.backup_path).st_mode & 0o777
            self.assertEqual(mode, 0o600)

    def test_dry_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = self.make_paths(tmp, "xray")
            cfg = paths["xray"]["config"]
            os.makedirs(os.path.dirname(cfg), exist_ok=True)
            original = '{"old":true}'
            with open(cfg, "w") as f:
                f.write(original)
            runner = FakeRunner()
            ap = ClientApplier(runner, paths, backup_root=os.path.join(tmp, "bak"),
                               dry_run=True, wait_seconds=0)
            res = ap.apply("xray", '{"new":true}')
            self.assertTrue(res.ok)
            with open(cfg) as f:
                self.assertEqual(f.read(), original)
            restarts = [c for c in runner.calls if c[0][:2] == ["systemctl", "restart"]]
            self.assertFalse(restarts)


if __name__ == "__main__":
    unittest.main()
