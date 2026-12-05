"""备份归档列表（builtins.list_backups / _backup_dirs）的回归测试。

背景：归档目录历史上指向 `/var/lib/proxy-control-center-agent/backups`
（常驻 Agent 时代的路径）。现在优先用 PCC 数据目录，但必须**继续能读到旧目录**，
否则升级后已有归档全部"消失"、无法恢复。
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))

from pcc import builtins  # noqa: E402


class BackupDirTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="pcc-bak-")
        self.new = os.path.join(self.tmp, "data", "backups")
        self.legacy = os.path.join(self.tmp, "legacy-backups")
        os.makedirs(self.new, exist_ok=True)
        os.makedirs(self.legacy, exist_ok=True)
        self._saved = {k: os.environ.get(k) for k in
                       ("PCC_BACKUP_DIR", "PCC_AGENT_BACKUP_DIR", "PCC_DATA_DIR")}
        os.environ.pop("PCC_BACKUP_DIR", None)
        os.environ.pop("PCC_AGENT_BACKUP_DIR", None)
        os.environ["PCC_DATA_DIR"] = os.path.join(self.tmp, "data")

    def tearDown(self):
        for k, v in self._saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def _archive(self, d: str, name: str, with_meta: bool = True):
        path = os.path.join(d, name)
        with open(path, "wb") as fh:
            fh.write(b"\x1f\x8b\x08\x00fake")
        if with_meta:
            with open(path[:-7] + ".json", "w", encoding="utf-8") as fh:
                json.dump({"paths": ["/etc/x"], "created_at": "2026-12-04T00:00:00Z"}, fh)
        return path

    def test_data_dir_takes_priority(self):
        dirs = builtins._backup_dirs()
        self.assertEqual(dirs[0], self.new)
        self.assertIn("/var/lib/proxy-control-center-agent/backups", dirs)

    def test_explicit_env_wins(self):
        os.environ["PCC_BACKUP_DIR"] = self.legacy
        try:
            self.assertEqual(builtins._backup_dirs()[0], self.legacy)
        finally:
            os.environ.pop("PCC_BACKUP_DIR", None)

    def test_legacy_dir_is_still_listed(self):
        # 旧部署通过 PCC_AGENT_BACKUP_DIR 指向老的 Agent 目录
        self._archive(self.legacy, "xray-server-20261201-000000.tar.gz")
        os.environ["PCC_AGENT_BACKUP_DIR"] = self.legacy
        try:
            out = builtins.list_backups("xray", "server")
        finally:
            os.environ.pop("PCC_AGENT_BACKUP_DIR", None)
        names = [b["name"] for b in out["backups"]]
        self.assertIn("xray-server-20261201-000000.tar.gz", names)

    def test_filter_by_project_and_role(self):
        self._archive(self.new, "xray-server-20261204-000000.tar.gz")
        self._archive(self.new, "mihomo-client-20261204-000000.tar.gz")
        out = builtins.list_backups("xray", "server")
        self.assertEqual([b["name"] for b in out["backups"]],
                         ["xray-server-20261204-000000.tar.gz"])

    def test_restorable_requires_metadata(self):
        self._archive(self.new, "xray-server-a.tar.gz", with_meta=True)
        self._archive(self.new, "xray-server-b.tar.gz", with_meta=False)
        out = {b["name"]: b for b in builtins.list_backups("xray", "server")["backups"]}
        self.assertTrue(out["xray-server-a.tar.gz"]["restorable"])
        self.assertFalse(out["xray-server-b.tar.gz"]["restorable"])

    def test_sorted_newest_first(self):
        p1 = self._archive(self.new, "xray-server-old.tar.gz")
        p2 = self._archive(self.new, "xray-server-new.tar.gz")
        old = time.time() - 1000
        os.utime(p1, (old, old))
        out = builtins.list_backups("xray", "server")["backups"]
        self.assertEqual(out[0]["name"], "xray-server-new.tar.gz")

    def test_missing_dirs_do_not_raise(self):
        os.environ["PCC_DATA_DIR"] = os.path.join(self.tmp, "nope")
        out = builtins.list_backups()
        self.assertEqual(out["backups"], [])


class BackupDirDedupTests(unittest.TestCase):
    """审核发现 D1：软链/相对路径指向同一目录时，归档会被重复列出。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="pcc-bakdedup-")
        self.real = os.path.join(self.tmp, "real", "backups")
        os.makedirs(self.real, exist_ok=True)
        self.link = os.path.join(self.tmp, "link-backups")
        os.symlink(self.real, self.link)
        self._saved = {k: os.environ.get(k) for k in
                       ("PCC_BACKUP_DIR", "PCC_AGENT_BACKUP_DIR", "PCC_DATA_DIR")}
        os.environ["PCC_DATA_DIR"] = os.path.join(self.tmp, "data-none")

    def tearDown(self):
        for k, v in self._saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def _archive(self, name):
        path = os.path.join(self.real, name)
        with open(path, "wb") as fh:
            fh.write(b"\x1f\x8b\x08\x00fake")
        with open(path[:-7] + ".json", "w", encoding="utf-8") as fh:
            json.dump({"paths": ["/etc/x"], "created_at": "2026-12-04T00:00:00Z"}, fh)
        return path

    def test_symlink_and_relative_paths_dedupe_by_realpath(self):
        os.environ["PCC_BACKUP_DIR"] = self.real
        os.environ["PCC_AGENT_BACKUP_DIR"] = os.path.relpath(self.real)
        try:
            dirs = builtins._backup_dirs()
        finally:
            os.environ.pop("PCC_AGENT_BACKUP_DIR", None)
        self.assertEqual(len(dirs), len({os.path.realpath(d) for d in dirs}))
        self.assertEqual(dirs[0], self.real)          # 首次出现的位置与写法保留

    def test_list_backups_does_not_repeat_same_archive(self):
        self._archive("xray-server-20261204-000000.tar.gz")
        os.environ["PCC_BACKUP_DIR"] = self.real
        os.environ["PCC_AGENT_BACKUP_DIR"] = self.link
        try:
            names = [b["name"] for b in builtins.list_backups("xray", "server")["backups"]]
        finally:
            os.environ.pop("PCC_AGENT_BACKUP_DIR", None)
        self.assertEqual(names, ["xray-server-20261204-000000.tar.gz"])

    def test_distinct_dirs_are_both_kept(self):
        other = os.path.join(self.tmp, "other-backups")
        os.makedirs(other, exist_ok=True)
        os.environ["PCC_BACKUP_DIR"] = self.real
        os.environ["PCC_AGENT_BACKUP_DIR"] = other
        try:
            dirs = builtins._backup_dirs()
        finally:
            os.environ.pop("PCC_AGENT_BACKUP_DIR", None)
        self.assertIn(os.path.normpath(other), dirs)
        self.assertIn(os.path.normpath(self.real), dirs)


class BackupDirWriteTest(unittest.TestCase):
    def test_new_archive_goes_to_primary_dir(self):
        tmp = tempfile.mkdtemp(prefix="pcc-bakw-")
        dirs = builtins._backup_dirs()
        self.assertTrue(dirs)
        # 只验证"写入目录 = 候选列表第一个"这一契约，不真的打包
        self.assertEqual(builtins._backup_dir(), dirs[0])


if __name__ == "__main__":
    unittest.main()


class RestorePathGuardTests(unittest.TestCase):
    """restore 只接受 PCC 自己归档目录里的 tar.gz（审核发现的任意覆盖风险）。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="pcc-restore-")
        self.bak = os.path.join(self.tmp, "backups")
        os.makedirs(self.bak, exist_ok=True)
        self._saved = {k: os.environ.get(k) for k in ("PCC_BACKUP_DIR", "PCC_DATA_DIR")}
        os.environ["PCC_BACKUP_DIR"] = self.bak

    def tearDown(self):
        for k, v in self._saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def _fake_tar(self, path):
        with open(path, "wb") as fh:
            fh.write(b"\x1f\x8b\x08\x00fake")
        return path

    def test_outside_archive_is_refused(self):
        evil = self._fake_tar(os.path.join(self.tmp, "evil.tar.gz"))
        fn = builtins.BUILTINS["config.restore"]
        with self.assertRaises(RuntimeError) as cm:
            fn({"path": evil, "project_id": "xray", "role": "server"},
               lambda *a: None, lambda *a: None)
        self.assertIn("only accepts archives created by PCC", str(cm.exception))

    def test_traversal_is_refused(self):
        inside = self._fake_tar(os.path.join(self.bak, "xray-server-a.tar.gz"))
        evil = os.path.join(self.bak, "..", "evil.tar.gz")
        self._fake_tar(os.path.join(self.tmp, "evil.tar.gz"))
        fn = builtins.BUILTINS["config.restore"]
        with self.assertRaises(RuntimeError):
            fn({"path": evil, "project_id": "xray", "role": "server"},
               lambda *a: None, lambda *a: None)
        self.assertTrue(os.path.exists(inside))   # 正常归档仍在

    def test_inside_without_meta_is_refused(self):
        inside = self._fake_tar(os.path.join(self.bak, "xray-server-b.tar.gz"))
        fn = builtins.BUILTINS["config.restore"]
        with self.assertRaises(RuntimeError) as cm:
            fn({"path": inside, "project_id": "xray", "role": "server"},
               lambda *a: None, lambda *a: None)
        self.assertIn("metadata", str(cm.exception))
