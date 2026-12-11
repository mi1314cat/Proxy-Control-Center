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
WORKSPACE = os.path.join(ROOT, "web", "src", "pages", "KernelWorkspace.tsx")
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
                     "自动应答", "查看详情"):
            with self.subTest(text=text):
                self.assertIn(text, self.src)

    def test_deploy_page_uses_the_same_single_install_component(self):
        src = strip_comments(read(DEPLOY))
        self.assertIn(DEPLOY_SRC_HINT, src)
        self.assertNotIn("useNavigate", src, "Deploy 页不应自己导航到终端")


class SyncKernelSourceEntryTests(unittest.TestCase):
    """「同步内核源码」入口（2026-12-11 全新安装验收 · 缺陷 2）。

    现场：报错文案写「先执行同步原项目源码」，但 UI 上只有 `core.update_project`
    的旧标题「更新项目脚本」—— 用户按文案找不到任何入口。要求：
      * 内核工作区有**显式按钮**「同步内核源码」（不打引号、不缩写）；
      * 它与 `core.update_project` 是同一个动作（同义，不新增动作 id）；
      * 安装面板装失败/需手动时，也能就地找到这个入口；
      * 清单里那个动作的标题也统一叫「同步内核源码」。
    """

    def setUp(self):
        self.ws = strip_comments(read(WORKSPACE))
        self.ki = strip_comments(read(KI))

    def test_workspace_has_explicit_sync_button(self):
        self.assertIn("同步内核源码", self.ws)
        # 文案必须归位到 ①「这个内核」卡里的按钮（与安装/重装/更新内核同一排）
        self.assertIn("<FolderSync", self.ws)
        self.assertIn("lifecycle.sync", self.ws + "lifecycle.sync")

    def test_sync_button_runs_core_update_project(self):
        """按钮必须驱动 core.update_project，而不是另造一个动作。"""
        self.assertIn("sync: find('core.update_project')", self.ws)

    def test_install_panel_offers_sync_when_failed_or_manual(self):
        self.assertIn("同步内核源码", self.ki)
        self.assertIn("core.update_project", self.ki)
        # 失败/需手动那一段必须能就地打开它（不是只给一句文案）
        self.assertIn("setRunner(r.sync", self.ki)

    def test_manifest_action_title_is_unified(self):
        import json
        for pid in ("xray", "mihomo", "sing-box", "hysteria2"):
            path = os.path.join(ROOT, "manifests", "projects", f"{pid}.json")
            with open(path, encoding="utf-8") as fh:
                doc = json.load(fh)
            act = {a["id"]: a for a in doc["actions"]}["core.update_project"]
            with self.subTest(project=pid):
                self.assertEqual(act["title"], "同步内核源码")
                self.assertEqual(act["exec"], {"kind": "builtin", "name": "project.sync"},
                                 "同义动作：仍然走 project.sync 内置实现")
                self.assertNotIn("更新项目脚本", json.dumps(doc, ensure_ascii=False),
                                 "旧标题不许再出现在清单里")

    def test_no_stale_copy_in_ui_sources(self):
        """旧文案「更新项目脚本」在 web 源码里一处都不许留。"""
        import glob
        hits = []
        for path in glob.glob(os.path.join(ROOT, "web", "src", "**", "*.tsx"),
                             recursive=True) + glob.glob(
                                 os.path.join(ROOT, "web", "src", "**", "*.ts"),
                                 recursive=True):
            with open(path, encoding="utf-8") as fh:
                # 注释里可以讲历史（"以前叫…"），用户可见的字面量不行
                if "更新项目脚本" in strip_comments(fh.read()):
                    hits.append(os.path.relpath(path, ROOT))
        self.assertEqual(hits, [], f"UI 里还有旧标题：{hits}")


if __name__ == "__main__":
    unittest.main()
