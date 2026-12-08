"""四核「内核管理」卡片**同一套模板**（任务：HY2 的样式和其它内核不一致）。

用户原话："客户端这边的内核管理，我们的 Hysteria2，它的那个样式和其他的还是有点不一致。"

CC 实测（`GET /api/cores`，客户端角色，admin）后整理出的差异清单：

  | 字段        | HY2 客户端                | mihomo / sing-box / xray        | 差异 |
  |-------------|---------------------------|---------------------------------|------|
  | 名称        | Hysteria2                 | Mihomo / Sing-box / Xray        | — |
  | 状态 pill   | active                    | active                          | — |
  | 额外徽标    | **单协议（Lock, accent）** | 无                              | HY2 独占 |
  | 角色        | 客户端                    | 客户端                          | — |
  | 内核版本    | `v2.12.3`（带 v）         | `1.19.34` / `1.14.7` / `26.3.27` | **格式不同** |
  | 项目版本    | 无（null）                | 52f8a1b… / 63f7afc… / 2.8.17     | HY2 少一行 |
  | 安装状态    | 已安装                    | 已安装                          | — |
  | 服务状态    | 运行中 **+ 额外一段"服务状态：…（不需要处理）"** | 只有格子里那项 | **HY2 独占段落（重复）** |
  | 开机自启    | 已启用                    | 已启用                          | — |
  | 节点/协议   | 标签「协议」、值「1 种」  | 标签「节点」、值数字            | **同一格换标签+换单位** |
  | 局域网接入  | 有（socks5/http）         | 无（listen=null）               | **HY2 独占整块** |
  | 服务单元    | hysteria-client.service   | mihomo-client / sb-client / xray-client | — |
  | 入口        | 进入工作区                | 进入工作区                      | — |

对齐口径（本文件钉住）：

  1. **字段集合一致**：四张卡由同一个 `CORE_CARD_FIELDS` 顺序渲染，`Object.keys(card)`
     四核完全相同；「节点」一列四核都按数字显示，协议作为同格的第二行小字。
  2. **徽标是语义，不是样式分支**：`singleProtocol` / `clientSubscription` 来自
     `KERNEL_TRAITS` + `coreBadges()`；把 traits 换成别的内核（测试里给 sing-box
     打开 singleProtocol）它就显示同一枚徽标 —— 证明页面没有按内核名特判。
  3. **版本格式统一**：`shortVersion('v2.12.3') === '2.12.3'`（不再一半带 v）。
  4. **源码自查**：`Cores.tsx` 里不许再出现 `c.id === 'hysteria2'` 这类分支、
     不许有"（不需要处理）"那段独占文案、不许只有 HY2 才解析 listen。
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
    tmp = tempfile.mkdtemp(prefix="pcc-cards-uniform-")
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


#: CC `/api/cores` 的原样形状（客户端角色，四个都已安装）
CC_ROWS = """
  const rows = [
    { project_id: 'xray', role: 'client', installed: true, project_version: '2.8.17',
      engine_version: 'Xray 26.3.27 (Xray, Penetrates Everything.) d2758a0 (go1.26.1 linux/arm64)',
      service_name: 'xray-client.service', service_status: 'active', node_count: 10,
      protocols: [], unit: 'xray-client.service', enabled: true, listen: null },
    { project_id: 'mihomo', role: 'client', installed: true, project_version: '52f8a1bab29c',
      engine_version: '1.19.34', service_name: 'mihomo-client.service',
      service_status: 'active', node_count: 0, protocols: [],
      unit: 'mihomo-client.service', enabled: true, listen: null },
    { project_id: 'sing-box', role: 'client', installed: true, project_version: '63f7afcfa0e3',
      engine_version: 'sing-box version 1.14.7', service_name: 'sb-client.service',
      service_status: 'active', node_count: 52, protocols: ['tcp'],
      unit: 'sb-client.service', enabled: true, listen: null },
    { project_id: 'hysteria2', role: 'client', installed: true, project_version: null,
      engine_version: 'v2.12.3', service_name: 'hysteria-client.service',
      service_status: 'active', node_count: 2, protocols: ['hysteria2'],
      unit: 'hysteria-client.service', enabled: true,
      listen: 'socks5=192.0.2.178:26542;http=192.0.2.178:26543' },
  ]
"""


@unittest.skipUnless(NODE, "本机没有 node，跳过纯函数真值测试（源码自查仍在跑）")
class UniformCardTruthTest(unittest.TestCase):
    """真实 import `coreCards.ts`：四张卡的字段/徽标/版本口径。"""

    @classmethod
    def setUpClass(cls):
        cls.out = run_ts(CARDS, CC_ROWS + """
          const cards = m.buildCoreCards(rows, 'client')
          const flipped = m.buildCoreCards(rows, 'client', {
            traits: {
              ...m.KERNEL_TRAITS,
              'sing-box': { singleProtocol: true, clientSubscription: false },
              hysteria2: { singleProtocol: false, clientSubscription: true },
            },
          })
          return {
            fields: m.CORE_CARD_FIELDS,
            labels: m.CORE_CARD_LABELS,
            ids: cards.map(c => c.id),
            keySets: cards.map(c => Object.keys(c).sort()),
            versions: cards.map(c => c.version),
            protocols: cards.map(c => c.protocols),
            nodeCounts: cards.map(c => c.nodeCount),
            listenRows: cards.map(c => c.listenRows.length),
            badgeIds: cards.map(c => c.badges.map(b => b.id)),
            badgeTones: cards.map(c => c.badges.map(b => b.tone)),
            flippedBadgeIds: flipped.map(c => c.badges.map(b => b.id)),
            single: cards.map(c => c.singleProtocol),
            sub: cards.map(c => c.clientSubscription),
            shortV: [m.shortVersion('v2.12.3'), m.shortVersion('1.19.34'),
                      m.shortVersion('sing-box version 1.14.7'),
                      m.shortVersion('Xray 26.3.27 (Xray, Penetrates Everything.) d2758a0'),
                      m.shortVersion(''), m.shortVersion(null)],
            parseProtos: [m.parseProtocols(['a', 'b']), m.parseProtocols('a,b'),
                           m.parseProtocols(null), m.parseProtocols('')],
          }
        """)

    # ---------------------------------------------------------- 1) 字段集合一致
    def test_four_cards_have_identical_keys(self):
        sets = self.out["keySets"]
        self.assertEqual(len(sets), 4)
        for k in sets[1:]:
            self.assertEqual(k, sets[0], "四张卡的对象字段必须完全一致（除徽标的值不同）")

    def test_field_order_is_shared_single_source(self):
        self.assertEqual(self.out["fields"],
                         ["role", "version", "installed", "service", "enabled",
                          "nodes", "lan"])
        # 每个字段都有中文标签（页面与测试共用同一份）
        for f in self.out["fields"]:
            self.assertTrue(self.out["labels"].get(f), f)
        self.assertEqual(self.out["labels"]["nodes"], "节点")
        self.assertEqual(self.out["labels"]["lan"], "局域网接入")

    def test_node_count_is_a_number_for_every_kernel(self):
        """"节点"这一列四核都是数字（HY2 以前显示"1 种"，换了标签又换了单位）。"""
        self.assertEqual(self.out["nodeCounts"], [10, 0, 52, 2])
        self.assertEqual(self.out["protocols"], [[], [], ["tcp"], ["hysteria2"]])

    def test_listen_rows_are_parsed_for_all_kernels(self):
        """局域网接入的解析对四核走同一份实现（HY2 有数据就 2 行，其它 0 行）。"""
        self.assertEqual(self.out["listenRows"], [0, 0, 0, 2])

    # ---------------------------------------------------------- 2) 版本格式统一
    def test_version_prefix_v_is_normalised(self):
        self.assertEqual(self.out["shortV"],
                         ["2.12.3", "1.19.34", "1.14.7", "26.3.27", "", ""])
        for v in self.out["versions"]:
            self.assertFalse(v.startswith("v"), f"版本号不该带 v 前缀：{v!r}")
        self.assertEqual(self.out["versions"], ["26.3.27", "1.19.34", "1.14.7", "2.12.3"])

    def test_protocol_string_and_array_are_normalised(self):
        self.assertEqual(self.out["parseProtos"],
                         [["a", "b"], ["a", "b"], [], []])

    # ---------------------------------------------------------- 3) 徽标是语义不是样式
    def test_only_the_single_protocol_kernel_gets_badges(self):
        self.assertEqual(self.out["badgeIds"],
                         [[], [], [], ["single-protocol", "no-client-subscription"]])
        self.assertEqual(self.out["single"], [False, False, False, True])
        self.assertEqual(self.out["sub"], [True, True, True, False])
        # 语义徽标的 tone 也不按内核写死，是徽标自身的语义
        self.assertEqual(self.out["badgeTones"][3], ["accent", "neutral"])

    def test_badges_follow_traits_not_kernel_name(self):
        """把 traits 换到 sing-box 上，徽标就跟着走 —— 证明没有 `if id === 'hysteria2'`。"""
        self.assertEqual(self.out["flippedBadgeIds"],
                         [[], [], ["single-protocol", "no-client-subscription"], []])

    def test_badges_carry_stable_ids(self):
        self.assertEqual(self.out["badgeIds"][3],
                         ["single-protocol", "no-client-subscription"])


class CoresPageSourceTest(unittest.TestCase):
    """源码自查：页面里不许再有 HY2 独占的样式分支。"""

    @classmethod
    def setUpClass(cls):
        cls.src = _read(CORES_PAGE)
        cls.cards = _read(CARDS)

    def test_no_kernel_id_branches_in_card(self):
        for needle in ("c.id === 'hysteria2'", 'c.id === "hysteria2"'):
            self.assertFalse(needle in self.src, f"卡片里不能按内核名分支：{needle}")
        self.assertFalse("parseHy2ClientListen" in self.src,
                         "HY2 专用解析不能再由页面调用（统一走 card.listenRows）")

    def test_status_wording_is_page_level_not_hy2_only(self):
        """「服务状态：…（不需要处理）」这句现在是**页面级口径**（四核通用、只说一次），
        不再是 HY2 那张卡里独占的重复段落。"""
        idx = self.src.find("不需要处理")
        self.assertGreaterEqual(idx, 0, "服务状态的口径说明必须存在（用户要求不要像告警）")
        self.assertEqual(self.src.count("不需要处理"), 1,
                         "这句话只允许出现一次（页面级），不能每张卡各挂一份")
        self.assertLess(idx, self.src.index("cards.map("),
                        "口径说明在四核循环之外，不是某一张卡独占的内容")

    def test_template_uses_the_shared_field_table(self):
        self.assertIn("CORE_CARD_FIELDS", self.src)
        self.assertIn("CORE_CARD_LABELS", self.src)
        self.assertIn("c.badges.map(", self.src, "徽标必须来自 card.badges（数据驱动）")

    def test_single_protocol_badge_is_not_hardcoded(self):
        self.assertFalse("singleProtocol &&" in self.src,
                         "不许在页面里直接判 singleProtocol 画徽标（走 badges）")
        self.assertIn("KERNEL_TRAITS", self.cards, "内核天性表在 coreCards.ts 里")
        self.assertIn("coreBadges", self.cards, "徽标由纯函数算，页面只画")

    def test_lan_block_is_not_hy2_only(self):
        # 局域网接入整块在 map 里（四核共用），不是在某个 if 里
        i = self.src.index("CORE_CARD_LABELS[CORE_CARD_FIELDS[6]]")
        self.assertGreater(i, 0)
        before = self.src[:i]
        self.assertIn("cards.map(", before, "局域网接入必须在四核循环内部")


if __name__ == "__main__":
    unittest.main()
