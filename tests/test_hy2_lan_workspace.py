"""HY2「局域网开放」真的能开 + 工作区对齐 + 日志操作统一 —— 回归测试。

用户实测的三件事，逐条钉住（前端 .tsx 跑不了 node import，沿用本项目既有的
"扫源码钉结构"口径；后端用真函数 + mock 的 kctl 返回）：

  1. "操作日志里 `client.lan.open` **返回 ok 两次**，但界面显示黄色告警"
     → 根因是 PCC 调的是内核的占位命令 `client lan on`（内核回 UNSUPPORTED）。
       现在的契约是 `kctl client lan --listen <ip:port> --proto both`，成功必须回
       **绿色**数据（listen / urls / primary），失败/回滚必须回**红色**（内核原文），
       只有内核确实太旧时才是"这台机器的内核不支持，请先更新 kctl"。
  2. "客户端角色的 HY2 工作区和其他三个内核格格不入，多了一些东西"
     → 客户端角色的 Tab 与其它内核同一套；HY2 专属内容收进「高级」。
  3. "日志有两个入口：运维中心有完整操作，工作区里的日志只能看"
     → 工作区「日志」Tab 必须与「运维中心 → 内核日志」同一套操作：
       刷新 / 下载 / 清空（admin + 二次确认 + 审计；文件先备份；journal 只做视图级）。
"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WEB = os.path.join(ROOT, "web", "src")
sys.path.insert(0, os.path.join(ROOT, "server"))

from pcc import lan  # noqa: E402

HY2_LOOPBACK = "socks5:\n  listen: 127.0.0.1:26542\nhttp:\n  listen: 127.0.0.1:26543\n"
CAPS_OK = {"commands": {"client.lan": {"supported": True, "since": 14,
                                       "options": ["--listen", "--proto", "--allow-lan"]}}}


def _read(*parts: str) -> str:
    with open(os.path.join(*parts), encoding="utf-8") as fh:
        return fh.read()


def _fn_body(src: str, header: str) -> str:
    """截取一个函数/组件从 header 到下一个顶层 `export function` / 注释块的正文。"""
    i = src.index(header)
    j = len(src)
    for marker in ("\n/* ----------", "\nexport function ", "\nfunction "):
        k = src.find(marker, i + len(header))
        if k != -1:
            j = min(j, k)
    return src[i:j]


class _LanBase(unittest.TestCase):
    LAN_IP = "192.0.2.178"

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="pcc-hy2lan-")
        self._old = {k: os.environ.get(k) for k in
                     ("PCC_LAN_IP", "PCC_UNIT_DIR", "PCC_KERNEL_HYSTERIA2_DIR")}
        os.environ["PCC_LAN_IP"] = self.LAN_IP
        os.environ["PCC_UNIT_DIR"] = os.path.join(self.tmp, "systemd")
        os.makedirs(os.environ["PCC_UNIT_DIR"], exist_ok=True)
        d = os.path.join(self.tmp, "hysteria2")
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "current.yaml"), "w", encoding="utf-8") as fh:
            fh.write(HY2_LOOPBACK)
        os.environ["PCC_KERNEL_HYSTERIA2_DIR"] = d
        self.dir = d
        self._patchers = [
            mock.patch.object(lan, "_has_binary", return_value=True),
            mock.patch.object(lan, "tcp_probe", return_value=False),
        ]
        for p in self._patchers:
            p.start()

    def tearDown(self):
        for p in reversed(self._patchers):
            p.stop()
        for k, v in self._old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


class OpenToLanGreenContract(_LanBase):
    """成功路径：PCC 必须回绿色数据（前端只画，不再自己拼）。"""

    def _open(self, payload=None, caps=None):
        payload = payload or {
            "ok": True, "code": "OK", "message": "已写入并确认生效: socks5=…",
            "listen": {"socks5": "192.0.2.178:26542", "http": "192.0.2.178:26543"},
            "lan_urls": ["http://192.0.2.178:26543", "socks5://192.0.2.178:26542"],
            "changed": True, "restarted": True, "warning": "", "close_command": "…",
        }
        with mock.patch.object(lan.kernelcli, "capabilities",
                               return_value=caps or CAPS_OK), \
             mock.patch.object(lan.kernelcli, "call",
                               return_value={"ok": True, "data": payload,
                                             "_duration_ms": 42}) as called:
            return lan.open_to_lan("hysteria2"), called

    def test_calls_the_real_listen_command(self):
        res, called = self._open()
        self.assertTrue(res["ok"])
        called.assert_called_once_with(
            "hysteria2", "client", "lan", "--listen", "192.0.2.178:26542",
            "--proto", "both", timeout=180.0)

    def test_green_payload_has_what_the_ui_shows(self):
        res, _ = self._open()
        self.assertEqual(res["code"], "OK")
        self.assertEqual(res["listen"]["socks5"], "192.0.2.178:26542")
        self.assertEqual(res["primary"], "socks5://192.0.2.178:26542")
        self.assertIn("http://192.0.2.178:26543", res["urls"])
        self.assertTrue(res["restarted"])
        self.assertTrue(res["changed"])
        # 成功时**不许**再带"缺能力/请给命令"的字段（那正是黄色告警的来源）
        self.assertNotIn("unsupported", res)
        self.assertFalse(res.get("needs_kernel_support"))

    def test_default_target_is_lan_ip_plus_existing_socks_port(self):
        res, called = self._open()
        self.assertEqual(res["target"], "192.0.2.178:26542")
        # 默认写具体局域网 IP（比 0.0.0.0 窄）→ 不需要 --allow-lan
        self.assertNotIn("--allow-lan", called.call_args[0])

    def test_wildcard_target_needs_allow_lan_flag(self):
        with mock.patch.object(lan.kernelcli, "capabilities", return_value=CAPS_OK), \
             mock.patch.object(lan.kernelcli, "call",
                               return_value={"ok": True, "data": {"listen": {}, "lan_urls": []}}) as called:
            lan.open_to_lan("hysteria2", listen="0.0.0.0:26542")
        args = called.call_args[0]
        self.assertIn("0.0.0.0:26542", args)
        self.assertIn("--allow-lan", args, "0.0.0.0 必须显式带上安全闸")

    def test_wildcard_warning_is_passed_through(self):
        payload = {"ok": True, "code": "OK", "listen": {"socks5": "0.0.0.0:26542"},
                   "lan_urls": ["socks5://192.0.2.178:26542"],
                   "warning": "监听 0.0.0.0 = 代理暴露到整个局域网", "changed": True,
                   "restarted": True}
        res, _ = self._open(payload=payload)
        self.assertIn("暴露", res["warning"])


class OpenToLanRedContract(_LanBase):
    """失败/回滚路径：必须回红色数据，并**带内核原文**（不美化、不吞）。"""

    def test_rolled_back_keeps_kernel_error_and_manual_commands(self):
        err = lan.kernelcli.CliError(
            "hysteria2", "ROLLED_BACK",
            "写入后没确认成功。内核原文: FATAL failed to initialize client",
            {"rolled_back": True, "rollback_verified": True, "failed_step": "rollback",
             "kernel_error": "FATAL failed to initialize client",
             "backup": "/tmp/hy2-client-lan-bak/current.yaml-1.yaml",
             "manual_commands": ["cp /tmp/x /root/catmi/hy2_client/current.yaml"]})
        with mock.patch.object(lan.kernelcli, "capabilities", return_value=CAPS_OK), \
             mock.patch.object(lan.kernelcli, "call", side_effect=err):
            res = lan.open_to_lan("hysteria2")
        self.assertFalse(res["ok"])
        self.assertEqual(res["code"], "ROLLED_BACK")
        self.assertTrue(res["rolled_back"])
        self.assertTrue(res["rollback_verified"])
        self.assertEqual(res["failed_step"], "rollback")
        self.assertIn("FATAL failed to initialize client", res["kernel_error"])
        self.assertIn("内核原文", res["reason"])
        self.assertTrue(res["manual_commands"])
        self.assertTrue(res["backup"].endswith(".yaml"))
        # 回滚是内核做的，PCC 不该甩"请你自己改 yaml"的黄告警
        self.assertFalse(res.get("needs_kernel_support"))

    def test_kernel_without_capability_says_update_kctl(self):
        with mock.patch.object(lan.kernelcli, "capabilities", return_value=None), \
             mock.patch.object(lan.kernelcli, "call") as called:
            res = lan.open_to_lan("hysteria2")
        called.assert_not_called()
        self.assertTrue(res["unsupported"])
        self.assertTrue(res["needs_kernel_support"])
        self.assertIn("这台机器的内核不支持", res["reason"])
        self.assertIn("更新 kctl", res["reason"])
        self.assertTrue(res["suggested_commands"])

    def test_no_lan_ip_refuses_instead_of_guessing(self):
        with mock.patch.object(lan.kernelcli, "capabilities", return_value=CAPS_OK), \
             mock.patch.object(lan, "local_ips", return_value=[]), \
             mock.patch.object(lan.kernelcli, "call") as called:
            res = lan.open_to_lan("hysteria2")
        called.assert_not_called()
        self.assertFalse(res["ok"])
        self.assertEqual(res["code"], "NO_LAN_IP")


class EntryCapabilityTest(_LanBase):
    def test_entry_exposes_the_capability_block(self):
        with mock.patch.object(lan.kernelcli, "capabilities", return_value=CAPS_OK):
            e = lan.entry("hysteria2")
        self.assertTrue(e["client_lan_capability"]["supported"])
        self.assertEqual(e["client_lan_capability"]["since"], 14)
        self.assertTrue(e["action"]["available"])
        self.assertFalse(e["action"]["needs_kernel_support"])


# ------------------------------------------------------------------ 前端接线
class Hy2ClientAccessCardTest(unittest.TestCase):
    """"开放到局域网"必须在这张卡上出现**能开**的按钮 + 绿/红两种结果。"""

    @classmethod
    def setUpClass(cls):
        cls.src = _read(WEB, "components", "Hy2Workspace.tsx")
        cls.card = _fn_body(cls.src, "export function Hy2ClientAccessCard")

    def test_card_posts_to_the_real_endpoint(self):
        self.assertIn("/api/client/lan/open", self.card)
        self.assertIn("kernel: 'hysteria2'", self.card)
        self.assertIn("/api/client/lan'", self.card, "卡片要读真实监听（lan.view）")

    def test_green_success_renders_lan_address_and_copy(self):
        self.assertIn("已开放到局域网", self.card)
        self.assertIn("result.listen?.socks5", self.card)
        self.assertIn("copyText", self.card, "socks5:// 地址必须可复制")
        self.assertIn("close_command", self.card, "必须告诉用户怎么改回仅本机")

    def test_red_failure_shows_kernel_raw_text(self):
        self.assertIn("result.kernel_error", self.card)
        self.assertIn("内核原文", self.card)
        self.assertIn("rolled_back", self.card)
        self.assertIn("rollback_verified", self.card)

    def test_unsupported_copy_exactly_says_update_kctl(self):
        self.assertIn("这台机器的内核不支持，请先更新 kctl", self.card)


class ClientWorkspaceAlignmentTest(unittest.TestCase):
    """客户端角色的 HY2 与另外三个内核同一套 Tab；多出来的东西收进「高级」。"""

    @classmethod
    def setUpClass(cls):
        cls.src = _read(WEB, "pages", "KernelWorkspace.tsx")

    def test_extra_tabs_are_server_only(self):
        self.assertIn("const showHy2ExtraTabs = isHy2 && currentRole === 'server'", self.src)
        self.assertIn("if (showHy2ExtraTabs) extra.push(HY2_TAB, HY2_SHUNT_TAB)", self.src)
        # 日常 Tab 条只有通用的五个 + 高级（客户端不再多出两个）
        self.assertIn("const TABS: { id: TabId; label: string; icon: LucideIcon }[] = [", self.src)
        self.assertIn("{ id: 'advanced', label: '高级', icon: SlidersHorizontal }", self.src)

    def test_hy2_extras_live_in_advanced_for_clients(self):
        adv = self.src[self.src.index("const ADVANCED_TAB"):]
        self.assertIn("这个内核是干什么的（说明）", adv)
        self.assertIn("一键体检（14 项）", adv)
        self.assertIn("<Hy2NodesRelayTab />", adv)
        self.assertIn("<Hy2ShuntTab />", adv)
        self.assertIn("<Hy2FeaturesCard />", adv)
        self.assertIn("isHy2 && currentRole === 'client'", adv)

    def test_top_of_workspace_is_identical_for_clients(self):
        head = self.src[:self.src.index("<Tabs")]
        self.assertIn("{isHy2 && currentRole === 'server' && <Hy2IntroBar role={currentRole} />}", head)
        self.assertIn("{isHy2 && currentRole === 'server' && <Hy2Doctor />}", head)

    def test_overview_card_order_is_shared(self):
        ov = self.src[self.src.index("{activeTab === 'overview' && ("):]
        i_sem = ov.index("<InstallSemantics")
        i_over = ov.index("<OverviewTab")
        i_card = ov.index("<Hy2ClientAccessCard")
        self.assertLess(i_sem, i_over, "安装语义在最前")
        self.assertLess(i_over, i_card, "内核特有卡排在通用概览之后（与其它内核同顺序）")


class WorkspaceLogsParityTest(unittest.TestCase):
    """工作区「日志」= 运维中心「内核日志」同一套操作（刷新/下载/清空）。"""

    @classmethod
    def setUpClass(cls):
        cls.src = _read(WEB, "pages", "KernelWorkspace.tsx")
        cls.body = _fn_body(cls.src, "function WorkspaceLogsTab(")

    def test_refresh_download_clear_are_all_wired(self):
        for text in ("/api/kernels/logs", "/download?", "/clear"):
            self.assertIn(text, self.body, text)
        self.assertIn("刷新", self.body)
        self.assertIn("下载", self.body)
        self.assertIn("清空", self.body)

    def test_clear_keeps_the_danger_semantics(self):
        """清空日志仍然是危险动作，但确认方式改成"勾选框 + 主按钮"。

        用户反馈："要确认的就一个 Y/N 就好了，不要让我输特别多。" 所以前端不再
        让人手打来源 id / CLEAR：一个勾选框 + 「确认清空」按钮，后端要求的
        `confirm` 字段由前端自动填（护栏还在后端，用户只点一次）。
        """
        # 护栏：后端仍要求 confirm=来源 id；前端自动填，不需要用户输入
        self.assertIn("confirm: clearing.id", self.body)
        self.assertIn("ackClear", self.body, "必须有勾选框状态")
        self.assertIn("type=\"checkbox\"", self.body, "确认方式是勾选框，不是输入框")
        self.assertNotIn("confirmText", self.body, "不再让人手打确认字样")
        self.assertIn("dry_run", self.body, "必须先能预览")
        self.assertIn("backup: true", self.body, "文件日志先备份再 truncate")
        self.assertIn("physical:false", self.body, "journal 只做视图级清空，必须如实标注")
        self.assertIn("审计", self.body)

    def test_clear_button_is_gated_by_the_checkbox(self):
        self.assertIn("const confirmOk = !!clearing && ackClear", self.body)
        self.assertIn("disabled={busy || !confirmOk}", self.body)

    def test_logs_tab_uses_the_shared_component(self):
        self.assertIn("<WorkspaceLogsTab projectId={projectId}", self.src)
        self.assertNotIn("<LogsTab project=", self.src,
                         "旧的『只能看』列表不许再挂上去")


if __name__ == "__main__":
    unittest.main()
