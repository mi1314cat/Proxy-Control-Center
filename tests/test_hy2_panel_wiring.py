"""HY2「自研面板找不到」的根因修复（RN 2026-12-08 一键建节点失败）。

现场原文（task_logs / stderr）：
    {"ok": false, "code": "MISSING_DEPENDENCY",
     "message": "缺少依赖: 缺少可用的 hy2-panel-b.sh
                 （找过 /root/catmi/hy2/、/root/catmi/hy2/、INSTALL_DIR；
                  需要含 __HY2_JSON__ 的 2.1.6+ 面板）"}

根因链（每一步都有现场证据）：
  1. 面板**存在**且版本够（v2.1.6），但它只在 PCC 的源码缓存
     `/var/lib/proxy-control-center/projects/hysteria2/` 里；
  2. PCC 的 kctl 分发只把 `kctl.sh` 落到 `/root/catmi/hy2/`，面板没落；
  3. kctl.sh 找面板只认 `$HY2_PANEL_B` / 自己所在目录 / `/root/catmi/hy2/` /
     `$INSTALL_DIR` / `/opt/hysteria2/`，**不认 PCC 的源码缓存**；
  4. 而探测层"多文件契约"允许"kctl 在本地、面板在缓存"混搭，门控显示 ready ——
     于是点了才知道失败。

修法：把面板位置**显式**通过 `HY2_PANEL_B` 传给 kctl（它的第一优先级），
并且优先取 kctl 同目录那份（同来源、版本一致）。
"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))


class Hy2PanelResolutionTests(unittest.TestCase):
    def setUp(self):
        from pcc import batch
        self.batch = batch
        self.tmp = tempfile.mkdtemp(prefix="pcc-hy2panel-")
        self.cache = os.path.join(self.tmp, "projects")
        self._old_cache = os.environ.get("PCC_SOURCE_CACHE")
        os.environ["PCC_SOURCE_CACHE"] = self.cache
        # 安装目录
        self.install_dir = os.path.join(self.tmp, "catmi", "hy2")
        os.makedirs(self.install_dir, exist_ok=True)
        # 源码缓存里的面板（现场的真实位置）
        os.makedirs(os.path.join(self.cache, "hysteria2"), exist_ok=True)
        self.cache_panel = os.path.join(self.cache, "hysteria2", "hy2-panel-b.sh")
        with open(self.cache_panel, "w", encoding="utf-8") as fh:
            fh.write("#!/bin/bash\n# __HY2_JSON__ v2.1.6\n")
        self.kctl = os.path.join(self.install_dir, "kctl.sh")
        with open(self.kctl, "w", encoding="utf-8") as fh:
            fh.write("#!/bin/bash\necho kctl\n")
        os.chmod(self.kctl, 0o755)

    def tearDown(self):
        if self._old_cache is None:
            os.environ.pop("PCC_SOURCE_CACHE", None)
        else:
            os.environ["PCC_SOURCE_CACHE"] = self._old_cache

    def test_panel_falls_back_to_source_cache(self):
        got = self.batch.hy2_panel_path(self.kctl)
        self.assertEqual(got, self.cache_panel,
                         "面板只在源码缓存里 → 必须能找到它（现场就是这样失败的）")

    def test_panel_next_to_kctl_wins(self):
        local = os.path.join(self.install_dir, "hy2-panel-b.sh")
        with open(local, "w", encoding="utf-8") as fh:
            fh.write("#!/bin/bash\n")
        self.assertEqual(self.batch.hy2_panel_path(self.kctl), local,
                         "同目录那份优先：同来源、版本一致")

    def test_missing_everywhere_is_empty(self):
        os.unlink(self.cache_panel)
        self.assertEqual(self.batch.hy2_panel_path(self.kctl), "")

    def test_fill_hy2_passes_the_panel_through_env(self):
        """建节点的 argv 里带上 HY2_PANEL_B —— kctl 的第一优先级就是它。"""
        from pcc import batch
        kp = batch.KernelPlan(kernel="hysteria2")
        kp.script = self.kctl
        kp.install_dir = self.install_dir
        kp.port_start = kp.port_end = 30040
        kp.cert_mode = "self"
        batch._fill_hy2(kp, "rn")
        self.assertEqual(kp.env.get("HY2_PANEL_B"), self.cache_panel)
        self.assertIn("--domain", kp.argv)
        self.assertTrue(any("源码缓存" in n for n in kp.notes),
                        f"要如实说明面板来自哪里：{kp.notes}")

    def test_self_signed_domain_reaches_the_kernel(self):
        """用户填的自签域名要变成 `--domain`（不是永远用内核默认伪装域名）。"""
        from pcc import batch
        kp = batch.KernelPlan(kernel="hysteria2")
        kp.script = self.kctl
        kp.install_dir = self.install_dir
        kp.port_start = kp.port_end = 30040
        kp.cert_mode = "self"
        kp.cert_domain = "hy2.example.com"
        batch._fill_hy2(kp, "rn")
        argv = " ".join(kp.argv)
        self.assertIn("--domain hy2.example.com", argv)


class Hy2DetectionGateTests(unittest.TestCase):
    """探测层：混搭要说得出来，不能只显示 ready 什么都不提。"""

    def test_mixed_pair_produces_a_note(self):
        import tempfile
        from pcc import batch
        tmp = tempfile.mkdtemp(prefix="pcc-hy2det-")
        cache = os.path.join(tmp, "projects")
        install = os.path.join(tmp, "hy2")
        os.makedirs(install, exist_ok=True)
        os.makedirs(os.path.join(cache, "hysteria2"), exist_ok=True)
        old = os.environ.get("PCC_SOURCE_CACHE")
        os.environ["PCC_SOURCE_CACHE"] = cache
        self.addCleanup(
            lambda: os.environ.pop("PCC_SOURCE_CACHE", None) if old is None
            else os.environ.__setitem__("PCC_SOURCE_CACHE", old))
        with open(os.path.join(install, "kctl.sh"), "w", encoding="utf-8") as fh:
            fh.write("#!/bin/bash\n")
        with open(os.path.join(cache, "hysteria2", "hy2-panel-b.sh"), "w",
                  encoding="utf-8") as fh:
            fh.write("#!/bin/bash\n")
        det = batch._detect_entry("hysteria2", install)
        self.assertEqual(det["script"], os.path.join(install, "kctl.sh"),
                         "本地 kctl 仍然是第一顺位（不偷偷换成缓存里的）")
        joined = " ".join(det["notes"])
        self.assertIn("HY2_PANEL_B", joined,
                      f"混搭时必须在提示里写明用 HY2_PANEL_B 指过去：{det['notes']}")


class Hy2SampleConfigContractTests(unittest.TestCase):
    """源码契约：安装收敛那一步不许在样例配置上硬启动。"""

    def test_converge_checks_sample_config_before_start(self):
        path = os.path.join(ROOT, "server", "pcc", "kernel_install.py")
        with open(path, encoding="utf-8") as fh:
            src = fh.read()
        self.assertIn("hy2_sample_config_reason", src)
        self.assertIn("skipped_start", src)
        # 判定必须发生在 systemctl start 之前
        # 启动调用传的是动词（start/restart 取决于是否刚从旧配置恢复）
        self.assertLess(src.index("hy2_sample_config_reason"),
                        src.index("_systemctl(verb, unit, timeout=60)"))


if __name__ == "__main__":
    unittest.main()
