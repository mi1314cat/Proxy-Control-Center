import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from pcc2 import core, proxy_switch, server  # noqa: E402


class TestCore(unittest.TestCase):
    def test_projects_latest_repos(self):
        repos = {p["repo"] for p in core.PROJECTS.values()}
        self.assertEqual(len(core.PROJECTS), 8)
        for old in ("xray--core", "mihomo--core", "sing-box-core"):
            self.assertFalse(any(old in r for r in repos))

    def test_no_pty_no_vendor(self):
        for p in core.PROJECTS.values():
            for argv in p["actions"].values():
                joined = " ".join(argv)
                self.assertNotIn("vendor", joined)
                self.assertNotIn("pty", joined.lower())

    def test_four_dry_run(self):
        for kind in ("install", "share"):
            r = core.four_in_one(kind, dry_run=True)
            self.assertTrue(r["ok"], r)
            self.assertEqual(set(r["results"]), set(core.KERNELS))

    def test_proxy_panel_client_actions(self):
        p = core.PROJECTS["proxy-panel"]
        self.assertEqual(p["kind"], "client")
        for a in ("status", "test", "doctor", "scan", "use", "off"):
            self.assertIn(a, p["actions"])
        for a in ("scan", "use", "off"):
            self.assertIn(a, core.WRITE_ACTIONS)
        r = core.run_action("proxy-panel", "use", {"node": "7890"}, dry_run=True)
        self.assertEqual(r["proxy"], "http://127.0.0.1:7890")
        # 无独立仓库：install 如实拒绝，不假装下载
        self.assertFalse(core.install("proxy-panel")["ok"])

    def test_unknown_action_honest(self):
        self.assertFalse(core.run_action("hysteria2", "import")["ok"])
        self.assertFalse(core.run_action("nope", "status")["ok"])

    def test_redact(self):
        out = core.redact({"token": "x", "url": "https://e", "ok": True})
        self.assertEqual(out["token"], "***")
        self.assertEqual(out["url"], "***")

    def test_matrix_hy2_no_argo(self):
        hy2 = [m for m in core.ARGO_MATRIX if m["kernel"] == "hysteria2"]
        self.assertTrue(hy2 and not any(m["argo"] for m in hy2))

    def test_password_roundtrip(self):
        h = server.hash_password("correct horse battery")
        self.assertTrue(server.verify_password("correct horse battery", h))
        self.assertFalse(server.verify_password("wrong", h))

    def test_verify_v1_migrated_hash(self):
        # v1 (server/pcc/security.py) stores scrypt dklen=32; a migrated
        # admin must still log in. Regression: verify once omitted dklen
        # (hashlib default 64) so migrated logins always failed.
        import base64
        import hashlib
        salt = b"0123456789abcdef"
        dk = hashlib.scrypt(b"user-changed-pw", salt=salt, n=16384, r=8,
                            p=1, dklen=32, maxmem=64 * 1024 * 1024)
        b64 = lambda b: base64.urlsafe_b64encode(b).decode().rstrip("=")  # noqa: E731
        stored = f"scrypt$16384$8$1${b64(salt)}${b64(dk)}"
        self.assertTrue(server.verify_password("user-changed-pw", stored))
        self.assertFalse(server.verify_password("wrong", stored))

    def test_old_state_normalized_and_corrupt_backed_up(self):
        import json
        import tempfile
        old_dir = server.STATE_DIR
        try:
            with tempfile.TemporaryDirectory() as td:
                server.STATE_DIR = td
                path = os.path.join(td, "pcc2.json")
                # non-dict / incomplete admin / malformed sessions / unknown field
                with open(path, "w") as fh:
                    json.dump({"admin": {"username": "a"},
                               "sessions": {"x": {}, "y": {"exp": 9999999999}},
                               "future_field": 1}, fh)
                st = server.load_state()
                self.assertNotIn("admin", st)
                self.assertEqual(list(st["sessions"]), ["y"])
                self.assertEqual(st["future_field"], 1)
                with open(path, "w") as fh:
                    fh.write("[1,2]")
                self.assertEqual(server.load_state(), {})
                with open(path, "w") as fh:
                    fh.write("{corrupt")
                self.assertEqual(server.load_state(), {})
                self.assertTrue(os.path.exists(path + ".bak-corrupt"))
        finally:
            server.STATE_DIR = old_dir


class TestProxySwitch(unittest.TestCase):
    def test_switch_covers_all_sources(self):
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            # stale uppercase pointing at dead 2080: the original bug
            os.makedirs(os.path.join(td, "etc"), exist_ok=True)
            with open(os.path.join(td, "etc/environment"), "w") as fh:
                fh.write('HTTPS_PROXY="http://127.0.0.1:2080"\nKEEP=1\n')
            r = proxy_switch.switch(7890, root=td, verify=False)
            self.assertTrue(r["ok"])
            st = proxy_switch.status(root=td)
            file_sources = {k: v for k, v in st["sources"].items()
                            if k != "process_env"}
            seen = {x for vals in file_sources.values()
                    for x in vals.values() if x}
            self.assertEqual(seen, {"http://127.0.0.1:7890"})
            env_text = open(os.path.join(td, "etc/environment")).read()
            self.assertIn("KEEP=1", env_text)
            for v in proxy_switch.PROXY_VARS:
                self.assertIn(v, env_text)
            proxy_switch.off(root=td)
            self.assertIn("KEEP=1",
                          open(os.path.join(td, "etc/environment")).read())
            self.assertFalse(os.path.exists(
                os.path.join(td, "etc/profile.d/pcc-proxy.sh")))

    def test_normalize_and_snippet(self):
        self.assertEqual(proxy_switch.normalize("7890"),
                         "http://127.0.0.1:7890")
        self.assertIn("HTTPS_PROXY", proxy_switch.shell_snippet(
            "http://127.0.0.1:7890"))
        self.assertIn("unset", proxy_switch.shell_snippet(None))
        with self.assertRaises(ValueError):
            proxy_switch.normalize("not a proxy")


if __name__ == "__main__":
    unittest.main()
