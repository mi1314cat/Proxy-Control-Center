"""「节点」Tab 合并 / 建完提示 / 启停按钮 / 首端口放行 —— 前端接线回归测试。

用户实测三件事，前端必须有对应的**唯一**落点（这组测试盯的就是"只改一半"）：

  1. "我尝试创建了一个，创建成功了，但它是停止的状态，为什么？"
     → 建完结果卡必须出现「节点已创建，但**没有启动**」+ 一键启动（调
       `/api/client/hysteria2/node/action`），并且**不自动启动**。
  2. "我发现节点里面没有，而是在『节点与中继』里面有这个东西，这两个到底有什么区别？"
     → 节点（含未启动的）只出现在「节点」Tab；「中继与分流」里**不许**再有节点表。
  3. "期望：建完能直接启动，并且一目了然。"
     → 状态三态徽标（运行中·已停止·未启用）、首端口放行标记、启停/删除按钮与风险标注。

前端是 .tsx（带 React），跑不了 node 直接 import，所以这里沿用本项目既有的
「扫源码钉住结构」口径：断言的是**具体接线**（组件、接口路径、文案、判定条件），
不是"文件里有几个字"。
"""
from __future__ import annotations

import os
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WEB = os.path.join(ROOT, "web", "src")


def _read(*parts: str) -> str:
    with open(os.path.join(*parts), encoding="utf-8") as fh:
        return fh.read()


def _fn_body(src: str, header: str) -> str:
    """截取一个函数/组件从 header 到下一个顶层 `/* ---` 或 `export function` 的正文。"""
    i = src.index(header)
    j = len(src)
    for marker in ("\n/* ----------", "\nexport function ", "\nfunction "):
        k = src.find(marker, i + len(header))
        if k != -1:
            j = min(j, k)
    return src[i:j]


class NodesTabMergeTest(unittest.TestCase):
    """「节点」Tab 以 `kctl server nodes`（磁盘真相）为准；中继页不再重复渲染节点表。"""

    def setUp(self):
        self.workspace = _read(WEB, "pages", "KernelWorkspace.tsx")
        self.hy2 = _read(WEB, "components", "Hy2Workspace.tsx")

    def test_nodes_tab_renders_the_kctl_node_panel_for_hysteria2(self):
        # 导入表随「局域网接入」卡长大（2026-12-07：客户端角色要有 socks5/http 端口卡），
        # 断言"这几个组件都来自同一个模块"，不再钉死一行的换行位置。
        self.assertIn("from '../components/Hy2Workspace'", self.workspace)
        for comp in ('Hy2FeaturesCard', 'Hy2IntroBar', 'Hy2NodesRelayTab',
                     'Hy2NodesTab', 'Hy2ShuntTab', 'Hy2ClientAccessCard'):
            self.assertIn(comp, self.workspace, f"工作区必须导入 {comp}")
        body = self.workspace[self.workspace.index("const activeTab: TabId ="):]
        self.assertIn("{activeTab === 'nodes' && (", body)
        self.assertIn("isHy2 ? <Hy2NodesTab /> : (", body)
        # 其它内核仍然走通用节点表（不能因为 HY2 改了就把别人也换掉）。
        # 2026-12-10：多加了一个 `kernelLabel`（删除失败文案要点名是哪个内核），
        # 所以只钉"同一个组件 + 同一批必需 props"，不再钉死一行的换行位置。
        self.assertIn("<NodesTab nodes={nodes} readonly={readonly}", body)
        self.assertIn("onChanged={load}", body)
        self.assertIn("kernelLabel=", body)

    def test_relay_tab_no_longer_has_a_node_table(self):
        relay = _fn_body(self.hy2, "export function Hy2NodesRelayTab()")
        self.assertNotIn("view.nodes.map", relay, "「中继与分流」里不许再有节点表")
        self.assertNotIn("<Hy2CreateNode", relay, "建节点表单只应该出现在「节点」Tab")
        self.assertNotIn("kctl server nodes", relay)
        # 中继产物本身仍然要显示
        self.assertIn("kctl server relay list", relay)
        self.assertIn("relay?.mappings", relay)
        # 并且要给一句指路，别让用户以为节点"消失"了
        self.assertIn("「节点」Tab", relay)

    def test_nodes_panel_is_the_only_place_that_calls_node_action(self):
        panel = _fn_body(self.hy2, "export function Hy2NodesTab()")
        self.assertIn("/api/client/hysteria2/node/action", panel)
        self.assertIn("/api/client/hysteria2/node/delete", panel)
        self.assertIn("kctl server node start|stop|restart --name N", panel)


class NodeStateBadgeTest(unittest.TestCase):
    """三态徽标：运行中 / 已停止 / 未启用 —— 判定依据是 active + enabled，不是猜。"""

    def setUp(self):
        self.src = _read(WEB, "components", "Hy2Workspace.tsx")
        self.body = _fn_body(self.src, "function nodeStateView(")

    def test_three_states_are_derived_from_active_and_enabled(self):
        self.assertIn("if (n.active)", self.body)
        self.assertIn("'运行中'", self.body)
        self.assertIn("enabled === 'enabled' || enabled === 'enabled-runtime'", self.body)
        self.assertIn("'已停止'", self.body)
        self.assertIn("'未启用'", self.body)
        # 读不到 enabled 时不许假装"未启用"是确凿事实（要标出来）
        self.assertIn("enabled === 'unknown'", self.body)

    def test_status_column_renders_the_badge_and_raw_state(self):
        panel = _fn_body(self.src, "export function Hy2NodesTab()")
        self.assertIn("nodeStateView(n)", panel)
        # 原始 state/enabled 也露出来（用户能对上 journalctl / systemctl 的输出）
        self.assertIn("{n.state}", panel)


class CreateSaysNotStartedTest(unittest.TestCase):
    """建完问一句：创建成功但未启动 → 明确提示 + 一键启动（不自动启动）。"""

    def setUp(self):
        self.src = _read(WEB, "components", "Hy2Workspace.tsx")
        self.create = _fn_body(self.src, "export function Hy2CreateNode(")

    def test_result_card_says_it_is_not_started(self):
        self.assertIn("节点已创建，但<b>没有启动</b>", self.create)
        self.assertIn("立即启动", self.create)
        # 解释"为什么是停止的"（先看再动），这是用户的原话疑问
        self.assertIn("先看再动", self.create)

    def test_one_click_start_goes_through_the_kernel(self):
        self.assertIn("const startCreated = useCallback(", self.create)
        self.assertIn("/api/client/hysteria2/node/action", self.create)
        self.assertIn("action: 'start'", self.create)

    def test_creation_itself_does_not_start_anything(self):
        # 建节点请求体里不许带任何"启动"意图；只有用户点按钮才发 action 请求
        submit = self.create[self.create.index("const submit = useCallback("):]
        submit = submit[:submit.index("const startCreated")]
        self.assertNotIn("node/action", submit)
        self.assertNotIn("startCreated()", submit)

    def test_start_result_is_three_state(self):
        panel = _fn_body(self.src, "export function Hy2NodeActionOutcome(")
        # 成功 / 失败（内核原文）/ 已回滚
        self.assertIn("state_tone", panel)
        self.assertIn("kernel_error", panel)
        self.assertIn("ROLLED_BACK", panel)
        self.assertIn("final_state", panel)
        # 失败时日志尾也要能展开看（journalctl -u <unit> -n 20）
        self.assertIn("log_tail", panel)


class FirstPortAndRiskTest(unittest.TestCase):
    """首端口放行标记 + 启停/删除的风险标注与能力闸门。"""

    def setUp(self):
        self.src = _read(WEB, "components", "Hy2Workspace.tsx")
        self.panel = _fn_body(self.src, "export function Hy2NodesTab()")

    def test_first_port_open_is_rendered_from_the_kernel(self):
        self.assertIn("n.first_port_open === true", self.panel)
        self.assertIn("已放行", self.panel)
        self.assertIn("n.first_port_open === false", self.panel)
        self.assertIn("未放行", self.panel)
        # null = 没读到，不许显示成"未放行"
        self.assertIn("防火墙状态没读到", self.panel)

    def test_hop_range_marker_is_gone_and_only_local_state_shows(self):
        """产品决定（2026-12）：节点行**只讲本机这一层**。

        以前"已放行"旁边还并列一句黄色的"区间未整段"，看起来像自相矛盾；
        云厂商侧的策略（安全组/上游 ACL）不属于本机可用性 → 界面不显示、不标黄。
        """
        self.assertNotIn("n.hop_range_open === false", self.panel)
        self.assertNotIn("区间未整段", self.panel)
        self.assertNotIn("云安全组", self.panel)
        # 首端口仍是唯一的那一档本机状态
        self.assertIn("首端口", self.panel)
        self.assertIn("已放行", self.panel)
        # 跳跃只留一句中性说明（不是黄条）
        self.assertIn("本机只看首端口", self.panel)

    def test_buttons_are_greyed_with_a_reason_when_capability_missing(self):
        self.assertIn("const opsDisabled = (a: string) => !opOf(a)?.supported", self.panel)
        self.assertIn("opsReason('start')", self.panel)
        self.assertIn("opsReason('delete')", self.panel)
        self.assertIn("按钮已置灰", self.panel)

    def test_stop_and_delete_carry_risk_language(self):
        self.assertIn("停止会断掉该节点上所有在线连接", self.panel)
        self.assertIn('<RiskBadge risk="critical" />', self.panel)
        self.assertIn("删除会删配置", self.panel)
        self.assertIn("会删除", self.panel)
        self.assertIn("会保留", self.panel)
        self.assertIn("/tmp/hy2-node-del-bak/", self.panel)

    def test_delete_requires_an_explicit_confirm_token(self):
        self.assertIn("confirm: 'DELETE'", self.panel)


class HelpAnswersTheTwoQuestionsTest(unittest.TestCase):
    """两个疑问必须在界面里有中文说明（<Help>），而不是只写在文档里。"""

    def setUp(self):
        self.src = _read(WEB, "components", "Hy2Workspace.tsx")
        self.panel = _fn_body(self.src, "export function Hy2NodesTab()")

    def test_help_explains_why_a_new_node_is_stopped(self):
        self.assertIn("为什么建完是停止的", self.panel)
        self.assertIn("建节点故意不启动", self.panel)
        self.assertIn("<Help ", self.panel)

    def test_help_explains_why_the_first_port_must_be_opened(self):
        self.assertIn("为什么需要放行首端口", self.panel)
        # 原理：nat 先于 filter → 宿主只放首端口就够（原来那句"云厂商安全组…"已按产品决定撤掉）
        self.assertIn("REDIRECT", self.panel)
        self.assertIn("nat 先于 filter", self.panel)
        # 主机之外的策略只在 risk 里留一句"自己确认"，不再是指令式的黄条
        self.assertIn("主机之外的网络策略", self.panel)
        self.assertNotIn("云厂商安全组在宿主机之外", self.panel)

    def test_help_cites_its_source(self):
        # 帮助文案要能追到内核说明书（本项目既有口径：不写没来源的解释）
        self.assertIn("FEATURES.zh.md", self.panel)


class OverviewContractInFrontendTest(unittest.TestCase):
    """前端类型必须跟着后端契约走：新字段缺一个，页面就静默显示"—"。"""

    def setUp(self):
        self.src = _read(WEB, "components", "Hy2Workspace.tsx")

    def test_new_node_fields_are_typed(self):
        for field in ("enabled?: string", "cert_mode?: string", "cert_source?: string",
                      "cert_stale?: boolean | null", "first_port_open?: boolean | null",
                      "hop_range_open?: boolean | null"):
            self.assertIn(field, self.src)

    def test_firewall_and_node_ops_are_typed_on_the_overview(self):
        self.assertIn("export interface Hy2Firewall", self.src)
        self.assertIn("export interface Hy2NodeOps", self.src)
        self.assertIn("firewall: Hy2Firewall", self.src)
        self.assertIn("node_ops: Hy2NodeOps", self.src)
        self.assertIn("nodes_never_started", self.src)

    def test_action_result_type_matches_the_backend_payload(self):
        body = _fn_body(self.src, "export interface Hy2NodeActionResult")
        for field in ("state_label", "state_tone", "final_state", "kernel_error",
                      "log_tail", "is_rolled_back", "is_failed", "changed"):
            self.assertIn(field, body)


# ===================================================================== 体检缓存失效
class DoctorCacheInvalidationTest(unittest.TestCase):
    """P1-3：写操作后体检缓存必须失效 + 重拉，否则同一行两个徽标互相打脸。"""

    def setUp(self):
        self.src = _read(WEB, "components", "Hy2Workspace.tsx")
        self.lib = _read(WEB, "lib", "hy2Doctor.ts")
        self.dialog = _fn_body(self.src, "function Hy2FirewallDialog(")

    def test_store_offers_invalidate_and_reload_after_write(self):
        self.assertIn("export function invalidateDoctor", self.lib)
        self.assertIn("export function reloadDoctorAfterWrite", self.lib)
        self.assertIn("void refreshDoctor()", self.lib)

    def test_cache_key_contains_node_and_backend_version(self):
        self.assertIn("export function doctorCacheKey", self.lib)
        self.assertIn("version?.core", self.lib)
        self.assertIn("version?.kctl", self.lib)
        self.assertIn("stale", self.lib)

    def test_every_write_path_reloads_the_doctor(self):
        # 启停 / 删除 / 放行 / 分流 apply / 建节点 / 一键启动 / 中继写：都调同一个钩子
        self.assertGreaterEqual(self.src.count("reloadDoctorAfterWrite()"), 6, self.src.count("reloadDoctorAfterWrite()"))
        self.assertIn("reloadDoctorAfterWrite()", _fn_body(self.src, "export function Hy2NodesTab()"))
        self.assertIn("reloadDoctorAfterWrite()", self.dialog)

    def test_manual_reload_button_still_exists(self):
        comp = _read(WEB, "components", "Hy2Doctor.tsx")
        self.assertIn("重新体检", comp)


# ===================================================================== 小修（S3 / S5）
class DefaultRowDeleteTest(unittest.TestCase):
    """S3：default 行的删除按钮一定失败 → 直接置灰并写明原因。"""

    def test_default_row_delete_is_disabled_with_reason(self):
        src = _read(WEB, "components", "Hy2Workspace.tsx")
        panel = _fn_body(src, "export function Hy2NodesTab()")
        self.assertIn("n.name === 'default' || opsDisabled('delete')", panel)
        self.assertIn("模板节点", panel)


class PortCheckFailureIsSurfacedTest(unittest.TestCase):
    """S5：建节点前的 `ports/check` 失败不许被 `catch {}` 吞掉。"""

    def test_failure_sets_a_visible_warning(self):
        src = _read(WEB, "components", "Hy2Workspace.tsx")
        create = _fn_body(src, "export function Hy2CreateNode(")
        submit = create[create.index("const submit = useCallback("):]
        submit = submit[:submit.index("const startCreated")]
        self.assertIn("setPortWarn(", submit)
        self.assertIn("端口预检", submit)
        self.assertNotIn("catch {\n      // 校验服务本身失败", submit)
        # 黄条真的渲染出来（不是只 set 不画）
        self.assertIn("{portWarn && (", create)
        self.assertIn("端口预检失败，这次只做了内核侧校验", create)

