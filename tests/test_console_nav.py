"""「内核工作区 → 网页终端」的两条硬规则（用户踩过两次，都是有明确路径的 bug）。

背景：用户的操作路径是 **内核 → 工作区 → 「协议」Tab → 点里面的项 → 跳进了终端**。
根因有两条，都由 `web/src/lib/consoleNav.ts` 这一份纯函数负责收口：

  1. **HY2 的建节点不该走 pty**：`node.create` 在 manifest 里是交互式 PTY 菜单，
     但 HY2 有 `kctl server node create` 这条非交互写入口，Web 里有带默认值与校验的表单。
     `NodesTab` 与 `ProtocolsTab` 都必须走**同一个函数**（`openNodeCreate` → `nodeCreateGoesToForm`），
     不许各写一份（上一轮只修了 `NodesTab`，于是「协议」Tab 里点「创建」还是跳终端）。
  2. **跳终端必须带 `intent=menu`**：不带的话 `NodeConsole` 会退回"先选主机 / 项目 /
     角色 / 菜单"的普通模式，等于没有直达。URL 一律由 `consoleUrl()` 拼，
     页面里不许再手写 `/console?…`（本文件会扫源码钉住这点）。

`consoleNav.ts` 是**无依赖的纯 TS**，所以这里用 node 直接 import 它来做真值测试
（Node ≥ 22 自带类型剥离）。没有 node 的环境退化成源码自查，测试仍然有意义、不空转。
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from urllib.parse import parse_qs, urlparse

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))

WEB = os.path.join(ROOT, "web", "src")
NAV = os.path.join(WEB, "lib", "consoleNav.ts")
EGRESS = os.path.join(WEB, "lib", "hy2Egress.ts")
NODE = shutil.which("node")

#: node 太旧（不认 .ts）时的特征，遇到就整类跳过，而不是把测试判红
_OLD_NODE = ("ERR_UNKNOWN_FILE_EXTENSION", "Unknown file extension",
             "ERR_UNSUPPORTED_ESM_URL_SCHEME", "Cannot use import statement")


def _read(*parts: str) -> str:
    with open(os.path.join(*parts), encoding="utf-8") as fh:
        return fh.read()


def run_ts(module_path: str, body: str):
    """在 node 里 import 一个 .ts 模块并跑一段表达式，返回它 JSON 化的结果。

    `body` 是一个 IIFE 的函数体，里面可以用 `m`（模块命名空间）。
    """
    driver = (
        "import { pathToFileURL } from 'node:url'\n"
        "const m = await import(pathToFileURL(process.argv[2]).href)\n"
        "const out = (() => {\n" + body + "\n})()\n"
        "console.log(JSON.stringify(out))\n"
    )
    tmp = tempfile.mkdtemp(prefix="pcc-nav-")
    path = os.path.join(tmp, "driver.mjs")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(driver)
    proc = subprocess.run([NODE, "--no-warnings", path, module_path],
                          capture_output=True, text=True, timeout=60)
    if proc.returncode != 0:
        if any(sig in proc.stderr for sig in _OLD_NODE):
            raise unittest.SkipTest(f"node 版本太旧，不支持直接 import .ts：{proc.stderr[:120]}")
        raise AssertionError(f"node 跑 {os.path.basename(module_path)} 失败：\n{proc.stderr}")
    return json.loads(proc.stdout.strip().splitlines()[-1])


@unittest.skipUnless(NODE, "本机没有 node，跳过纯函数真值测试（源码自查仍在跑）")
class ConsoleUrlTest(unittest.TestCase):
    """`consoleUrl()`：拼出来的 URL 必须带 intent=menu + 正确的 project/role。"""

    @classmethod
    def setUpClass(cls):
        cls.out = run_ts(NAV, r"""
          const menu = m.consoleUrl({ hostId: 'local', projectId: 'hysteria2', role: 'server' })
          const act = m.consoleUrl({ hostId: 'h1', projectId: 'xray', role: 'client',
                                     actionId: 'core.install.client' })
          const weird = m.consoleUrl({ hostId: 'h 1', projectId: 'sing-box', role: 'server',
                                       actionId: 'a&b=c?d' })
          return { menu, act, weird, intent: m.CONSOLE_INTENT_MENU }
        """)

    def _q(self, url: str) -> dict:
        parsed = urlparse(url)
        self.assertEqual(parsed.path, "/console")
        return {k: v[0] for k, v in parse_qs(parsed.query).items()}

    def test_every_url_carries_intent_menu(self):
        self.assertEqual(self.out["intent"], "menu")
        for key in ("menu", "act", "weird"):
            q = self._q(self.out[key])
            self.assertEqual(q.get("intent"), "menu", f"{key} 少了 intent=menu：{self.out[key]}")

    def test_project_and_role_come_from_the_entry_not_the_instance(self):
        q = self._q(self.out["act"])
        self.assertEqual(q["project"], "xray")
        # 客户端入口必须带 client：带 server 会落到服务端菜单（用户抱怨过）
        self.assertEqual(q["role"], "client")
        self.assertEqual(q["host"], "h1")
        self.assertEqual(q["action"], "core.install.client")

    def test_menu_target_has_no_action(self):
        q = self._q(self.out["menu"])
        self.assertEqual(q["project"], "hysteria2")
        self.assertEqual(q["role"], "server")
        self.assertNotIn("action", q, "「进入原生菜单」不该钉死某条动作")

    def test_values_are_url_encoded(self):
        q = self._q(self.out["weird"])
        self.assertEqual(q["host"], "h 1")
        self.assertEqual(q["project"], "sing-box")
        self.assertEqual(q["action"], "a&b=c?d")

    def test_query_keys_are_exactly_the_expected_set(self):
        self.assertEqual(set(self._q(self.out["menu"])),
                         {"host", "project", "role", "intent"})
        self.assertEqual(set(self._q(self.out["act"])),
                         {"host", "project", "role", "intent", "action"})


@unittest.skipUnless(NODE, "本机没有 node，跳过纯函数真值测试（源码自查仍在跑）")
class NodeCreateDispatchTest(unittest.TestCase):
    """HY2 的建节点一律走 Web 表单；其它内核 / 其它动作仍走原来的路。"""

    @classmethod
    def setUpClass(cls):
        cases = [
            ("hysteria2", "node.create"),
            ("hysteria2", "node.create.tokyo"),
            ("hysteria2", None),
            ("hysteria2", ""),
            ("hysteria2", "node.batch_create"),
            ("hysteria2", "node.delete"),
            ("hysteria2", "core.install.server"),
            ("xray", "node.create"),
            ("xray", None),
            ("", "node.create"),
        ]
        body = (
            "return " + json.dumps(cases, ensure_ascii=False) + ".map(([p, a], i) => ({\n"
            "  i, project: p, action: a,\n"
            "  form: m.nodeCreateGoesToForm(p, a),\n"
            "  isCreate: m.isNodeCreateAction(a),\n"
            "}))"
        )
        cls.rows = {r["i"]: r for r in run_ts(NAV, body)}
        cls.tab = run_ts(NAV, "return { tab: m.HY2_NODE_FORM_TAB, menu: m.menuTarget('h','p','server') }")

    def test_hy2_create_goes_to_the_form(self):
        for i in (0, 1, 2, 3):
            self.assertTrue(self.rows[i]["form"],
                            f"HY2 的创建入口应该切到 Web 表单，不是开终端：{self.rows[i]}")

    def test_hy2_non_create_actions_keep_the_old_path(self):
        # 导出全部节点 / 删除节点：真实存在的原生菜单，不能假装有 Web 表单
        for i in (4, 5, 6):
            self.assertFalse(self.rows[i]["form"], self.rows[i])
            self.assertFalse(self.rows[i]["isCreate"], self.rows[i])

    def test_other_kernels_are_untouched(self):
        for i in (7, 8, 9):
            self.assertFalse(self.rows[i]["form"], self.rows[i])

    def test_form_tab_id_matches_the_workspace_tab(self):
        # KernelWorkspace 的 TabId 与这个常量必须是同一个值，否则切不过去。
        # PCC 2.1：建节点表单从「节点与中继」搬到了「节点」Tab —— 那本来就是节点该在的地方
        # （用户："我发现节点里面没有，而是在『节点与中继』里面有这个东西"）。
        self.assertEqual(self.tab["tab"], "nodes")
        src = _read(WEB, "pages", "KernelWorkspace.tsx")
        self.assertIn("'nodes'", src)
        self.assertIn("HY2_NODE_FORM_TAB", src)
        # 中继页的旧 id 仍在（现在叫「中继与分流」，只放中继/分流，不再有节点表）
        self.assertIn("'hy2nodes'", src)


@unittest.skipUnless(NODE, "本机没有 node，跳过纯函数真值测试（源码自查仍在跑）")
class DomainExplainTest(unittest.TestCase):
    """「我 gpt.com 想从指定出口出来」——界面要能**看得见**它落到哪。"""

    @classmethod
    def setUpClass(cls):
        rules = [
            {"index": 1, "raw": "reject(geoip:cn)", "outbound": "reject", "match": "geoip:cn",
             "kind": "ip", "kind_label": "GeoIP 数据库", "malformed": False,
             "outbound_in_list": False, "outbound_builtin": True},
            {"index": 2, "raw": "socks01(suffix:gpt.com)", "outbound": "socks01",
             "match": "suffix:gpt.com", "kind": "domain", "kind_label": "域名",
             "malformed": False, "outbound_in_list": True, "outbound_builtin": False},
            {"index": 3, "raw": "direct(all)", "outbound": "direct", "match": "all",
             "kind": "all", "kind_label": "全部流量", "malformed": False,
             "outbound_in_list": False, "outbound_builtin": True},
        ]
        egress = {
            "available": True, "node": "default", "mode": "acl+outbounds",
            "default_outbound": "socks01", "default_kind": "outbound",
            "outbounds": [], "rules": rules, "counts": {"outbounds": 1, "rules": 3},
            "empty": False, "empty_reason": "", "unavailable_reason": "", "note": "",
            "supported_types": ["direct", "socks5", "http"], "writable_types": ["socks5", "http"],
            "unsupported_types": ["vmess"], "capability_note": "",
            "write": {"available": False, "reason": "", "blocked_by": [],
                      "kernel_requirement": ""},
        }
        empty = dict(egress, rules=[], outbounds=[], counts={"outbounds": 0, "rules": 0},
                     default_outbound="", default_kind="direct", empty=True)
        body = f"""
          const eg = {json.dumps(egress, ensure_ascii=False)}
          const none = {json.dumps(empty, ensure_ascii=False)}
          return {{
            gpt: m.explainDomain(eg, 'gpt.com'),
            gptText: m.explainDomainText(eg, 'gpt.com'),
            sub: m.explainDomain(eg, 'chat.gpt.com'),
            other: m.explainDomain(eg, 'example.org'),
            otherText: m.explainDomainText(eg, 'example.org'),
            nothing: m.explainDomain(none, 'gpt.com'),
            nothingText: m.explainDomainText(none, 'gpt.com'),
          }}
        """
        cls.out = run_ts(EGRESS, body)

    def test_domain_rule_is_shown_as_the_hit(self):
        hit = self.out["gpt"]
        self.assertEqual(hit["via"], "rule")
        self.assertEqual(hit["rule"]["index"], 2)
        self.assertEqual(hit["outbound"], "socks01")
        self.assertIn("gpt.com", self.out["gptText"])
        self.assertIn("socks01", self.out["gptText"])

    def test_subdomain_also_hits_the_suffix_rule(self):
        self.assertEqual(self.out["sub"]["outbound"], "socks01")

    def test_everything_else_falls_to_the_all_rule(self):
        hit = self.out["other"]
        self.assertEqual(hit["via"], "rule")
        self.assertEqual(hit["outbound"], "direct")
        self.assertTrue(hit["uncertainBefore"], "前面有 geoip 规则，必须标「结论可能不准」")
        self.assertIn("direct", self.out["otherText"])

    def test_no_rule_means_default_outbound_not_direct(self):
        self.assertEqual(self.out["nothing"]["via"], "default")
        self.assertIn("默认出口", self.out["nothingText"])
        self.assertNotIn("命中第", self.out["nothingText"])

    def test_blank_input_asks_for_a_domain_instead_of_guessing(self):
        text = run_ts(EGRESS, "return m.explainDomainText(null, '  ')")
        self.assertIn("域名", text)


class SourceWiringTest(unittest.TestCase):
    """源码自查（不需要 node）：拼 URL 只有一处、两处创建入口共用同一个函数。"""

    def test_console_url_module_is_the_single_source(self):
        src = _read(NAV)
        self.assertIn("export function consoleUrl", src)
        self.assertIn("CONSOLE_INTENT_MENU", src)
        self.assertIn("export function nodeCreateGoesToForm", src)
        self.assertIn("export function isNodeCreateAction", src)

    def test_no_page_hand_writes_a_console_url(self):
        """页面里不许手写 `/console?…`：漏一个 `intent=menu` 就退回普通模式。"""
        offenders = []
        for base, _dirs, files in os.walk(WEB):
            for name in files:
                if not name.endswith((".ts", ".tsx")):
                    continue
                path = os.path.join(base, name)
                rel = os.path.relpath(path, WEB)
                if rel.replace(os.sep, "/") == "lib/consoleNav.ts":
                    continue      # 唯一允许拼 URL 的地方
                text = _read(path)
                # 路由注册（path="/console"）不算拼 URL
                if "/console?" in text:
                    offenders.append(rel)
        self.assertEqual(offenders, [], f"这些文件还在手写终端 URL：{offenders}")

    def test_workspace_uses_console_url_for_every_pty_hop(self):
        src = _read(WEB, "pages", "KernelWorkspace.tsx")
        self.assertIn("consoleUrl(actionTarget(", src)
        self.assertIn("consoleUrl(menuTarget(", src)

    def test_install_panel_also_goes_direct(self):
        src = _read(WEB, "components", "KernelInstall.tsx")
        self.assertIn("consoleUrl(", src)
        self.assertIn("actionTarget(", src)

    def test_both_create_entry_points_share_one_function(self):
        """`NodesTab` 的「添加节点」与 `ProtocolsTab` 的「创建」必须是同一份实现。"""
        src = _read(WEB, "pages", "KernelWorkspace.tsx")
        self.assertIn("onAdd={() => openNodeCreate()}", src)
        self.assertIn("onCreate={openNodeCreate}", src)
        self.assertEqual(src.count("const openNodeCreate = useCallback("), 1,
                         "openNodeCreate 只能有一份实现")
        # 旧的「在 NodesTab 里内联判断 HY2」写法必须已经消失
        self.assertNotIn("if (isHy2) { setTab('hy2nodes')", src)
        # ProtocolsTab 自己也把创建交给 onCreate，而不是直接 onRun
        self.assertIn("onCreate: (a?: ActionDef | null, proto?: string) => void", src)

    def test_run_action_checks_hy2_before_the_pty_branch(self):
        src = _read(WEB, "pages", "KernelWorkspace.tsx")
        head = src.index("const runAction = (a: ActionDef) => {")
        body = src[head:head + 1400]
        self.assertLess(body.index("nodeCreateGoesToForm"), body.index("ptyIds.has("),
                        "HY2 建节点的判断必须排在 pty 分派之前")

    def test_node_console_direct_mode_is_a_real_landing_page(self):
        """直达模式：能返回工作区、不再问主机/项目/角色、显式动作一进来就附着。"""
        src = _read(WEB, "pages", "NodeConsole.tsx")
        self.assertIn("/cores/${initial.project}", src)          # 一键回工作区
        self.assertIn("initial.intent === 'menu'", src)
        self.assertIn("const explicit = !!initial.action", src)  # 带 action 的入口也会附着
        self.assertIn("其它动作", src)
        self.assertIn("moreActions", src)

    def test_hy2_workspace_has_the_egress_tab(self):
        src = _read(WEB, "pages", "KernelWorkspace.tsx")
        self.assertIn("出站与分流", src)
        self.assertIn("Hy2ShuntTab", src)
        comp = _read(WEB, "components", "Hy2Workspace.tsx")
        self.assertIn("export function Hy2ShuntTab", comp)
        # 空态 + "我会怎么配" + 支持/不支持清单都要在界面上
        self.assertIn("还没有出站与规则", comp)
        self.assertIn("我会怎么配", comp)
        self.assertIn("Hysteria2 支持什么出口", comp)


class WorkspaceInformationArchitectureTest(unittest.TestCase):
    """工作区的 IA 三条硬规则（详细断言在 `test_workspace_ia.py`，这里只钉住导航相关的那一半）。

    用户反馈："我无法分别是安装的是**我的那个项目**的东西，还是安装这个**内核**" ——
    所以「安装/更新」必须在界面上被拆成三块，而不是一句混在一起的"安装更新"。
    """

    def setUp(self):
        self.src = _read(WEB, "pages", "KernelWorkspace.tsx")

    def test_install_and_update_are_split_into_three_blocks(self):
        for title in ("① ${kname(", "② 内核工具（kctl）", "③ PCC 自身"):
            self.assertIn(title, self.src, f"缺区块标题：{title}")
        # ③ 必须自己说清"不影响内核"
        self.assertIn("不影响内核", self.src)

    def test_update_kernel_button_exists_with_explicit_wording(self):
        # 用户原话："比如更新内核这个按钮我好像没找到"
        self.assertIn("更新内核（当前", self.src)
        self.assertIn("最新版本由内核脚本决定", self.src)
        self.assertIn("core.update_kernel", self.src)

    def test_advanced_tab_is_last_and_not_the_default(self):
        self.assertIn("{ id: 'advanced', label: '高级'", self.src)
        self.assertIn("useState<TabId>('overview')", self.src)
        self.assertNotIn("useState<TabId>('advanced')", self.src)

    def test_console_url_helpers_are_still_the_single_source(self):
        """IA 改造没有把「跳终端」拉回手写 URL（这条是上一轮的回归护栏）。"""
        self.assertIn("consoleUrl(menuTarget(", self.src)
        self.assertNotIn("/console?", self.src)


if __name__ == "__main__":
    unittest.main()
