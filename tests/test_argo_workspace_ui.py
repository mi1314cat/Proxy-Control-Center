"""Argo 工作区前端接线（R3-A §1.1 / §1.4 / P3 复验）。

用户痛点 P3 的原话："有个创建节点的按钮，点了没有任何东西还报了个错"。
根因不是按钮坏了，而是 **Argo 套了内核模板**（`KernelWorkspace` 对任何项目都渲染
「添加节点」，而 Argo 根本没有结构化建节点动作 → 同步拒绝并抛
`该项目没有可用的结构化节点创建动作（清单未登记）`）。

所以这份测试盯的是结构，不是文案好看：

  1. `/cores/argo` 走 **ArgoWorkspace**，不再走内核模板；
  2. Argo 页面源码里**没有** `添加节点` / `节点` / `协议` / `分享` 这些内核模板的词；
  3. 四块按固定顺序出现（安装与版本 → 隧道 → 新建 → 挂载与路由）；
  4. 卡片上的按钮**带名字**下发（`initialValues={{name: t.name}}`），不是全局操作；
  5. 所有按钮都在网页里执行：数据全部来自 `/api/argo/*`，`panel.open` 只出现在
     「高级 / 逃生门」里，而且页面里**没有**"去控制台点菜单"这类甩锅文案；
  6. `ActionRunner` 真的按 manifest 的 `advanced` / `show_if` 渲染，并且默认值照常提交。

前端是 .tsx（跑不了 node 直接 import 组件），所以沿用本仓库既有的"扫源码钉结构"口径
（与 `test_hy2_node_ui.py` 同一套）：断言具体接线，不断言"文件里有几个字"。
纯函数的行为另有一份真跑测试（`test_argo_params.py::ParamLogicBehaviourTests`）。
"""
from __future__ import annotations

import os
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WEB = os.path.join(ROOT, "web", "src")


def _read(*parts: str) -> str:
    with open(os.path.join(*parts), encoding="utf-8") as fh:
        return fh.read()


class RoutingTests(unittest.TestCase):
    def setUp(self):
        self.app = _read(WEB, "App.tsx")

    def test_cores_argo_is_its_own_workspace(self):
        self.assertIn("import('./pages/ArgoWorkspace')", self.app)
        self.assertIn('<Route path="/cores/argo" element={<ArgoWorkspace />} />', self.app)
        self.assertIn('<Route path="/cores/:projectId" element={<KernelWorkspace />} />', self.app)

    def test_argo_route_is_declared_before_the_kernel_wildcard(self):
        argo_idx = self.app.index('path="/cores/argo"')
        kernel_idx = self.app.index('path="/cores/:projectId"')
        self.assertLess(argo_idx, kernel_idx,
                        "静态段写在动态段之后会被 :projectId 抢走（可读性 + 保险）")


class ArgoPageSourceTests(unittest.TestCase):
    def setUp(self):
        self.page = _read(WEB, "pages", "ArgoWorkspace.tsx")

    def test_no_kernel_template_vocabulary(self):
        """P3 复验：那四个词是内核模板的残留，Argo 页面一个都不许有。"""
        for word in ("添加节点", "节点", "协议", "分享"):
            self.assertNotIn(word, self.page, f"Argo 页面不许出现「{word}」")

    def test_four_blocks_in_the_fixed_order(self):
        titles = ["安装与版本", "隧道", "新建隧道", "挂载与路由"]
        idx = [self.page.index(f"> {t}</span>") if f"> {t}</span>" in self.page else self.page.index(t)
               for t in titles]
        self.assertEqual(idx, sorted(idx), f"四块顺序被改了：{titles}")
        for t in titles:
            self.assertIn(t, self.page)

    def test_overview_is_one_call_and_routes_health_are_real_endpoints(self):
        self.assertIn("/api/argo/overview", self.page)
        self.assertIn("/api/argo/routes?name=", self.page)
        self.assertIn("/api/argo/health", self.page)

    def test_every_card_button_carries_the_tunnel_name(self):
        for action_id in ("tunnel.stop", "tunnel.restart", "tunnel.sync",
                          "tunnel.rollback", "tunnel.journal"):
            self.assertIn(f"run('{action_id}', {{ name: t.name }}", self.page,
                          f"{action_id} 必须只作用于这一条隧道")
        self.assertIn("name: t.name, mode: t.mode", self.page)

    def test_actions_run_inside_the_web_not_in_a_terminal(self):
        """用户明确说过：不要"去控制台里点菜单"。页面上只允许 ActionRunner 派发。"""
        self.assertIn("<ActionRunner", self.page)
        self.assertIn("onDispatched", self.page)
        self.assertIn("<TaskDrawer", self.page)
        for bad in ("去控制台", "去终端", "请 SSH"):
            self.assertNotIn(bad, self.page)

    def test_panel_open_only_lives_in_the_advanced_escape_hatch(self):
        self.assertEqual(self.page.count("run('panel.open')"), 1)
        idx = self.page.index("run('panel.open')")
        block = self.page[max(0, idx - 1200):idx]
        self.assertIn("逃生门", block, "panel.open 只能放在「高级 / 逃生门」里")

    def test_honest_copy_for_what_argo_cannot_do(self):
        # 删除隧道：argo 当前版本没有 tunnels remove —— 页面必须如实说明
        self.assertIn("当前版本不支持删除隧道", self.page)
        # quick 域名会变 / 过期域名是中性说明
        self.assertIn("quick 域名每次重建都会变", self.page)
        self.assertIn("域名可能已过期", self.page)
        # 人话状态，而不是把 inner 的 inactive 甩给用户
        self.assertIn("'已停止'", self.page)
        self.assertIn("'运行中'", self.page)

    def test_install_block_is_visible_even_when_not_installed(self):
        self.assertIn("这台机器还没有 Argo", self.page)
        self.assertIn("argo.install", self.page)
        self.assertIn("setJournalOpen", self.page)


class ActionRunnerTests(unittest.TestCase):
    """`advanced` 折叠 + `show_if` 联动 + 默认值提交（契约 §1.4）。"""

    def setUp(self):
        self.runner = _read(WEB, "components", "ActionRunner.tsx")
        self.logic = _read(WEB, "lib", "actionParams.ts")

    def test_runner_uses_the_manifest_driven_split(self):
        self.assertIn("splitParams", self.runner)
        self.assertIn("collectParams", self.runner)
        self.assertIn("ParamSpec", self.runner)

    def test_advanced_block_is_collapsed_by_default(self):
        self.assertIn("advanced: true", self.logic)
        self.assertIn("高级参数", self.runner)
        self.assertIn("useState(false)", self.runner)
        self.assertIn("showAdvanced", self.runner)

    def test_defaults_are_submitted_through_collect_params(self):
        self.assertIn("const payload: Record<string, unknown> = collectParams(paramSpec, values)",
                      self.runner)

    def test_show_if_semantics_exist_and_are_documented(self):
        self.assertIn("show_if", self.logic)
        self.assertIn("export function showIfMet", self.logic)
        self.assertIn("全部 AND", self.logic)

    def test_initial_values_let_a_card_scope_an_action(self):
        self.assertIn("initialValues", self.runner)
        self.assertIn("initKey", self.runner)

    def test_logic_module_is_pure_and_react_free(self):
        self.assertNotIn("from 'react'", self.logic)
        self.assertNotIn("useState", self.logic)
        for fn in ("splitParams", "collectParams", "showIfMet", "autoTunnelName", "paramValue"):
            self.assertIn(f"export function {fn}", self.logic)


class KernelWorkspaceUntouchedTests(unittest.TestCase):
    """别的内核仍然走内核模板 —— 不能因为给 Argo 开了新页就把它们一起改掉。"""

    def test_kernel_workspace_still_renders_add_node_for_kernels(self):
        ws = _read(WEB, "pages", "KernelWorkspace.tsx")
        self.assertIn("openNodeCreate", ws)
        self.assertIn("该项目没有可用的结构化节点创建动作（清单未登记）", ws)

    def test_p3_error_message_is_unreachable_from_the_argo_path(self):
        """Argo 页面自己不会拼出那个报错（它没有任何"建节点"入口）。"""
        page = _read(WEB, "pages", "ArgoWorkspace.tsx")
        self.assertNotIn("结构化节点创建动作", page)
        self.assertNotIn("openNodeCreate", page)


if __name__ == "__main__":
    unittest.main()
