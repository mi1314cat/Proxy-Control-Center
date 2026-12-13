"""证书扫描器测试（S2）。"""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))

from pcc import certs  # noqa: E402


def _run(argv):
    return subprocess.run(argv, capture_output=True, text=True)


def _gen_rsa_key(path):
    _run(["openssl", "genrsa", "-out", path, "2048"]).check_returncode()


def _gen_ec_key(path):
    _run(["openssl", "ecparam", "-genkey", "-name", "prime256v1", "-out", path]).check_returncode()


def _gen_self_signed(cert_path, key_path, cn, days=365, san=None, not_after_days=None):
    _gen_rsa_key(key_path)
    subj = "/CN=%s" % cn
    args = ["openssl", "req", "-new", "-x509", "-key", key_path, "-out", cert_path,
            "-days", str(days), "-subj", subj]
    if san:
        args += ["-addext", "subjectAltName=%s" % san]
    _run(args).check_returncode()


def _gen_expired_cert(cert_path, key_path, cn,
                      not_before="20200101000000Z", not_after="20200201000000Z"):
    """造一张**已经过期**的证书（notAfter 是写死的过去时间）。

    为什么不用 `openssl x509 -req -days -1`：负数天数各版本口径不一致，
    OpenSSL 3.0.2 收，slim 镜像里那版直接拒绝（非正数天数），用例于是变成
    “宿主 openssl 版本检测”而不是“过期证书能不能识别”。

    这里走 `openssl ca -selfsign -startdate/-enddate`：有效期是**显式绝对时间**，
    1.1/3.x 全认，既不依赖“今天是哪天”，也不会随日期推移从“过期”漂成“快过期”。
    CA 脚手架放独立临时目录，**不放进被测目录**（否则 scan 会把 newcerts/ 里的副本再扫一遍）。
    """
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
        _gen_rsa_key(key_path)
        csr = os.path.join(ca, "x.csr")
        _run(["openssl", "req", "-new", "-key", key_path, "-out", csr,
              "-subj", "/CN=%s" % cn]).check_returncode()
        _run(["openssl", "ca", "-batch", "-selfsign", "-notext",
              "-keyfile", key_path, "-in", csr, "-out", cert_path,
              "-startdate", not_before, "-enddate", not_after,
              "-md", "sha256", "-config", cnf]).check_returncode()
    finally:
        shutil.rmtree(ca, ignore_errors=True)


class CertScanTests(unittest.TestCase):
    def test_normal_usable(self):
        d = tempfile.mkdtemp(prefix="pcc-cert-")
        key = os.path.join(d, "key.pem")
        cert = os.path.join(d, "cert.pem")
        _gen_self_signed(cert, key, "example.com", days=365,
                         san="DNS:example.com")
        out = certs.scan(extra_dirs=[d])
        ci = next(c for c in out if c.domain == "example.com")
        self.assertTrue(ci.usable, ci.reasons)
        self.assertEqual(ci.sans, ["example.com"])
        self.assertTrue(ci.key_matches)

    def test_key_mismatch(self):
        d = tempfile.mkdtemp(prefix="pcc-cert-")
        keyA = os.path.join(d, "keyA.pem")
        keyB = os.path.join(d, "key.pem")
        cert = os.path.join(d, "cert.pem")
        _gen_rsa_key(keyA)
        _gen_rsa_key(keyB)
        _run(["openssl", "req", "-new", "-x509", "-key", keyA, "-out", cert,
              "-days", "365", "-subj", "/CN=example.com",
              "-addext", "subjectAltName=DNS:example.com"]).check_returncode()
        try:
            os.remove(keyA)
        except OSError:
            pass
        out = certs.scan(extra_dirs=[d])
        ci = next(c for c in out if c.domain == "example.com")
        self.assertFalse(ci.usable)
        self.assertFalse(ci.key_matches)
        self.assertTrue(any("不匹配" in r for r in ci.reasons), ci.reasons)

    def test_reality_disguise(self):
        base = tempfile.mkdtemp(prefix="pcc-cert-")
        d = os.path.join(base, "mihomo", "conf", "certs")
        os.makedirs(d, exist_ok=True)
        key = os.path.join(d, "key.pem")  # intentionally not created
        cert = os.path.join(d, "cert-bing.com.crt")
        # generate key then discard to make cert, but remove key file
        _gen_rsa_key(key)
        _run(["openssl", "req", "-new", "-x509", "-key", key, "-out", cert,
              "-days", "36500", "-subj", "/CN=bing.com",
              "-addext", "subjectAltName=DNS:bing.com"]).check_returncode()
        try:
            os.remove(key)
        except OSError:
            pass
        out = certs.scan(extra_dirs=[d])
        ci = next(c for c in out if c.domain == "bing.com")
        self.assertTrue(ci.reality_disguise, ci.reasons)
        self.assertFalse(ci.usable)

    def test_multi_san(self):
        d = tempfile.mkdtemp(prefix="pcc-cert-")
        key = os.path.join(d, "key.pem")
        cert = os.path.join(d, "cert.pem")
        _gen_self_signed(cert, key, "example.com", days=365,
                         san="DNS:example.com,DNS:www.example.com,DNS:api.example.com")
        out = certs.scan(extra_dirs=[d])
        ci = next(c for c in out if c.domain == "example.com")
        self.assertGreaterEqual(len(ci.sans), 2)
        self.assertIn("www.example.com", ci.sans)
        self.assertIn("api.example.com", ci.sans)

    def test_expired(self):
        d = tempfile.mkdtemp(prefix="pcc-cert-")
        key = os.path.join(d, "key.pem")
        cert = os.path.join(d, "cert.pem")
        _gen_expired_cert(cert, key, "expired.com")
        out = certs.scan(extra_dirs=[d])
        ci = next(c for c in out if c.domain == "expired.com")
        self.assertFalse(ci.usable)
        self.assertTrue(ci.days_left is not None and ci.days_left < 0)

    def test_dedup_keeps_best(self):
        d1 = tempfile.mkdtemp(prefix="pcc-cert-")
        d2 = tempfile.mkdtemp(prefix="pcc-cert-")
        # low quality: no key
        key = os.path.join(d1, "key.pem")
        cert = os.path.join(d1, "cert.pem")
        _gen_rsa_key(key)
        _run(["openssl", "req", "-new", "-x509", "-key", key, "-out", cert,
              "-days", "365", "-subj", "/CN=dup.com",
              "-addext", "subjectAltName=DNS:dup.com"]).check_returncode()
        os.remove(key)
        # high quality: with key
        key2 = os.path.join(d2, "key.pem")
        cert2 = os.path.join(d2, "cert.pem")
        _gen_self_signed(cert2, key2, "dup.com", days=365,
                         san="DNS:dup.com")
        out = certs.scan(extra_dirs=[d1, d2])
        dup = [c for c in out if c.domain == "dup.com"]
        self.assertEqual(len(dup), 1)
        ci = dup[0]
        self.assertTrue(ci.key_matches)

    def test_missing_or_broken(self):
        d = tempfile.mkdtemp(prefix="pcc-cert-")
        broken = os.path.join(d, "broken.pem")
        with open(broken, "w") as fh:
            fh.write("not a cert")
        try:
            out = certs.scan(extra_dirs=[d, "/nonexistent/path/xyz"])
        except Exception as e:  # noqa: BLE001
            self.fail("scan raised: %r" % e)
        # broken file skipped
        self.assertIsInstance(out, list)


if __name__ == "__main__":
    unittest.main()
