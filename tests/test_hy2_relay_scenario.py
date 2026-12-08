"""中继场景向导 + 「两套认证」说明的回归测试（纯读源码 / 纯函数，不起任何服务）。

用户真实场景：
```
CC（客户端）──HY2 隧道──> RN（中继服务端）───> 目标服务器:某端口（该端口本身是一个 HY2 节点）
```
他问"这里面有两套密码和认证，客户端这边怎么配置？"

结论（已与内核实现逐条核对）：
  * 第一套 = 隧道认证（CC→RN 那个 HY2 节点自己的 auth/obfs/ECH）；
  * 第二套 = 目标服务自己的认证；
  * 中继只搬字节流，**不解析也不使用**目标的认证 → 客户端只在最外层配一次。

这一组测试盯四件事：
  1. 判定逻辑（`web/src/lib/hy2RelayScenario.ts`）：三个问题的分支、缺输入、低位端口、UDP 口径；
  2. 向导接线：3 个问题 + 「填入下面的表单」+ "目标自己的账号密码不用填"；
  3. 「这是什么」折叠说明（默认折叠、3 行内讲清两套认证）；
  4. `docs/14-relay-explained.md`：三段图、两套认证、逐字段示例、3 个常见错误，且命令与
     `vendor/kctl/hysteria2/kctl.sh` 现状一致（grep 核对）。
"""
from __future__ import annotations

import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WEB = os.path.join(ROOT, "web", "src")
DOCS = os.path.join(ROOT, "docs")
KCTL = os.path.join(ROOT, "vendor", "kctl", "hysteria2", "kctl.sh")
sys.path.insert(0, os.path.join(ROOT, "server"))


def _read(*parts: str) -> str:
    with open(os.path.join(*parts), encoding="utf-8") as fh:
        return fh.read()


class ScenarioLogicTest(unittest.TestCase):
    """判定逻辑（纯函数）：三个问题 → 「CC 上填什么」。"""

    def setUp(self):
        self.lib = _read(WEB, "lib", "hy2RelayScenario.ts")

    def test_exports_the_plan_entrypoint(self):
        self.assertIn("export function planRelayScenario(", self.lib)
        self.assertIn("export function suggestLocalPort(", self.lib)
        self.assertIn("export function scenarioSummary(", self.lib)
        self.assertIn("export const RELAY_REACH_OPTIONS", self.lib)

    def test_three_questions_are_the_only_inputs(self):
        # ① 网段 ② 协议 ③ 要不要认证（+ 目标端口/内网地址这两个必填输入）
        for key in ("reach:", "proto:", "auth:", "targetPort:", "lanHost", "publicHost"):
            self.assertIn(key, self.lib, key)

    def test_server_local_maps_to_loopback_of_the_server(self):
        self.assertIn("host = '127.0.0.1'", self.lib)
        self.assertIn("127.x 是服务端**自己**的回环", self.lib)

    def test_missing_inputs_are_reported_not_guessed(self):
        self.assertIn("missing.push('目标端口（1-65535）')", self.lib)
        self.assertIn("missing.push(input.reach === 'server-lan'", self.lib)
        # host 只允许安全字符（不带 scheme/路径）
        self.assertIn("HOST_RE", self.lib)
        self.assertIn("不要带 http:// 或路径", self.lib)

    def test_low_port_gets_a_stable_suggestion(self):
        self.assertIn("if (targetPort >= 1024) return targetPort", self.lib)
        self.assertIn("10000 + targetPort", self.lib)
        self.assertIn("低位端口", self.lib)

    def test_auth_note_says_the_target_password_is_not_configured_here(self):
        self.assertIn("**这里没有第二套密码要填**", self.lib)
        self.assertIn("不解析也不使用它的认证", self.lib)
        self.assertIn("PCC 上只需要第 1 步那一次隧道认证", self.lib)

    def test_udp_is_honest_about_success_rate(self):
        self.assertIn("udpForwarding", self.lib)
        self.assertIn("成功率取决于链路", self.lib)
        self.assertIn("20s", self.lib)
        self.assertIn("tcp_connect_ok", self.lib)


class WizardWiringTest(unittest.TestCase):
    """向导接线：三个问题 + 把结果填进表单 + 「这是什么」折叠说明。"""

    def setUp(self):
        self.src = _read(WEB, "components", "Hy2RelayWizard.tsx")

    def test_wizard_uses_the_pure_planner(self):
        self.assertIn("planRelayScenario", self.src)
        self.assertIn("scenarioSummary", self.src)
        self.assertIn("RELAY_REACH_OPTIONS", self.src)

    def test_three_questions_are_rendered_in_order(self):
        for label in ("① 目标在哪个网段可达？", "② 目标端口是什么协议？",
                      "③ 目标本身要不要认证？"):
            self.assertIn(label, self.src, label)

    def test_result_fills_the_form_but_writes_nothing(self):
        self.assertIn("填入下面的表单", self.src)
        self.assertIn("setLocal(String(scPlan.localPort))", self.src)
        self.assertIn("setRemote(scPlan.remoteAddr)", self.src)
        # 明确说"本步不写任何文件"（写入仍是 mapping add + apply）
        self.assertIn("本步不写任何文件", self.src)
        self.assertIn("server relay mapping add", _read(WEB, "lib", "hy2RelayScenario.ts")
                      + self.src)

    def test_result_says_target_credentials_are_not_configured_here(self):
        self.assertIn("目标自己的账号密码：不用填在这里", self.src)

    def test_what_is_this_block_is_collapsed_and_explains_two_auth(self):
        # 默认折叠：<details><summary>…（不是一块常驻大段文字）
        self.assertIn("<details", self.src)
        # 折叠由 <details> 表达，标题不再重复"默认折叠"；两套认证仍必须在标题里点出来
        self.assertIn("这是什么？两套认证，但客户端只在最外层填一次", self.src)
        self.assertIn("第一套：隧道认证", self.src)
        self.assertIn("第二套：目标自己的认证", self.src)
        self.assertIn("不解析、也不使用", self.src)
        self.assertIn("docs/14-relay-explained.md", self.src)


class RelayExplainedDocTest(unittest.TestCase):
    """文档：三段场景、两套认证、逐字段示例、3 个常见错误、命令与 kctl 现状一致。"""

    def setUp(self):
        self.doc = _read(DOCS, "14-relay-explained.md")
        self.kctl = _read(KCTL)

    def test_has_the_three_hop_scenario_and_diagram(self):
        for needle in ("CC", "HY2 隧道", "RN", "目标", "tcpForwarding", "udpForwarding"):
            self.assertIn(needle, self.doc, needle)

    def test_states_both_authentication_sets_and_the_conclusion(self):
        self.assertIn("隧道认证", self.doc)
        self.assertIn("目标认证", self.doc)
        self.assertIn("不解析", self.doc)
        self.assertIn("只在最外层", self.doc)

    def test_has_field_by_field_example(self):
        for needle in ("本地端口", "远端地址", "协议", "127.0.0.1:10000", "10.0.0.6:80"):
            self.assertIn(needle, self.doc, needle)

    def test_lists_three_common_mistakes(self):
        self.assertIn("三个最常见的错误", self.doc)
        self.assertIn("远端填成", self.doc)
        self.assertIn("忘了放行本机防火墙", self.doc)
        self.assertIn("以为中继会", self.doc)

    def test_udp_caveat_is_stated(self):
        self.assertIn("udp_sent_only", self.doc)
        self.assertIn("成功率取决于链路", self.doc)

    def test_cloud_check_line_lives_only_in_docs(self):
        # 文档里允许有一句"本机都放行了还不行，再看服务商控制台"；界面里没有（见另一组测试）
        self.assertIn("云安全组", self.doc)

    def test_commands_in_the_doc_exist_in_the_current_kctl(self):
        for cmd in ("server relay probe", "server relay mapping list",
                    "server relay mapping add", "server relay mapping remove",
                    "server relay apply", "server relay server show",
                    "server relay server set"):
            self.assertIn(cmd, self.doc, cmd)             # 文档里写了
            key = '"' + cmd.replace(" ", ".") + '"'       # capabilities 里的 id
            self.assertIn(key, self.kctl, f"kctl 里没有 {cmd}（文档写过时了）")

    def test_probe_flags_match_kctl_contract(self):
        # kctl 的 options 是 --host/--port/--proto；文档里给的例子必须一致
        self.assertIn('"options": ["--host", "--port", "--proto"]', self.kctl)
        self.assertIn("--host H --port P [--proto tcp|udp]", self.doc)

    def test_doc_points_to_the_ui_place(self):
        self.assertIn("用我的场景生成配置", self.doc)
        self.assertIn("中继与分流", self.doc)


if __name__ == "__main__":       # pragma: no cover
    unittest.main()
