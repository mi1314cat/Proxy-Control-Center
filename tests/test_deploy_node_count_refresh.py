"""部署页「① 装内核」卡的节点数必须跟着创建刷新（RN 2026-12-10 复验 §6.2，P3）。

现象（用户视角）：在部署页「② 建节点」里建成一个节点后，同一页「① 装内核」还是
`Xray 26.11.9 · 8 节点`，而工作区 Tab 已经是 `节点 9`、接口 `/api/nodes` 也是 9。
用户会以为"没建成"。

根因：① 的数字来自 `/api/hosts/{id}/cores` 的 `node_count` 快照（面板自己加载一次、
之后只在自己「自动清点」时刷新）；② 创建成功后只 `POST /api/hosts/local/scan`
更新 DB，**没有告诉①重拉**。

修法（约定写在 `web/src/lib/nodesChanged.ts`）：
  * 改动方：清点完成 → `notifyNodesChanged()`；
  * 订阅方：①那张卡收到信号只 `load()`（重拉 cores）。
两端都要接线，缺一端就等于没修 —— 所以这里用源码断言把两端钉死。
"""
from __future__ import annotations

import os
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WEB = os.path.join(ROOT, "web", "src")


def _web(*parts: str) -> str:
    with open(os.path.join(WEB, *parts), encoding="utf-8") as fh:
        return fh.read()


class NodesChangedSignalTests(unittest.TestCase):
    def test_signal_module_exists(self):
        src = _web("lib", "nodesChanged.ts")
        self.assertIn("export const NODES_CHANGED_EVENT = 'pcc:nodes-changed'", src)
        self.assertIn("export function notifyNodesChanged", src)
        self.assertIn("export function onNodesChanged", src)

    def test_create_awaits_scan_then_notifies(self):
        """自定义建节点：清点**完成后**才广播（订阅方读的是 DB 快照）。"""
        src = _web("components", "NodeSchemaForm.tsx")
        self.assertIn("notifyNodesChanged", src)
        self.assertIn("'/api/hosts/local/scan'", src)
        scan = src.index("'/api/hosts/local/scan'")
        notify = src.index("notifyNodesChanged()", scan)
        self.assertLess(scan, notify, "必须先清点再广播，否则①读到的还是旧快照")
        self.assertIn("await api.post('/api/hosts/local/scan')", src,
                      "清点要 await：不然广播可能早于 DB 更新")

    def test_batch_run_notifies_on_finish(self):
        """一键建节点（批量）跑完也要广播，同样先清点。"""
        src = _web("components", "NodeRun.tsx")
        self.assertIn("notifyNodesChanged", src)
        self.assertIn("'/api/hosts/local/scan'", src)

    def test_deploy_card_subscribes_and_reloads(self):
        """① 那张卡（KernelInstallPanel）必须订阅并重拉，而不是只在自己 mount 时读一次。"""
        src = _web("components", "KernelInstall.tsx")
        self.assertIn("onNodesChanged", src)
        self.assertIn("onNodesChanged(() => { void load() })", src)

    def test_deploy_page_has_both_panels(self):
        """同一页上既有①也有②，否则"同一页数字不一致"这个现象复现不出来。"""
        src = _web("pages", "Deploy.tsx")
        self.assertIn("KernelInstallPanel", src)
        self.assertIn("NodeRunPanel", src)


if __name__ == "__main__":
    unittest.main()


class CoresChangedSignalTests(unittest.TestCase):
    """P1（删除审计 ❌-6 (b)）：cores 也要有广播，不能只广播节点表。

    卸载内核成功后 `/api/cores` 仍报 `installed=true`，就是因为没有任何人告诉
    内核页/仪表盘"重拉"。约定与节点表同一套，只是事件名分开。
    """

    def test_signal_module_exports_cores_event(self):
        src = _web("lib", "nodesChanged.ts")
        self.assertIn("export const CORES_CHANGED_EVENT = 'pcc:cores-changed'", src)
        self.assertIn("export function notifyCoresChanged", src)
        self.assertIn("export function onCoresChanged", src)
        self.assertIn("export function notifyInventoryChanged", src)

    def test_task_completion_notifies_both_tables(self):
        """任何任务落终态 → 两张表一起失效（后端已自动清点，前端只重拉）。"""
        src = _web("lib", "store.tsx")
        self.assertIn("notifyInventoryChanged()", src)
        self.assertIn("['succeeded', 'failed', 'cancelled', 'timeout']", src)

    def test_cores_page_subscribes(self):
        self.assertIn("onCoresChanged", _web("pages", "Cores.tsx"))

    def test_dashboard_subscribes(self):
        self.assertIn("onCoresChanged", _web("pages", "Dashboard.tsx"))

    def test_kernel_workspace_subscribes(self):
        self.assertIn("onCoresChanged", _web("pages", "KernelWorkspace.tsx"))

    def test_deploy_panel_subscribes(self):
        src = _web("components", "KernelInstall.tsx")
        self.assertIn("onCoresChanged", src)
