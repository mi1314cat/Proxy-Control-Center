import os
import tempfile
import unittest


class PublicBaseDomainTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="pcc-pubbase-")
        from pcc.db import Database
        self.db = Database(os.path.join(self.tmp, "pcc.db"))
        self.db.init()

    def test_normalize_public_url_accepts_domain_and_scheme(self):
        from pcc import prefs
        self.assertEqual(prefs.normalize_public_url("example.com"), "https://example.com")
        self.assertEqual(prefs.normalize_public_url("https://example.com/"), "https://example.com")
        self.assertEqual(prefs.normalize_public_url("http://example.com:8443/path/"),
                         "http://example.com:8443/path")
        self.assertEqual(prefs.normalize_public_url(""), "")

    def test_normalize_public_url_rejects_bad_value(self):
        from pcc import prefs
        with self.assertRaises(ValueError):
            prefs.normalize_public_url("ftp://example.com")
        with self.assertRaises(ValueError):
            prefs.normalize_public_url("javascript:alert(1)")

    def test_save_site_info_persists_normalized_public_url(self):
        from pcc import prefs
        info = prefs.save_site_info(self.db, public_url="example.com")
        self.assertEqual(info["public_url"], "https://example.com")
        info2 = prefs.save_site_info(self.db, public_url="https://panel.example.com/base/")
        self.assertEqual(info2["public_url"], "https://panel.example.com/base")
        info3 = prefs.save_site_info(self.db, public_url="")
        self.assertEqual(info3["public_url"], "")

    def test_resolve_public_base_uses_normalized_setting(self):
        from pcc import api_sub_admin, prefs
        from pcc.config import CONFIG

        class _Ctx:
            pass

        ctx = _Ctx()
        ctx.db = self.db
        old_base = CONFIG.base_path
        old_pub = CONFIG.public_base_url
        try:
            CONFIG.base_path = ""
            CONFIG.public_base_url = ""
            prefs.save_site_info(self.db, public_url="example.com")
            self.assertEqual(api_sub_admin.resolve_public_base(ctx), "https://example.com")
        finally:
            CONFIG.base_path = old_base
            CONFIG.public_base_url = old_pub


if __name__ == "__main__":
    unittest.main()
