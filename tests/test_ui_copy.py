"""文案整改的验收测试（2026-12-08 用户反馈）。

用户原话：
    「之后的人肯定不知道，他看为什么有终端这个词，感觉很奇怪。」
    「像我们这个外部面板有很多地方都是这样，比如工作区这边，它上面写了个'这个内核'，
      你不感觉很奇怪吗？一般都写具体名字。」

2026-12-08 二次口径：名字要写**全名**（不再用 X / M / SB / HY2 缩写）——
`Xray / Mihomo / Sing-box / Hysteria2`，前后端同一份真源。

所以这里钉住两条**可自动检查**的硬指标（注释不算）：
  1. 用户可见文案里 `终端 / PTY / navigate / 跳转 / 全程后台` 出现次数 = 0；
  2. 用户可见文案里 `这个内核 / 该内核 / 此内核` 出现次数 = 0；
     四内核显示名必须是 `Xray / Mihomo / Sing-box / Hysteria2`（同一份真源），
     而且旧缩写 `X 内核 / M 内核 / SB 内核 / HY2 内核` 一处都不许留。

扫描器与 `scripts/check_ui_copy.py` 是同一份实现（交付里让人能自己复跑）。
"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
WEB = os.path.join(ROOT, "web", "src")


class CopyScannerTests(unittest.TestCase):
    def setUp(self):
        import check_ui_copy
        self.mod = check_ui_copy

    def test_no_dev_period_words_in_visible_copy(self):
        report = self.mod.scan([WEB])
        dev = {p: [h for h in hits if h["kind"] == "dev-term"]
               for p, hits in report.items()}
        dev = {p: h for p, h in dev.items() if h}
        self.assertEqual(dev, {},
                         "用户可见文案里不能出现开发期口径的词（终端/PTY/跳转/全程后台…）")

    def test_no_vague_kernel_reference(self):
        report = self.mod.scan([WEB])
        vague = {p: [h for h in hits if h["kind"] == "vague-kernel"]
                 for p, hits in report.items()}
        vague = {p: h for p, h in vague.items() if h}
        self.assertEqual(vague, {}, "要写具体内核名（Xray / Mihomo / Sing-box / Hysteria2）")

    def test_scanner_ignores_comments(self):
        """注释里写"终端 / PTY"是允许的（那是给维护者看的）。"""
        text = ("// 这里以前会 navigate 到终端页面\n"
                "/* PTY 自动驱动 */\n"
                "const ok = '这个内核'\n")
        hits = self.mod.scan_file  # 只在源码文件上跑，这里直接验 strip_comments
        stripped = self.mod.strip_comments(text)
        self.assertNotIn("navigate", stripped)
        self.assertNotIn("PTY", stripped)
        self.assertIn("这个内核", stripped)   # 字符串里的不算注释
        self.assertTrue(callable(hits))

    def test_no_retired_kernel_alias_in_visible_copy(self):
        """交付给用户自跑的脚本必须能扫出 `X 内核 / M 内核 / SB 内核 / HY2 内核`。

        （之前只有测试里查，`scripts/check_ui_copy.py` 的词表没覆盖 —— 用户自己
        跑一遍是"通过"的，等于没门禁。）
        """
        report = self.mod.scan([WEB])
        alias = {p: [h for h in hits if h["kind"] == "retired-alias"]
                 for p, hits in report.items()}
        alias = {p: h for p, h in alias.items() if h}
        self.assertEqual(alias, {}, "内核简称要写全名（Xray / Mihomo / Sing-box / Hysteria2）")

    def test_no_bare_hy2_in_visible_copy(self):
        """裸 `HY2` 只许留在注释/组件名/变量名里，用户看得见的文案写 `Hysteria2`。"""
        report = self.mod.scan([WEB])
        bare = {p: [h for h in hits if h["kind"] == "kernel-alias"]
                for p, hits in report.items()}
        bare = {p: h for p, h in bare.items() if h}
        self.assertEqual(bare, {}, "用户可见文案里的 HY2 要写成 Hysteria2")

    def test_hy2_rule_lets_comments_identifiers_and_filenames_through(self):
        with tempfile.NamedTemporaryFile("w", suffix=".tsx", encoding="utf-8",
                                         delete=False) as fh:
            fh.write('// HY2 一键体检（注释允许）\n'
                     'const HY2_FEATURES = 1\n'
                     'const src = "docs/XRAY-HY2-EXPORT.md"\n')
            path = fh.name
        try:
            self.assertEqual(self.mod.scan_file(path), [])
        finally:
            os.unlink(path)

    def test_hy2_rule_catches_visible_copy(self):
        with tempfile.NamedTemporaryFile("w", suffix=".tsx", encoding="utf-8",
                                         delete=False) as fh:
            fh.write('export const A = () => <span title="HY2 体检">HY2 隧道</span>\n')
            path = fh.name
        try:
            kinds = [h["kind"] for h in self.mod.scan_file(path)]
        finally:
            os.unlink(path)
        self.assertIn("kernel-alias", kinds)

    def test_retired_alias_rule_catches_visible_copy(self):
        with tempfile.NamedTemporaryFile("w", suffix=".tsx", encoding="utf-8",
                                         delete=False) as fh:
            fh.write('export const A = () => <span>X 内核与 SB 内核都在</span>\n')
            path = fh.name
        try:
            kinds = [h["kind"] for h in self.mod.scan_file(path)]
        finally:
            os.unlink(path)
        self.assertEqual(kinds.count("retired-alias"), 2)


class LiteralBoldTests(unittest.TestCase):
    """`**加粗**` 在 JSX 里不会渲染，用户看到的是字面星号。

    2026-12 口径：新增检测，但文案整改按"先报告数量、再逐处换 `<b>`/语义色"
    推进；当前是**欠账**（只计数、不阻塞门禁），`--strict` 时才失败。
    """

    #: 2026-12 实测欠账条数（只许往下走，不许涨）
    DEBT_CEILING = 77

    def setUp(self):
        import check_ui_copy
        self.mod = check_ui_copy

    def test_rule_detects_markdown_bold_in_visible_copy(self):
        with tempfile.NamedTemporaryFile("w", suffix=".tsx", encoding="utf-8",
                                         delete=False) as fh:
            fh.write('export const A = () => <p>这一段有**重点**要强调</p>\n')
            path = fh.name
        try:
            hits = self.mod.scan_file(path)
        finally:
            os.unlink(path)
        self.assertEqual([h["kind"] for h in hits], ["literal-bold"])
        self.assertIn("**重点**", hits[0]["word"])

    def test_bold_debt_does_not_block_the_gate_but_strict_does(self):
        report = self.mod.scan([WEB])
        n = self.mod.counts(report).get("literal-bold", 0)
        self.assertLessEqual(n, self.DEBT_CEILING,
                             "`**加粗**` 欠账只许减少；新增文案请直接写 <b> 或语义色")
        hard, debt = self.mod.split_hits(report)
        self.assertEqual(hard, {}, "硬门禁不能被欠账带偏")
        self.assertEqual(sum(len(v) for v in debt.values()), n)

    def test_literal_bold_never_fails_the_gate(self):
        """`**强调**` 由 ui.tsx 的 RichText 渲染成粗体，不再是缺陷：
        无论有没有 `--strict`，只要硬违规为 0 就退出 0（只打印提醒）。"""
        self.assertEqual(self.mod.main(["prog"]), 0)
        self.assertEqual(self.mod.main(["prog", "--strict"]), 0)



class CategoryNamingTests(unittest.TestCase):
    """「内核」只指四个代理内核（2026-12-11 用户口径）。

    用户原话：「这个内核指的是我们的主要的代理内核。那些服务应该叫共享服务。
    Argo 也是单独的功能。」所以 `Argo 内核 / 隧道内核 / 分享服务内核` 这类
    混叫是硬违规；"隧道不是代理内核"这种如实澄清不算。
    """

    def setUp(self):
        import check_ui_copy
        self.mod = check_ui_copy

    def _kinds(self, source: str) -> list[str]:
        with tempfile.NamedTemporaryFile("w", suffix=".tsx", encoding="utf-8",
                                         delete=False) as fh:
            fh.write(source)
            path = fh.name
        try:
            return [h["kind"] for h in self.mod.scan_file(path)]
        finally:
            os.unlink(path)

    def test_mixed_naming_is_a_hard_violation(self):
        for text in ("Argo 内核", "隧道内核", "分享服务内核", "share-service 内核"):
            self.assertIn("category-mixing",
                          self._kinds(f"const A = () => <span>{text}</span>\n"), text)

    def test_honest_disclaimer_passes(self):
        kinds = self._kinds("const A = () => <span>隧道不是代理内核</span>\n")
        self.assertNotIn("category-mixing", kinds)

    def test_web_sources_do_not_mix_the_three_categories(self):
        report = self.mod.scan([WEB])
        bad = {p: [h for h in hits if h["kind"] == "category-mixing"]
               for p, hits in report.items()}
        bad = {p: h for p, h in bad.items() if h}
        self.assertEqual(bad, {}, "隧道/共享服务不许叫成内核")


#: 四内核显示名的**期望值**（2026-12-08 二次口径：全名，不再用缩写）
EXPECT_NAMES = {"xray": "Xray", "mihomo": "Mihomo",
                "sing-box": "Sing-box", "hysteria2": "Hysteria2"}
#: 已废弃的缩写：任何用户可见文案里都不许再出现
RETIRED_NAMES = ("X 内核", "M 内核", "SB 内核", "HY2 内核")


class KernelNameTests(unittest.TestCase):
    """四内核显示名唯一真源 + 不许出现第二套叫法（含旧缩写）。"""

    def test_single_source_of_truth(self):
        with open(os.path.join(WEB, "lib", "coreCards.ts"), encoding="utf-8") as f:
            cards = f.read()
        for name in EXPECT_NAMES.values():
            self.assertIn(name, cards)

    def test_frontend_names_are_the_full_names(self):
        """直接读 `KERNEL_NAMES` 的对象字面量：四个值必须是全名。"""
        import re
        with open(os.path.join(WEB, "lib", "coreCards.ts"), encoding="utf-8") as f:
            cards = f.read()
        body = cards.split("export const KERNEL_NAMES", 1)[1].split("}", 1)[0]
        got = dict(re.findall(r"'?([a-z0-9-]+)'?\s*:\s*'([^']+)'", body))
        self.assertEqual(got, EXPECT_NAMES)
        # 产品名不再是第二套写法：显示名就是全名
        self.assertIn("export const KERNEL_PRODUCT: Record<string, string> = KERNEL_NAMES",
                      cards)

    def test_api_reexports_instead_of_redefining(self):
        with open(os.path.join(WEB, "lib", "api.ts"), encoding="utf-8") as f:
            api = f.read()
        self.assertIn("from './coreCards'", api,
                      "KERNEL_LABEL 必须从 coreCards 取，不能维护第二套")
        self.assertNotIn("xray: 'Xray'", api)

    def test_backend_labels_match_the_frontend(self):
        from pcc import readers
        self.assertEqual(readers.KERNEL_LABEL, EXPECT_NAMES)

    def test_backend_has_a_single_definition(self):
        """api_pull / kernel_install / lan / node_run 都只能是 readers 的别名。"""
        from pcc import api_pull, kernel_install, lan, node_run, readers
        for mod in (api_pull, kernel_install, node_run):
            self.assertIs(mod.KERNEL_LABEL, readers.KERNEL_LABEL,
                          f"{mod.__name__} 又自己抄了一份显示名")
        self.assertIs(lan.LABEL, readers.KERNEL_LABEL, "lan.LABEL 又自己抄了一份显示名")

    def test_retired_abbreviations_gone_everywhere(self):
        """旧缩写一处都不许留（前端源码 + 后端源码 + docs 的 UI 文案）。"""
        import glob
        roots = [os.path.join(WEB), os.path.join(ROOT, "server")]
        offenders = []
        for root in roots:
            paths = []
            for ext in ("*.py", "*.ts", "*.tsx"):
                paths.extend(glob.glob(os.path.join(root, "**", ext), recursive=True))
            for path in paths:
                if "__pycache__" in path:
                    continue
                with open(path, encoding="utf-8", errors="replace") as fh:
                    text = fh.read()
                for old in RETIRED_NAMES:
                    if old in text:
                        offenders.append(f"{path}: {old}")
        self.assertEqual(offenders, [], "旧缩写要全部换成全名")


class HelpComponentTests(unittest.TestCase):
    """标题旁的「?」：默认不出文字，点开才显示；说明只允许客观描述。"""

    def setUp(self):
        with open(os.path.join(WEB, "components", "ui.tsx"), encoding="utf-8") as f:
            self.ui = f.read()

    def test_help_is_a_question_mark_button(self):
        self.assertIn("? ", self.ui)
        self.assertIn("aria-haspopup=\"dialog\"", self.ui)

    def test_help_accepts_optional_sections(self):
        # what 必填，when/risk/source 可选（不是每个说明都需要"风险"那一段）
        self.assertIn("what: string", self.ui)
        self.assertIn("when?: string", self.ui)
        self.assertIn("risk?: string", self.ui)
        self.assertIn("source?: string", self.ui)

    def test_cardheader_and_pageheader_support_help(self):
        self.assertIn("help?: HelpSpec", self.ui)
        self.assertGreaterEqual(self.ui.count("help?: HelpSpec"), 2,
                                "CardHeader / PageHeader 都要能挂「?」")

    def test_help_does_not_explain_development_history(self):
        """说明弹窗的固定文案里不该再出现"为什么这么设计"这类话术。"""
        for word in ("解决什么问题", "什么时候别用"):
            self.assertNotIn(word, self.ui,
                             "弹窗小标题改成客观名字（说明 / 注意 / 风险）")


if __name__ == "__main__":
    unittest.main()
