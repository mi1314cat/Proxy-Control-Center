"""文案整改的验收测试（2026-12-08 用户反馈）。

用户原话：
    「之后的人肯定不知道，他看为什么有终端这个词，感觉很奇怪。」
    「像我们这个外部面板有很多地方都是这样，比如工作区这边，它上面写了个'这个内核'，
      你不感觉很奇怪吗？一般都写 X 内核、M 内核。」

所以这里钉住两条**可自动检查**的硬指标（注释不算）：
  1. 用户可见文案里 `终端 / PTY / navigate / 跳转 / 全程后台` 出现次数 = 0；
  2. 用户可见文案里 `这个内核 / 该内核 / 此内核` 出现次数 = 0；
     四内核显示名必须是 `X 内核 / M 内核 / SB 内核 / HY2 内核`（同一份真源）。

扫描器与 `scripts/check_ui_copy.py` 是同一份实现（交付里让人能自己复跑）。
"""
from __future__ import annotations

import os
import sys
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
        self.assertEqual(vague, {}, "要写具体内核名（X 内核 / M 内核 / SB 内核 / HY2 内核）")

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


class KernelNameTests(unittest.TestCase):
    """四内核显示名唯一真源 + 不许出现第二套叫法。"""

    def test_single_source_of_truth(self):
        with open(os.path.join(WEB, "lib", "coreCards.ts"), encoding="utf-8") as f:
            cards = f.read()
        for short in ("X 内核", "M 内核", "SB 内核", "HY2 内核"):
            self.assertIn(short, cards)

    def test_api_reexports_instead_of_redefining(self):
        with open(os.path.join(WEB, "lib", "api.ts"), encoding="utf-8") as f:
            api = f.read()
        self.assertIn("from './coreCards'", api,
                      "KERNEL_LABEL 必须从 coreCards 取，不能维护第二套")
        self.assertNotIn("xray: 'Xray'", api)

    def test_backend_labels_match_the_frontend(self):
        from pcc import readers
        self.assertEqual(readers.KERNEL_LABEL,
                         {"xray": "X 内核", "mihomo": "M 内核",
                          "sing-box": "SB 内核", "hysteria2": "HY2 内核"})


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
