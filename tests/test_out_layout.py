"""`out/` 两层布局回归（RN 2026-12-11 最终验收 P0-1，C10/C11 同源）。

现场事实（写进本测试，防止再犯）：

  * 卸载备份里 `out/` 有 51 个条目，sing-box 的客户端产物实际在
    `out/out/sb_client-*.json`；
  * 重装只恢复 `config/`，`out/` 顶层没有 `sb_client-*.json`
    → 四合一订阅该通道 `available=false count=0 bytes=0`；
  * 把 `out/out/sb_client-*.json` 拷回 `out/` 顶层后，同通道立刻
    `count=17 bytes=7577`（与该订阅历史 `last_bytes` 吻合）。

两条修复各有一组断言：

  A. `restore.restore_missing()` 恢复 `out/` 时**把 `out/out/*` 摊平到顶层**，
     撞名时保留较新/较全的一份并记日志，且恢复后 `sub_content` 真的能收到节点；
  B. 四个收集器（xray / mihomo / sing-box / 聚合通道）**同时 glob `out/` 与
     `out/out/`**，任一种布局都能收到产物（不依赖恢复链路是否被跑过）。
"""
from __future__ import annotations

import io
import json
import os
import shutil
import sys
import tarfile
import tempfile
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))

from pcc import restore, sub_content  # noqa: E402

_ENV_KEYS = ("PCC_CONTENT_XRAY_DIR", "PCC_CONTENT_MIHOMO_DIR",
             "PCC_CONTENT_SING_BOX_DIR", "PCC_CONTENT_HYSTERIA2_NODES")


class _Layout(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="pcc-outlayout-")
        self._env = {k: os.environ.pop(k, None) for k in _ENV_KEYS}

    def tearDown(self):
        for key, val in self._env.items():
            if val is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = val
        shutil.rmtree(self.tmp, ignore_errors=True)

    # ---- 工具
    def write(self, rel: str, content: str) -> str:
        path = os.path.join(self.tmp, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(content)
        return path

    def read(self, rel: str) -> str:
        with open(os.path.join(self.tmp, rel), "r", encoding="utf-8") as fh:
            return fh.read()


class RestoreOutTests(_Layout):
    """A 段：恢复链路把 `out/out/*` 摊平到 `out/` 顶层。"""

    def _backup(self, files: dict[str, str], *, items: list[str] | None = None,
                archive_name: str = "sing-box-server.tar.gz") -> str:
        """按 `uninstall._make_backup` 的形状造一份卸载备份，返回备份根目录。"""
        install = os.path.join(self.tmp, "catmi", "sing-box")
        os.makedirs(install, exist_ok=True)
        stamp = "pcc-uninstall-backup-20261211-030617"
        base = os.path.join(self.tmp, "root", stamp)
        os.makedirs(base, exist_ok=True)
        arc = os.path.join(base, archive_name)
        abs_items = [os.path.join(install, rel) for rel in (items or ["out"])]
        with tarfile.open(arc, "w:gz") as tf:
            for rel, content in files.items():
                # 归档里的路径 = 安装目录相对 + rel（与 uninstall 的 arcname 同构：
                # 绝对路径去掉前导 "/"）
                data = content.encode("utf-8")
                info = tarfile.TarInfo(name=os.path.join(
                    install.lstrip("/"), rel.lstrip("/")))
                info.size = len(data)
                info.mtime = int(time.time())
                tf.addfile(info, io.BytesIO(data))
        with open(os.path.join(base, "MANIFEST.json"), "w", encoding="utf-8") as fh:
            json.dump({"project_id": "sing-box", "role": "server",
                       "created_at": time.time(),
                       "archive": arc, "items": abs_items}, fh)
        os.makedirs(self.tmp, exist_ok=True)
        return os.path.join(self.tmp, "root")

    def test_nested_out_is_flattened_so_collector_finds_it(self):
        """备份里只有 `out/out/sb_client-*.json` → 恢复后必须在 `out/` 顶层。"""
        files = {f"out/out/sb_client-{i:02d}.json":
                 json.dumps({"outbounds": [{"tag": f"n{i}", "type": "vless"}]})
                 for i in range(1, 4)}
        files["config/00-direct.json"] = '{"outbounds": []}'
        files["config/vless-01.json"] = '{"inbounds": []}'
        root = self._backup(files, items=["out", "config"])
        install = os.path.join(self.tmp, "catmi", "sing-box")
        out = restore.restore_missing("sing-box", "server", root=root)
        self.assertTrue(out["found"])
        self.assertIn(os.path.join(install, "out", "sb_client-01.json"), out["restored"])
        # 摊平后顶层三个产物齐全
        self.assertEqual(
            sorted(os.listdir(os.path.join(install, "out"))),
            ["sb_client-01.json", "sb_client-02.json", "sb_client-03.json"])
        self.assertEqual(out["out_files"], 3)
        # nodes 只数 config/ 片段（不把产物重复算成"节点"）
        self.assertEqual(out["nodes"], 1)
        # 恢复完成后收集器立刻能拿到（这就是验收断言 count>0）
        os.environ["PCC_CONTENT_SING_BOX_DIR"] = install
        res = sub_content.content_for("sing-box", use_cache=False)
        self.assertTrue(res["available"], res.get("reason"))
        self.assertEqual(res["count"], 3)
        self.assertGreater(res["bytes"], 0)

    def test_top_level_layout_still_restored(self):
        """老布局（产物就在 `out/*.json`）也必须照常恢复。"""
        files = {"out/sb_client-01.json":
                 json.dumps({"outbounds": [{"tag": "a"}]})}
        root = self._backup(files)
        install = os.path.join(self.tmp, "catmi", "sing-box")
        out = restore.restore_missing("sing-box", "server", root=root)
        self.assertTrue(out["found"])
        self.assertTrue(os.path.isfile(
            os.path.join(install, "out", "sb_client-01.json")))
        self.assertEqual(out["out_files"], 1)

    def test_collision_keeps_fuller_copy_and_logs_it(self):
        """`out/x` 与 `out/out/x` 都在 → 保留较新/较全的一份，并记进 flattened。"""
        small = json.dumps({"outbounds": [{"tag": "a"}]})
        full = json.dumps({"outbounds": [{"tag": "a"}, {"tag": "b"}]})
        files = {"out/sb_client-all.json": small,
                 "out/out/sb_client-all.json": full}
        root = self._backup(files)
        install = os.path.join(self.tmp, "catmi", "sing-box")
        out = restore.restore_missing("sing-box", "server", root=root)
        self.assertTrue(out["found"])
        self.assertEqual(len(out["flattened"]), 1)
        self.assertEqual(out["flattened"][0]["action"], "replaced")
        self.assertEqual(out["flattened"][0]["dropped"].endswith("out/sb_client-all.json"),
                         True)
        got = json.loads(self.read("catmi/sing-box/out/sb_client-all.json"))
        self.assertEqual(len(got["outbounds"]), 2)     # 留下了更全的那份

    def test_preexisting_top_level_file_is_not_overwritten(self):
        """顶层已有新装文件 → 一个字都不覆盖（摊平只补缺，不动新装产物）。"""
        install = os.path.join(self.tmp, "catmi", "sing-box")
        fresh = json.dumps({"outbounds": [{"tag": "fresh"}]})
        files = {"out/out/sb_client-all.json":
                 json.dumps({"outbounds": [{"tag": "old"}, {"tag": "old2"}]})}
        os.makedirs(os.path.join(install, "out"), exist_ok=True)
        with open(os.path.join(install, "out", "sb_client-all.json"), "w",
                  encoding="utf-8") as fh:
            fh.write(fresh)
        root = self._backup(files, items=["out"])
        out = restore.restore_missing("sing-box", "server", root=root)
        self.assertFalse(out["restored"])
        self.assertTrue(out["skipped"])
        self.assertEqual(json.loads(self.read(
            "catmi/sing-box/out/sb_client-all.json"))["outbounds"][0]["tag"], "fresh")


class CollectorLayoutTests(_Layout):
    """B 段：收集器自己两级都 glob（恢复链路没跑过也不能瞎）。"""

    def test_singbox_out_and_out_out(self):
        self.write("sb/out/sb_client-01.json",
                   json.dumps({"outbounds": [{"tag": "top"}]}))
        self.write("sb/out/out/sb_client-02.json",
                   json.dumps({"outbounds": [{"tag": "nested"}]}))
        os.environ["PCC_CONTENT_SING_BOX_DIR"] = os.path.join(self.tmp, "sb")
        res = sub_content.content_for("sing-box", use_cache=False)
        self.assertTrue(res["available"], res.get("reason"))
        self.assertEqual(res["count"], 2)
        tags = {o["tag"] for o in json.loads(res["content"])["outbounds"]}
        self.assertEqual(tags, {"top", "nested"})

    def test_singbox_nested_only(self):
        """只有 `out/out/`（现场布局）也必须能用 —— 这是 P0-1 的原始失败点。"""
        self.write("sb/out/out/sb_client-01.json",
                   json.dumps({"outbounds": [{"tag": "nested"}]}))
        os.environ["PCC_CONTENT_SING_BOX_DIR"] = os.path.join(self.tmp, "sb")
        res = sub_content.content_for("sing-box", use_cache=False)
        self.assertTrue(res["available"], res.get("reason"))
        self.assertEqual(res["count"], 1)
        self.assertGreater(res["bytes"], 0)

    def test_singbox_same_file_in_both_levels_is_not_double_counted(self):
        body = json.dumps({"outbounds": [{"tag": "same"}]})
        self.write("sb/out/sb_client-01.json", body)
        self.write("sb/out/out/sb_client-01.json", body)
        os.environ["PCC_CONTENT_SING_BOX_DIR"] = os.path.join(self.tmp, "sb")
        res = sub_content.content_for("sing-box", use_cache=False)
        self.assertTrue(res["available"])
        self.assertEqual(res["count"], 1)          # 按 tag 去重，不因布局翻倍

    def test_xray_share_and_yaml_in_both_levels(self):
        self.write("xray/out/all_share.txt", "vless://u@198.51.100.10:443#top\n")
        self.write("xray/out/out/extra_share.txt",
                   "trojan://p@198.51.100.10:8443#nested\n")
        os.environ["PCC_CONTENT_XRAY_DIR"] = os.path.join(self.tmp, "xray")
        res = sub_content.content_for("xray", use_cache=False)
        self.assertTrue(res["available"], res.get("reason"))
        self.assertEqual(res["count"], 2)
        self.assertIn("#top", res["content"])
        self.assertIn("#nested", res["content"])

    def test_mihomo_client_fragments_in_both_levels(self):
        self.write("mihomo/out/a_client-01.yaml",
                   "proxies:\n  - name: top\n    type: vmess\n")
        self.write("mihomo/out/out/b_client-02.yaml",
                   "proxies:\n  - name: nested\n    type: ss\n")
        os.environ["PCC_CONTENT_MIHOMO_DIR"] = os.path.join(self.tmp, "mihomo")
        res = sub_content.content_for("mihomo", use_cache=False)
        self.assertTrue(res["available"], res.get("reason"))
        self.assertEqual(res["count"], 2)
        self.assertIn("name: top", res["content"])
        self.assertIn("name: nested", res["content"])

    def test_aggregate_channel_reads_both_levels(self):
        """聚合通道（mihomo-all）用的是自己那套 glob，也要两级都看。"""
        self.write("mihomo/out/a_client-01.yaml",
                   "proxies:\n  - name: top\n    type: vmess\n")
        self.write("mihomo/out/out/b_client-02.yaml",
                   "proxies:\n  - name: nested\n    type: ss\n")
        os.environ["PCC_CONTENT_MIHOMO_DIR"] = os.path.join(self.tmp, "mihomo")
        files = sub_content._agg_files_for("mihomo")
        self.assertEqual({os.path.basename(f) for f in files},
                         {"a_client-01.yaml", "b_client-02.yaml"})

    def test_missing_both_levels_reports_reason(self):
        self.write("sb/out/readme.txt", "nothing\n")
        os.environ["PCC_CONTENT_SING_BOX_DIR"] = os.path.join(self.tmp, "sb")
        res = sub_content.content_for("sing-box", use_cache=False)
        self.assertFalse(res["available"])
        self.assertIn("out/out", res["reason"])     # 原因要说明两级都找过


if __name__ == "__main__":
    unittest.main()
