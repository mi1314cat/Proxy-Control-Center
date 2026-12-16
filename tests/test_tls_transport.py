"""TLS transport / reverse-proxy trust tests (PCC Web server).

All fixtures use placeholder domains and temp directories; no real listener
is started.  Covers:
  * PEM missing / incomplete / mismatched / expired cert-key validation
  * PCC_TLS_MODE=require vs auto posture warnings
  * trusted vs untrusted X-Forwarded-Proto (HSTS/request scheme)
  * Secure cookie attribute on HTTPS (direct or trusted proxy)
  * security headers (Permissions-Policy / HSTS)
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))


def _run(argv):
    return subprocess.run(argv, capture_output=True, text=True)


def _gen_self_signed(cert_path, key_path, cn="example.com", days=365, san=None):
    args = ["openssl", "req", "-x509", "-newkey", "ec",
            "-pkeyopt", "ec_paramgen_curve:P-256", "-nodes",
            "-keyout", key_path, "-out", cert_path, "-days", str(days),
            "-subj", f"/CN={cn}"]
    if san:
        args += ["-addext", f"subjectAltName={san}"]
    p = _run(args)
    if p.returncode != 0:
        raise RuntimeError(p.stderr)


def _gen_dated(cert_path, key_path, cn, not_before, not_after):
    """Explicit validity window (e.g. expired/not-yet-valid cert)."""
    ca = tempfile.mkdtemp(prefix="pcc-tlstest-ca-")
    try:
        os.makedirs(os.path.join(ca, "newcerts"), exist_ok=True)
        open(os.path.join(ca, "index.txt"), "w").close()
        with open(os.path.join(ca, "serial"), "w", encoding="utf-8") as fh:
            fh.write("1000\n")
        cnf = os.path.join(ca, "openssl.cnf")
        with open(cnf, "w", encoding="utf-8") as fh:
            fh.write("[ca]\ndefault_ca = CA_default\n"
                     "[CA_default]\n"
                     "dir = {d}\ncerts = $dir\nnew_certs_dir = $dir/newcerts\n"
                     "database = $dir/index.txt\nserial = $dir/serial\n"
                     "default_md = sha256\npolicy = pol\nunique_subject = no\n"
                     "[pol]\ncommonName = supplied\n".format(d=ca))
        p = _run(["openssl", "genpkey", "-algorithm", "EC", "-pkeyopt",
                  "ec_paramgen_curve:P-256", "-out", key_path])
        if p.returncode != 0:
            raise RuntimeError(p.stderr)
        csr = os.path.join(ca, "x.csr")
        _run(["openssl", "req", "-new", "-key", key_path, "-out", csr,
              "-subj", f"/CN={cn}"]).check_returncode()
        p = _run(["openssl", "ca", "-batch", "-selfsign", "-notext",
                  "-keyfile", key_path, "-in", csr, "-out", cert_path,
                  "-startdate", not_before, "-enddate", not_after,
                  "-md", "sha256", "-config", cnf])
        if p.returncode != 0:
            raise RuntimeError(p.stderr)
    finally:
        shutil.rmtree(ca, ignore_errors=True)


class TLSValidationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="pcc-tlsval-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.cert = os.path.join(self.tmp, "example.crt")
        self.key = os.path.join(self.tmp, "example.key")
        self.other_key = os.path.join(self.tmp, "other.key")
        _gen_self_signed(self.cert, self.key, "example.com",
                         san="DNS:example.com")
        _gen_self_signed(os.path.join(self.tmp, "other.crt"), self.other_key,
                         "other.example.com", san="DNS:other.example.com")

    def _cfg(self, **kw):
        base = dict(tls_mode="auto", tls_cert=self.cert, tls_key=self.key,
                    tls_domain="", bind="127.0.0.1", behind_proxy=True,
                    cookie_secure=False, trust_proxy_header=False,
                    trusted_proxies="127.0.0.1,::1")
        base.update(kw)
        return SimpleNamespace(**base)

    def test_missing_files_rejected(self):
        from pcc import tls_policy
        r = tls_policy.validate_server_tls(
            os.path.join(self.tmp, "nope.crt"), self.key)
        self.assertFalse(r["ok"])
        self.assertEqual(r["code"], "CERT_MISSING")
        r = tls_policy.validate_server_tls(self.cert,
                                           os.path.join(self.tmp, "nope.key"))
        self.assertFalse(r["ok"])
        self.assertEqual(r["code"], "KEY_MISSING")

    def test_incomplete_pair_rejected(self):
        from pcc import tls_policy
        pair, errors, _warn = tls_policy.resolve_server_tls(
            self._cfg(tls_key=""))
        self.assertIsNone(pair)
        self.assertTrue(any("together" in e for e in errors))
        pair, errors, _warn = tls_policy.resolve_server_tls(
            self._cfg(tls_cert=""))
        self.assertIsNone(pair)
        self.assertTrue(errors)

    def test_mismatched_key_rejected(self):
        from pcc import tls_policy
        r = tls_policy.validate_server_tls(self.cert, self.other_key)
        self.assertFalse(r["ok"])
        self.assertIn(r["code"], ("KEY_MISMATCH", "KEY_INVALID"))
        pair, errors, _warn = tls_policy.resolve_server_tls(
            self._cfg(tls_key=self.other_key))
        self.assertIsNone(pair)
        self.assertTrue(any("TLS configuration rejected" in e for e in errors))

    def test_expired_cert_rejected(self):
        from pcc import tls_policy
        cert = os.path.join(self.tmp, "old.crt")
        key = os.path.join(self.tmp, "old.key")
        _gen_dated(cert, key, "example.com",
                   "20200101000000Z", "20200102000000Z")
        r = tls_policy.validate_server_tls(cert, key)
        self.assertFalse(r["ok"])
        self.assertEqual(r["code"], "CERT_EXPIRED")

    def test_domain_mismatch_rejected_when_configured(self):
        from pcc import tls_policy
        r = tls_policy.validate_server_tls(self.cert, self.key,
                                           domain="other.example.com")
        self.assertFalse(r["ok"])
        self.assertEqual(r["code"], "CERT_DOMAIN_MISMATCH")
        r = tls_policy.validate_server_tls(self.cert, self.key,
                                           domain="example.com")
        self.assertTrue(r["ok"])

    def test_valid_self_signed_pass_with_warning(self):
        from pcc import tls_policy
        pair, errors, warnings = tls_policy.resolve_server_tls(self._cfg())
        self.assertEqual(pair, (self.cert, self.key))
        self.assertFalse(errors)
        self.assertTrue(any("自签" in w for w in warnings))

    def test_mode_off_ignores_cert_with_warning(self):
        from pcc import tls_policy
        pair, errors, warnings = tls_policy.resolve_server_tls(
            self._cfg(tls_mode="off"))
        self.assertIsNone(pair)
        self.assertFalse(errors)
        self.assertTrue(any("PCC_TLS_MODE=off" in w for w in warnings))

    def test_public_bind_without_tls_warns_in_auto_refuses_in_require(self):
        from pcc import tls_policy
        cfg = self._cfg(tls_cert="", tls_key="", bind="0.0.0.0",
                        tls_mode="auto")
        pair, errors, warnings = tls_policy.resolve_server_tls(cfg)
        self.assertIsNone(pair)
        self.assertFalse(errors)
        self.assertTrue(any("non-loopback" in w for w in warnings))
        cfg.tls_mode = "require"
        pair, errors, warnings = tls_policy.resolve_server_tls(cfg)
        self.assertIsNone(pair)
        self.assertTrue(any("PCC_TLS_MODE=require" in e for e in errors))

    def test_loopback_require_needs_proxy(self):
        from pcc import tls_policy
        cfg = self._cfg(tls_cert="", tls_key="", bind="127.0.0.1",
                        behind_proxy=False, tls_mode="require")
        _pair, errors, _warn = tls_policy.resolve_server_tls(cfg)
        self.assertTrue(any("PCC_BEHIND_PROXY=0" in e for e in errors))
        cfg.behind_proxy = True
        _pair, errors, _warn = tls_policy.resolve_server_tls(cfg)
        self.assertFalse(errors)


class RequestSchemeTests(unittest.TestCase):
    def setUp(self):
        from pcc.config import CONFIG
        self.CONFIG = CONFIG
        self._saved = {k: getattr(CONFIG, k) for k in
                       ("trust_proxy_header", "trusted_proxies",
                        "hsts_max_age", "hsts_include_subdomains",
                        "cookie_secure", "behind_proxy", "cookie_name",
                        "cookie_name_legacy", "session_ttl", "role")}
        CONFIG.role = "server"
        CONFIG.trust_proxy_header = False

    def tearDown(self):
        for k, v in self._saved.items():
            setattr(self.CONFIG, k, v)

    def _req(self, peer="127.0.0.1", xfp="", is_tls=False):
        from pcc.web import Request
        req = Request()
        req.method = "GET"
        req.path = "/"
        req.headers = {}
        req.peer = peer
        req.is_tls = is_tls
        req.client_ip = peer
        if xfp:
            req.headers["x-forwarded-proto"] = xfp
        req.ctx = {}
        return req

    def test_xfp_trusted_boundary(self):
        from pcc.web import request_is_https
        self.CONFIG.trust_proxy_header = False
        self.assertFalse(request_is_https(self._req(xfp="https")))
        self.CONFIG.trust_proxy_header = True
        self.assertFalse(request_is_https(
            self._req(peer="203.0.113.9", xfp="https")))
        self.assertFalse(request_is_https(self._req(xfp="http")))
        self.assertTrue(request_is_https(self._req(xfp="https")))

    def test_direct_tls_marks_https(self):
        from pcc.web import request_is_https
        self.CONFIG.trust_proxy_header = False
        self.assertTrue(request_is_https(self._req(is_tls=True)))

    def test_hsts_only_over_https(self):
        from pcc.web import security_headers_for
        self.CONFIG.trust_proxy_header = True
        self.CONFIG.hsts_max_age = 15552000
        self.CONFIG.hsts_include_subdomains = False
        plain = dict(security_headers_for(self._req(xfp="http")))
        https = dict(security_headers_for(self._req(xfp="https")))
        self.assertNotIn("Strict-Transport-Security", plain)
        self.assertEqual(https.get("Strict-Transport-Security"),
                         "max-age=15552000")
        self.assertIn("Permissions-Policy", plain)
        self.CONFIG.hsts_max_age = 0
        self.assertNotIn("Strict-Transport-Security",
                         dict(security_headers_for(self._req(xfp="https"))))

    def test_hsts_include_subdomains(self):
        from pcc.web import security_headers_for
        self.CONFIG.trust_proxy_header = True
        self.CONFIG.hsts_max_age = 60
        self.CONFIG.hsts_include_subdomains = True
        headers = dict(security_headers_for(self._req(xfp="https")))
        self.assertEqual(headers["Strict-Transport-Security"],
                         "max-age=60; includeSubDomains")

    def test_app_handle_attaches_security_headers(self):
        from pcc.web import App, Router, Request
        router = Router()

        @router.get("/api/ping", auth="public")
        def ping(req):
            return {"ok": True}

        app = App(router, None)
        req = self._req(is_tls=True)
        req.path = "/api/ping"
        resp = app.handle(req)
        names = {k.lower(): v for k, v in resp.headers}
        self.assertIn("permissions-policy", names)
        self.assertIn("strict-transport-security", names)

    def test_secure_cookie_on_https_and_trusted_proxy(self):
        from pcc import api_auth
        from pcc.web import Request
        self.CONFIG.trust_proxy_header = False
        self.CONFIG.cookie_secure = False
        self.CONFIG.cookie_name = "pcc_session_v2"
        self.CONFIG.cookie_name_legacy = "pcc_session"
        self.CONFIG.session_ttl = 3600
        self.CONFIG.behind_proxy = True
        ctx = object()
        sess = {"session": "opaque-session-value", "csrf": "csrf",
                "expires_at": 9999999999}

        def cookie_for(req):
            resp = api_auth._session_payload(ctx, req, sess, 1, "admin",
                                            "admin", False)
            vals = [v for k, v in resp.headers
                    if k.lower() == "set-cookie"
                    and v.startswith("pcc_session_v2=")
                    and "Max-Age=0" not in v]
            self.assertEqual(len(vals), 1)
            return vals[0]

        plain = cookie_for(self._req(xfp="http"))
        self.assertNotIn("; Secure", plain)
        direct = cookie_for(self._req(is_tls=True))
        self.assertIn("; Secure", direct)
        self.CONFIG.trust_proxy_header = True
        proxied = cookie_for(self._req(xfp="https"))
        self.assertIn("; Secure", proxied)
        untrusted = cookie_for(self._req(peer="203.0.113.9", xfp="https"))
        self.assertNotIn("; Secure", untrusted)

    def test_explicit_cookie_secure_still_works(self):
        from pcc import api_auth
        self.CONFIG.cookie_secure = True
        self.CONFIG.cookie_name = "pcc_session_v2"
        self.CONFIG.session_ttl = 3600
        resp = api_auth._session_payload(
            object(), self._req(), {"session": "s", "csrf": "c",
                                    "expires_at": 1},
            1, "admin", "admin", False)
        val = [v for k, v in resp.headers
               if k.lower() == "set-cookie" and v.startswith("pcc_session_v2=")
               and "Max-Age=0" not in v][0]
        self.assertIn("; Secure", val)


if __name__ == "__main__":
    unittest.main()
