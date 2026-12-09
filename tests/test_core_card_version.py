"""四张内核卡的「内核版本」**每一格都必须有字**（用户报告：只有 HY2 有版本）。

RN 真机现象（v0.2.25，`/cores`，服务端角色，admin）：
  * Xray / Mihomo / Sing-box 三张卡的「内核版本」是空的（连 `—` 都没有）；
  * Hysteria2 显示 `2.14.0` 正常。
接口层没问题（`GET /api/cores` 四行都有值，`_core_public()` 也算好了 `version`），
所以问题只能出在**前端选行 + 取字段**这两步。本文件把两条根因钉死：

  1. **选错行（跨 host 串行）**：`/api/cores` 返回库里**所有 host** 的行
     （`ORDER BY host_id, project_id, role`），而内核管理页只画本机。
     `indexCores()` 以前只按 `role` 过滤、同一 project_id **先到的为准** ——
     历史 host（`selfhost.merge_legacy_hosts()` 只在扫描之后才合并）留下的空行
     按 host_id 排在前，就会顶掉本机那行：卡片上的「内核版本」于是为空/不对。
     HY2 只在 `local` 上有行 → 看起来"只有 HY2 正常"。
     （"内核管理只看本机"是 3a2ee04 修过的用户需求，重构时丢掉了。）

  2. **少读一个字段**：后端 `_core_public()` 已经把显示口径算成 `version`
     （`short_version(engine_version or project_version)`），前端却只读
     `engine_version`；行里只有 project_version、或引擎版本探测失败只回了
     `version` 时，卡片整格空白。现在按 engine → version → project 依次兜底。

测试口径：
  * 用 node 直接 import `web/src/lib/coreCards.ts` 跑真值断言
    （与 `test_core_cards.py` / `test_core_card_uniform.py` 同一个套路）；
  * 再对 `Cores.tsx` / `coreCards.ts` 做源码自查：版本那一格必须带 `|| '—'`，
    页面必须把本机 host_id 传进 `buildCoreCards`。
"""
from __future__ import annotations

import json
import os
import re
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
    tmp = tempfile.mkdtemp(prefix="pcc-cards-version-")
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


#: RN 真机 `/api/cores` 的形状（服务端角色，四核都在本机 `local`，`version` 是
#: `_core_public()` 算好的显示值 —— 事故现场四行**都**有值）。
RN_ROWS = """
  const rows = [
    { id: 1, host_id: 'local', project_id: 'xray', role: 'server', installed: true,
      project_version: '2.8.17', engine_version: '26.11.9', version: '26.11.9',
      service_name: 'xray.service', service_status: 'active', node_count: 5,
      unit: 'xray.service', enabled: true, listen: null },
    { id: 2, host_id: 'local', project_id: 'mihomo', role: 'server', installed: true,
      project_version: '52f8a1bab29c', engine_version: '1.19.34', version: '1.19.34',
      service_name: 'mihomo.service', service_status: 'active', node_count: 3,
      unit: 'mihomo.service', enabled: true, listen: null },
    { id: 3, host_id: 'local', project_id: 'sing-box', role: 'server', installed: true,
      project_version: '63f7afcfa0e3', engine_version: '1.14.8', version: '1.14.8',
      service_name: 'sing-box.service', service_status: 'active', node_count: 2,
      unit: 'sing-box.service', enabled: true, listen: null },
    { id: 4, host_id: 'local', project_id: 'hysteria2', role: 'server', installed: true,
      project_version: null, engine_version: 'v2.14.0', version: '2.14.0',
      service_name: 'hysteria-server.service', service_status: 'active', node_count: 4,
      unit: 'hysteria-server.service', enabled: true, listen: null },
  ]
"""


@unittest.skipUnless(NODE, "本机没有 node，跳过纯函数真值测试（源码自查仍在跑）")
class CoreCardVersionTruthTest(unittest.TestCase):
    """真值：不管后端把版本放在哪个字段，四张卡都得显示出来。"""

    @classmethod
    def setUpClass(cls):
        cls.out = run_ts(CARDS, RN_ROWS + """
          // ① 正常形状：四行都在本机、字段齐全
          const normal = m.buildCoreCards(rows, 'server', { hostId: 'local' })

          // ② 只回了 `version`（引擎版本探测失败 / 老库只有 project_version）
          const apiOnly = m.buildCoreCards(rows.map(r => ({ ...r, engine_version: null })), 'server',
                                           { hostId: 'local' })

          // ③ 只有 project_version
          const projectOnly = m.buildCoreCards(
            rows.map(r => ({ ...r, engine_version: null, version: null })), 'server',
            { hostId: 'local' })

          // ④ 真的什么都没有 → 空串（页面负责画「—」，绝不能整格留白）
          const empty = m.buildCoreCards(
            rows.map(r => ({ ...r, engine_version: null, project_version: null, version: null })),
            'server', { hostId: 'local' })

          // ⑤ 跨 host 串行：历史 host 'cc' 的**空行**排在前面（host_id 排序 'cc' < 'local'）
          const ghost = rows.map(r => ({
            ...r, host_id: 'cc', installed: false, service_status: 'inactive',
            engine_version: null, project_version: null, version: null,
          }))
          const shadowed = m.buildCoreCards([...ghost, ...rows], 'server', { hostId: 'local' })
          const shadowedNoHint = m.buildCoreCards([...ghost, ...rows], 'server')

          // ⑥ 两台主机**都有数据**（老机器上装的是旧内核）：本机那行仍然必须胜出
          const oldRemote = rows.map(r => ({
            ...r, host_id: 'cc', engine_version: '0.0.1-old', version: '0.0.1-old',
            project_version: '0.0.1-old',
          }))
          const bothHosts = m.buildCoreCards([...oldRemote, ...rows], 'server', { hostId: 'local' })
          const bothHostsNoHint = m.buildCoreCards([...oldRemote, ...rows], 'server')

          return {
            ids: normal.map(c => c.id),
            normal: normal.map(c => c.version),
            apiOnly: apiOnly.map(c => c.version),
            projectOnly: projectOnly.map(c => c.version),
            empty: empty.map(c => c.version),
            shadowed: shadowed.map(c => c.version),
            shadowedInstalled: shadowed.map(c => c.installed),
            shadowedNoHint: shadowedNoHint.map(c => c.version),
            bothHosts: bothHosts.map(c => c.version),
            bothHostsNoHint: bothHostsNoHint.map(c => c.version),
            shortV: [m.shortVersion('v2.14.0'), m.shortVersion('26.11.9'),
                      m.shortVersion(''), m.shortVersion(null)],
          }
        """)

    # ------------------------------------------------- 现场：四核都得有版本
    def test_all_four_cards_show_a_version_on_the_reported_payload(self):
        self.assertEqual(self.out["ids"],
                         ["xray", "mihomo", "sing-box", "hysteria2"])
        self.assertEqual(self.out["normal"],
                         ["26.11.9", "1.19.34", "1.14.8", "2.14.0"])
        for v in self.out["normal"]:
            self.assertTrue(v, "四张卡的「内核版本」都不许为空")

    def test_version_falls_back_to_the_api_computed_field(self):
        """`_core_public()` 给的 `version` 也是真源之一（前端以前完全没读）。"""
        self.assertEqual(self.out["apiOnly"],
                         ["26.11.9", "1.19.34", "1.14.8", "2.14.0"])

    def test_version_falls_back_to_project_version(self):
        self.assertEqual(self.out["projectOnly"],
                         ["2.8.17", "52f8a1bab29c", "63f7afcfa0e3", ""])

    def test_truly_unknown_version_is_empty_not_a_made_up_value(self):
        """真没有就是空串（页面画「—」）；**不许编造版本号**。"""
        self.assertEqual(self.out["empty"], ["", "", "", ""])
        self.assertEqual(self.out["shortV"], ["2.14.0", "26.11.9", "", ""])

    # ------------------------------------------------- 根因：跨 host 选错行
    def test_local_host_row_wins_over_a_shadowing_historical_host(self):
        """历史 host 的空行排在前面时，本机那行必须仍然胜出。"""
        self.assertEqual(self.out["shadowed"],
                         ["26.11.9", "1.19.34", "1.14.8", "2.14.0"])
        self.assertEqual(self.out["shadowedInstalled"], [True, True, True, True])

    def test_local_host_row_wins_even_when_the_other_host_has_data(self):
        """两台机器都有版本时，也不能画到别的主机上的旧内核。"""
        self.assertEqual(self.out["bothHosts"],
                         ["26.11.9", "1.19.34", "1.14.8", "2.14.0"])
        # 没传本机 host_id 的调用方退化成"先到为准"（本页不会走这条路，只保证不炸）
        self.assertEqual(self.out["bothHostsNoHint"], ["0.0.1-old"] * 4)

    def test_without_host_hint_the_row_with_data_still_wins(self):
        """没传 host_id 的调用方也不该被空行顶掉（退化成"有数据的优先"）。"""
        self.assertEqual(self.out["shadowedNoHint"],
                         ["26.11.9", "1.19.34", "1.14.8", "2.14.0"])


class CoreCardVersionSourceTest(unittest.TestCase):
    """源码自查：口径写在库与页面里，不靠"记得"。"""

    def setUp(self):
        self.lib = _read(CARDS)
        self.page = _read(CORES_PAGE)

    def test_version_cell_can_never_be_blank(self):
        """页面那一格必须有 `c.version || … '—'`（用户原话：连 `—` 都没有）。

        允许中间夹"清点中…"这类临时文案，但**兜底必须是横线**：既不能渲染空串，
        也不能换成别的占位词。
        """
        m = re.search(r"\{c\.version \|\|[^}]{0,120}?\}", self.page, re.S)
        self.assertIsNotNone(m, "「内核版本」那一格必须以 `c.version ||` 开头做兜底")
        self.assertIn("'—'", m.group(0),
                      "「内核版本」那一格的最终兜底必须是 '—'（真没有版本时也要有字）")

    def test_page_hands_the_local_host_id_to_build_core_cards(self):
        """页面必须把本机 host_id 传下去，否则会画到别的主机的行。"""
        self.assertRegex(
            self.page, r"buildCoreCards\(cores,\s*currentRole,\s*\{[^}]*hostId",
            "Cores.tsx 的 buildCoreCards 调用必须带 { hostId: localHost?.id }")

    def test_index_cores_prefers_the_given_host(self):
        self.assertIn("hostId", self.lib)
        self.assertRegex(
            self.lib, r"export function indexCores\([^)]*hostId",
            "indexCores 要接受 hostId，才能做到「只看本机」")

    def test_library_reads_the_api_computed_version_field(self):
        """`_core_public()` 的 `version` 必须参与兜底（以前只读 engine_version）。"""
        self.assertRegex(
            self.lib, r"core as \{ version\?: string \| null \}",
            "buildCoreCards 要读接口预算好的 `version` 字段做兜底")

        self.assertRegex(
            self.lib,
            r"shortVersion\(engineVersion\)\s*\|\|\s*shortVersion\(apiVersion\)\s*\|\|\s*shortVersion\(projectVersion\)",
            "版本口径必须是 engine_version → version → project_version 依次兜底")


if __name__ == "__main__":
    unittest.main()
