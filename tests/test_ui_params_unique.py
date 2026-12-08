"""部署页「参数区只有一块」与设置页「同一项只出现一次」的护栏。

用户原话（2026-12-08）：
    「设置参数怎么上面有一个，下面也有一个？上面和下面有一些冲突，不知道是怎么设计的。」
    「为什么会出现两个地方？你是这边有什么特殊的设置？还是单纯忘记给下面那个删除了？」

于是钉住两条：
  1. 部署页上**带参数的提交区域恰好 1 个**（`NodeRunPanel`），旧的「部署参数」卡
     （基础端口 / 服务器标识 / 证书 + dry-run 计划 + 确认执行）必须消失；
  2. 设置页的同一个设置项只渲染一次：可编辑的那一份是唯一真源，
     只读展示必须用**同一个生效值**（不能一个读 DB、一个读环境变量）。
"""
from __future__ import annotations

import os
import re
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))
WEB = os.path.join(ROOT, "web", "src")


def _read(*parts: str) -> str:
    with open(os.path.join(WEB, *parts), encoding="utf-8") as fh:
        return fh.read()


def _strip_comments(text: str) -> str:
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    return re.sub(r"(?m)^\s*//.*$", "", text)


class DeploySingleParamBlockTests(unittest.TestCase):
    """部署页：安装 → 建节点 → 只读状态，参数区只有一块。"""

    def setUp(self):
        self.src = _read("pages", "Deploy.tsx")
        self.code = _strip_comments(self.src)

    def test_exactly_one_param_panel(self):
        self.assertEqual(self.code.count("<NodeRunPanel"), 1)
        self.assertEqual(self.code.count("<KernelInstallPanel"), 1)

    def test_old_deploy_params_are_gone(self):
        for gone in ("部署参数", "基础端口", "服务器标识（节点名前缀）",
                     "生成部署计划", "确认执行", "/api/deploy/plan", "/api/deploy/run"):
            with self.subTest(gone=gone):
                self.assertNotIn(gone, self.code)

    def test_order_install_then_nodes_then_readonly(self):
        i_install = self.code.index("<KernelInstallPanel")
        i_nodes = self.code.index("<NodeRunPanel")
        i_status = self.code.index("原生入口状态")
        self.assertLess(i_install, i_nodes)
        self.assertLess(i_nodes, i_status)

    def test_readonly_block_has_no_form_controls(self):
        """③ 只能是只读状态：不许再有 checkbox / select / input 喂参数。"""
        tail = self.code[self.code.index("原生入口状态"):]
        for control in ("<input", "<select", "<textarea"):
            self.assertNotIn(control, tail)

    def test_node_form_owns_the_only_submit_call(self):
        """带参数的提交发生在 NodeRunPanel 里，且它是唯一一处 POST 建节点。"""
        nodes = _read("components", "NodeRun.tsx")
        self.assertIn("/api/nodes/run", nodes)
        self.assertEqual(self.code.count("/api/nodes/run"), 0,
                         "部署页本身不该自己 POST 建节点参数")


class SettingsUniquenessTests(unittest.TestCase):
    """设置页：同一项只有一个可编辑入口，只读区显示的是同一个生效值。"""

    def setUp(self):
        self.src = _read("pages", "Settings.tsx")
        self.code = _strip_comments(self.src)

    def test_public_url_is_editable_once(self):
        # 「对外地址」只允许有一个输入框（SiteCard）
        self.assertEqual(self.code.count('<Field label="对外地址"'), 1)
        self.assertEqual(self.code.count("value={publicUrl}"), 1)

    def test_readonly_row_says_effective_value(self):
        self.assertIn("对外地址（生效值）", self.code)
        self.assertIn("PUBLIC_URL_SOURCE", self.code)

    def test_duplicate_setting_keys(self):
        """把每个 `<Field label="X"` 的标签收集起来，同一页不许重复。"""
        labels = re.findall(r'<Field label="([^"]+)"', self.code)
        dupes = {x for x in labels if labels.count(x) > 1}
        self.assertEqual(dupes, set(), f"同一设置项渲染了两次：{dupes}")


class EffectivePublicUrlTests(unittest.TestCase):
    """`/api/system` 报的对外地址必须是**生效值**（设置 > 环境变量）。"""

    def test_settings_value_wins_over_env(self):
        import tempfile
        from pcc import api_system, prefs
        from pcc.config import CONFIG
        from pcc.db import Database

        tmp = tempfile.mkdtemp(prefix="pcc-purl-")
        db = Database(os.path.join(tmp, "t.db"))
        try:
            db.init()
            old_env = CONFIG.public_base_url
            CONFIG.public_base_url = "https://env.example:18788"
            self.addCleanup(setattr, CONFIG, "public_base_url", old_env)

            prefs.set_setting(db, prefs.PUBLIC_URL, "")
            self.assertEqual(api_system._effective_public_url(db),
                             ("https://env.example:18788", "env"))

            prefs.set_setting(db, prefs.PUBLIC_URL, "https://db.example:18788")
            self.assertEqual(api_system._effective_public_url(db),
                             ("https://db.example:18788", "settings"))
        finally:
            pass


if __name__ == "__main__":
    unittest.main()
