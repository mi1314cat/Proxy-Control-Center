"""install.sh / proxyctl 菜单的产品级约束（任务 1 文案 + 任务 2 结构）。

四个断言方向：

1. **测试机名不出现在产品里**：install.sh 与 proxyctl 的菜单、usage 里不允许出现
   `RN` / `CC` 这类内部测试机的名字（`仅 <机器名>` 这种写法尤其不能有）。
2. **两套菜单都按本机状态动态生成**：未安装 → `[1] 安装服务端`；已安装 →
   `[1] 进入我的面板`。编号 1..N 连续、0 是退出，`[N]` 格式（不再是 `N.`）。
3. **不再问角色**：菜单/子流程里不允许出现 `[server/client]` 这类手打提示，
   「更新哪个角色 / 卸载哪个角色」两个旧提示必须消失。
4. **「清理旧架构遗留 Agent」从菜单消失，但 CLI 兼容保留**。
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


def _block(sh: str, name: str) -> str:
    """取出 shell 脚本里某个顶层函数的函数体（到下一个顶层函数定义为止）。"""
    start = sh.index("%s() {" % name)
    m = re.search(r"\n([A-Za-z_][A-Za-z0-9_]*)\(\) \{", sh[start + 1:])
    end = start + 1 + m.start() if m else len(sh)
    return sh[start:end]


ITEM_RE = re.compile(r'\[(\d+)\]\$\{C_RESET\} ([^"]+)')


def _items(body: str) -> list[tuple[int, str]]:
    # 0 是退出/返回，不算"菜单项"
    return [(int(n), text) for n, text in ITEM_RE.findall(body) if int(n) != 0]


def _item_map(body: str) -> dict[int, str]:
    out: dict[int, str] = {}
    for n, text in _items(body):
        out.setdefault(n, text)
    return out


class TestNoTestMachineNames(unittest.TestCase):
    """菜单 / usage / 代码注释里不能把测试机名写进产品。"""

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

    def test_absent_menu_uses_role_semantics(self):
        items = _item_map(_block(_read(INSTALL_SH), "render_menu_absent"))
        self.assertIn("安装服务端（Server）", items[1])
        self.assertIn("管理端", items[1])
        self.assertIn("安装客户端（Client）", items[2])
        self.assertIn("被管理端", items[2])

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
    """两种菜单的结构：编号 [N]、连续、0 退出、状态行在菜单前面。"""

    def test_absent_menu_items(self):
        items = _item_map(_block(_read(INSTALL_SH), "render_menu_absent"))
        self.assertEqual(sorted(items), [1, 2, 3, 4], "未安装菜单应为 4 项 + 0 退出")
        self.assertIn("安装服务端（Server）", items[1])
        self.assertIn("安装客户端（Client）", items[2])
        self.assertIn("系统诊断", items[3])
        self.assertIn("系统状态", items[4])

    def test_installed_menu_items(self):
        items = _item_map(_block(_read(INSTALL_SH), "render_menu_installed"))
        self.assertEqual(sorted(items), list(range(1, 10)),
                         "已安装菜单应为 9 项 + 0 退出")
        self.assertIn("进入我的面板", items[1])
        self.assertIn("更新 PCC", items[2])
        self.assertIn("管理内核", items[3])
        self.assertIn("账户与密码", items[4])
        self.assertIn("Web 端口管理", items[5])
        self.assertIn("运行日志", items[6])
        self.assertIn("系统诊断", items[7])
        self.assertIn("卸载", items[8])
        self.assertIn("角色设置", items[9])

    def test_prompt_range_matches_items(self):
        sh = _read(INSTALL_SH)
        # 未安装：4 项 → [0-4]；已安装：9 项 → [0-9]
        self.assertIn("read_choice 4", _block(sh, "menu"))
        self.assertIn("read_choice 9", _block(sh, "menu_installed_loop"))
        self.assertIn("请选择 [0-%s]", _block(sh, "read_choice"))
        # proxyctl 已安装菜单 11 项
        self.assertIn("read_choice 11", _block(_read(PROXYCTL), "menu_installed_loop"))

    def test_menu_starts_with_state_line(self):
        sh = _read(INSTALL_SH)
        for name in ("render_menu_absent", "render_menu_installed", "render_menu_conflict"):
            body = _block(sh, name)
            first = next(line for line in body.splitlines() if "本机状态" in line)
            # 状态行必须在第一个菜单项之前
            self.assertLess(body.index(first), body.index("[1]"))

    def test_installed_menu_state_line_fields(self):
        body = _block(_read(INSTALL_SH), "render_menu_installed")
        for field in ("role_label_of", "role_version", "panel_url", "unit_state_label", "kernel_count"):
            self.assertIn(field, body, "状态行必须包含 %s" % field)

    def test_cleanup_agent_item_is_gone_from_menu(self):
        sh = _read(INSTALL_SH)
        for name in ("render_menu_absent", "render_menu_installed", "menu_absent_action",
                     "menu_installed_loop", "menu"):
            self.assertNotIn("清理旧架构遗留 Agent", _block(sh, name), name)
            self.assertNotIn("cleanup_legacy_agent", _block(sh, name), name)

    def test_uninstall_is_item_8_and_role_settings_follows(self):
        items = _item_map(_block(_read(INSTALL_SH), "render_menu_installed"))
        self.assertEqual(8, [n for n, t in items.items() if "卸载" in t][0])
        self.assertEqual(9, [n for n, t in items.items() if "角色设置" in t][0])

    def test_menu_has_no_rn_cc(self):
        out = subprocess.run(["bash", INSTALL_SH], input="0\n", capture_output=True,
                             text=True, timeout=60, env={**os.environ, "NO_COLOR": "1"}).stdout
        self.assertEqual(re.findall(r"\bRN\b", out), [])
        self.assertEqual(re.findall(r"\bCC\b", out), [])


class TestRoleIsNeverAskedAgain(unittest.TestCase):
    """任务 1：更新/卸载/端口/账户/诊断里不再手打 [server/client]。"""

    def test_no_manual_role_prompts_in_install_sh(self):
        sh = _read(INSTALL_SH)
        for needle in ("更新哪个角色", "卸载哪个角色", "[server/client]", "server/client]:"):
            self.assertNotIn(needle, sh, "install.sh 里仍有手打角色的提示：%s" % needle)

    def test_no_manual_role_prompts_in_proxyctl(self):
        tool = _read(PROXYCTL)
        for needle in ("更新哪个角色", "卸载哪个角色", "[server/client]"):
            self.assertNotIn(needle, tool, "proxyctl 里仍有手打角色的提示：%s" % needle)

    def test_subflows_print_operating_role_header(self):
        sh = _read(INSTALL_SH)
        self.assertIn("正在操作", sh)
        for name in ("update_role", "uninstall_role"):
            self.assertIn("op_title", _block(sh, name),
                          "%s 的标题行必须显示「正在操作：<角色>」" % name)

    def test_role_flag_still_supported(self):
        proc = subprocess.run(["bash", INSTALL_SH, "--help"], capture_output=True,
                              text=True, timeout=30)
        self.assertIn("--role server|client", proc.stdout)
        # --role 缺省时用检测值：usage 里要写清楚
        self.assertIn("缺省时用检测值", proc.stdout)


class TestCleanupAgentCliRetained(unittest.TestCase):
    """菜单移除，CLI 保留（老机器还有 pcc-agent 残留要清）。"""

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
