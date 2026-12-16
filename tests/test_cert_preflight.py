"""统一证书预检（cert_preflight）测试。

覆盖：配对（SPKI SHA256）、过期/未生效、多 SAN、单层通配符、CN 回退、
服务用户可读性、Nginx 信任等级、Argo 不需要本地源站证书、输出不泄漏 PEM，
以及内核 vendored 副本与 PCC 规范源逐字节一致。
"""
from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))


def _kc(project: str, rel: str):
    """定位内核仓库文件；兼容仓库布局（../../kernel-projects）和容器（../kernel-projects）。"""
    for base in (os.path.join(ROOT, "..", "kernel-projects"),
                 os.path.join(ROOT, "..", "..", "kernel-projects"),
                 os.path.join(ROOT, "kernel-projects")):
        p = os.path.normpath(os.path.join(base, project, rel))
        if os.path.isfile(p):
            return p
    return None

from pcc import cert_preflight  # noqa: E402
from pcc import certs as pcc_certs  # noqa: E402


def _run(argv):
    return subprocess.run(argv, capture_output=True, text=True)


def _gen_self_signed(cert_path, key_path, cn, days=365, san=None):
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
    """显式起止时间（YYYYMMDDHHMMSSZ），用于过期/未生效证书。"""
    ca = tempfile.mkdtemp(prefix="pcc-certca-")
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


def _cli(*args, cwd=None):
    env = dict(os.environ)
    env["PYTHONPATH"] = os.path.join(ROOT, "server")
    return subprocess.run(
        [sys.executable, "-m", "pcc.cert_preflight", *args],
        capture_output=True, text=True, cwd=cwd or ROOT, env=env)


class PreflightCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="pcc-certpre-")
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def paths(self, name="x"):
        return (os.path.join(self.tmp, name + ".crt"),
                os.path.join(self.tmp, name + ".key"))

    def test_direct_self_signed_passes_with_warning(self):
        cert, key = self.paths()
        _gen_self_signed(cert, key, "example.com", san="DNS:example.com")
        r = cert_preflight.inspect_pair(cert, key, "example.com", "direct")
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["code"], "OK")
        self.assertTrue(r["self_signed"])
        self.assertTrue(r["key_match"])
        self.assertTrue(r["sans"] == ["example.com"])
        self.assertTrue(any("自签" in w for w in r["warnings"]))
        self.assertFalse(r["trusted"])

    def test_nginx_rejects_self_signed(self):
        cert, key = self.paths()
        _gen_self_signed(cert, key, "example.com", san="DNS:example.com")
        r = cert_preflight.inspect_pair(cert, key, "example.com", "nginx")
        self.assertFalse(r["ok"])
        self.assertEqual(r["code"], "CERT_UNTRUSTED")

    def test_missing_cert(self):
        r = cert_preflight.inspect_pair(os.path.join(self.tmp, "none.crt"),
                                       profile="direct")
        self.assertEqual(r["code"], "CERT_MISSING")

    def test_key_mismatch(self):
        cert, key = self.paths("a")
        _gen_self_signed(cert, key, "example.com", san="DNS:example.com")
        _, key2 = self.paths("b")
        _gen_self_signed(os.path.join(self.tmp, "b.crt"), key2,
                         "example.com", san="DNS:example.com")
        r = cert_preflight.inspect_pair(cert, key2, "example.com", "direct")
        self.assertEqual(r["code"], "KEY_MISMATCH")
        self.assertFalse(r["key_match"])

    def test_derived_key(self):
        cert, key = self.paths()
        _gen_self_signed(cert, key, "example.com", san="DNS:example.com")
        r = cert_preflight.inspect_pair(cert, "", "example.com", "direct")
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["key_source"], "derived")
        self.assertEqual(os.path.realpath(r["key_path"]), os.path.realpath(key))

    def test_expired(self):
        cert, key = self.paths()
        _gen_dated(cert, key, "example.com",
                   "20200101000000Z", "20200201000000Z")
        r = cert_preflight.inspect_pair(cert, key, "example.com", "direct")
        self.assertEqual(r["code"], "CERT_EXPIRED")

    def test_not_yet_valid(self):
        cert, key = self.paths()
        _gen_dated(cert, key, "example.com",
                   "20300101000000Z", "20400101000000Z")
        r = cert_preflight.inspect_pair(cert, key, "example.com", "direct")
        self.assertEqual(r["code"], "CERT_NOT_YET_VALID")

    def test_multi_san_second_domain(self):
        cert, key = self.paths()
        _gen_self_signed(cert, key, "example.com",
                         san="DNS:example.com,DNS:www.example.com")
        r = cert_preflight.inspect_pair(cert, key, "www.example.com", "direct")
        self.assertTrue(r["ok"], r)
        self.assertIn("www.example.com", r["sans"])
        r2 = cert_preflight.inspect_pair(cert, key, "other.example.com", "direct")
        self.assertEqual(r2["code"], "CERT_DOMAIN_MISMATCH")

    def test_wildcard_single_label_only(self):
        cert, key = self.paths()
        _gen_self_signed(cert, key, "*.example.com", san="DNS:*.example.com")
        ok = cert_preflight.inspect_pair(cert, key, "a.example.com", "direct")
        self.assertTrue(ok["ok"], ok)
        bad = cert_preflight.inspect_pair(cert, key, "a.b.example.com", "direct")
        self.assertEqual(bad["code"], "CERT_DOMAIN_MISMATCH")
        apex = cert_preflight.inspect_pair(cert, key, "example.com", "direct")
        self.assertEqual(apex["code"], "CERT_DOMAIN_MISMATCH")

    def test_host_matches_rules(self):
        self.assertTrue(cert_preflight.host_matches("*.example.com", "a.example.com"))
        self.assertFalse(cert_preflight.host_matches("*.example.com", "a.b.example.com"))
        self.assertFalse(cert_preflight.host_matches("*.example.com", "example.com"))
        self.assertFalse(cert_preflight.host_matches("a.*.example.com", "a.b.example.com"))
        self.assertTrue(cert_preflight.host_matches("example.com", "EXAMPLE.COM."))

    def test_cn_fallback_rejects_garbage_cn(self):
        cert, key = self.paths()
        _gen_self_signed(cert, key, "common name")
        r = cert_preflight.inspect_pair(cert, key, "example.com", "direct")
        self.assertEqual(r["code"], "CERT_DOMAIN_MISMATCH")
        self.assertIn("CN", r["reason"])

    def test_argo_does_not_require_local_cert(self):
        r = cert_preflight.inspect_pair("", profile="argo", domain="example.com")
        self.assertTrue(r["ok"], r)
        self.assertIn("不需要本地源站证书", r["reason"])

    def test_argo_with_self_signed_cert_still_validates_pair(self):
        cert, key = self.paths()
        _gen_self_signed(cert, key, "example.com", san="DNS:example.com")
        r = cert_preflight.inspect_pair(cert, key, "example.com", "argo")
        self.assertTrue(r["ok"], r)
        bad = cert_preflight.inspect_pair(cert, "", "example.com", "argo")
        self.assertTrue(bad["ok"])  # 自动推导私钥
        missing = cert_preflight.inspect_pair(cert, key, "other.example.com", "argo")
        self.assertEqual(missing["code"], "CERT_DOMAIN_MISMATCH")

    def test_service_user_cannot_read(self):
        if os.geteuid() != 0:
            self.skipTest("需要 root 才能以服务用户探测")
        import pwd
        try:
            pwd.getpwnam("nobody")
        except KeyError:
            self.skipTest("没有 nobody 用户")
        cert, key = self.paths()
        _gen_self_signed(cert, key, "example.com", san="DNS:example.com")
        os.chmod(self.tmp, 0o700)
        os.chmod(key, 0o600)
        r = cert_preflight.inspect_pair(cert, key, "example.com", "direct",
                                       service_user="nobody")
        self.assertFalse(r["ok"])
        self.assertEqual(r["code"], "CERT_UNREADABLE")
        self.assertIn("nobody", r["reason"])

    def test_key_permission_warning(self):
        cert, key = self.paths()
        _gen_self_signed(cert, key, "example.com", san="DNS:example.com")
        os.chmod(key, 0o644)
        r = cert_preflight.inspect_pair(cert, key, "example.com", "direct")
        self.assertTrue(r["ok"], r)
        self.assertTrue(any("权限过宽" in w for w in r["warnings"]), r["warnings"])

    def test_output_never_contains_pem_material(self):
        cert, key = self.paths()
        _gen_self_signed(cert, key, "example.com", san="DNS:example.com")
        r = cert_preflight.inspect_pair(cert, key, "example.com", "nginx")
        blob = json.dumps(r, ensure_ascii=False)
        for secret in ("PRIVATE KEY", "BEGIN CERTIFICATE", "MII", "MFkw"):
            self.assertNotIn(secret, blob)
        self.assertNotIn("PRIVATE KEY", r.get("reason", ""))
        self.assertNotIn("MFkw", r.get("reason", ""))

    def test_unknown_profile(self):
        cert, key = self.paths()
        _gen_self_signed(cert, key, "example.com", san="DNS:example.com")
        r = cert_preflight.inspect_pair(cert, key, "example.com", "bogus")
        self.assertEqual(r["code"], "CERT_UNKNOWN_PROFILE")

    def test_cli_exit_codes_and_json(self):
        cert, key = self.paths()
        _gen_self_signed(cert, key, "example.com", san="DNS:example.com")
        ok = _cli("--cert", cert, "--key", key, "--domain", "example.com",
                  "--profile", "direct")
        self.assertEqual(ok.returncode, 0, ok.stderr)
        self.assertTrue(json.loads(ok.stdout)["ok"])
        bad = _cli("--cert", cert, "--key", key, "--domain", "other.example.com",
                   "--profile", "direct")
        self.assertEqual(bad.returncode, 1)
        self.assertEqual(json.loads(bad.stdout)["code"], "CERT_DOMAIN_MISMATCH")


class VendoredCopyTests(unittest.TestCase):
    """三个内核仓库的 vendored 副本必须与 PCC 规范源逐字节一致。"""

    COPIES = (
        ("xray--core", "conf/lib/cert_preflight.py"),
        ("mihomo--core", "src/lib/cert_preflight.py"),
        ("sing-box-core", "src/conf/cert_preflight.py"),
    )

    def test_copies_identical(self):
        src = os.path.join(ROOT, "server", "pcc", "cert_preflight.py")
        with open(src, "rb") as fh:
            want = fh.read()
        seen = 0
        for project, rel in self.COPIES:
            p = _kc(project, rel)
            if not p:
                continue
            seen += 1
            with open(p, "rb") as fh:
                self.assertEqual(fh.read(), want,
                                 f"vendored 副本漂移: {p}（改规范源后跑 scripts/sync_cert_preflight.sh）")
        self.assertTrue(seen > 0, "找不到任何 vendored 副本（kernel-projects 未检出？）")


class ScanDirUnifiedTests(unittest.TestCase):
    def test_certs_and_readers_share_one_dir_list(self):
        self.assertEqual(pcc_certs.CERT_SCAN_DIRS,
                         list(cert_preflight.CERT_SCAN_DIRS))
        from pcc import readers
        self.assertEqual(readers.CERT_SCAN_DIRS,
                         list(cert_preflight.CERT_SCAN_DIRS))
        # readers 的独立运行兜底清单也不能和规范源漂移
        self.assertEqual(readers._FALLBACK_CERT_SCAN_DIRS,
                         list(cert_preflight.CERT_SCAN_DIRS))

    def test_required_dirs_present(self):
        for want in ("/home/web/certs", "/root/catmi/xray/certs",
                     "/root/catmi/sing-box/cert", "/root/catmi/hy2/certs",
                     "/root/catmi/mihomo/conf/certs",
                     "/etc/letsencrypt/live/*"):
            self.assertIn(want, cert_preflight.CERT_SCAN_DIRS)


class TlsVerificationNotDisabledTests(unittest.TestCase):
    """静态门禁：不允许再用 CERT_NONE / proxy_ssl_verify off 掩盖证书问题。"""

    KERNELS = (
        ("xray--core", "conf/lib/nginx_apply.py", "proxy_ssl_verify off"),
        ("mihomo--core", "src/lib/cdn.sh", "proxy_ssl_verify off"),
        ("sing-box-core", "src/conf/cdn.sh", "proxy_ssl_verify off"),
        ("", "server/pcc/landing.py", "CERT_NONE"),
        ("", "server/pcc/landing.py", "check_hostname = False"),
    )

    def test_no_disabled_tls_verification(self):
        seen = 0
        for project, rel, needle in self.KERNELS:
            p = _kc(project, rel) if project else os.path.join(ROOT, rel)
            if not p or not os.path.isfile(p):
                continue
            seen += 1
            with open(p, encoding="utf-8", errors="replace") as fh:
                text = "\n".join(
                    ln for ln in fh.read().splitlines()
                    if not ln.lstrip().startswith("#"))
            self.assertNotIn(needle, text, f"{rel} 仍包含 {needle!r}")
        self.assertTrue(seen >= 2)

    def test_nginx_origin_verify_on(self):
        for project, rel in (("mihomo--core", "src/lib/cdn.sh"),
                             ("sing-box-core", "src/conf/cdn.sh")):
            p = _kc(project, rel)
            if not p:
                continue
            with open(p, encoding="utf-8", errors="replace") as fh:
                self.assertIn("proxy_ssl_verify on", fh.read(), rel)

    def test_kernel_cdn_cli_surface(self):
        """内核 install-preset 必须接受统一参数（空格/等号、none/auto/fallback/cert-path）。"""
        for project, rel in (("xray--core", "install-preset.sh"),
                             ("mihomo--core", "install-preset.sh"),
                             ("sing-box-core", "install-preset.sh")):
            p = _kc(project, rel)
            if not p:
                continue
            with open(p, encoding="utf-8", errors="replace") as fh:
                text = fh.read()
            for needle in ("--cdn-fallback", "--cert-path", "--key-path",
                           "auto", "none"):
                self.assertIn(needle, text, f"{rel} 缺少 {needle}")
            self.assertIn("--*=*", text, f"{rel} 没有 --name=value 解析")

    def test_xray_nginx_site_is_tls(self):
        p = _kc("xray--core", "conf/lib/nginx_apply.py")
        if not p:
            self.skipTest("kernel-projects 未检出")
        with open(p, encoding="utf-8") as fh:
            text = fh.read()
        self.assertIn("listen 443 ssl;", text)
        self.assertIn("ssl_certificate     ", text)
        self.assertNotIn("f\"    listen 80;", text)

    def test_singbox_installed_and_repo_cert_preflight_paths(self):
        p = _kc("sing-box-core", "install-preset.sh")
        if not p:
            self.skipTest("kernel-projects 未检出")
        with open(p, encoding="utf-8") as fh:
            text = fh.read()
        # 安装根 conf/（src/conf 的落地目录）优先，仓库态 src/conf 兜底
        self.assertIn('"$ROOT/conf/cert_preflight.py"', text)
        self.assertIn('"$ROOT/src/conf/cert_preflight.py"', text)
        self.assertIn("CERT_PREFLIGHT_BIN", text)

    def test_readers_is_standalone_safe(self):
        """readers.py 会被 inventory 拼进 `python3 -` 执行；无父包也不能 ImportError。"""
        p = os.path.join(ROOT, "server", "pcc", "readers.py")
        with open(p, encoding="utf-8") as fh:
            src = fh.read()
        r = subprocess.run(
            [sys.executable, "-"],
            input=src + "\nprint('READERS_OK')\n",
            capture_output=True, text=True, cwd=ROOT)
        self.assertEqual(r.returncode, 0, r.stderr[-500:])
        self.assertIn("READERS_OK", r.stdout)

    def test_readers_scan_expands_glob_dirs(self):
        from pcc import readers
        tmp = tempfile.mkdtemp(prefix="pcc-readers-glob-")
        try:
            d = os.path.join(tmp, "live", "example.com")
            os.makedirs(d)
            cert = os.path.join(d, "cert-example.com.crt")
            key = os.path.join(d, "key-example.com.key")
            _gen_self_signed(cert, key, "example.com",
                             san="DNS:example.com")
            old = list(readers.CERT_SCAN_DIRS)
            readers.CERT_SCAN_DIRS = [os.path.join(tmp, "live", "*")]
            try:
                rows = readers.scan_certs()
            finally:
                readers.CERT_SCAN_DIRS = old
            row = next((x for x in rows if x["cert_path"] == cert), None)
            self.assertIsNotNone(row, rows)
            self.assertTrue(row["key_path"], row)
        finally:
            shutil.rmtree(tmp, True)


class LandingBackfillTests(unittest.TestCase):
    def _load_script(self):
        import importlib.util
        p = os.path.join(ROOT, "scripts", "landing_tls_backfill.py")
        spec = importlib.util.spec_from_file_location("landing_tls_backfill", p)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod

    def _db_with_https(self, tmp, cert):
        from pcc.db import Database
        from pcc.prefs import set_setting
        db_path = os.path.join(tmp, "pcc.db")
        db = Database(db_path)
        db.init()
        table = {"/secret-a1b2": {
            "project": "xray", "node": "x-vless01-TLS-CDN",
            "port": 36464, "scheme": "https", "sni": "",
            "host": "tunnel.example.com",
        }}
        set_setting(db, "landing.proxies", json.dumps(table))
        return db, db_path, table

    def test_dry_run_then_apply_backfills_cert_and_sni(self):
        import contextlib
        import io
        from pcc import landing
        tmp = tempfile.mkdtemp(prefix="pcc-backfill-")
        self.addCleanup(shutil.rmtree, tmp, True)
        cert, key = os.path.join(tmp, "leaf.crt"), os.path.join(tmp, "leaf.key")
        _gen_self_signed(cert, key, "node.example.com",
                         san="DNS:node.example.com")
        db, db_path, _table = self._db_with_https(tmp, cert)
        mod = self._load_script()
        with mock.patch.object(landing, "node_proxy_info",
                               return_value={"tls_cert": cert,
                                             "sni": "node.example.com"}), \
                mock.patch.dict(os.environ,
                                {"PCC_LANDING_TLS_BACKUP_DIR": os.path.join(tmp, "bak")}):
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(mod.main(["--db", db_path]), 0)
            row = db.q1("SELECT value FROM settings WHERE key=?",
                        ("landing.proxies",))
            before = json.loads(row["value"])
            self.assertNotIn("tls_cert", before["/secret-a1b2"])
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(mod.main(["--db", db_path, "--apply"]), 0)
            after = json.loads(db.q1(
                "SELECT value FROM settings WHERE key=?",
                ("landing.proxies",))["value"])
            self.assertEqual(after["/secret-a1b2"]["tls_cert"], cert)
            self.assertEqual(after["/secret-a1b2"]["sni"], "node.example.com")
            # 原字段不能丢
            self.assertEqual(after["/secret-a1b2"]["host"], "tunnel.example.com")
            self.assertEqual(after["/secret-a1b2"]["port"], 36464)
            self.assertTrue(os.path.isdir(os.path.join(tmp, "bak")))

    def test_unresolvable_entry_refuses_without_allow_partial(self):
        import contextlib
        import io
        from pcc import landing
        tmp = tempfile.mkdtemp(prefix="pcc-backfill-")
        self.addCleanup(shutil.rmtree, tmp, True)
        cert, key = os.path.join(tmp, "leaf.crt"), os.path.join(tmp, "leaf.key")
        _gen_self_signed(cert, key, "node.example.com",
                         san="DNS:node.example.com")
        db, db_path, _table = self._db_with_https(tmp, cert)
        mod = self._load_script()
        with mock.patch.object(landing, "node_proxy_info",
                               return_value={"tls_cert": "",
                                             "sni": ""}), \
                mock.patch.object(landing, "_reader_node_extra", return_value={}):
            with contextlib.redirect_stdout(io.StringIO()), \
                    contextlib.redirect_stderr(io.StringIO()):
                rc = mod.main(["--db", db_path, "--apply"])
            self.assertEqual(rc, 1)
            raw = db.q1("SELECT value FROM settings WHERE key=?",
                        ("landing.proxies",))["value"]
            self.assertNotIn("tls_cert", json.loads(raw)["/secret-a1b2"])


class NodeProxyInfoTests(unittest.TestCase):
    def test_mihomo_singbox_filled_from_local_config(self):
        from pcc import landing, kernelcli, readers
        for project, probe_name in (("mihomo", "probe_mihomo"),
                                    ("sing-box", "probe_singbox")):
            rep = readers.CoreReport(project, "server")
            rep.nodes.append(readers._node(
                project, "server", "nodeA", name="nodeA", protocol="vless",
                security="tls", port=23456,
                extra={"path": "/secret-path", "sni": "node.example.com",
                       "cert_files": ["/tmp/node.example.com.crt"]}))
            with mock.patch.object(kernelcli, "call",
                                   return_value={"ok": True, "data": {
                                       "degraded": True, "nodes": []}}), \
                    mock.patch.object(readers, probe_name,
                                      return_value=rep):
                info = landing.node_proxy_info(project, "nodeA")
            self.assertEqual(info["path"], "/secret-path", (project, info))
            self.assertEqual(info["port"], 23456, (project, info))
            self.assertEqual(info["security"], "tls", (project, info))
            self.assertEqual(info["scheme"], "https", (project, info))
            self.assertEqual(info["sni"], "node.example.com", (project, info))
            self.assertEqual(info["tls_cert"], "/tmp/node.example.com.crt")
            self.assertEqual(info["source"], "config")
            self.assertEqual(info["reason"], "")

    def test_xray_rich_entry_cert_files_used(self):
        from pcc import landing, kernelcli
        doc = {"ok": True, "data": {"degraded": False, "nodes": [{
            "id": "x1", "tag": "x1", "port": 36464, "security": "tls",
            "path": "/p", "sni": "node.example.com",
            "cert_files": ["/tmp/x1.crt"]}]}}
        with mock.patch.object(kernelcli, "call", return_value=doc):
            info = landing.node_proxy_info("xray", "x1")
        self.assertEqual(info["tls_cert"], "/tmp/x1.crt")
        self.assertEqual(info["sni"], "node.example.com")
        self.assertEqual(info["scheme"], "https")
        self.assertEqual(info["source"], "nodes")


if __name__ == "__main__":
    unittest.main()
