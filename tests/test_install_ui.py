"""前端源码断言（问题 2）：点「一键安装」**不产生任何前端导航**。

这些断言不跑浏览器：直接把组件源码切成函数体，检查它调用了什么。原因：
  * 用户在验收时明确说「绝对不允许点了就跳到别的内核面板」——这是行为契约，
    不是样式问题，所以用源码级契约钉住最稳；
  * `tsc + vite build` 只能证明类型/打包，证明不了"没有 navigate"。
"""
from __future__ import annotations

import os
import re
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
KI = os.path.join(ROOT, "web", "src", "components", "KernelInstall.tsx")
DEPLOY = os.path.join(ROOT, "web", "src", "pages", "Deploy.tsx")
DEPLOY_SRC_HINT = "KernelInstallPanel"


def read(path: str) -> str:
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def strip_comments(src: str) -> str:
    """去掉 // 与 /* */ 注释：断言只针对代码，别被说明文字里的示例误伤。"""
    src = re.sub(r"/\*.*?\*/", "", src, flags=re.S)
    return re.sub(r"(?m)//.*$", "", src)


def body_of(src: str, name: str) -> str:
    """粗切函数体：从 `const name = ...` 到下一个同缩进的定义。"""
    m = re.search(rf"const {re.escape(name)}\s*=", src)
    if not m:
        raise AssertionError(f"没找到 {name}")
    start = m.start()
    rest = src[start:]
    # 下一个顶格/两空格缩进的定义（const xxx = / useEffect( / 如果 出现）
    nxt = re.search(r"\n  (?:const|useEffect|if \(|useMemo)", rest[10:])
    return rest[: nxt.start() + 10] if nxt else rest


class KernelInstallNoNavigationTests(unittest.TestCase):

    def setUp(self):
        self.src = strip_comments(read(KI))

    def test_install_all_never_navigates(self):
        body = body_of(self.src, "installAll")
        self.assertIn("startInstall(", body)
        self.assertNotIn("navigate(", body, "一键安装绝不允许前端导航")
        self.assertNotIn("openInConsole(", body, "一键安装绝不允许自动打开终端")
        self.assertNotIn("consoleUrl(", body)
        self.assertNotIn("window.location", body)

    def test_single_install_never_navigates(self):
        body = body_of(self.src, "installOne")
        self.assertIn("startInstall(", body)
        self.assertNotIn("navigate(", body)
        self.assertNotIn("openInConsole(", body)
        # 也不能再走 /api/actions + waitTask 的旧路径（那是非交互动作的老实现）
        self.assertNotIn("/api/actions", body)
        self.assertNotIn("waitTask(", body)

    def test_install_uses_background_api_and_polls(self):
        self.assertIn("/api/install/run", self.src)
        self.assertIn("/api/install/runs/", self.src)
        self.assertIn("installRunId", self.src)
        # 进度条/转圈由轮询数据驱动
        self.assertIn("inst.progress", self.src)

    def test_manual_terminal_is_an_explicit_button_only(self):
        # navigate 只允许出现在 openInConsole（手动按钮）与 runUpdate（用户显式点更新）里
        self.assertIn("const openInConsole", self.src)
        self.assertIn("手动安装", self.src)
        self.assertIn("手动", self.src)
        navigate_sites = [m.start() for m in re.finditer(r"\bnavigate\(", self.src)]
        self.assertEqual(len(navigate_sites), 2, navigate_sites)
        for pos in navigate_sites:
            ctx = self.src[max(0, pos - 400):pos]
            self.assertTrue("openInConsole" in ctx or "runUpdate" in ctx,
                            "navigate 只能出现在手动按钮/更新动作里")

    def test_ui_has_progress_failure_and_fragile_markers(self):
        for text in ("未开始", "安装中", "成功", "失败", "重试", "展开日志",
                     "PTY 自动驱动（脆弱）", "查看详情"):
            with self.subTest(text=text):
                self.assertIn(text, self.src)

    def test_deploy_page_uses_the_same_single_install_component(self):
        src = strip_comments(read(DEPLOY))
        self.assertIn(DEPLOY_SRC_HINT, src)
        self.assertNotIn("useNavigate", src, "Deploy 页不应自己导航到终端")


if __name__ == "__main__":
    unittest.main()
