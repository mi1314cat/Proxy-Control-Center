"""分享全选 / Mihomo 总配置 / Argo 资格的前端接线检查（源码级，不启服务）。"""
from __future__ import annotations

import os
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WEB = os.path.join(ROOT, "web", "src")


def _read(*parts: str) -> str:
    with open(os.path.join(*parts), encoding="utf-8") as fh:
        return fh.read()


class ShareAllUiTests(unittest.TestCase):
    def setUp(self):
        self.dialog = _read(WEB, "components", "NodeShareDialog.tsx")
        self.subscription = _read(WEB, "pages", "Subscription.tsx")
        self.sharing = _read(WEB, "pages", "Sharing.tsx")
        self.card = _read(WEB, "components", "MihomoAllCard.tsx")
        self.form = _read(WEB, "components", "NodeSchemaForm.tsx")

    def test_dialog_has_select_all_and_multi_selection(self):
        for marker in ("全选当前内核", "data-share-all", "data-share-node-id",
                       "selectedIds", "/api/node-shares", "node_ids",
                       "all: true", "全部 ${", "已选 ${"):
            self.assertIn(marker, self.dialog, f"分享弹窗缺少 {marker}")
        # 仍保留旧单节点 API（已发布语义不破坏）
        self.assertIn("`/api/nodes/${encodeURIComponent(nodeId)}/shares`", self.dialog)
        # 不再只用一个 select 强制单选
        self.assertNotIn('value={nodeId} data-share-node', self.dialog)

    def test_default_is_select_all_for_generic_share_entry(self):
        self.assertIn("setSelectedIds(list.map((n) => n.id))", self.dialog,
                      "通用「生成分享」默认应全选当前内核")

    def test_result_shows_scope_and_allows_aggregate_vs_single(self):
        self.assertIn("allSelected || selectedIds.length > 1", self.dialog)
        self.assertIn("result.scope === 'all'", self.dialog)
        self.assertIn("result.scope === 'node'", self.dialog)
        self.assertIn("absoluteShareUrl(s.url, result.share_port)", self.dialog)

    def test_argo_checkbox_is_gated_by_backend_eligibility(self):
        for marker in ("/api/node-schema/argo-eligibility", "argoEligibility",
                       "data-argo-ineligible", "当前组合不能挂到 Argo",
                       "argoEligibility?.eligible === true",
                       "data-argo-option"):
            self.assertIn(marker, self.form, f"NodeSchemaForm 缺少 {marker}")
        # 勾选只在 eligible 时出现/可提交
        self.assertIn("checked={attachArgo && argoUsable && argoEligible}", self.form)

    def test_mihomo_all_card_is_visible_and_uses_real_channel_share_api(self):
        for marker in ("Mihomo 总配置（四内核合集）", "data-mihomo-all-card",
                       "data-mihomo-all-share", "/api/sub-content/shares",
                       "missing_kernels", "sources", "updated_at",
                       "skipped_count", "生成分享", "CopyButton",
                       "ttl_hours", "max_uses"):
            self.assertIn(marker, self.card, f"Mihomo 总配置卡片缺少 {marker}")
        # 两个页面都能看到（/subscription 为主，/sharing 里分享后可直接管理）
        self.assertIn("MihomoAllCard", self.subscription)
        self.assertIn("MihomoAllCard", self.sharing)
        self.assertIn("[MIHOMO_ALL]: 'Mihomo 总配置（四内核合集）'", self.subscription)
        # provider 过滤里也要能找出 mihomo-all 分享
        self.assertIn('value="mihomo-all"', self.sharing)


if __name__ == "__main__":
    unittest.main()
