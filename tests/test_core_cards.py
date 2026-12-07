"""「内核管理」页 / 「安装缺失」面板的四核不变量（用户报告的"看不见内核"）。

现象（客户端角色）：
  * "内核管理那边压根看不见内核" —— HY2 那张卡以前是 `installed ? 渲染 : null`，
    未安装时**整张卡消失**，四个内核实际只剩三个；
  * "「安装缺失」那边也没有缺失选项。不知道是已经装了所以没有缺失、只是没显示，还是什么。"
    —— 安装面板的 `MANAGED` 只写死 xray / mihomo / sing-box，HY2 从来不在列表里；
    三个都装好时列表为空、只有一句"没有缺失的内核"，用户无法判断是哪种情况。

修法（**一份实现，两个页面共用**）：把卡模型抽成无 React 依赖的
`web/src/lib/coreCards.ts`，页面只负责画。本文件用 node 直接 import 它做真值断言
（与 `test_console_nav.py` 同一个套路；node 太旧就跳过真值测试，源码自查仍然跑）：

  1. 四个内核**永远**出现在 `buildCoreCards()` 的结果里（空数据也不例外）；
  2. 未安装的卡 `entry === 'install'`（有安装入口），已安装的 `entry === 'workspace'`；
  3. 全部已安装时 `installSummary()` 给"全部已安装"，有缺的时点名缺哪几个；
  4. 源码自查：页面里不能再出现"按 installed 过滤内核"的写法。
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))

WEB = os.path.join(ROOT, "web", "src")
CARDS = os.path.join(WEB, "lib", "coreCards.ts")
CORES_PAGE = os.path.join(WEB, "pages", "Cores.tsx")
INSTALL_PANEL = os.path.join(WEB, "components", "KernelInstall.tsx")
WORKSPACE = os.path.join(WEB, "pages", "KernelWorkspace.tsx")
NODE = shutil.which("node")

_OLD_NODE = ("ERR_UNKNOWN_FILE_EXTENSION", "Unknown file extension",
             "ERR_UNSUPPORTED_ESM_URL_SCHEME", "Cannot use import statement")


def _read(path: str) -> str:
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def run_ts(module_path: str, body: str):
    """在 node 里 import 一个 .ts 模块并跑一段表达式，返回它 JSON 化的结果。"""
    driver = (
        "import { pathToFileURL } from 'node:url'\n"
        "const m = await import(pathToFileURL(process.argv[2]).href)\n"
        "const out = (() => {\n" + body + "\n})()\n"
        "console.log(JSON.stringify(out))\n"
    )
    tmp = tempfile.mkdtemp(prefix="pcc-cards-")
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


#: 一份"四核里只有 xray/mihomo/sing-box 装了、HY2 没装"的 /api/cores 行（客户端角色）
CORES_ROWS = """
  const rows = [
    { project_id: 'xray', role: 'client', installed: true, project_version: '2.8.17',
      engine_version: 'Xray 26.3.27 (Xray, Penetrates Everything.) d2758a0 (go1.26.1 linux/arm64)',
      service_name: 'xray-client.service', service_status: 'active',
      node_count: 3, unit: 'xray-client.service', enabled: true, listen: null },
    { project_id: 'mihomo', role: 'client', installed: true, project_version: '52f8a1bab29c',
      engine_version: '1.19.34', service_name: 'mihomo-client.service', service_status: 'inactive',
      node_count: 2, unit: 'mihomo-client.service', enabled: false, listen: null },
    { project_id: 'sing-box', role: 'client', installed: true, project_version: '63f7afcfa0e3',
      engine_version: '1.14.7', service_name: 'sb-client.service', service_status: 'active',
      node_count: 0, unit: 'sb-client.service', enabled: true, listen: null },
    { project_id: 'hysteria2', role: 'client', installed: false, project_version: null,
      engine_version: null, service_name: null, service_status: null, node_count: 0,
      unit: null, enabled: null, listen: null },
  ]
"""


@unittest.skipUnless(NODE, "本机没有 node，跳过纯函数真值测试（源码自查仍在跑）")
class CoreCardsTruthTest(unittest.TestCase):
    """四核不变量：真实 import `coreCards.ts` 跑断言，不是扫源码猜。"""

    @classmethod
    def setUpClass(cls):
        cls.out = run_ts(CARDS, CORES_ROWS + """
          const client = m.buildCoreCards(rows, 'client')
          const server = m.buildCoreCards(rows, 'server')
          const empty = m.buildCoreCards([], 'client')
          const nullish = m.buildCoreCards(null, 'client')
          return {
            order: m.KERNEL_ORDER,
            clientIds: client.map(c => c.id),
            clientInstalled: client.map(c => c.installed),
            clientEntry: client.map(c => c.entry),
            clientVersions: client.map(c => c.version),
            clientProjectVersions: client.map(c => c.projectVersion),
            clientEngineVersions: client.map(c => c.engineVersion),
            shortVersions: [
              m.shortVersion('Xray 26.3.27 (Xray, Penetrates Everything.) d2758a0 (go1.26.1 linux/arm64)'),
              m.shortVersion('v2.12.3'), m.shortVersion('1.19.34'), m.shortVersion(''), m.shortVersion(null),
            ],
            shouldAutoScan: [
              m.shouldAutoScan(null, null, 1_000_000),                       // 没扫过 -> 扫
              m.shouldAutoScan(1000, 1_005_000, 1_000_000),                  // 本会话刚扫过 -> 不扫
              m.shouldAutoScan(null, 1_005_000, 1_000_000),                  // marker 新 -> 不扫
              m.shouldAutoScan(1, 500_000, 1_000_000),                       // marker 旧 + 快照旧 -> 扫
              m.shouldAutoScan(990, null, 1_000_000),                        // 快照很新但本会话没扫 -> 扫
              m.shouldAutoScan(990, 500_000, 1_000_000),                     // marker 旧 + 快照新 -> 不扫
            ],
            needsScan: [
              m.needsScan(null),
              m.needsScan(0),
              m.needsScan(1000, 1000 * 1000, 120),        // 900s 前 -> 需要
              m.needsScan(1000 * 1000 - 30, 1000 * 1000, 120), // 30s 前 -> 不需要
              m.needsScan(1000 * 1000 + 600, 1000 * 1000, 120), // 未来时间 -> 需要（时钟漂移）
            ],
            clientSingle: client.map(c => c.singleProtocol),
            serverIds: server.map(c => c.id),
            serverInstalled: server.map(c => c.installed),
            emptyIds: empty.map(c => c.id),
            nullishIds: nullish.map(c => c.id),
            summaryClient: m.installSummary(client),
            summaryEmpty: m.installSummary(empty),
            summaryAll: m.installSummary(m.buildCoreCards(rows.map(r => ({ ...r, installed: true })), 'client')),
            missingIds: m.missingCores(client).map(c => c.id),
            allInstalled: m.allInstalled(client),
            allInstalledEmpty: m.allInstalled([]),
            running: client.map(c => c.running),
            stateLabel: client.map(c => c.stateLabel),
            enabled: client.map(c => c.enabled),
          }
        """)

    # -------------------------------------------------------------- 四个内核永远在
    def test_four_kernels_are_always_listed(self):
        for key in ("clientIds", "serverIds", "emptyIds", "nullishIds"):
            self.assertEqual(self.out[key], ["xray", "mihomo", "sing-box", "hysteria2"],
                             f"{key}：四个内核必须永远列出（含未安装的 HY2）")
        self.assertEqual(self.out["order"], ["xray", "mihomo", "sing-box", "hysteria2"])

    def test_empty_data_does_not_shrink_the_list(self):
        self.assertEqual(len(self.out["emptyIds"]), 4)
        self.assertEqual(len(self.out["nullishIds"]), 4)

    # -------------------------------------------------------------- 未安装态
    def test_uninstalled_hy2_still_has_an_install_entry(self):
        self.assertEqual(self.out["clientInstalled"],
                         [True, True, True, False])
        self.assertEqual(self.out["clientEntry"],
                         ["workspace", "workspace", "workspace", "install"],
                         "未安装的内核必须给「安装」入口（entry='install'）")

    def test_missing_list_contains_hy2(self):
        self.assertEqual(self.out["missingIds"], ["hysteria2"],
                         "「安装缺失」必须列出 HY2 客户端")

    # -------------------------------------------------------------- 角色过滤
    def test_other_role_rows_are_treated_as_not_installed(self):
        self.assertEqual(self.out["serverInstalled"], [False, False, False, False],
                         "客户端角色的行不能被当成服务端已安装")

    # -------------------------------------------------------------- 文案
    def test_all_installed_has_explicit_sentence(self):
        self.assertIn("全部已安装", self.out["summaryAll"])
        self.assertIn("Hysteria2", self.out["summaryAll"],
                      "全部已安装时要把四个内核的名字说出来")

    def test_missing_summary_names_the_missing_kernels(self):
        self.assertIn("缺少 1 个内核", self.out["summaryClient"])
        self.assertIn("Hysteria2", self.out["summaryClient"])
        self.assertFalse(self.out["allInstalled"])

    def test_auto_scan_is_session_throttled_not_age_only(self):
        # 关键行为：本会话没扫过就一定要扫（否则"进页面自动清点"看不出效果），
        # 本会话刚扫过 120s 内不重复打探测。
        self.assertEqual(self.out["shouldAutoScan"], [True, False, False, True, True, False])
        # 第 1 条和第 5 条是"能看见"的保证：本会话第一次进页面一定清点一次。

    def test_empty_summary_is_never_blank(self):
        self.assertTrue(self.out["summaryEmpty"].strip(), "摘要不能是空串")
        self.assertFalse(self.out["allInstalledEmpty"])

    # -------------------------------------------------------------- 版本与状态
    def test_version_is_the_kernel_binary_version(self):
        # 口径（审阅要求统一）：内核版本 = engine_version（短化）；项目版本单列
        self.assertEqual(self.out["clientVersions"],
                         ["26.3.27", "1.19.34", "1.14.7", ""],
                         "四个内核的「内核版本」都取二进制版本；取不到才退回项目版本")
        # 项目版本（xray-dialer 2.8.17 / mihomo 提交哈希 / sing-box 提交哈希）单列，
        # 绝不混进「内核版本」那一格
        self.assertEqual(self.out["clientProjectVersions"],
                         ["2.8.17", "52f8a1bab29c", "63f7afcfa0e3", ""])
        self.assertEqual(self.out["clientEngineVersions"][3], "",
                         "HY2 客户端没有二进制版本时不能编造")

    def test_running_flag_and_state_label(self):
        self.assertEqual(self.out["running"], [True, False, True, False])
        self.assertEqual(self.out["stateLabel"][0], "已安装 · 运行中")
        self.assertEqual(self.out["stateLabel"][3], "未安装")

    def test_enabled_tri_state_is_preserved(self):
        self.assertEqual(self.out["enabled"], [True, False, True, None],
                         "enabled 必须是三态：True/False/None(判不了)，不要压成 bool")

    def test_hysteria2_is_the_single_protocol_kernel(self):
        self.assertEqual(self.out["clientSingle"], [False, False, False, True])


@unittest.skipUnless(NODE, "本机没有 node，跳过纯函数真值测试（源码自查仍在跑）")
class Hy2ClientListenParseTest(unittest.TestCase):
    """「局域网接入」端口解析：与后端 `readers._hy2_client_listen()` 同源口径。"""

    @classmethod
    def setUpClass(cls):
        cls.out = run_ts(CARDS, """
          return {
            two: m.parseHy2ClientListen('socks5=127.0.0.1:26542;http=127.0.0.1:26543'),
            one: m.parseHy2ClientListen('socks5=0.0.0.0:1080'),
            empty: m.parseHy2ClientListen(''),
            nullish: m.parseHy2ClientListen(null),
            junk: m.parseHy2ClientListen('garbage;;http=:8080'),
            labels: m.parseHy2ClientListen('socks5=127.0.0.1:26542').map(r => m.listenRowLabel(r)),
            hintLocal: m.lanShareHint(m.parseHy2ClientListen('socks5=127.0.0.1:26542')),
            hintLan: m.lanShareHint(m.parseHy2ClientListen('socks5=0.0.0.0:1080')),
            hintNone: m.lanShareHint([]),
          }
        """)

    def test_two_ports(self):
        self.assertEqual([r["kind"] for r in self.out["two"]], ["socks5", "http"])
        self.assertEqual(self.out["two"][0]["port"], 26542)
        self.assertEqual(self.out["two"][1]["address"], "127.0.0.1:26543")

    def test_empty_and_nullish_are_safe(self):
        self.assertEqual(self.out["empty"], [])
        self.assertEqual(self.out["nullish"], [])

    def test_junk_entries_are_dropped(self):
        self.assertEqual(len(self.out["junk"]), 1)
        self.assertEqual(self.out["junk"][0]["kind"], "http")

    def test_label(self):
        self.assertEqual(self.out["labels"], ["SOCKS5 127.0.0.1:26542"])

    def test_lan_hints(self):
        self.assertIn("只监听本机", self.out["hintLocal"])
        self.assertIn("局域网", self.out["hintLan"])
        self.assertNotIn("只监听本机", self.out["hintLan"])
        self.assertIn("没有读到", self.out["hintNone"])


class CoresPageSourceTest(unittest.TestCase):
    """源码自查：页面**不许**自己按 installed 过滤内核（两处 bug 都是这么来的）。"""

    @classmethod
    def setUpClass(cls):
        cls.cores = _read(CORES_PAGE)
        cls.panel = _read(INSTALL_PANEL)
        cls.cards = _read(CARDS)

    def test_cores_page_iterates_the_card_model(self):
        self.assertIn("buildCoreCards", self.cores,
                      "「内核管理」页必须用 buildCoreCards() 产出的四张卡")
        self.assertIn("cards.map(", self.cores, "四张卡由 cards.map 渲染（不是三个 id 的 map）")

    def test_no_conditional_kernel_card_disappearing(self):
        # 旧 bug 的原文：`{byKernel.get(SINGLE_PROTOCOL)?.installed ? (() => {`
        self.assertNotIn("?.installed ? (", self.cores,
                         "不许再出现「未安装就不渲染这张卡」的写法")
        self.assertNotIn("SINGLE_PROTOCOL", self.cores,
                         "单协议内核不再单独一张条件卡：它与另外三个走同一个循环")

    def test_cores_page_offers_install_entry_when_missing(self):
        self.assertIn("entry", self.cards)
        self.assertIn("安装", self.cores)
        self.assertIn("/setup", self.cores, "未安装时必须给「去部署」入口")

    def test_install_panel_lists_four_kernels(self):
        self.assertIn("KERNEL_ORDER", self.panel,
                      "安装面板的内核列表必须来自 KERNEL_ORDER（含 HY2），不能写死三个")
        self.assertNotIn("const MANAGED = ['xray', 'mihomo', 'sing-box']", self.panel,
                         '旧写死三个内核的 MANAGED 常量不能再出现')

    def test_install_panel_has_all_installed_sentence(self):
        self.assertIn("installSummary", self.panel)
        self.assertIn("全部已安装", self.cards,
                      "「全部已安装」这句话必须由 installSummary 产出")

    def test_cores_page_auto_scans_on_first_load(self):
        """**最关键的一条**：页面进来必须自动清点一次。

        `/api/cores` 读的是 SQLite 快照，只有 `POST /api/hosts/{id}/scan` 会刷新。
        旧页面只 `load()` 快照、从不触发清点，于是"探测修好了但页面还是旧值" ——
        真机上就是这一条让用户永远看到 `hysteria2 installed=False`（审阅实测复现）。
        """
        self.assertIn("shouldAutoScan", self.cores, "进入页面要判断是否清点（快照年龄 + 会话节流）")
        self.assertIn("sessionStorage", self.cores, "节流标记放会话里，刷新页面也记得")
        self.assertIn("/scan`", self.cores, "自动清点必须调 POST /api/hosts/{id}/scan")
        self.assertIn("autoScanRef", self.cores, "自动清点只能触发一次（避免反复挂载打爆探测）")
        self.assertIn("上次清点", self.cores, "页头必须显示上次清点时间（否则用户不知道数据多旧）")

    def test_install_panel_auto_scans_too(self):
        # 「安装缺失」读的是同一份快照，同样会陈旧
        self.assertIn("needsScan", self.panel)
        self.assertIn("/scan`", self.panel)

    def test_version_columns_are_labelled_separately(self):
        # 内核版本 / 项目版本 两个口径必须分开显示，不能混成一格
        self.assertIn("内核版本", self.cores)
        self.assertIn("项目", self.cores)
        self.assertIn("projectVersion", self.cards)

    def test_workspace_shows_client_lan_access(self):
        self.assertIn("Hy2ClientAccessCard", _read(WORKSPACE),
                      "HY2 客户端工作区必须有「局域网接入」卡（socks5/http 端口）")
        self.assertIn("Hy2ClientAccessCard", _read(
            os.path.join(WEB, "components", "Hy2Workspace.tsx")))


if __name__ == "__main__":
    unittest.main()
