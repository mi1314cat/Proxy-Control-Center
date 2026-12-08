"""内核健康度 `state_health`：ok / failed / half_installed / unknown 四种判定。

来源是 RN 2026-12-07 的事故：

    卸载删到一半终端断开，内核二进制已经被删掉，systemd 单元还挂着 failed，
    PCC 这边却显示"已安装 · 未运行"—— 用户完全看不出"这套安装已经残了"。

所以这里钉住三件事：

  1. `readers.health_state()` **纯函数**的四种结果（以及两条容易判错的边界：
     服务"停着"不是半安装；`--keep-data` 卸载后只剩 conf/out 也不是半安装）。
  2. `probe_xray_server()` 把"二进制被删、单元还在 failed"的现场**真的**报成
     half_installed，并且 `installed` 不再因为 conf/ 还在就继续为真。
  3. 前端卡片模型（`web/src/lib/coreCards.ts`，node 直接 import）：
     half_installed 卡片飘红、文案不再写"运行中"、给「清理残留 / 重新安装」两个入口。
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

from pcc import readers  # noqa: E402

WEB = os.path.join(ROOT, "web", "src")
CARDS = os.path.join(WEB, "lib", "coreCards.ts")
CORES_PAGE = os.path.join(WEB, "pages", "Cores.tsx")
NODE = shutil.which("node")
_OLD_NODE = ("ERR_UNKNOWN_FILE_EXTENSION", "Unknown file extension",
             "ERR_UNSUPPORTED_ESM_URL_SCHEME", "Cannot use import statement")


def _read(path: str) -> str:
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def run_ts(module_path: str, body: str):
    driver = (
        "import { pathToFileURL } from 'node:url'\n"
        "const m = await import(pathToFileURL(process.argv[2]).href)\n"
        "const out = (() => {\n" + body + "\n})()\n"
        "console.log(JSON.stringify(out))\n"
    )
    tmp = tempfile.mkdtemp(prefix="pcc-health-")
    path = os.path.join(tmp, "driver.mjs")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(driver)
    proc = subprocess.run([NODE, "--no-warnings", path, module_path],
                          capture_output=True, text=True, timeout=60)
    if proc.returncode != 0:
        if any(sig in proc.stderr for sig in _OLD_NODE):
            raise unittest.SkipTest(f"node 版本太旧，不支持直接 import .ts：{proc.stderr[:120]}")
        raise AssertionError(f"node 跑 {os.path.basename(module_path)} 失败：\n{proc.stderr}")
    return json.loads(proc.stdout.strip().splitlines()[-1])


class HealthStatePureTest(unittest.TestCase):
    """`health_state()` 的四种结果 + 两条边界。"""

    def test_ok_when_every_part_present(self):
        state, why = readers.health_state(
            unit="xrayls.service", unit_exists=True, unit_state="active",
            binary="/usr/local/bin/xray", install_dir="/root/catmi/xray")
        self.assertEqual(state, "ok")
        self.assertEqual(why, "")

    def test_stopped_service_is_ok_not_half_installed(self):
        # 停着不是病：HY2 建完节点故意不启动、用户手动停服都是正常形态。
        # 把 inactive 判成 half_installed 会让四张卡天天飘红（回归护栏）。
        state, _ = readers.health_state(
            unit="mihomo.service", unit_exists=True, unit_state="inactive",
            binary="/root/catmi/mihomo/mihomo", install_dir="/root/catmi/mihomo")
        self.assertEqual(state, "ok")

    def test_failed_unit(self):
        state, why = readers.health_state(
            unit="xray.service", unit_exists=True, unit_state="failed",
            binary="/usr/local/bin/xray", install_dir="/usr/local/etc/xray")
        self.assertEqual(state, "failed")
        self.assertIn("failed", why)

    def test_half_installed_missing_binary(self):
        # 事故现场：unit 在、目录在，ExecStart 指向的 xrayls 已经被删。
        state, why = readers.health_state(
            unit="xrayls.service", unit_exists=True, unit_state="inactive",
            binary="", install_dir="/root/catmi/xray")
        self.assertEqual(state, "half_installed")
        self.assertIn("二进制", why)

    def test_half_installed_missing_unit(self):
        state, why = readers.health_state(
            unit="", unit_exists=False, unit_state="",
            binary="/root/catmi/xray/xrayls", install_dir="/root/catmi/xray")
        self.assertEqual(state, "half_installed")
        self.assertIn("单元", why)

    def test_half_installed_missing_install_dir(self):
        state, why = readers.health_state(
            unit="sing-box.service", unit_exists=True, unit_state="active",
            binary="/root/catmi/sing-box/sing-box", install_dir="")
        self.assertEqual(state, "half_installed")
        self.assertIn("安装目录", why)

    def test_data_only_after_keep_data_is_unknown_not_half(self):
        # --keep-data 卸载后的正常形态：conf/out 留着，单元和二进制都没了。
        state, why = readers.health_state(install_dir="/root/catmi/xray")
        self.assertEqual(state, "unknown")
        self.assertIn("保留数据", why)

    def test_nothing_at_all_is_unknown(self):
        self.assertEqual(readers.health_state(), ("unknown", ""))

    def test_probe_error_is_unknown(self):
        state, why = readers.health_state(probe_ok=False, unit="x.service",
                                          unit_exists=True, unit_state="active")
        self.assertEqual(state, "unknown")
        self.assertIn("探测失败", why)

    def test_values_are_exactly_the_four_contract_values(self):
        self.assertEqual(set(readers.HEALTH_VALUES),
                         {"ok", "failed", "half_installed", "unknown"})


class XrayProbeHealthTest(unittest.TestCase):
    """真实探测路径：xrayls 二进制被删 + 单元 failed → half_installed（不是"已安装"）。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="pcc-xray-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        os.makedirs(os.path.join(self.tmp, "conf"), exist_ok=True)
        with open(os.path.join(self.tmp, "conf", "00-base.json"), "w") as fh:
            json.dump({"inbounds": [{"tag": "base", "protocol": "vless"}]}, fh)
        self.patches = [
            mock.patch.object(readers, "XRAY_SERVER_DIRS", [self.tmp]),
            mock.patch.object(readers, "systemd_exists",
                              side_effect=lambda u: u == "xrayls.service"),
            mock.patch.object(readers, "systemd_state",
                              side_effect=lambda u: "failed" if u == "xrayls.service" else ""),
        ]
        for p in self.patches:
            p.start()
            self.addCleanup(p.stop)

    def test_missing_binary_with_failed_unit_is_half_installed(self):
        with mock.patch.object(readers, "_xray_server_binary", return_value=""):
            rep = readers.probe_xray_server()
        self.assertFalse(rep.installed, "conf/ 还在也不该再报'已安装'")
        self.assertEqual(rep.state_health, "half_installed")
        self.assertIn("二进制", rep.health_reason)
        self.assertEqual(rep.service_name, "xrayls.service")

    def test_complete_but_failed_is_failed(self):
        binary = os.path.join(self.tmp, "xrayls")
        with open(binary, "w") as fh:
            fh.write("#!/bin/sh\necho 'Xray 26.3.27'\n")
        os.chmod(binary, 0o755)
        rep = readers.probe_xray_server()
        self.assertTrue(rep.installed)
        self.assertEqual(rep.state_health, "failed")

    def test_complete_and_running_is_ok(self):
        binary = os.path.join(self.tmp, "xrayls")
        with open(binary, "w") as fh:
            fh.write("#!/bin/sh\necho 'Xray 26.3.27'\n")
        os.chmod(binary, 0o755)
        readers.systemd_state.side_effect = lambda u: "active"
        rep = readers.probe_xray_server()
        self.assertEqual(rep.state_health, "ok")

    def test_health_lands_in_to_dict(self):
        with mock.patch.object(readers, "_xray_server_binary", return_value=""):
            rep = readers.probe_xray_server()
        d = rep.to_dict()
        self.assertEqual(d["state_health"], "half_installed")
        self.assertIn("二进制", d["health_reason"])


class HealthCardUiTest(unittest.TestCase):
    """卡片模型 + 横幅文案（node 直接 import .ts，与 test_core_cards.py 同一套路）。"""

    @classmethod
    def setUpClass(cls):
        if not NODE:
            raise unittest.SkipTest("node 不可用，跳过前端真值断言")

    def test_half_installed_card_is_red_and_offers_two_entries(self):
        out = run_ts(CARDS, """
          const rows = [{ project_id: 'xray', role: 'server', installed: true,
            service_status: 'failed', engine_version: '', project_version: '1.0',
            node_count: 0, unit: 'xrayls.service', enabled: false,
            state_health: 'half_installed', health_reason: '缺 ExecStart 指向的内核二进制' }]
          const cards = m.buildCoreCards(rows, 'server')
          const x = cards.find(c => c.id === 'xray')
          return { health: x.stateHealth, attention: x.needsAttention,
                   label: x.stateLabel, tone: m.healthTone(x.stateHealth),
                   badge: m.healthLabel(x.stateHealth, true), reason: x.healthReason }
        """)
        self.assertEqual(out["health"], "half_installed")
        self.assertTrue(out["attention"])
        self.assertNotIn("运行中", out["label"])
        self.assertIn("半安装", out["label"])
        self.assertEqual(out["tone"], "bad")
        self.assertIn("半安装", out["badge"])
        self.assertIn("二进制", out["reason"])

    def test_failed_card_says_failure_not_running(self):
        out = run_ts(CARDS, """
          const rows = [{ project_id: 'xray', role: 'server', installed: true,
            service_status: 'failed', node_count: 0, state_health: 'failed' }]
          const x = m.buildCoreCards(rows, 'server').find(c => c.id === 'xray')
          return { attention: x.needsAttention, label: x.stateLabel,
                   tone: m.healthTone(x.stateHealth) }
        """)
        self.assertTrue(out["attention"])
        self.assertEqual(out["tone"], "bad")
        self.assertNotIn("运行中", out["label"])

    def test_ok_card_still_runs_normally(self):
        out = run_ts(CARDS, """
          const rows = [{ project_id: 'xray', role: 'server', installed: true,
            service_status: 'active', node_count: 1, state_health: 'ok' }]
          const x = m.buildCoreCards(rows, 'server').find(c => c.id === 'xray')
          return { attention: x.needsAttention, label: x.stateLabel, running: x.running }
        """)
        self.assertFalse(out["attention"])
        self.assertIn("运行中", out["label"])
        self.assertTrue(out["running"])

    def test_interrupted_banner_text_is_exact(self):
        out = run_ts(CARDS, """
          return m.unfinishedBanner({ title: '卸载 Xray 服务端', state: 'interrupted',
                                      running: false, startedAt: 1796642336 })
        """)
        self.assertEqual(out["title"], "上次操作（卸载 Xray 服务端）未完成，控制台已断开")
        self.assertEqual(out["tone"], "bad")

    def test_running_banner_does_not_claim_disconnected(self):
        out = run_ts(CARDS, """
          return m.unfinishedBanner({ title: '安装 Mihomo', state: 'in_progress',
                                      running: true })
        """)
        self.assertNotIn("已断开", out["title"])
        self.assertIn("进行中", out["title"])

    def test_cores_page_wires_banner_and_two_entries(self):
        src = _read(CORES_PAGE)
        self.assertIn("/api/actions/unfinished", src)
        self.assertIn("unfinishedBanner", src)
        self.assertIn("清理残留", src)
        self.assertIn("重新安装", src)
        self.assertIn("core.uninstall.", src)


if __name__ == "__main__":
    unittest.main()
