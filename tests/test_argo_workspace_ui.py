"""Argo 工作区前端接线（R3-A §1.1 / §1.4 / P3 复验）。

用户痛点 P3 的原话："有个创建节点的按钮，点了没有任何东西还报了个错"。
根因不是按钮坏了，而是 **Argo 套了内核模板**（`KernelWorkspace` 对任何项目都渲染
「添加节点」，而 Argo 根本没有结构化建节点动作 → 同步拒绝并抛
`该项目没有可用的结构化节点创建动作（清单未登记）`）。

所以这份测试盯的是结构，不是文案好看：

  1. `/cores/argo` 走 **ArgoWorkspace**，不再走内核模板；
  2. Argo 页面源码里**没有** `添加节点` / `节点` / `分享` 这些内核模板的词；
  3. 五块按固定顺序出现（安装与版本 → 隧道 → 新建隧道 → 新建公网入口 → 挂载与路由），
     Cloudflare 授权卡插在安装与版本之后、隧道之前；
  4. 卡片上的按钮**带名字**下发（`initialValues={{name: t.name}}`），不是全局操作；
  5. 所有按钮都在网页里执行：数据全部来自 `/api/argo/*`，`panel.open` 只出现在
     「高级 / 逃生门」里，而且页面里**没有**"去控制台点菜单"这类甩锅文案；
  6. `ActionRunner` 真的按 manifest 的 `advanced` / `show_if` 渲染，并且默认值照常提交；
  7. Cloudflare 授权卡只轮询 `waiting`，一次性 URL 不落本地存储、不进 toast、不自动弹窗；
  8. 固定 named 走 `POST /api/argo/named`（不是 `tunnel.start`），未登录置灰，
     create 成功 start 失败显示「部分成功」；
  9. 隧道卡不重复展示全局保活；ENC 文案从 `entryProto.options` 推导，不写死 xhttp。

前端是 .tsx（跑不了 node 直接 import 组件），所以沿用本仓库既有的"扫源码钉结构"口径
（与 `test_hy2_node_ui.py` 同一套）：断言具体接线，不断言"文件里有几个字"。
纯函数的行为另有一份真跑测试（`test_argo_params.py::ParamLogicBehaviourTests`）。
"""
from __future__ import annotations

import os
import re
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
        """P3 复验：内核模板的残留（「添加节点」）Argo 页面不许有。

        R6-C 起「协议」「传输」是**合法**用词了；本轮起挂载表 kernel-node 行
        也要有真正的「分享」按钮（NodeShareDialog，带 TTL/次数），所以「分享」
        和「节点」不再是禁用词。仍然禁止把内核工作区的「添加节点」整块塞进来。
        """
        self.assertNotIn("添加节点", self.page)
        self.assertIn("分享", self.page, "挂载表必须有真正的分享入口")
        self.assertIn("NodeShareDialog", self.page)

    def test_five_blocks_in_the_fixed_order(self):
        titles = ["安装与版本", "隧道", "新建隧道", "新建公网入口", "挂载与路由"]
        idx = [self.page.index(f"> {t}</span>") if f"> {t}</span>" in self.page else self.page.index(t)
               for t in titles]
        self.assertEqual(idx, sorted(idx), f"五块顺序被改了：{titles}")
        for t in titles:
            self.assertIn(t, self.page)

    def test_login_card_sits_between_install_and_tunnels(self):
        install = self.page.index("> 安装与版本</span>")
        login = self.page.index("<ArgoLoginCard")
        tunnel = self.page.index("> 隧道</span>")
        self.assertLess(install, login)
        self.assertLess(login, tunnel)

    def test_header_badge_reads_overview_login(self):
        self.assertIn("argoLoginBadge(login)", self.page)
        self.assertIn("const login = ov?.login ?? null", self.page)
        self.assertIn("const loginReady = isArgoLoggedIn(login)", self.page)

    def test_tunnel_cards_do_not_repeat_the_global_health_timer(self):
        start = self.page.index("> 隧道</span>")
        end = self.page.index("> 新建隧道</span>")
        block = self.page[start:end]
        self.assertNotIn("health_timer", block,
                         "全局保活只放安装卡/页头，不要每条隧道重复一次")
        self.assertNotIn("保活", block)
        # 安装卡仍保留自愈定时器
        self.assertIn("install?.health_timer", self.page)

    def test_tunnel_card_shows_hostname_and_fixed_or_temporary_explanation(self):
        start = self.page.index("> 隧道</span>")
        end = self.page.index("> 新建隧道</span>")
        block = self.page[start:end]
        self.assertIn("hostname（本机 ingress）", block)
        self.assertIn("quick 域名每次重建都会变", block)
        self.assertIn("固定域名", block)

    def test_no_made_up_domain_age_or_last_error_fields(self):
        # 后端没有提供这些字段 → 页面不显示，不能靠造数据把卡填满
        for field in ("domain_age", "last_error"):
            self.assertNotIn(field, self.page)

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


class EntryBlockTests(unittest.TestCase):
    """「新建公网入口」= Argo 自己的联动区（R6-C，用户点名要的那块）。

    用户原话：「单独做一个区域，做 Argo 联动性的东西……我点击，然后选择内核。选择协议
    和传输方式。这里的传输方式和协议，我需要你在这里做区分，只支持 Argo 的传输与协议
    才在这里显示。」

    所以这里钉的是**数据从哪来**：内核/协议/传输必须 map 后端给的清单
    （`/api/argo/entry-options`），页面里不许出现写死的协议/传输数组 ——
    写死就等于又一次"每个创建都有 Argo 选项，但很多都不支持"。
    """

    def setUp(self):
        self.page = _read(WEB, "pages", "ArgoWorkspace.tsx")

    def test_block_exists_between_new_tunnel_and_attach(self):
        # 认**卡片标题**，不认正文里第一次出现的词（页内导航文案也会提到这两块）
        title = self.page.index("> 新建公网入口</span>")
        new_tunnel = self.page.index("> 新建隧道</span>")
        attach = self.page.index("> 挂载与路由</span>")
        self.assertLess(new_tunnel, title)
        self.assertLess(title, attach)

    def test_options_come_from_the_backend_not_a_hardcoded_table(self):
        self.assertIn("/api/argo/entry-options", self.page)
        for expr in ("entryKernels.map", "entryProtos.map", "entryTransports.map"):
            self.assertIn(expr, self.page, f"清单必须来自后端（缺 {expr}）")
        # 注释里可以解释"reality / Hysteria2 为什么挂不上"（那是给人看的说明），
        # 但**代码**里不许有写死的协议/传输组合 —— 去掉注释再扫一遍
        code = re.sub(r"/\*.*?\*/", "", self.page, flags=re.S)
        code = re.sub(r"//[^\n]*", "", code)
        for literal in ('["ws", "xhttp"', "['ws', 'xhttp'",
                        '"httpupgrade"', "reality"):
            self.assertNotIn(literal, code,
                             f"代码里出现了写死的组合 {literal!r}：那正是用户抱怨的乱源")

    def test_creating_calls_nodes_create_with_attach_argo(self):
        self.assertIn("'/api/nodes/create'", self.page)
        self.assertIn("attach_argo:", self.page)
        self.assertIn("创建并挂上", self.page)
        # 参数来自档位（options[].params），不是页面拼的
        self.assertIn("...entryOption.params", self.page)

    def test_enc_toggle_only_when_the_transport_has_one(self):
        self.assertIn("{encAvailable && (", self.page)
        # ENC 与回落互斥必须写在开关旁边（用户要能看懂为什么不给回落选项）
        idx = self.page.index("{encAvailable && (")
        block = self.page[idx:idx + 900]
        self.assertIn("互斥", block)
        self.assertIn("回落", block)

    def test_enc_transports_are_derived_and_xhttp_is_not_hardcoded(self):
        self.assertIn("const encTransports = (entryProto?.options ?? [])", self.page)
        self.assertIn("ws + ML-KEM 是旧 Argo 兼容档", self.page)
        # 用户点名的旧文案：不能再说「ENC 在 xhttp 这一档上」；代码里也不许写死 xhttp
        self.assertNotIn("ENC 在", self.page)
        code = re.sub(r"/\*.*?\*/", "", self.page, flags=re.S)
        code = re.sub(r"//[^\n]*", "", code)
        self.assertNotIn("xhttp", code)
        # ws 的 ENC 档位一旦由内核清单给出（options.enc=true），现有 encAvailable 会自动显示复选框
        self.assertIn("some((o) => o.transport === entryTransport2 && o.enc)", self.page)

    def test_failure_reason_is_shown_verbatim(self):
        self.assertIn("entryResult.argo.reason", self.page)
        self.assertIn("entryFail", self.page)
        # 不许把原因吞掉只弹一句"失败"
        self.assertNotIn("创建失败'", self.page)


class CloudflareLoginCardTests(unittest.TestCase):
    """Cloudflare 网页授权卡（§3.1）：状态来自 API，URL 是一次性凭据。"""

    def setUp(self):
        self.card = _read(WEB, "components", "ArgoLoginCard.tsx")
        self.page = _read(WEB, "pages", "ArgoWorkspace.tsx")

    def test_card_is_wired_to_overview_login(self):
        self.assertIn("<ArgoLoginCard", self.page)
        self.assertIn("login={login}", self.page)
        self.assertIn("onChange={applyLogin}", self.page)
        self.assertIn("fallbackAccount={ov?.domain_memory?.account ?? null}", self.page)
        self.assertIn("fallbackZone={ov?.domain_memory?.zone ?? null}", self.page)

    def test_posts_then_polls_get_only_while_waiting(self):
        self.assertIn("api.post<ArgoLoginStatus>(", self.card)
        self.assertIn("'/api/argo/login'", self.card)
        self.assertIn("api.get<ArgoLoginStatus>('/api/argo/login')", self.card)
        self.assertIn("LOGIN_POLL_MS = 2500", self.card)
        self.assertIn("if (!waiting) return", self.card)
        self.assertIn("visibilitychange", self.card)
        # 同一时刻只一个 in-flight：递归 setTimeout + inFlight 闸门
        # （setInterval 只用于倒计时显示，不是轮询）
        self.assertIn("if (stopped || inFlight || pageHidden()) return", self.card)
        self.assertIn("window.setTimeout", self.card)
        self.assertNotIn("setInterval(tick", self.card)

    def test_url_never_enters_storage_toast_popup_or_iframe(self):
        for text in (self.card, self.page):
            self.assertNotIn("localStorage", text)
            self.assertNotIn("sessionStorage", text)
        self.assertNotIn("useToast", self.card)
        self.assertNotIn("push(", self.card, "URL 不能进 toast（CopyButton 自己只提示复制结果）")
        self.assertNotIn("window.open", self.card)
        self.assertNotIn("<iframe", self.card)
        # 只读输入框 + 复制 + 普通链接，用户自己点开
        self.assertIn("readOnly", self.card)
        self.assertIn("href={login.url}", self.card)
        self.assertIn("CopyButton text={login.url}", self.card)

    def test_states_have_required_affordances(self):
        for marker in ("登录 Cloudflare", "打开授权页", "重新授权", "重试",
                       "账号级授权，PCC 不读取证书内容"):
            self.assertIn(marker, self.card)
        # done：account/zone 截断 + cert 路径/验证状态
        for marker in ("login?.cert?.path", "login?.cert?.validated",
                       "login?.account", "login?.zone", "shortId("):
            self.assertIn(marker, self.card)
        # failed/expired：原文 reason/message，不改写
        self.assertIn("login?.reason", self.card)
        self.assertIn("login?.message", self.card)

    def test_polling_stops_on_unmount_and_visibility_change(self):
        self.assertIn("removeEventListener('visibilitychange'", self.card)
        self.assertIn("if (timer) window.clearTimeout(timer)", self.card)
        self.assertIn("let stopped = false", self.card)


class NamedTunnelFlowTests(unittest.TestCase):
    """固定 named 表单：create + start 走 /api/argo/named，不直接调 tunnel.start。"""

    def setUp(self):
        self.page = _read(WEB, "pages", "ArgoWorkspace.tsx")

    def test_mode_radio_switches_quick_and_named(self):
        self.assertIn("type=\"radio\"", self.page)
        self.assertIn("checked={tunnelMode === 'quick'}", self.page)
        self.assertIn("checked={tunnelMode === 'named'}", self.page)
        self.assertIn("临时 quick", self.page)
        self.assertIn("固定 named", self.page)

    def test_quick_uses_manifest_action_with_live_port(self):
        self.assertIn("run('tunnel.start', { name: 'default', mode: 'quick', port: text })",
                      self.page)
        self.assertIn("const realtimeOriginPort = ov?.origin_check?.origin_port", self.page)
        self.assertIn("?? ov?.origin_check?.landing_port ?? null", self.page)
        self.assertNotIn("8080", self.page,
                         "端口必须取实时回源值，不能回落 manifest 的 8080 默认值")

    def test_named_uses_own_endpoint_and_never_tunnel_start(self):
        self.assertIn("api.post<ArgoNamedResult>('/api/argo/named', body)", self.page)
        self.assertNotIn("run('tunnel.start', { name: nextNamedName", self.page)
        self.assertNotIn("run('tunnel.start', { name: namedName", self.page)
        self.assertNotIn("mode: 'named'", self.page,
                         "建 named 不能借 manifest 的 tunnel.start（那是 token 模式）")
        self.assertIn("origin_port: port", self.page)
        self.assertIn("overwrite_dns: namedOverwriteDns", self.page)
        self.assertIn("body.root_domain = root", self.page)

    def test_named_button_is_disabled_until_logged_in(self):
        self.assertIn("disabled={namedBusy || !loginReady}", self.page)
        self.assertIn("先登录 Cloudflare", self.page)
        self.assertIn("isArgoLoggedIn", self.page)
        self.assertIn("cert.pem", self.page)

    def test_named_result_shows_partial_started_and_warnings(self):
        self.assertIn("namedResult.partial", self.page)
        self.assertIn("部分成功", self.page)
        self.assertIn("namedResult.started", self.page)
        self.assertIn("namedResult.warnings", self.page)
        self.assertIn("namedResult.message", self.page)
        # 部分成功是 warn，不是 err（create 成功 start 失败不能报成创建失败）
        self.assertIn("push('warn', res.message || '固定隧道已创建，但启动失败')", self.page)
        self.assertNotIn("push('err', res", self.page)

    def test_named_prefills_from_memory_and_existing_hosts(self):
        self.assertIn("ov?.domain_memory?.root_domain", self.page)
        self.assertIn("ov?.domain_memory?.last_hostname", self.page)
        self.assertIn("t.hosts", self.page)
        self.assertIn("const rootCandidates = useMemo", self.page)
        self.assertIn("const hostnameCandidates = useMemo", self.page)
        self.assertIn("setNamedRootDomain((cur) => (cur.trim() ? cur : memoryRoot))", self.page)

    def test_name_auto_numbers_but_stays_editable(self):
        self.assertIn("if (!namedNameTouched) setNamedName(nextNamedName)", self.page)
        self.assertIn("setNamedNameTouched(true)", self.page)

    def test_root_domain_suggests_default_hostname(self):
        """输入根域名后 hostname 自动给默认值（隧道名.根域名），同名隧道有 host 则复用。"""
        self.assertIn("const [namedHostnameTouched, setNamedHostnameTouched] = useState(false)", self.page)
        self.assertIn("const [namedHostnameAuto, setNamedHostnameAuto] = useState(false)", self.page)
        self.assertIn("if (namedHostnameTouched) return", self.page)
        self.assertIn("const desired = `${name}.${root}`", self.page)
        self.assertIn("const same = tunnels.find((t) => String(t.name) === (namedName.trim() || nextNamedName))", self.page)
        self.assertIn("输入根域名会自动给出默认 hostname（隧道名.根域名），可改。", self.page)
        self.assertIn("setNamedHostnameTouched(true)", self.page)


class ClientConfigAtCreationTests(unittest.TestCase):
    """用户在哪儿建，就在哪儿直接拿到配置：Argo 创建回执原位展示。

    用户抱怨「我在哪里建的，就应该在哪里直接拿到客户端配置」。所以入口创建成功后
    回执下方必须直接渲染 `entryResult.client`（后端 `POST /api/nodes/create` 已带回
    这个节点自己的配置）；挂载失败也不影响拿配置。
    """

    def setUp(self):
        self.page = _read(WEB, "pages", "ArgoWorkspace.tsx")
        self.card = _read(WEB, "components", "NodeClientConfig.tsx")

    def test_receipt_type_and_jsx_carry_the_client_config(self):
        self.assertIn("type NodeClientConfig as NodeClientConfigData", self.page)
        self.assertIn("client?: NodeClientConfigData", self.page)
        self.assertIn("<NodeClientConfig config={entryResult.client} />", self.page)

    def test_client_is_rendered_below_the_receipt_not_only_on_success(self):
        idx = self.page.index("<NodeClientConfig config={entryResult.client} />")
        before = self.page[max(0, idx - 1500):idx]
        self.assertIn("入口已创建", before)
        self.assertIn("没挂上（入口本身已经建好）", before)
        # 回执保留后端原样返回的 client，不能丢掉只留 argo
        self.assertIn("setEntryResult({ ...res, argo: res.argo ?? null })", self.page)

    def test_component_has_tabs_copy_and_collapsed_preview(self):
        for marker in ('role="tablist"', 'role="tab"', 'aria-selected={i === active}',
                       '<CopyButton text={current.content} label="复制配置" />',
                       '<details className="rounded-md border', '展开查看内容'):
            self.assertIn(marker, self.card, f"NodeClientConfig 缺少 {marker}")
        # 大内容默认不铺满：内容放进默认折叠的 details，而不是直接裸 <pre>
        self.assertIn("config.reason || '后端没有给出原因'", self.card,
                      "ok:false 必须原样显示后端 reason")
        self.assertIn("已截断", self.card, "截断标记要显示出来")
        self.assertIn("这里不会用别的节点或整份订阅顶替", self.card)


class EntryNamedPortWarningTests(unittest.TestCase):
    """named 表单端口：与实测回源不同时警告，但不自动改用户输入。"""

    def setUp(self):
        self.page = _read(WEB, "pages", "ArgoWorkspace.tsx")

    def test_mismatch_warning_is_shown_with_the_live_port(self):
        self.assertIn(
            "Argo 回源通常应是当前伪装页端口 {realtimeOriginPort}；"
            "填成别的服务（例如 8788 是 PCC 面板）会把那个服务暴露到公网，"
            "确认是你想要的服务再提交。", self.page)
        self.assertIn("parsePort(namedPort) !== realtimeOriginPort", self.page)

    def test_warning_does_not_auto_rewrite_the_named_port_input(self):
        idx = self.page.index("parsePort(namedPort) !== realtimeOriginPort")
        # 警告块本身只提示；没有在 mismatch 分支里 setNamedPort 改写用户输入
        tail = self.page[idx:idx + 700]
        self.assertNotIn("setNamedPort(", tail)
        self.assertIn('value={namedPort}', self.page[max(0, idx - 900):idx])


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
