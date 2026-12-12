"""Argo 的**入口**必须指向它自己的工作区，不是终端。

2026-12-12 用户反馈原话：
  "隧道（Argo）我在面板里面怎么没有发现过它的这个专属工作区啊？
   我只点到了它的终端，我一点它就直接到我们的终端了。"

根因两条：
  1. 侧边栏**没有** Argo 入口 → 专属页面无从发现；
  2. 「总览」与「内核管理」的隧道区块，按钮写的是"在控制台里操作" → 直接跳终端。
做出来的页面没人能进，等于没做。
"""
from __future__ import annotations

import os
import re
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WEB = os.path.join(ROOT, "web", "src")


def _read(*parts: str) -> str:
    with open(os.path.join(WEB, *parts), encoding="utf-8") as fh:
        return fh.read()


class ArgoEntryPointTests(unittest.TestCase):
    def test_sidebar_has_argo_workspace_entry(self):
        src = _read("components", "Layout.tsx")
        self.assertIn("'/cores/argo'", src,
                      "侧边栏必须有 Argo 工作区入口，否则用户找不到")

    def test_page_title_knows_argo_workspace(self):
        src = _read("components", "Layout.tsx")
        self.assertIn("'/cores/argo': '隧道（Argo）'", src)

    def test_dashboard_tunnel_links_to_workspace_not_console(self):
        src = _read("pages", "Dashboard.tsx")
        # 隧道那一段必须链到工作区
        self.assertIn('to="/cores/argo"', src)
        # 且不许再把 argo 往终端里送
        self.assertNotIn("project=argo", src)
        self.assertNotIn("'argo', 'server'", src,
                         "不许再用 consoleUrl(menuTarget(..., 'argo', ...)) 把用户丢进终端")

    def test_cores_tunnel_block_links_to_workspace(self):
        src = _read("components", "TunnelBlock.tsx")
        self.assertIn('to="/cores/argo"', src)
        self.assertNotIn('to="/console"', src,
                         "隧道区块不许再给'在控制台里操作'这种把用户丢进终端的入口")

    def test_workspace_route_registered_before_project_route(self):
        src = _read("App.tsx")
        argo = src.index('path="/cores/argo"')
        generic = src.index('path="/cores/:projectId"')
        self.assertLess(argo, generic,
                        "/cores/argo 必须排在 /cores/:projectId 之前，否则会被通配吃掉")


if __name__ == "__main__":
    unittest.main()
