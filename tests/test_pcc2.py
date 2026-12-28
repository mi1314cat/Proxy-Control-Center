import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from pcc2 import core, server  # noqa: E402


class TestCore(unittest.TestCase):
    def test_seven_projects_latest_repos(self):
        repos = {p["repo"] for p in core.PROJECTS.values()}
        self.assertEqual(len(core.PROJECTS), 7)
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


if __name__ == "__main__":
    unittest.main()
