"""CC settings-at-rest encryption / migration tests."""
from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import stat
import sys
import tempfile
import types
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))

TOKEN = "tok-secret-1234567890"
URL = "https://pcc.example.com/sub/" + TOKEN


class AtRestTests(unittest.TestCase):
    def setUp(self):
        from pcc.config import CONFIG
        self.CONFIG = CONFIG
        self._saved = {k: getattr(CONFIG, k) for k in
                       ("role", "data_dir", "etc_dir", "state_dir",
                        "settings_encryption")}
        self.tmp = tempfile.mkdtemp(prefix="pcc-atrest-")
        CONFIG.role = "client"
        CONFIG.data_dir = os.path.join(self.tmp, "data")
        CONFIG.etc_dir = os.path.join(self.tmp, "etc")
        CONFIG.state_dir = os.path.join(self.tmp, "state")
        CONFIG.settings_encryption = "auto"
        CONFIG.ensure_dirs()
        from pcc.db import Database
        self.db = Database(CONFIG.db_path)
        self.db.init()

    def tearDown(self):
        for k, v in self._saved.items():
            setattr(self.CONFIG, k, v)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _raw(self, key):
        row = self.db.q1("SELECT value FROM settings WHERE key=?", (key,))
        return row["value"] if row else ""

    def test_save_encrypts_tokens_and_roundtrips(self):
        from pcc import atrest, client_sub
        src = client_sub.Source(id="s1", label="home", prefix="h",
                                url=URL, token=TOKEN)
        client_sub.save_sources(self.db, [src])
        raw = self._raw(client_sub.SOURCES_KEY)
        self.assertIn(atrest.MARKER, raw)
        self.assertNotIn(TOKEN, raw)
        self.assertNotIn("pcc.example.com", raw)
        # per-install key is 0600 under the etc dir
        mode = stat.S_IMODE(os.stat(self.CONFIG.secret_path).st_mode)
        self.assertEqual(mode, 0o600)
        # round-trip keeps existing subscription usable
        got = client_sub.load_sources(self.db)
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0].url, URL)
        self.assertEqual(got[0].token, TOKEN)
        # output/masking helpers never reveal the full token
        self.assertNotIn(TOKEN, json.dumps(got[0].to_dict(), ensure_ascii=False))

    def test_legacy_plaintext_migrates_on_load_and_startup(self):
        from pcc import atrest, client_sub
        legacy = {"url": URL, "token": TOKEN, "label": "legacy",
                  "saved_at": 1.0}
        sources = {"sources": [{"id": "s1", "label": "legacy", "url": URL,
                                "token": TOKEN, "enabled": True}]}
        self.db.insert("settings", {"key": client_sub.SETTINGS_KEY,
                                    "value": json.dumps(legacy)})
        self.db.insert("settings", {"key": client_sub.SOURCES_KEY,
                                    "value": json.dumps(sources)})
        # reading already migrates
        got = client_sub.load_sources(self.db)
        self.assertEqual(got[0].token, TOKEN)
        self.assertIn(atrest.MARKER, self._raw(client_sub.SOURCES_KEY))
        self.assertNotIn(TOKEN, self._raw(client_sub.SOURCES_KEY))
        cfg = client_sub.load(self.db)
        self.assertEqual(cfg.token, TOKEN)
        self.assertIn(atrest.MARKER, self._raw(client_sub.SETTINGS_KEY))
        self.assertNotIn(TOKEN, self._raw(client_sub.SETTINGS_KEY))
        # explicit startup migration is idempotent
        client_sub.migrate_settings(self.db)
        self.assertIn(atrest.MARKER, self._raw(client_sub.SOURCES_KEY))

    def test_legacy_single_source_migrates_when_sources_missing(self):
        from pcc import atrest, client_sub
        self.db.insert("settings", {
            "key": client_sub.SETTINGS_KEY,
            "value": json.dumps({"url": URL, "token": TOKEN, "label": "old"})})
        got = client_sub.load_sources(self.db)
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0].token, TOKEN)
        self.assertIn(atrest.MARKER, self._raw(client_sub.SOURCES_KEY))
        self.assertNotIn(TOKEN, self._raw(client_sub.SOURCES_KEY))

    def test_tampered_or_wrong_key_value_is_not_returned_or_logged(self):
        from pcc import atrest, client_sub
        src = client_sub.Source(id="s1", url=URL, token=TOKEN)
        client_sub.save_sources(self.db, [src])
        raw = self._raw(client_sub.SOURCES_KEY)
        doc = json.loads(raw)
        doc["data"] = ("A" if doc["data"][0] != "A" else "B") + doc["data"][1:]
        self.db.execute("UPDATE settings SET value=? WHERE key=?",
                        (json.dumps(doc), client_sub.SOURCES_KEY))
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            got = client_sub.load_sources(self.db)
        self.assertEqual(got, [])
        log_text = err.getvalue()
        self.assertNotIn(TOKEN, log_text)
        self.assertNotIn(doc["data"], log_text)
        with self.assertRaises(atrest.AtRestError):
            atrest.decode_setting(client_sub.SOURCES_KEY, json.dumps(doc))

    def test_mode_off_keeps_plaintext_compat(self):
        from pcc import atrest, client_sub
        self.CONFIG.settings_encryption = "off"
        client_sub.save_sources(self.db, [
            client_sub.Source(id="s1", url=URL, token=TOKEN)])
        raw = self._raw(client_sub.SOURCES_KEY)
        self.assertNotIn(atrest.MARKER, raw)
        self.assertIn(TOKEN, raw)
        self.assertEqual(client_sub.load_sources(self.db)[0].token, TOKEN)

    def test_required_mode_fails_closed_without_leaking(self):
        from pcc import atrest, client_sub
        self.CONFIG.settings_encryption = "required"
        with mock.patch.object(atrest, "_master_key",
                               side_effect=atrest.AtRestError("no key")):
            with self.assertRaises(atrest.AtRestError):
                client_sub.save_sources(self.db, [
                    client_sub.Source(id="s1", url=URL, token=TOKEN)])
        self.assertEqual(self._raw(client_sub.SOURCES_KEY), "")

    def test_required_mode_refuses_legacy_plaintext_migration(self):
        """required 下旧明文不能因为加密不可用而被静默读出/留在库里。"""
        from pcc import atrest, client_sub
        legacy = {"sources": [{"id": "s1", "label": "legacy", "url": URL,
                               "token": TOKEN, "enabled": True}]}
        self.db.insert("settings", {"key": client_sub.SOURCES_KEY,
                                    "value": json.dumps(legacy)})
        self.CONFIG.settings_encryption = "required"
        with mock.patch.object(atrest, "_master_key",
                               side_effect=atrest.AtRestError("no key")):
            with self.assertRaises(atrest.AtRestError):
                client_sub.migrate_settings(self.db)
            with self.assertRaises(atrest.AtRestError):
                client_sub.load_sources(self.db)
        # 失败时不能删除或改写旧明文；token 也不进 stderr（由 AtRestError 保证）。
        self.assertIn(TOKEN, self._raw(client_sub.SOURCES_KEY))

    def test_normal_empty_settings_no_key_side_effect(self):
        from pcc import client_sub
        self.assertEqual(client_sub.load_sources(self.db), [])
        self.assertEqual(client_sub.load(self.db).url, "")

    def test_required_settings_migration_blocks_server_start(self):
        """required 下启动迁移失败必须返回 3，不能带着旧明文进入服务态。"""
        import main as srv_main
        from pcc import atrest, client_sub
        args = types.SimpleNamespace(allow_no_admin=True, bind=None, port=None,
                                     tls_cert=None, tls_key=None)
        fake_ctx = types.SimpleNamespace(
            auth=types.SimpleNamespace(user_count=lambda: 0), db=self.db)
        self.CONFIG.settings_encryption = "required"
        with mock.patch.object(srv_main, "build", return_value=fake_ctx), \
                mock.patch.object(srv_main, "build_app", return_value=object()), \
                mock.patch("pcc.tls_policy.resolve_server_tls",
                           return_value=({}, [], [])), \
                mock.patch.object(client_sub, "migrate_settings",
                                  side_effect=atrest.AtRestError("no key")):
            rc = srv_main.cmd_serve(args)
        self.assertEqual(rc, 3)


if __name__ == "__main__":
    unittest.main()
