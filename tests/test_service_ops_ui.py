"""前端「简单操作」硬规则（PCC 2.1 · 用户抱怨"点启动感觉调用了终端"）。

用户原话：

    我点击启动，感觉它直接调用了终端，这种简单操作就尽量给个提示就好，
    不要去终端。可以有个启动动画，但去终端是多此一举。

前端这块只有三件事，全部钉在 `web/src/lib/serviceOps.ts` 这一份无依赖纯 TS 里：

  1. `service.start|stop|restart`（含 `.client`）判定 → 必须走直连接口；
  2. 成功 toast 说清单元与真实状态（`unit active`），失败 toast 首行是内核/systemd 原文；
  3. 失败 toast 带「查看日志」→ 工作区日志 Tab（`/cores/<id>?tab=logs`），
     **不**跳终端。

页面侧的硬约束（源码断言）：分派点里 `isServiceOp()` 必须排在 pty 判定**之前**；
常用操作条要内联转圈（`busy`）而不是导航；「原生菜单」保持独立 `<Link>`。

node ≥ 22 直接 import .ts（类型剥离）；老 node 退化成源码自查，测试不空转。
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))

WEB = os.path.join(ROOT, "web", "src")
SERVICE_OPS = os.path.join(WEB, "lib", "serviceOps.ts")
WORKSPACE = os.path.join(WEB, "pages", "KernelWorkspace.tsx")
UI = os.path.join(WEB, "components", "ui.tsx")
NODE = shutil.which("node")

_OLD_NODE = ("ERR_UNKNOWN_FILE_EXTENSION", "Unknown file extension",
             "ERR_UNSUPPORTED_ESM_URL_SCHEME", "Cannot use import statement",
             "Unexpected token 'export'")


def _read(*parts: str) -> str:
    with open(os.path.join(*parts), encoding="utf-8") as fh:
        return fh.read()


def run_ts(module_path: str, body: str):
    """node 里 import 一个 .ts 模块并跑一段 IIFE（`m` = 模块命名空间）。"""
    driver = (
        "import { pathToFileURL } from 'node:url'\n"
        "const m = await import(pathToFileURL(process.argv[2]).href)\n"
        "const out = (() => {\n" + body + "\n})()\n"
        "console.log(JSON.stringify(out))\n"
    )
    tmp = tempfile.mkdtemp(prefix="pcc-svcops-")
    path = os.path.join(tmp, "driver.mjs")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(driver)
    r = subprocess.run([NODE, "--experimental-strip-types", path, module_path],
                       capture_output=True, text=True, timeout=120)
    if r.returncode != 0:
        err = (r.stderr or "") + (r.stdout or "")
        if any(k in err for k in _OLD_NODE):
            raise unittest.SkipTest(f"node 不支持 .ts 直读：{err[-200:]}")
        raise AssertionError(f"node 驱动失败：{err[-800:]}")
    return json.loads((r.stdout or "").strip().splitlines()[-1])


@unittest.skipUnless(NODE, "没有 node，跳过 TS 真值测试")
class ServiceOpsTsTest(unittest.TestCase):
    """纯函数真值：动作判定 / 日志落点 / toast 文案（成功与失败两种口径）。"""

    def test_verb_detection(self):
        out = run_ts(SERVICE_OPS, """
          const ids = ['service.start','service.stop','service.restart',
                       'service.start.client','service.stop.client','service.restart.client',
                       'service.status','logs.view','core.update_kernel',''];
          return {
            ops: ids.map((id) => m.serviceOpOf(id)),
            is: ids.map((id) => m.isServiceOp(id)),
            order: m.SERVICE_OPS,
          };
        """)
        self.assertEqual(out["ops"], ["start", "stop", "restart",
                                      "start", "stop", "restart",
                                      None, None, None, None])
        self.assertEqual(out["is"], [True, True, True, True, True, True,
                                     False, False, False, False])
        self.assertEqual(out["order"], ["start", "stop", "restart"])
        # 三个动词必须有中文文案 + 进行中文案（按钮内联 spinner 用）
        self.assertEqual(out["order"], ["start", "stop", "restart"])

    def test_labels_are_chinese(self):
        out = run_ts(SERVICE_OPS, """
          return { label: m.SERVICE_OP_LABEL, busy: m.SERVICE_OP_BUSY };
        """)
        self.assertEqual(out["label"], {"start": "启动", "stop": "停止", "restart": "重启"})
        self.assertEqual(out["busy"], {"start": "正在启动…", "stop": "正在停止…",
                                       "restart": "正在重启…"})

    def test_log_url_points_at_workspace_logs_tab(self):
        out = run_ts(SERVICE_OPS, """
          return { a: m.serviceLogUrl('sing-box'), b: m.serviceLogUrl('hysteria2') };
        """)
        self.assertEqual(out["a"], "/cores/sing-box?tab=logs")
        self.assertEqual(out["b"], "/cores/hysteria2?tab=logs")

    def test_success_toast_names_unit_state_and_route(self):
        out = run_ts(SERVICE_OPS, """
          const res = { ok: true, project: 'sing-box', role: 'server', op: 'start',
                        route: 'kctl.service', unit: 'sing-box.service', state: 'active',
                        duration_ms: 120 };
          return m.serviceToast('start', 'Sing-box', res, undefined, 'sing-box');
        """)
        self.assertEqual(out["kind"], "ok")
        self.assertIn("启动成功", out["msg"])
        self.assertIn("Sing-box", out["msg"])
        self.assertIn("sing-box.service", out["msg"])
        self.assertIn("active", out["msg"])
        self.assertIn("kctl.service", out["msg"])
        self.assertEqual(out["logLabel"], "")
        self.assertEqual(out["logUrl"], "")

    def test_failure_toast_carries_first_line_and_log_link(self):
        out = run_ts(SERVICE_OPS, """
          const res = { ok: false, project: 'sing-box', role: 'server', op: 'restart',
                        route: 'systemctl', unit: 'sing-box.service',
                        message: 'Job for sing-box.service failed\\nsecond line',
                        journal_tail: ['a', 'b'] };
          return m.serviceToast('restart', 'Sing-box', res, undefined, 'sing-box');
        """)
        self.assertEqual(out["kind"], "err")
        self.assertIn("重启失败", out["msg"])
        self.assertIn("Job for sing-box.service failed", out["msg"])
        self.assertNotIn("second line", out["msg"])       # 只取首行，不刷屏
        self.assertIn("systemctl", out["msg"])            # 走了哪条路也写清楚
        self.assertEqual(out["logLabel"], "查看日志")
        self.assertEqual(out["logUrl"], "/cores/sing-box?tab=logs")

    def test_failure_without_payload_still_has_link(self):
        """连响应体都没有（网络断/网关 502）时，用入口已知的 projectId 给落点。"""
        out = run_ts(SERVICE_OPS, """
          return m.serviceToast('stop', 'Xray', null, new Error('network down'), 'xray');
        """)
        self.assertEqual(out["kind"], "err")
        self.assertIn("network down", out["msg"])
        self.assertEqual(out["logUrl"], "/cores/xray?tab=logs")

    def test_summary_truncates_long_messages(self):
        out = run_ts(SERVICE_OPS, """
          const long = 'x'.repeat(400);
          return m.serviceSummary({ ok: false, message: long });
        """)
        self.assertLessEqual(len(out), 141)
        self.assertTrue(out.endswith("…"))


class WorkspaceSourceTest(unittest.TestCase):
    """页面侧：直连优先于 pty、内联 spinner、失败给日志 Tab、原生菜单独立。"""

    def setUp(self):
        self.src = _read(WORKSPACE)

    def _run_action_body(self) -> str:
        start = self.src.index("const runAction = (a: ActionDef) => {")
        return self.src[start:self.src.index("setRunner(a)", start)]

    def test_service_dispatch_comes_before_pty_navigation(self):
        body = self._run_action_body()
        self.assertIn("isServiceOp(a.id)", body)
        self.assertLess(body.index("isServiceOp(a.id)"), body.index("ptyIds.has("),
                        "服务动词必须排在 pty 判定之前：否则某天清单标成 pty 又会跳终端")

    def test_start_stop_restart_do_not_navigate(self):
        """启停分派里不许出现 `navigate(consoleUrl(...))`（那就是"去终端"）。"""
        body = self.src[self.src.index("const runService = useCallback"):
                        self.src.index("const runAction = (a: ActionDef) => {")]
        self.assertNotIn("navigate(", body)
        self.assertNotIn("consoleUrl(", body)
        self.assertIn("/api/kernels/", body)
        self.assertIn("service", body)

    def test_quick_bar_runs_inline_with_spinner(self):
        start = self.src.index("function QuickActionBar(")
        end = self.src.index("function DangerModal(", start)
        bar = self.src[start:end]
        self.assertIn("busy: ServiceOp | null", bar)
        self.assertIn("SERVICE_OP_BUSY", bar)
        self.assertIn("<Spinner", bar)
        self.assertNotIn("navigate(", bar)
        self.assertIn("busy={svcBusy}", self.src)

    def test_failure_toast_switches_to_logs_tab(self):
        """失败 toast 的动作 = `to: t.logUrl`（`/cores/<id>?tab=logs`），且页面认这个深链。"""
        body = self.src[self.src.index("const runService = useCallback"):
                        self.src.index("const runAction = (a: ActionDef) => {")]
        self.assertIn("t.logLabel", body)
        self.assertIn("to: t.logUrl", body)
        self.assertNotIn("navigate(", body)
        # 深链落点：?tab=logs 必须真的切到日志 Tab（否则点进去还是概览）
        self.assertIn("searchParams.get('tab')", self.src)
        self.assertIn("setTab(wanted as TabId)", self.src)

    def test_native_menu_stays_a_separate_entry(self):
        start = self.src.index("function QuickActionBar(")
        bar = self.src[start:self.src.index("function DangerModal(", start)]
        self.assertIn("it.id === 'menu'", bar)
        self.assertIn("<Link key={it.id} to={menuHref}", bar)
        self.assertIn("原生菜单", bar)

    def test_toast_supports_action_link(self):
        ui = _read(UI).replace(" ", "").replace("\n", "")
        self.assertIn("ToastAction", ui)
        self.assertIn("t.action?.label", ui)
        self.assertIn("to={t.action.to}", ui)
        self.assertIn("onClick={t.action.onClick}", ui)

    def test_run_service_uses_the_shared_toast_copy(self):
        """文案只有一份（`serviceOps.serviceToast`）：页面不许自己拼成功/失败句子。"""
        body = self.src[self.src.index("const runService = useCallback"):
                        self.src.index("const runAction = (a: ActionDef) => {")]
        self.assertIn("serviceToast(op, kernelLabel", body)
        self.assertIn("push(t.kind, t.msg", body)
        self.assertIn("res = ", body)


if __name__ == "__main__":
    unittest.main()
