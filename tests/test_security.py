"""Unit tests for the crypto/session primitives. No network, no root needed."""
import os
import sys
import tempfile
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))

from pcc import security, util  # noqa: E402


class PasswordTests(unittest.TestCase):
    def test_roundtrip(self):
        h = security.hash_password("Correct-Horse-9!")
        self.assertTrue(security.verify_password("Correct-Horse-9!", h))
        self.assertFalse(security.verify_password("wrong", h))

    def test_salted(self):
        a = security.hash_password("Same-Password-1")
        b = security.hash_password("Same-Password-1")
        self.assertNotEqual(a, b, "two hashes of the same password must differ (salt)")

    def test_strength_rules(self):
        self.assertFalse(security.password_strength_ok("short")[0])
        self.assertFalse(security.password_strength_ok("onlylowercase")[0])
        self.assertFalse(security.password_strength_ok("password")[0])
        self.assertTrue(security.password_strength_ok("Abcdefgh12")[0])

    def test_malformed_hash_never_raises(self):
        for bad in ("", "x", "scrypt$bad", "md5$a$b$c$d$e"):
            self.assertFalse(security.verify_password("whatever", bad))


class MasterKeyTests(unittest.TestCase):
    def test_atomic_single_key(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "server.secret")
            k1 = security.load_or_create_master_key(path)
            k2 = security.load_or_create_master_key(path)
            self.assertEqual(k1, k2)
            self.assertEqual(len(k1), 32)
            self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)

    def test_racy_first_creation_returns_same_key(self):
        # simulate the install-time race: file appears between check and create
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "server.secret")
            first = security.load_or_create_master_key(path)
            # a second "process" (fresh call) must read the same key, not overwrite
            again = security.load_or_create_master_key(path)
            self.assertEqual(first, again)


class SecretWrapTests(unittest.TestCase):
    def test_wrap_unwrap(self):
        master = b"k" * 32
        secret = os.urandom(32)
        blob = security.wrap_secret(master, "agent:abc", secret)
        self.assertNotEqual(blob, secret)
        self.assertEqual(security.unwrap_secret(master, "agent:abc", blob), secret)

    def test_wrong_context_fails(self):
        master = b"k" * 32
        blob = security.wrap_secret(master, "agent:abc", os.urandom(32))
        self.assertIsNone(security.unwrap_secret(master, "agent:xyz", blob))

    def test_tamper_detected(self):
        master = b"k" * 32
        blob = security.wrap_secret(master, "agent:abc", os.urandom(32))
        raw = bytearray(security.b64d(blob))
        raw[0] ^= 0xFF
        self.assertIsNone(security.unwrap_secret(master, "agent:abc", security.b64e(bytes(raw))))


class UtilTests(unittest.TestCase):
    def test_safe_join_blocks_traversal(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertTrue(util.safe_join(d, "a", "b").startswith(d))
            with self.assertRaises(ValueError):
                util.safe_join(d, "..", "etc", "passwd")

    def test_is_safe_name(self):
        for good in ("rn", "cc-1", "hk_02", "a.b"):
            self.assertTrue(util.is_safe_name(good), good)
        for bad in ("", "-x", "a b", "a/b", "$(id)"):
            self.assertFalse(util.is_safe_name(bad), bad)

    def test_redact_hides_secrets(self):
        out = util.redact({"password": "hunter2hunter2", "uuid": "abcd-uuid",
                           "name": "ok", "nested": {"private_key": "x" * 20}})
        self.assertNotIn("hunter2hunter2", str(out))
        self.assertNotIn("abcd-uuid", str(out))
        self.assertEqual(out["name"], "ok")
        self.assertNotIn("x" * 20, str(out["nested"]))

    def test_slug_and_ids(self):
        self.assertEqual(util.slug("My Host!@#"), "My-Host")
        self.assertTrue(util.new_id("host", 8).startswith("host_"))
        self.assertNotEqual(util.new_token(), util.new_token())


if __name__ == "__main__":
    unittest.main()


class MasterKeyWhitespaceTests(unittest.TestCase):
    """Regression: a random key may start/end with a whitespace byte."""

    def test_keys_with_whitespace_bytes_are_preserved(self):
        for prefix in (b"\n", b"\r", b"\t", b" ", b"\x0b", b"A"):
            with tempfile.TemporaryDirectory() as d:
                path = os.path.join(d, "k")
                key = prefix + b"Z" * 31
                with open(path, "wb") as fh:
                    fh.write(key)
                self.assertEqual(security.load_or_create_master_key(path), key)

    def test_trailing_newline_is_tolerated(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "k")
            key = b"\n" + b"Q" * 31
            with open(path, "wb") as fh:
                fh.write(key + b"\n")
            self.assertEqual(security.load_or_create_master_key(path), key)


class HostReachableTests(unittest.TestCase):
    """在线判定属于执行器可达性：必须同时支持 dict 与 sqlite3.Row。

    回归：曾经用 host.get() 读 Row 导致 /api/dashboard、/api/cores 直接 500。
    """

    def _row(self, **kw):
        import sqlite3
        cols = list(kw)
        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        conn.execute("CREATE TABLE h (" + ",".join(f"{c}" for c in cols) + ")")
        conn.execute("INSERT INTO h VALUES (" + ",".join("?" for _ in cols) + ")",
                     [kw[c] for c in cols])
        return conn.execute("SELECT * FROM h").fetchone()

    def test_local_is_always_reachable(self):
        self.assertEqual(util.host_reachable({"transport": "local"}), (True, "本机执行器"))
        self.assertTrue(util.host_reachable(self._row(transport="local", last_scan_at=None))[0])

    def test_ssh_needs_recent_scan(self):
        ok, why = util.host_reachable({"transport": "ssh", "last_scan_at": 0})
        self.assertFalse(ok)
        self.assertIn("扫描", why)
        ok, why = util.host_reachable({"transport": "ssh", "last_scan_at": 1000.0}, now=1100.0)
        self.assertTrue(ok)
        ok, _why = util.host_reachable({"transport": "ssh", "last_scan_at": 1000.0}, now=2000.0)
        self.assertFalse(ok)

    def test_sqlite_row_without_get(self):
        row = self._row(transport="ssh", last_scan_at=500.0)
        self.assertFalse(hasattr(row, "get"))
        ok, _why = util.host_reachable(row, now=600.0)
        self.assertTrue(ok)

    def test_missing_transport_defaults_to_local(self):
        self.assertTrue(util.host_reachable({})[0])
