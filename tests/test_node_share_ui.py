"""P0 Web 分享闭环的源码接线检查（不启动服务、不跑浏览器）。

钉住的是用户路径上真正会点到的东西：
  1. 节点表每行有**可见**的「分享」按钮，不是 hover 图标；
  2. 创建回执里渲染 client + 「分享这个节点」；
  3. 工作区页头有「创建节点」主按钮；
  4. Argo 挂载表 kernel-node 行有「分享」（NodeShareDialog）与「配置」；
  5. 分享弹窗只问节点/有效期/次数/两种格式，调新 API，不含永久/不限选项；
  6. 「分享」Tab 的「生成分享」不再落到 share.manage 技术表单；
  7. Sharing 页优先 `/api/shares/live`，链接用真实分享服务端口。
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


class NodeShareDialogSourceTests(unittest.TestCase):
    def setUp(self):
        self.dialog = _read(WEB, "components", "NodeShareDialog.tsx")
        self.workspace = _read(WEB, "pages", "KernelWorkspace.tsx")
        self.argo = _read(WEB, "pages", "ArgoWorkspace.tsx")
        self.form = _read(WEB, "components", "NodeSchemaForm.tsx")
        self.sharing = _read(WEB, "pages", "Sharing.tsx")
        self.client = _read(WEB, "components", "NodeClientConfig.tsx")

    def test_dialog_posts_to_node_shares_api_with_time_and_uses(self):
        self.assertIn("`/api/nodes/${encodeURIComponent(nodeId)}/shares`", self.dialog)
        self.assertIn("ttl_hours: ttl, max_uses: maxUses, formats: chosenFormats", self.dialog)
        self.assertIn("TTL_OPTIONS", self.dialog)
        self.assertIn("24 小时（默认）", self.dialog)
        self.assertIn("1 次（默认）", self.dialog)
        for label in ("1 小时", "7 天", "30 天", "10 次", "100 次"):
            self.assertIn(label, self.dialog)
        # 不允许把 0（永久/不限）放进主选项
        self.assertNotIn("{ value: 0,", self.dialog)

    def test_dialog_asks_node_ttl_uses_and_only_two_formats(self):
        for marker in ("节点", "有效期", "最多领取次数", "data-share-node",
                       "data-share-ttl", "data-share-uses",
                       "data-share-format-native", "data-share-format-mihomo",
                       "本内核格式", "Mihomo YAML"):
            self.assertIn(marker, self.dialog, f"分享弹窗缺少 {marker}")
        # 不把英文 token 表当主界面
        self.assertNotIn("Token", self.dialog)
        self.assertNotIn("token_masked", self.dialog)

    def test_dialog_uses_real_share_port(self):
        self.assertIn("absoluteShareUrl(s.url, result.share_port)", self.dialog)
        self.assertIn("复制链接", self.dialog)

    def test_node_table_has_visible_share_button(self):
        self.assertIn("data-node-share={n.id}", self.workspace)
        self.assertIn("onShare?.(n)", self.workspace)
        self.assertIn("onShare={(n) => setShareTarget(", self.workspace)
        self.assertIn("<NodeShareDialog", self.workspace)
        # 仍是显式按钮，不是只藏在 RowActions 的 hover 图标里
        idx = self.workspace.index("data-node-share={n.id}")
        block = self.workspace[max(0, idx - 200):idx + 300]
        self.assertIn("btn-outline btn-sm", block)
        self.assertIn("分享", block)

    def test_header_has_create_node_primary_button(self):
        self.assertIn("data-create-node", self.workspace)
        self.assertIn("创建节点", self.workspace)
        idx = self.workspace.index("data-create-node")
        self.assertIn("openNodeCreate", self.workspace[idx:idx + 180])

    def test_protocol_row_passes_exact_protocol_id(self):
        self.assertIn("onCreate(primaryCreate, p)", self.workspace)
        # 不许再按显示名/协议列表模糊匹配后回退到别的协议
        self.assertNotIn("x.params?.protocol?.values ?? []).includes(p)", self.workspace)
        self.assertIn("explicitProto", self.workspace)

    def test_create_receipt_renders_client_and_share_cta(self):
        self.assertIn("client?: NodeClientConfigData", self.form)
        self.assertIn("<NodeClientConfig config={result.client} />", self.form)
        self.assertIn("data-node-share-cta", self.form)
        self.assertIn("分享这个节点", self.form)
        self.assertIn("<NodeShareDialog", self.form)

    def test_workspace_share_tab_no_longer_falls_into_manage_form(self):
        self.assertNotIn("actions.find((x) => /share/i.test(x.id))", self.workspace)
        self.assertIn("const generate = () => setShareOpen(true)", self.workspace)
        self.assertIn("<NodeShareDialog open={shareOpen}", self.workspace)

    def test_argo_mount_row_has_share_and_config_entries(self):
        self.assertIn("openLinkShare", self.argo)
        self.assertIn("NodeShareDialog", self.argo)
        self.assertIn("<Share2 size={12} /> 分享", self.argo)
        self.assertIn("<FileCode2 size={12} /> 配置", self.argo)
        self.assertIn("onClick={() => void openLinkCfg(l.ref)}", self.argo)
        self.assertIn("setShareTarget({ project, node })", self.argo)

    def test_sharing_page_prefers_live_and_real_port(self):
        self.assertIn("'/api/shares/live'", self.sharing)
        self.assertIn("absoluteShareUrl(r.url, sharePort)", self.sharing)
        self.assertIn("NodeShareDialog", self.sharing)
        self.assertIn("未知 / 历史", self.sharing)
        self.assertNotIn("window.location.origin", self.sharing)
        self.assertNotIn("没有分享记录", self.sharing)
        # 旧本地表只作兼容兜底
        self.assertIn("legacyToLive", self.sharing)

    def test_create_callback_refreshes_nodes_without_unmounting_receipt(self):
        """创建回执必须留在页面上：onCreated 只 reloadNodes，不能整页 load() 卸载表单。"""
        self.assertIn("onCreated={() => { void reloadNodes() }}", self.workspace)
        self.assertNotIn("onCreated={() => { void load() }}", self.workspace)

    def test_node_client_config_filters_to_native_and_mihomo(self):
        self.assertIn("visibleFormats(config?.project, config?.formats)", self.client)
        self.assertIn("formatLabel(config.project, f)", self.client)
        self.assertIn("formatDisplayLabel(project, format)", self.client)
        formats = _read(WEB, "lib", "shareFormats.ts")
        for marker in ("本内核（Xray URI）", "本内核（Sing-box JSON）", "Mihomo YAML",
                       "本内核（Hysteria2 YAML）"):
            self.assertIn(marker, formats)
        self.assertIn("role === 'native' || role === 'mihomo'", formats)


if __name__ == "__main__":
    unittest.main()
