"""内核工作区的信息架构（IA）测试：安装语义三分、常用操作条、高级 Tab、按钮去重。

用户反馈原话（这是本文件的验收口径）：

  1. "你那上面显示的**安装更新**，我无法分别是安装的是**我的那个项目**的东西，
     还是安装这个**内核**。"
     → 工作区必须分成三个各有标题、各有"这会动什么"的区块：
       ① 这个内核 / ② 内核工具(kctl) / ③ PCC 自身。
  2. "希望做出一些**精准化**的东西：简单的操作放上面，**精细化的操作专门找一个
     高级设置界面**。"
     → 顶部有常用操作条；精细项收进「高级」Tab，且**默认不选中**。
  3. "上面有很多按钮，有些**重复**，需要优化。比如**更新内核**这个按钮我好像没找到。"
     → 服务动词只在操作条出现一次；「更新内核」有名字、有位置、有明确文案。

这些都是**源码级**断言（页面不能被单测渲染，也不该为此引入 jsdom）：
断言的是"界面上有没有这句话/这个按钮/这条去重规则"，不是像素。
"""
from __future__ import annotations

import os
import re
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WEB = os.path.join(ROOT, "web", "src")
CJK = re.compile(r"[\u4e00-\u9fff]")


def _read(*parts: str) -> str:
    with open(os.path.join(*parts), encoding="utf-8") as fh:
        return fh.read()


#: 段落分隔注释（`\n/* -----`）。JSX 注释是 `{/* -----`，所以带换行前缀才不会截错。
SECTION = "\n/* ---"


def _block(src: str, start_marker: str, stop_marker: str = SECTION) -> str:
    """截取 start_marker 到下一个段落分隔注释之间的一段。"""
    i = src.index(start_marker)
    j = src.find(stop_marker, i + len(start_marker))
    if j == -1:
        j = len(src)
    return src[i:j]


def _workspace() -> str:
    return _read(WEB, "pages", "KernelWorkspace.tsx")


# ============================================================ 三区块：安装/更新语义
class ThreeBlocksTest(unittest.TestCase):
    """① 这个内核 / ② 内核工具(kctl) / ③ PCC 自身 三块必须都在，且各说清"会动什么"。"""

    def setUp(self):
        self.src = _workspace()
        self.blocks = _block(self.src, "function InstallSemantics(")

    def test_three_block_titles_exist(self):
        for title in ("① ${kname(", "② 内核工具（kctl）", "③ PCC 自身"):
            self.assertIn(title, self.blocks, f"缺区块标题：{title}")

    def test_each_block_says_what_it_touches(self):
        # 「会动 / 不会动」是那段两行说明的唯一实现，三块各挂一次
        self.assertIn("function TouchNote(", self.src)
        self.assertEqual(self.blocks.count("<TouchNote"), 3,
                         "三个区块必须各自挂一条「会动 / 不会动」")
        src = self.src
        self.assertIn("会动：", src)
        self.assertIn("不会动：", src)

    def test_block_one_has_the_four_lifecycle_buttons(self):
        b = self.blocks
        self.assertIn("{installed ? '重装' : '安装'}", b)      # 安装 / 重装
        self.assertIn("更新内核（当前", b)                     # 更新内核（必须存在）
        self.assertIn("最新版本由内核脚本决定", b)             # 版本口径：由内核脚本定
        self.assertIn("卸载…", b)

    def test_update_kernel_is_a_real_manifest_entry(self):
        # 「更新内核」不是新造的动作：它必须是清单里的 core.update_kernel
        self.assertIn("core.update_kernel", self.src)
        self.assertIn("update: ActionDef | null", self.src)

    def test_block_one_greys_the_update_button_with_a_reason(self):
        b = self.blocks
        self.assertIn("disabled={readonly || !update}", b)
        self.assertIn("「更新内核」置灰的原因", b)
        # 客户端角色与清单缺失要有不同的话，不能只说"不可用"
        self.assertIn("客户端角色没有独立的「更新内核」入口", b)
        self.assertIn("core.update_kernel", b)

    def test_block_two_is_kctl_not_the_kernel(self):
        b = self.blocks
        self.assertIn("发布版修订", b)
        self.assertIn("与发布版", b)
        self.assertIn("检查", b)
        self.assertIn("重新分发", b)
        # 必须说清"只覆盖一个 .sh 文件"
        self.assertIn("kctl.sh", b)
        self.assertIn("不是内核本体", b)

    def test_block_three_is_pcc_itself_and_explicitly_harmless_to_kernels(self):
        b = self.blocks
        self.assertIn("更新 PCC", b)
        self.assertIn("不影响内核", b)
        self.assertIn("PCC 控制台", b)
        # 「三块互不替代」的常驻说明已按文案整改撤掉：口径改由三块各自的定位 + ③ 明说「与上面两者完全分开」
        for scope in ("内核本体（", "PCC 调用内核的适配层", "与上面两者完全分开"):
            self.assertIn(scope, b, scope)

    def test_redistribute_and_pcc_update_are_command_specs(self):
        """②③ 在网页里没有写入口 → 不装假按钮，给"要在机器上执行"的命令说明。"""
        self.assertIn("function kctlRedistributeSpec(", self.src)
        self.assertIn("function pccUpdateSpec(", self.src)
        self.assertIn("function CommandModal(", self.src)
        self.assertIn("需在机器上执行", self.src)
        # 命令必须是真实入口
        self.assertIn("kctldist.py dist", self.src)
        self.assertIn("install.sh --mode update", self.src)


# ============================================================ 常用操作条
class QuickActionBarTest(unittest.TestCase):
    """顶部常用操作条：五个动词 + 状态徽标 + 缺失/危险动作的处理。"""

    def setUp(self):
        self.src = _workspace()
        self.bar = _block(self.src, "function QuickActionBar(")

    def test_bar_has_the_five_verbs_in_order(self):
        for label in ("'启动'", "'停止'", "'重启'", "'更新内核'", "'原生菜单'"):
            self.assertIn(label, self.src, f"常用操作条缺动词：{label}")

    def test_bar_shows_the_state_badge(self):
        self.assertIn("<StatusPill state={installed ? status : 'n/a'} />", self.bar)
        self.assertIn("运行中", self.bar)
        self.assertIn("已停止", self.bar)

    def test_bar_is_sticky_below_the_page_header(self):
        # Layout 的 header 是 sticky top-0 h-12，所以操作条必须 top-12
        self.assertIn("sticky top-12", self.bar)

    def test_missing_capability_is_greyed_with_a_reason(self):
        self.assertIn("reason", self.bar)
        # 每一格都有 reason → disabled + title（不许"点了没反应"）
        self.assertIn("const disabled = !!it.reason", self.bar)
        self.assertIn("const title = it.reason", self.bar)
        self.assertIn("disabled={disabled}", self.bar)

    def test_danger_verbs_ask_before_acting(self):
        # 停止 / 更新内核 / 卸载 走同一个二次确认（buildDanger + DangerModal）
        self.assertIn("danger: 'stop'", self.src)
        self.assertIn("danger: 'update'", self.src)
        self.assertIn("function buildDanger(", self.src)
        self.assertIn("function DangerModal(", self.src)
        self.assertIn("会做什么", self.src)
        self.assertIn("不会动什么", self.src)
        # 影响预览摆进弹窗，不是只有一句话
        self.assertIn("<ImpactPreview action={spec.action} />", self.src)

    def test_plain_verbs_do_not_ask(self):
        self.assertIn("{ id: 'start', label: '启动'", self.src)
        self.assertIn("{ id: 'restart', label: '重启'", self.src)
        # start / restart 的 danger 必须是 null（日常操作不弹窗）
        self.assertIn("reason: why(start, '启动服务'),\n      danger: null", self.src)
        self.assertIn("reason: why(restart, '重启服务'),\n      danger: null", self.src)


# ============================================================ 高级 Tab
class AdvancedTabTest(unittest.TestCase):
    """精细化操作收进「高级」Tab：同工作区内、默认不选中、内容齐。"""

    def setUp(self):
        self.src = _workspace()

    def test_advanced_tab_exists_and_is_last(self):
        self.assertIn("ADVANCED_TAB", self.src)
        self.assertIn("{ id: 'advanced', label: '高级'", self.src)
        # 永远拼在日常项之后
        self.assertIn("[...base, ADVANCED_TAB]", self.src)

    def test_advanced_is_not_in_the_daily_tab_list(self):
        daily = _block(self.src, "const TABS:", "\n/** 「高级」Tab")
        self.assertNotIn("'advanced'", daily.split("const ADVANCED_TAB")[0],
                         "「高级」不许混进日常 Tab 清单")

    def test_default_tab_is_overview_not_advanced(self):
        self.assertIn("useState<TabId>('overview')", self.src)
        self.assertNotIn("useState<TabId>('advanced')", self.src)

    def test_advanced_carries_the_fine_grained_items(self):
        # 摘录清单是模块级常量，Tab 正文引用它 —— 两段一起看
        adv = (_block(self.src, "const ADV_EXCERPTS:")
               + _block(self.src, "function AdvancedTab("))
        for needle in ("ECH 参数", "拥塞控制", "端口跳跃原始区间", "分流原始配置",
                       "证书与私钥", "unit 名称", "安装路径", "kctl 原始命令回显",
                       "一键复制全部命令", "带宽（bandwidth）"):
            self.assertIn(needle, adv, f"高级 Tab 缺内容：{needle}")

    def test_advanced_warns_and_offers_a_real_backup(self):
        adv = _block(self.src, "function AdvancedTab(")
        self.assertIn("这里会直接改内核配置，改前请先备份", adv)
        # 备份不是空话：挂的是清单里的 config.backup
        self.assertIn("config.backup", adv)
        self.assertIn("<Archive size={12} /> 先备份", adv)

    def test_advanced_is_read_only_excerpts(self):
        """高级 Tab 只摘原文 + 回显命令，PCC 不写内核配置。"""
        adv = _block(self.src, "function AdvancedTab(")
        self.assertIn("function pickLines(", self.src)
        self.assertIn("redact=1", adv)
        self.assertIn("只读", adv)
        # 不出现任何写接口
        self.assertNotIn("api.post", adv)
        self.assertNotIn("method: 'PUT'", adv)


# ============================================================ 去重清单
class DedupeTest(unittest.TestCase):
    """同一动作在同一页面只出现一次（源码断言）。"""

    def setUp(self):
        self.src = _workspace()

    def test_quick_verbs_are_looked_up_exactly_once(self):
        """服务动词的 id 只允许在 quickActionsFor 里查一次。"""
        for base in ("service.start", "service.stop", "service.restart"):
            self.assertEqual(
                self.src.count(f"find('{base}')"), 1,
                f"{base} 只应在常用操作条里被查找一次（其它地方统一走 excludeQuickVerbs）")
        # 角色的 id 拼法也只有一处实现
        self.assertEqual(self.src.count("function roleActionId("), 1)

    def test_service_tab_filters_the_quick_verbs_out(self):
        svc = _block(self.src, "function ServiceTab(")
        self.assertIn("excludeQuickVerbs(actions)", svc, )
        self.assertNotIn("const svc = actions\n", svc)
        # 旧版那句「这里不再重复」的说明框已按文案整改撤掉；口径改由代码本身钉住：
        # 这一页渲染的必须是**过滤后**的列表（渲染 actions 就等于把顶部条的动作又摆一遍）
        self.assertIn("svc.map(", svc)
        self.assertNotIn("actions.map(", svc)
        self.assertIn("不再重复", svc)

    def test_overview_no_longer_has_a_service_action_card(self):
        ov = _block(self.src, "function OverviewTab(")
        self.assertNotIn('title="常用操作"', ov, "概览页不许再有第二张「常用操作」卡")
        self.assertNotIn("<ActionRow", ov, "概览页不许再摆服务动作行")
        self.assertIn("顶部", ov)          # 指路到操作条

    def test_lifecycle_card_is_gone(self):
        self.assertNotIn("function LifecycleCard(", self.src)
        self.assertEqual(self.src.count("function InstallSemantics("), 1,
                         "安装/更新只能有一份实现")

    def test_config_tab_no_longer_repeats_install_actions(self):
        self.assertNotIn("byGroup('config', 'lifecycle')", self.src)

    def test_workspace_header_no_longer_duplicates_the_menu_button(self):
        self.assertNotIn("进入{roleLabel}原生菜单", self.src)
        # 原生菜单只留在操作条里
        self.assertEqual(self.src.count("{ id: 'menu', label: '原生菜单'"), 1)

    def test_install_panel_has_update_and_keeps_the_kernel_pcc_split(self):
        panel = _read(WEB, "components", "KernelInstall.tsx")
        self.assertIn("更新内核", panel)
        self.assertIn("core.update_kernel", panel)
        # 语义条：这张卡只动内核，不动 PCC。
        # 措辞 2026-12-07 由"三个内核"改成"四个内核"：HY2 客户端进了安装面板
        # （用户报告"「安装缺失」那边也没有缺失选项"），语义条的数目必须跟着真值走。
        self.assertIn("只会装 / 更新四个内核", panel)  # 语义条已收进标题旁的「?」
        self.assertIn("Hysteria2", panel)
        self.assertIn("不要用这里更新 PCC 自身", panel)
        # 更新按钮的入口必须与工作区同一个动作，不是自造
        self.assertIn("runUpdate", panel)

    def test_cores_page_says_this_page_is_kernels_only(self):
        cores = _read(WEB, "pages", "Cores.tsx")
        self.assertIn("PCC 自身的版本与更新不在这页", cores)
        self.assertIn("内核版本", cores)


# ============================================================ 文案口径
class WordingTest(unittest.TestCase):
    """三块 + 操作条的文案必须是中文、讲清后果，不许留英文状态串。"""

    def setUp(self):
        self.src = _workspace()

    def test_no_english_status_leaks_into_the_new_blocks(self):
        old = re.compile(r"per-node unit|default unit is", re.IGNORECASE)
        self.assertIsNone(old.search(self.src), "新文案里不许混进旧英文状态句")

    def test_update_wording_is_explicit(self):
        # 用户明确点名的按钮文案：更新内核（当前 X → 最新 x.y.z 由内核脚本决定）
        self.assertIn("更新内核（当前 {version || '未知'} → 最新版本由内核脚本决定）", self.src)
        self.assertIn("PCC 不指定版本号", self.src)

    def test_kernel_vs_pcc_difference_is_spelled_out(self):
        self.assertIn("更新内核不等于更新 PCC", self.src)
        self.assertIn("重新分发它 ≠ 更新内核", self.src)

    def test_new_copy_is_chinese(self):
        for text in ("停止 ${c.name}", "更新 ${c.name}", "卸载 ${c.name}"):
            self.assertIn(text, self.src)
            self.assertTrue(CJK.search(text))


if __name__ == "__main__":
    unittest.main()
