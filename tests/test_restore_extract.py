"""恢复备份时的解包安全边界（RN 2026-12-15 P0-2）。

守的是三件事：
  1. 绝对路径的证书符号链接（`/etc/hysteria/cert-*.crt -> /home/web/certs/*`）
     必须能解出来 —— `filter="data"` 会抛 AbsoluteLinkError，整包恢复中止；
  2. 成员名里的绝对路径 / `..` 仍然拒绝；
  3. 普通成员不能落在 symlink 成员下面（防「解包写穿软链」）。
"""
from __future__ import annotations

import io
import os
import sys
import tarfile
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))


def _tar_with(path: str, entries: list[tuple[str, str, str]]) -> None:
    """entries = [(name, kind, payload)]；kind = file|symlink|dir"""
    with tarfile.open(path, "w:gz") as tf:
        for name, kind, payload in entries:
            info = tarfile.TarInfo(name)
            if kind == "dir":
                info.type = tarfile.DIRTYPE
                info.mode = 0o755
                tf.addfile(info)
            elif kind == "symlink":
                info.type = tarfile.SYMTYPE
                info.linkname = payload
                info.mode = 0o777
                tf.addfile(info)
            else:
                data = payload.encode()
                info.size = len(data)
                info.mode = 0o644
                tf.addfile(info, io.BytesIO(data))


class ExtractAbsoluteSymlinkTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="pcc-restore-test-")
        self.arc = os.path.join(self.tmp, "a.tar.gz")
        self.dest = os.path.join(self.tmp, "out")
        os.makedirs(self.dest)

    def test_absolute_cert_symlink_extracts(self):
        from pcc import restore
        _tar_with(self.arc, [
            ("etc/hysteria", "dir", ""),
            ("etc/hysteria/pcc-hy2.yaml", "file", "listen: ':10000'\n"),
            ("etc/hysteria/cert-moontv.xyz.crt", "symlink",
             "/home/web/certs/moontv.xyz_cert.pem"),
        ])
        restore._extract(self.arc, self.dest)
        link = os.path.join(self.dest, "etc/hysteria/cert-moontv.xyz.crt")
        self.assertTrue(os.path.islink(link))
        self.assertEqual(os.readlink(link), "/home/web/certs/moontv.xyz_cert.pem")

    def test_parent_traversal_is_rejected(self):
        from pcc import restore
        _tar_with(self.arc, [("../escape", "file", "x")])
        with self.assertRaises(ValueError):
            restore._extract(self.arc, self.dest)

    def test_absolute_member_name_is_rejected(self):
        from pcc import restore
        _tar_with(self.arc, [("/etc/passwd", "file", "x")])
        with self.assertRaises(ValueError):
            restore._extract(self.arc, self.dest)

    @unittest.skipUnless(os.geteuid() == 0, "需要 root 才能验证属主保留")
    def test_extract_preserves_numeric_owner(self):
        """备份里 root:hysteria 0640 的私钥，解包后必须还是这个属主。"""
        from pcc import restore
        info = tarfile.TarInfo("etc/hysteria/server-tokyo.key")
        payload = b"KEY"
        info.size = len(payload)
        info.mode = 0o640
        info.uid = 0
        info.gid = 12345
        info.uname = "root"
        info.gname = "hysteria"
        with tarfile.open(self.arc, "w:gz") as tf:
            tf.addfile(info, io.BytesIO(payload))
        restore._extract(self.arc, self.dest)
        st = os.stat(os.path.join(self.dest, "etc/hysteria/server-tokyo.key"))
        self.assertEqual((st.st_uid, st.st_gid), (0, 12345))
        self.assertEqual(st.st_mode & 0o777, 0o640)

    def test_member_through_symlink_is_rejected(self):
        """先放 symlink、再放 symlink 下的文件 → 拒绝（否则可写到 /etc）。"""
        from pcc import restore
        _tar_with(self.arc, [
            ("escape", "symlink", "/tmp"),
            ("escape/pwned", "file", "x"),
        ])
        with self.assertRaises(ValueError):
            restore._extract(self.arc, self.dest)
        self.assertFalse(os.path.exists("/tmp/pwned"))


class RestoreTreeSymlinkTests(unittest.TestCase):
    def test_restore_tree_preserves_symlink(self):
        from pcc import restore
        tmp = tempfile.mkdtemp(prefix="pcc-restore-tree-")
        src = os.path.join(tmp, "src")
        dst = os.path.join(tmp, "dst")
        os.makedirs(src)
        with open(os.path.join(src, "node.yaml"), "w") as fh:
            fh.write("listen: ':1234'\n")
        os.symlink("/home/web/certs/x.crt", os.path.join(src, "cert.crt"))
        restored, skipped, nodes = restore._restore_tree(src, dst)
        self.assertTrue(restored, "整体搬过来时至少记录目标目录")
        self.assertTrue(os.path.islink(os.path.join(dst, "cert.crt")))
        self.assertEqual(os.readlink(os.path.join(dst, "cert.crt")),
                         "/home/web/certs/x.crt")
        self.assertEqual(nodes, 1)

    @unittest.skipUnless(os.geteuid() == 0, "需要 root 才能验证属主保留")
    def test_restore_tree_preserves_owner(self):
        """hy2 的 key 是 root:hysteria 0640 —— 不保留属主服务起不来。"""
        from pcc import restore
        tmp = tempfile.mkdtemp(prefix="pcc-restore-owner-")
        src = os.path.join(tmp, "src")
        dst = os.path.join(tmp, "dst")
        os.makedirs(src)
        key = os.path.join(src, "server-tokyo.key")
        with open(key, "w") as fh:
            fh.write("KEY")
        os.chown(key, 12345, 12345)
        os.chmod(key, 0o640)
        restore._restore_tree(src, dst)
        st = os.stat(os.path.join(dst, "server-tokyo.key"))
        self.assertEqual((st.st_uid, st.st_gid), (12345, 12345))
        self.assertEqual(st.st_mode & 0o777, 0o640)


if __name__ == "__main__":
    unittest.main()
