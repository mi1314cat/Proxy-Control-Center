"""Web 信息架构与视觉层级的验收断言（2026-12 整改）。

用户原话（本文件的验收口径）：
  * "区域与区域之间、功能与功能之间，这些东西都要很直观"；
  * "Web 端一定要做得好看一点"；
  * "尽量在 Web 端做，减少终端"。

与 `test_workspace_ia.py` 同一套路：页面不能被单测渲染，也不该为此引入 jsdom，
所以断言的是**结构**而不是像素 —— 界面上有没有这个分区、这句标题、这条规则。
钉住的是这次改动的六件事：

  ㈠ 工作区动作列表分三档：日常 / 高级 / 应急（交互式动作进折叠区、排最后）；
  ㈡ 每条动作的副标题由 manifest 的 risk + description 生成，不是逐条手写；
  ㈢ 危险动作（risk high/critical）统一红边按钮，确认仍走既有弹窗；
  ㈣ 部署页「预设（一组）」与「自定义（一个）」分两栏，标题写清区别；
  ㈤ 仪表盘按 状态 / 用量 / 隧道 / 告警 / 活动 分区，空态要说清原因；
  ㈥ 全局统一：LoadingState / BlankState / btn-danger-outline 各只有一份实现。

注意：这些是"文案与结构"门禁，改文案时请同步改这里（或反过来）。
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WEB = os.path.join(ROOT, "web", "src")


def _read(*parts: str) -> str:
    with open(os.path.join(WEB, *parts), encoding="utf-8") as fh:
        return fh.read()


def _css() -> str:
    with open(os.path.join(WEB, "index.css"), encoding="utf-8") as fh:
        return fh.read()


WORKSPACE = os.path.join("pages", "KernelWorkspace.tsx")
NODE_RUN = os.path.join("components", "NodeRun.tsx")
DEPLOY = os.path.join("pages", "Deploy.tsx")
DASHBOARD = os.path.join("pages", "Dashboard.tsx")


# ============================================================ ㈠㈡㈢ 工作区动作列表
class ActionTierTest(unittest.TestCase):
    """动作列表的三档分区：日常 → 高级 → 应急（原生菜单），无交互式的排前面。

    分档与副标题的**真值**在 `lib/actionTiers.ts`（纯函数、node 里可直接跑）；
    这里断言的是"页面确实用它来渲染"，两边一起看才完整。
    """

    def setUp(self):
        self.src = _read(WORKSPACE)
        self.lib = _read(os.path.join("lib", "actionTiers.ts"))

    def test_tier_helper_is_one_implementation(self):
        self.assertIn("export function actionTier(", self.lib)
        self.assertIn("export type ActionTier = 'daily' | 'advanced' | 'emergency'", self.lib)
        # 分档规则只有一处：交互式 → 应急；高/极高风险 → 高级；其余 → 日常
        body = self.lib[self.lib.index("export function actionTier("):]
        body = body[: body.index("\n}")]
        self.assertIn("if (isPty) return 'emergency'", body)
        self.assertIn("'high'", body)
        self.assertIn("'critical'", body)
        self.assertIn("? 'advanced' : 'daily'", body)
        # 页面不许自己再写一份分档逻辑
        self.assertEqual(self.src.count("risk === 'high'"), 1,
                         "页面里只该有 ActionRow 的红边判断，分档必须调 lib")

    def test_three_sections_have_one_naming_source(self):
        self.assertIn("export const TIER_META", self.lib)
        meta = self.lib[self.lib.index("export const TIER_META"):]
        meta = meta[: meta.index("\n}")]
        for label in ("日常", "高级", "应急"):
            self.assertIn(label, meta, f"三档的标题缺：{label}")

    def test_native_list_renders_daily_then_advanced_then_emergency(self):
        native = self.src[self.src.index("function NativeTab("):]
        native = native[: native.index("\n/* ---")]
        # 日常 / 高级 直接铺开，应急收进 <details>（折叠）
        self.assertIn('<TierBlock tier="daily"', native)
        self.assertIn('<TierBlock tier="advanced"', native)
        self.assertIn("<details", native)
        self.assertIn('<TierBlock tier="emergency"', native)
        # 排在最前面的必须是日常：无交互式的动作先出现
        self.assertLess(native.index('tier="daily"'), native.index('tier="advanced"'))
        self.assertLess(native.index('tier="advanced"'), native.index("<details"))
        self.assertLess(native.index("<details"), native.index('tier="emergency"'))

    def test_interactive_actions_are_flagged_for_rows(self):
        """动作行要知道"这一条点了会进内核菜单"：pty 名单经 context 下发。"""
        self.assertIn("const PtyIdsCtx = React.createContext", self.src)
        self.assertIn("<PtyIdsCtx.Provider value={ptySet}>", self.src)
        self.assertIn("const ptySet = useMemo(", self.src)
        self.assertIn("pty.has(action.id)", self.src)

    def test_subtitle_comes_from_manifest_not_from_a_handwritten_table(self):
        """副标题 = risk（会动什么）+ manifest 的 description（具体做什么）。"""
        self.assertIn("export function actionEffect(", self.lib)
        self.assertIn("export const RISK_EFFECT: Record<string, string>", self.lib)
        eff = self.lib[self.lib.index("export function actionEffect("):]
        eff = eff[: eff.index("\n}")]
        self.assertIn("a.description", eff, "副标题必须读 manifest 的 description")
        self.assertIn("a.risk", eff, "副标题必须带上 manifest 的 risk")
        # 动作行必须真的把副标题渲染出来（不是只有 hover 提示）
        row = self.src[self.src.index("function ActionRow("):]
        row = row[: row.index("\n/* ---")]
        self.assertIn("actionEffect(action, isPty)", row)
        self.assertIn("{effect}</div>", row)

    def test_dangerous_actions_share_one_style(self):
        row = self.src[self.src.index("function ActionRow("):]
        row = row[: row.index("\n/* ---")]
        self.assertIn("'btn-danger-outline'", row)
        # 确认弹窗不另造：仍然复用既有实现（源码里只有一份 DangerModal）
        self.assertEqual(self.src.count("function DangerModal("), 1)

    def test_quick_bar_danger_verbs_use_the_same_red_outline(self):
        bar = self.src[self.src.index("function QuickActionBar("):]
        bar = bar[: bar.index("\n/** 危险动作的二次确认")]
        self.assertIn("it.danger ? 'btn-danger-outline btn-sm'", bar)


# ============================================================ ㈣ 部署页两栏
class DeployTwoColumnTest(unittest.TestCase):
    """预设（一键建一组）与自定义（按字段建一个）分栏，标题写清区别。"""

    def setUp(self):
        self.src = _read(NODE_RUN)

    def test_two_columns_with_explicit_titles(self):
        self.assertIn("预设（一键）：一次建一组", self.src)
        self.assertIn("自定义：按字段建一个", self.src)
        self.assertIn("xl:grid-cols-2", self.src)

    def test_preset_is_left_and_custom_is_right(self):
        i_preset = self.src.index("预设（一键）：一次建一组")
        i_custom = self.src.index("自定义：按字段建一个")
        self.assertLess(i_preset, i_custom, "预设要在左、自定义在右")

    def test_custom_form_is_no_longer_hidden_behind_a_toggle(self):
        # 分栏之后右栏直接可填：不再有「展开 / 收起」的开关状态
        self.assertNotIn("customOpen", self.src)

    def test_deploy_page_has_ordered_step_sections(self):
        src = _read(DEPLOY)
        for step in ("① 装内核", "② 建节点", "③ 原生入口是否就绪"):
            self.assertIn(step, src, f"部署页缺步骤标题：{step}")
        self.assertLess(src.index("① 装内核"), src.index("② 建节点"))
        self.assertLess(src.index("② 建节点"), src.index("③ 原生入口是否就绪"))
        # 三步的顺序仍然是"装内核 → 建节点 → 只读状态"
        self.assertLess(src.index("<KernelInstallPanel"), src.index("<NodeRunPanel"))


# ============================================================ ㈤ 仪表盘分区
class DashboardSectionsTest(unittest.TestCase):
    """仪表盘五段：状态 / 用量 / 隧道 / 告警 / 活动，顺序固定、间距统一。"""

    def setUp(self):
        self.src = _read(DASHBOARD)

    def test_sections_in_order(self):
        order = ["状态", "用量", "隧道", "告警", "活动"]
        idx = []
        for name in order:
            marker = f"\n          {name}\n"
            self.assertIn(marker, self.src, f"仪表盘缺分区：{name}")
            idx.append(self.src.index(marker))
        self.assertEqual(idx, sorted(idx), "分区顺序必须是 状态 → 用量 → 隧道 → 告警 → 活动")

    def test_sections_use_one_header_component(self):
        # 统一卡片 header：五段都用 SectionTitle，不再手写 <h2>
        self.assertGreaterEqual(self.src.count("<SectionTitle"), 5)
        self.assertNotIn("<h2>内核状态</h2>", self.src)
        self.assertNotIn("<h2>快捷操作</h2>", self.src)

    def test_empty_states_say_why(self):
        """空态必须给原因，不是一句"暂无数据"。"""
        self.assertIn("export function BlankState", _read("components", "ui.tsx"))
        self.assertIn("<BlankState", self.src)
        self.assertIn("没有需要处理的告警", self.src)
        self.assertIn("还没有操作记录", self.src)
        self.assertIn("最近一次采集没有发现异常", self.src)
        # 不再用裸的一句"一切正常"占位
        self.assertNotIn(">一切正常<", self.src)

    def test_uninstalled_kernel_says_what_to_do(self):
        self.assertIn("这台机器没有安装它", self.src)
        self.assertIn("未安装，进「内核管理」可安装", self.src)

    def test_secondary_entries_are_folded_into_more(self):
        """同一功能只留一个主入口：其余入口收进「更多入口」折叠区。"""
        self.assertIn("更多入口", self.src)
        self.assertIn("<details", self.src)
        more = self.src[self.src.index("更多入口"):]
        for entry in ("/deploy", "/cores", "/subscription", "/console"):
            self.assertIn(entry, more, f"次要入口必须收在「更多入口」里：{entry}")

    def test_tunnel_has_only_one_console_entry(self):
        """隧道卡里"去控制台"只留一处（原来卡头、卡尾各一个）。"""
        tunnel = self.src[self.src.index("function TunnelCard("):]
        tunnel = tunnel[: tunnel.index("\n/* ---")]
        self.assertEqual(tunnel.count("consoleUrl("), 0,
                         "隧道卡里不该再有第二个控制台入口（分区标题已有一个）")
        self.assertNotIn("打开 Argo 原生面板", tunnel)


# ============================================================ ㈥ 全局统一
class GlobalPrimitivesTest(unittest.TestCase):
    """加载态 / 空态 / 危险按钮各只有一份实现，页面统一引用。"""

    def test_loading_state_is_one_component(self):
        ui = _read("components", "ui.tsx")
        self.assertIn("export function LoadingState(", ui)
        self.assertIn("export function BlankState(", ui)
        self.assertIn(".btn-danger-outline", _css(), "危险动作的统一样式要在设计系统里")

    def test_pages_use_the_shared_loading_state(self):
        for rel in (DEPLOY, DASHBOARD,
                    os.path.join("pages", "Operations.tsx"),
                    os.path.join("pages", "Sharing.tsx"),
                    os.path.join("pages", "Security.tsx"),
                    os.path.join("pages", "Subscription.tsx")):
            with self.subTest(page=rel):
                src = _read(rel)
                self.assertIn("LoadingState", src, f"{rel} 还在手写加载态")
                self.assertNotIn("'加载中…'", src, f"{rel} 还把加载中混进空态标题")

    def test_button_hierarchy_is_three_levels(self):
        for cls in (".btn-primary", ".btn-outline", ".btn-danger", ".btn-danger-outline"):
            self.assertIn(cls, _css(), f"按钮层级缺：{cls}")


# ============================================================ 真值测试（node 直跑纯函数）
NODE = shutil.which("node")
ACTION_TIERS = os.path.join(WEB, "lib", "actionTiers.ts")
MANIFESTS = os.path.join(ROOT, "manifests", "projects")


def _run_ts(module_path: str, body: str):
    """在 node 里 import 一个 .ts 模块并跑一段表达式，返回它 JSON 化的结果。"""
    driver = (
        "import { pathToFileURL } from 'node:url'\n"
        "import { readFileSync, readdirSync } from 'node:fs'\n"
        "const m = await import(pathToFileURL(process.argv[2]).href)\n"
        "const manifests = process.argv[3]\n"
        "const read = (f) => JSON.parse(readFileSync(f, 'utf8'))\n"
        "const all = readdirSync(manifests).filter((f) => f.endsWith('.json'))"
        ".map((f) => ({ file: f, doc: read(manifests + '/' + f) }))\n"
        "const out = (() => {\n" + body + "\n})()\n"
        "console.log(JSON.stringify(out))\n"
    )
    with tempfile.TemporaryDirectory(prefix="pcc-tiers-") as tmp:
        path = os.path.join(tmp, "driver.mjs")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(driver)
        proc = subprocess.run([NODE, path, module_path, MANIFESTS],
                              capture_output=True, text=True, timeout=90)
    if proc.returncode != 0:
        raise AssertionError(f"node 跑不动 actionTiers.ts：{proc.stderr[-800:]}")
    return json.loads(proc.stdout)


@unittest.skipUnless(NODE, "本机没有 node，跳过纯函数真值测试")
class ActionTiersTruthTest(unittest.TestCase):
    """用**真实的 manifest** 过一遍分档与副标题：文案不能让开发期词汇漏到界面上。"""

    @classmethod
    def setUpClass(cls):
        cls.rows = _run_ts(ACTION_TIERS, """
const rows = []
for (const { file, doc } of all) {
  for (const a of (doc.actions || [])) {
    rows.push({
      file, id: a.id, risk: a.risk,
      tier: m.actionTier(a, false),
      tierPty: m.actionTier(a, true),
      effect: m.actionEffect(a, false),
      effectPty: m.actionEffect(a, true),
      hasDesc: !!String(a.description || '').trim(),
    })
  }
}
return rows
""")

    def test_every_action_gets_a_tier(self):
        self.assertTrue(self.rows, "manifest 里一个动作都没读到，测试等于空转")
        for r in self.rows:
            self.assertIn(r["tier"], ("daily", "advanced", "emergency"), r)
            self.assertEqual(r["tierPty"], "emergency",
                             f"{r['file']}/{r['id']}：交互式动作必须进应急档")

    def test_tier_follows_risk_exactly(self):
        for r in self.rows:
            want = "advanced" if r["risk"] in ("high", "critical") else "daily"
            self.assertEqual(r["tier"], want, f"{r['file']}/{r['id']} 分档与 risk 不一致")

    def test_effect_never_leaks_dev_words_or_markdown(self):
        """用户可见的副标题里不许出现 终端 / PTY / **加粗**（这些是开发期口径）。"""
        bad = ("终端", "PTY", "navigate", "跳转", "**")
        for r in self.rows:
            for key in ("effect", "effectPty"):
                text = r[key]
                self.assertTrue(text, f"{r['file']}/{r['id']}：{key} 为空")
                for word in bad:
                    self.assertNotIn(word, text,
                                     f"{r['file']}/{r['id']} 的副标题漏出 {word}：{text}")

    def test_effect_is_short_enough_for_a_list_row(self):
        for r in self.rows:
            self.assertLessEqual(len(r["effect"]), 100,
                                 f"{r['file']}/{r['id']} 副标题太长：{r['effect']}")
            self.assertLessEqual(len(r["effectPty"]), 110,
                                 f"{r['file']}/{r['id']} 交互式副标题太长")

    def test_effect_states_the_risk_and_the_manifest_description(self):
        """副标题两段：risk 的后果 + 清单里的 description（后者可能被截断）。"""
        for r in self.rows:
            if not r["hasDesc"]:
                continue
            self.assertIn("风险", r["effect"],
                          f"{r['file']}/{r['id']} 副标题没写风险口径：{r['effect']}")


class ClampSentenceTest(unittest.TestCase):
    """截断规则：第一句优先，超长才截，且留省略号。"""

    @classmethod
    def setUpClass(cls):
        if not NODE:
            raise unittest.SkipTest("本机没有 node")
        cls.data = _run_ts(ACTION_TIERS, """
return {
  short: m.clampSentence('短句。'),
  long: m.clampSentence('一'.repeat(120)),
  sentence: m.clampSentence('第一句到此结束。第二句不该出现。'),
  fixed: m.userFacingText('在终端里逐项回答，**不会**改 PCC。'),
}
""")

    def test_short_sentence_is_untouched(self):
        self.assertEqual(self.data["short"], "短句。")

    def test_long_sentence_is_cut_with_ellipsis(self):
        self.assertLessEqual(len(self.data["long"]), 66)
        self.assertTrue(self.data["long"].endswith("…"))

    def test_first_sentence_wins(self):
        self.assertEqual(self.data["sentence"], "第一句到此结束。")

    def test_dev_words_are_neutralised(self):
        fixed = self.data["fixed"]
        self.assertNotIn("终端", fixed)
        self.assertNotIn("**", fixed)
        self.assertIn("内核菜单里", fixed)


if __name__ == "__main__":
    unittest.main()
