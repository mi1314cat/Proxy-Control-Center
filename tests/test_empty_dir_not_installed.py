"""空目录 ≠ 已安装（问题 2 的真机发现）。

PCC 的 install.sh 会为 systemd `ReadWritePaths=` 预建 /etc/hysteria 等目录
（不建的话沙箱里写不进去）。但如果探测把"空目录"当成"已安装"，全新机器上
HY2 会显示"已安装 · 版本未知 · 0 节点"，把用户引到"重装/卸载"的错误方向。
"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))


class EmptyDirIsNotInstalledTests(unittest.TestCase):

    def test_hy2_empty_dir_is_not_installed(self):
        from pcc import readers
        tmp = tempfile.mkdtemp(prefix="pcc-hy2-empty-")
        with mock.patch.object(readers, "_isdir",
                               side_effect=lambda *p: tmp if "/etc/hysteria" in p else ""), \
                mock.patch.object(readers, "_hy2_nodes_dir", return_value=tmp), \
                mock.patch.object(readers, "_hy2_binary", return_value=""), \
                mock.patch.object(readers, "systemd_exists", return_value=False):
            rep = readers.probe_hysteria2("server")
        self.assertFalse(rep.installed, rep.to_dict())

    def test_hy2_binary_means_installed(self):
        from pcc import readers
        tmp = tempfile.mkdtemp(prefix="pcc-hy2-bin-")
        with mock.patch.object(readers, "_isdir",
                               side_effect=lambda *p: tmp if "/etc/hysteria" in p else ""), \
                mock.patch.object(readers, "_hy2_nodes_dir", return_value=tmp), \
                mock.patch.object(readers, "_hy2_binary", return_value="/usr/local/bin/hysteria"), \
                mock.patch.object(readers, "systemd_exists", return_value=False), \
                mock.patch.object(readers, "run", return_value=(0, "Version: v2.14.0")):
            rep = readers.probe_hysteria2("server")
        self.assertTrue(rep.installed)
        self.assertEqual(rep.engine_version, "v2.14.0")

    def test_batch_first_dir_skips_empty_dir(self):
        from pcc import batch
        root = tempfile.mkdtemp(prefix="pcc-first-dir-")
        empty = os.path.join(root, "empty")
        real = os.path.join(root, "real")
        os.makedirs(empty)
        os.makedirs(real)
        open(os.path.join(real, "kctl.sh"), "w").close()
        self.assertEqual(batch._first_dir([empty, real]), real)
        self.assertEqual(batch._first_dir([empty]), "")


if __name__ == "__main__":
    unittest.main()
