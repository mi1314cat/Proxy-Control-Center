"""证书扫描的两个真 bug（2026-12-12 真机暴露）。

1. `key_path` 恒 NULL：找私钥时对**整个路径**做了 `cert→key` 替换，
   于是 `/root/.../certs/foo` 被换成 `/root/.../keys/foo` —— 目录名被改坏，候选全不存在。
2. 扫描目录缺四核自己的证书落点（xray/certs、sing-box/cert、hy2/certmeta），
   用户明明有证书，选择器里却看不到。
"""
from __future__ import annotations

import os
import sys
import subprocess
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))

from pcc import readers  # noqa: E402

class CertKeyPairingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="pcc-certs-")
        # 刻意让**目录名里含 cert**：这正是把老实现带进坑的形状
        self.cert_dir = os.path.join(self.tmp, "certs")
        os.makedirs(self.cert_dir, exist_ok=True)
        self.cert = os.path.join(self.cert_dir, "cert-example.com.pem")
        self.key = os.path.join(self.cert_dir, "key-example.com.key")
        # 用 openssl 生成一张**真**自签证书（假 PEM 解析不出域名，扫描会跳过）
        rc = subprocess.run(
            ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
             "-keyout", self.key, "-out", self.cert, "-days", "30",
             "-subj", "/CN=example.com"],
            capture_output=True).returncode
        if rc != 0 or not os.path.isfile(self.cert):
            self.skipTest("openssl 不可用，跳过证书配对测试")

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_key_is_found_when_directory_name_contains_cert(self):
        # scan_certs() 只认模块级 CERT_SCAN_DIRS；这里临时把它指向临时目录
        old_dirs = list(readers.CERT_SCAN_DIRS)
        readers.CERT_SCAN_DIRS = [self.tmp]
        try:
            rows = readers.scan_certs()
        finally:
            readers.CERT_SCAN_DIRS = old_dirs
        row = next((r for r in rows if r["cert_path"] == self.cert), None)
        self.assertIsNotNone(row, f"扫描没找到证书，实际={rows}")
        self.assertTrue(row["key_path"], "目录名含 cert 时也必须配上私钥（老实现会配成 keys/）")
        self.assertTrue(row["key_path"].endswith("key-example.com.key"))

    def test_four_kernel_cert_dirs_are_scanned(self):
        """四核自己的证书落点必须在扫描清单里，否则选择器看不到用户的证书。"""
        dirs = list(getattr(readers, "CERT_SCAN_DIRS", []))
        for want in ("/root/catmi/xray/certs", "/root/catmi/sing-box/cert",
                     "/root/catmi/hy2/certmeta"):
            self.assertTrue(any(d.rstrip("/") == want for d in dirs),
                            f"扫描清单缺少 {want}")


class PairingConventionsTests(unittest.TestCase):
    """按 mihomo / sing-box 的真实命名习惯配对（2026-12-12 用户提示"参考 sb 和 m 内核"）。

    mihomo `find_cert` 注释里点名的三种命名 + sing-box 的 cert-/key- 前缀习惯：
      cert-bing.com.crt          + cert-bing.com.key
      cert-01-cert-x.com.crt     + cert-01-cert-x.com.key   （带编号前缀）
      x.com_cert.pem             + x.com_key.pem            （_cert/_key 后缀）
      cert-z.com.crt             + key-z.com.key            （前缀 cert→key 互换）
    并且：**按内容判证书/私钥**，`_cert.pem` 不许被当成私钥。
    """

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="pcc-certs-conv-")
        self.dir = os.path.join(self.tmp, "certs")
        os.makedirs(self.dir, exist_ok=True)

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _pair(self, crt_name, key_name, cn):
        crt = os.path.join(self.dir, crt_name)
        key = os.path.join(self.dir, key_name)
        rc = subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
                             "-keyout", key, "-out", crt, "-days", "30", "-subj", f"/CN={cn}"],
                            capture_output=True).returncode
        if rc != 0:
            self.skipTest("openssl 不可用")

    def _scan(self):
        old = list(readers.CERT_SCAN_DIRS)
        readers.CERT_SCAN_DIRS = [self.tmp]
        try:
            return readers.scan_certs()
        finally:
            readers.CERT_SCAN_DIRS = old

    def _check(self, domain, want_cert, want_key):
        rows = self._scan()
        row = next((r for r in rows if r["domain"] == domain), None)
        self.assertIsNotNone(row, f"没扫到 {domain}，实际={[(r['domain'], r['cert_path']) for r in rows]}")
        self.assertEqual(os.path.basename(row["cert_path"]), want_cert)
        self.assertTrue(row["key_path"], f"{domain} 没配上私钥")
        self.assertEqual(os.path.basename(row["key_path"]), want_key)

    def test_plain_cert_prefix(self):
        self._pair("cert-bing.com.crt", "cert-bing.com.key", "bing.com")
        self._check("bing.com", "cert-bing.com.crt", "cert-bing.com.key")

    def test_numbered_prefix(self):
        self._pair("cert-01-cert-x.com.crt", "cert-01-cert-x.com.key", "x.com")
        self._check("x.com", "cert-01-cert-x.com.crt", "cert-01-cert-x.com.key")

    def test_cert_key_pem_suffix(self):
        self._pair("y.com_cert.pem", "y.com_key.pem", "y.com")
        self._check("y.com", "y.com_cert.pem", "y.com_key.pem")

    def test_singbox_cert_key_prefix_swap(self):
        self._pair("cert-z.com.crt", "key-z.com.key", "z.com")
        self._check("z.com", "cert-z.com.crt", "key-z.com.key")

    def test_cert_pem_is_never_used_as_key(self):
        """`*_cert.pem` 带 .pem 后缀，按后缀会被误当私钥 → 内核报 "failed to find any PEM data"。"""
        self._pair("w.com_cert.pem", "w.com_key.pem", "w.com")
        rows = self._scan()
        for r in rows:
            if r["key_path"]:
                self.assertNotIn("_cert.pem", os.path.basename(r["key_path"]),
                                 "私钥不许是那张 *_cert.pem 证书本身")


if __name__ == "__main__":
    unittest.main()
