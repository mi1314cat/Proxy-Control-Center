"""install.sh 菜单 / 文案的产品级约束（任务 1 + 任务 2）。

三个断言方向：

1. **测试机名不出现在产品里**：install.sh 与 proxyctl 的菜单、usage 里不允许出现
   `RN` / `CC` 这类内部测试机的名字（`仅 <机器名>` 这种写法尤其不能有）。
2. **菜单项数量与编号连续**：实际跑一次 `bash install.sh`（只到菜单、输入 0 退出），
   解析打印出来的编号必须是 1..N 连续、0 是退出，且 N 与源码里的项数一致。
3. **「清理旧架构遗留 Agent」从菜单消失，但 CLI 兼容保留**：菜单里既没有这一项也没有
   对应分支；`--mode cleanup-agent` 仍然可用（老机器还需要清理路径），并在 usage 里
   标注为「兼容保留」。
"""

from __future__ import annotations

import os
import re
import subprocess
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
INSTALL_SH = os.path.join(ROOT, "install.sh")
PROXYCTL = os.path.join(ROOT, "proxyctl")


def _read(path: str) -> str:
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def _menu_body(sh: str) -> str:
    """取出 install.sh 里 menu() 的函数体（到下一个顶层函数定义为止）。"""
    start = sh.index("menu() {")
    end = sh.index("\nusage() {", start)
    return sh[start:end]


def _menu_items(body: str) -> list[str]:
    return re.findall(r'^    say "  (\d+)\. (.+)"$', body, re.M)


class TestNoTestMachineNames(unittest.TestCase):
    """任务 1：菜单 / usage / 代码注释里不能把测试机名写进产品。"""

    def test_install_sh_has_no_rn_cc_tokens(self):
        sh = _read(INSTALL_SH)
        self.assertEqual(re.findall(r"\bRN\b", sh), [], "install.sh 里仍出现测试机名 RN")
        self.assertEqual(re.findall(r"\bCC\b", sh), [], "install.sh 里仍出现测试机名 CC")

    def test_proxyctl_has_no_rn_cc_tokens(self):
        tool = _read(PROXYCTL)
        self.assertEqual(re.findall(r"\bRN\b", tool), [], "proxyctl 里仍出现测试机名 RN")
        self.assertEqual(re.findall(r"\bCC\b", tool), [], "proxyctl 里仍出现测试机名 CC")

    def test_no_only_rn_or_only_cc_wording(self):
        for path in (INSTALL_SH, PROXYCTL, os.path.join(ROOT, "README.md")):
            text = _read(path)
            # 拆开拼，避免测试文件自己把这两个短语留在仓库里
            self.assertNotIn("仅 " + "RN", text, path)
            self.assertNotIn("仅 " + "CC", text, path)

    def test_menu_uses_role_semantics(self):
        items = dict(_menu_items(_menu_body(_read(INSTALL_SH))))
        self.assertIn("安装服务端（Server）", items["1"])
        self.assertIn("管理端", items["1"])
        self.assertIn("服务器上", items["1"])
        self.assertIn("安装客户端（Client）", items["2"])
        self.assertIn("被管理端", items["2"])
        self.assertIn("客户端机器上", items["2"])

    def test_proxyctl_menu_uses_role_semantics(self):
        tool = _read(PROXYCTL)
        self.assertIn("安装服务端（Server）", tool)
        self.assertIn("安装客户端（Client）", tool)
        self.assertNotIn("Server，仅", tool)
        self.assertNotIn("Client，仅", tool)

    def test_usage_text_is_generic(self):
        proc = subprocess.run(["bash", INSTALL_SH, "--help"],
                              capture_output=True, text=True, timeout=30)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("安装服务端（Server，管理端）", proc.stdout)
        self.assertIn("安装客户端（Client，被管理端）", proc.stdout)
        self.assertEqual(re.findall(r"\bRN\b", proc.stdout), [])
        self.assertEqual(re.findall(r"\bCC\b", proc.stdout), [])


class TestMenuStructure(unittest.TestCase):
    """任务 2：菜单项数量、编号连续、没有「清理旧架构遗留 Agent」。"""

    def _run_menu(self) -> str:
        """真跑一次菜单：只打印 + 输入 0 退出，不触发任何安装动作。"""
        proc = subprocess.run(["bash", INSTALL_SH], input="0\n",
                              capture_output=True, text=True, timeout=60,
                              env={**os.environ, "NO_COLOR": "1"})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return proc.stdout

    def test_menu_numbers_are_contiguous_from_one(self):
        out = self._run_menu()
        nums = [int(n) for n in re.findall(r"^\s+(\d+)\.\s", out, re.M)]
        self.assertIn(0, nums, "菜单缺少 0. 退出")
        quit_nums = [n for n in nums if n == 0]
        self.assertEqual(quit_nums, [0])
        items = [n for n in nums if n != 0]
        self.assertEqual(items, list(range(1, len(items) + 1)),
                         f"菜单编号不连续: {items}")

    def test_menu_item_count_matches_source(self):
        out = self._run_menu()
        func_nums = [int(n) for n, _ in _menu_items(_menu_body(_read(INSTALL_SH)))]
        out_nums = [int(n) for n in re.findall(r"^\s+(\d+)\.\s", out, re.M)]
        out_nums = [n for n in out_nums if n != 0]
        self.assertEqual(out_nums, func_nums, "菜单打印与源码项数不一致")
        self.assertEqual(len(func_nums), 9, f"菜单项应为 9 项，实际 {len(func_nums)}")

    def test_menu_prompt_range_matches_items(self):
        body = _menu_body(_read(INSTALL_SH))
        n = len(_menu_items(body))
        self.assertIn(f"请选择 [0-{n}]: ", body)

    def test_cleanup_agent_item_is_gone_from_menu(self):
        out = self._run_menu()
        self.assertNotIn("清理旧架构遗留 Agent", out)
        body = _menu_body(_read(INSTALL_SH))
        self.assertNotIn("清理旧架构遗留 Agent", body)
        self.assertNotIn("cleanup_legacy_agent", body)
        # 也不允许留空号（例如跳过 9 直接 10）
        nums = [int(x) for x in re.findall(r"^\s+(\d+)\.\s", out, re.M)]
        self.assertNotIn(10, nums)

    def test_uninstall_is_last_item(self):
        items = dict(_menu_items(_menu_body(_read(INSTALL_SH))))
        last = items[str(len(items))]
        self.assertIn("卸载", last)

    def test_menu_has_no_rn_cc(self):
        m = re.search(r"^    say \"  \d+\. (.+)\"$", _menu_body(_read(INSTALL_SH)), re.M)
        self.assertIsNotNone(m)
        out = self._run_menu()
        self.assertEqual(re.findall(r"\bRN\b", out), [])
        self.assertEqual(re.findall(r"\bCC\b", out), [])


class TestCleanupAgentCliRetained(unittest.TestCase):
    """任务 2 的取舍：菜单移除，CLI 保留（老机器还有 pcc-agent 残留要清）。"""

    def test_mode_case_still_handles_cleanup_agent(self):
        sh = _read(INSTALL_SH)
        self.assertIn("cleanup-agent) cleanup_legacy_agent ;;", sh)

    def test_cleanup_function_still_defined(self):
        sh = _read(INSTALL_SH)
        self.assertIn("cleanup_legacy_agent() {", sh)
        # 只处理旧架构的单元与目录，不碰新角色的路径
        self.assertIn("pcc-agent.service", sh)
        self.assertIn("AGENT_PREFIX", sh)

    def test_usage_documents_cli_as_compat(self):
        proc = subprocess.run(["bash", INSTALL_SH, "--help"],
                              capture_output=True, text=True, timeout=30)
        self.assertIn("cleanup-agent", proc.stdout)
        self.assertIn("兼容保留", proc.stdout)
        self.assertIn("已从菜单移除", proc.stdout)

    def test_legacy_agent_modes_still_rejected_with_hint(self):
        sh = _read(INSTALL_SH)
        self.assertIn("旧架构模式", sh)


class TestInstallShSyntax(unittest.TestCase):
    def test_bash_syntax(self):
        proc = subprocess.run(["bash", "-n", INSTALL_SH],
                              capture_output=True, text=True, timeout=30)
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_proxyctl_syntax(self):
        proc = subprocess.run(["bash", "-n", PROXYCTL],
                              capture_output=True, text=True, timeout=30)
        self.assertEqual(proc.returncode, 0, proc.stderr)


WEB = os.path.join(ROOT, "web")
WEB_SRC = os.path.join(WEB, "src")
WEB_DIST = os.path.join(WEB, "dist")


class TestWebUiHasNoTestMachineNames(unittest.TestCase):
    """Web 界面上也不能出现测试机名（与 install.sh / proxyctl 同一条产品约束）。

    `TestNoTestMachineNames` 只守了 install.sh / proxyctl / README；Web 界面是
    用户真正盯着看的那一层，同样不许把内部机器写进去。

    两个方向：

    1. **构建产物**（`web/dist`）：不许有 `RN` / `CC` 整词。dist 是浏览器实际加载的
       东西，而 esbuild 会把 `//`、`/* */`、`{/* */}` 全删掉 —— 所以在 dist 里命中就
       说明它写在**用户能看见的文案**里（注释里的缩写留在源码里不受这条约束）。
    2. **源码里的示例值**：`RN-HK` / `RN 主力` 这类直接渲染进 input placeholder 的
       字符串必须是通用占位（`server-a` / `主用线路`）。
    """

    def _dist_files(self) -> list[str]:
        if not os.path.isdir(WEB_DIST):
            self.skipTest("web/dist 不存在（未构建过），跳过产物文案检查")
        found = []
        for dirpath, _dirs, files in os.walk(WEB_DIST):
            for name in files:
                if name.endswith((".js", ".html")):
                    found.append(os.path.join(dirpath, name))
        if not found:
            self.skipTest("web/dist 里没有 .js/.html 产物")
        return sorted(found)

    def test_dist_bundles_have_no_rn_cc_tokens(self):
        offenders = []
        for path in self._dist_files():
            text = _read(path)
            for token in ("RN", "CC"):
                for m in re.finditer(rf"\b{token}\b", text):
                    lo, hi = max(0, m.start() - 30), min(len(text), m.end() + 30)
                    offenders.append(
                        f"{os.path.relpath(path, ROOT)}: …{text[lo:hi]}…")
        self.assertEqual(offenders, [], "Web 界面文案里仍有测试机名：\n" + "\n".join(offenders))

    def test_source_examples_use_generic_placeholders(self):
        # 拆开拼，避免测试文件自己把旧示例值留在仓库里
        old_examples = ("RN" + "-HK", "RN" + " 主力")
        for rel in ("ClientSubPanel.tsx", "Subscription.tsx"):
            path = os.path.join(WEB_SRC, "pages", rel)
            text = _read(path)
            for phrase in old_examples:
                self.assertNotIn(phrase, text, f"{rel} 里仍用内部机器名当示例值")
        self.assertIn('placeholder="server-a"',
                      _read(os.path.join(WEB_SRC, "pages", "ClientSubPanel.tsx")))
        self.assertIn('placeholder="主用线路"',
                      _read(os.path.join(WEB_SRC, "pages", "Subscription.tsx")))


if __name__ == "__main__":
    unittest.main()
