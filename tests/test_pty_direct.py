"""「进入内核原生菜单」必须是**角色直达**：打开终端 = 直接附着到该内核该角色的面板。

用户反馈：点了「进入原生菜单」还要在终端页选主机/项目/角色/一堆动作，等于没直达。
后端这条链的契约是：前端只传 (project, role → panel.open 动作 id)，
**argv 一律来自 manifest 的 `panel.open*`**（`hy2-panel-b.sh server`、`xbd menu`、…），
不许在 PCC 里再写一份"项目 → 命令"的映射。

本测试就是钉这条：
  * 每个内核、每个角色**恰好一条** `panel.open*` 动作（否则前端"取第一条 panel.open"
    会随机落到另一个角色上）；
  * 它是 pty 动作、不需要二次确认、没有自动填的 steps（直达不该被确认框挡住）；
  * `build_argv` 出来的 argv 尾部参数与 manifest 里那一行动**逐字相同**，
    路径也是 manifest 声明的 path/path_candidates 之一（占位符已插值）。
"""
from __future__ import annotations

import json
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))

from pcc import actions  # noqa: E402
from pcc.pty.manager import PtyManager, route_for  # noqa: E402

MANIFEST_DIR = os.path.join(ROOT, "manifests")
PROJECTS_DIR = os.path.join(MANIFEST_DIR, "projects")
#: 有交互面板的内核（share-service 是服务、没有面板）
KERNELS = ("hysteria2", "xray", "mihomo", "sing-box")
ROLES = ("server", "client")


def _manifest(project_id: str) -> dict:
    with open(os.path.join(PROJECTS_DIR, f"{project_id}.json"), encoding="utf-8") as fh:
        return json.load(fh)


class PanelDirectArgvTest(unittest.TestCase):
    """直达参数的唯一真源是 manifest（测试也只从 manifest 取期望值）。"""

    def setUp(self):
        self.reg = actions.Registry(MANIFEST_DIR)
        self.assertEqual(self.reg.errors, [], f"manifest errors: {self.reg.errors}")
        self.mgr = PtyManager(db=None, max_seconds=60, idle_seconds=60)

    # ------------------------------------------------------------------ helpers
    def _panel_action(self, project_id: str, role: str):
        """复刻前端的选择口径：本角色可用的动作里，取第一条 id 以 panel.open 开头的。"""
        proj = self.reg.project(project_id)
        self.assertIsNotNone(proj)
        acts = [a for a in proj.actions()
                if a.id.startswith("panel.open") and (a.role == role or a.role == "any")]
        return acts

    def _expected_exec(self, project_id: str, action_id: str) -> dict:
        man = _manifest(project_id)
        for a in man["actions"]:
            if a["id"] == action_id:
                return a
        self.fail(f"{project_id}: manifest 里没有动作 {action_id}")

    # ------------------------------------------------------------------ 断言
    def test_each_role_has_exactly_one_panel_action(self):
        for pid in KERNELS:
            for role in ROLES:
                acts = self._panel_action(pid, role)
                self.assertEqual(
                    len(acts), 1,
                    f"{pid}/{role}: 期望恰好 1 条 panel.open*，実际 "
                    f"{[a.id for a in acts]}（多条会让'直达'随机落到别的角色上）")

    def test_panel_action_is_a_direct_pty_menu(self):
        for pid in KERNELS:
            for role in ROLES:
                act = self._panel_action(pid, role)[0]
                man = self._expected_exec(pid, act.id)
                self.assertEqual(route_for(act.exec), "pty",
                                 f"{pid}/{role}: {act.id} 必须是 pty 动作")
                self.assertFalse(act.requires_confirm,
                                 f"{pid}/{role}: 直达不该被二次确认挡住")
                self.assertFalse(act.exec.get("steps"),
                                 f"{pid}/{role}: 直达不该有自动填的 steps（那是另一套映射）")
                self.assertIn(route_for(man["exec"]), ("pty",))

    def test_argv_comes_from_the_manifest(self):
        """argv 末尾的角色参数必须与 manifest 的 args 逐字相同，且路径来自 manifest。"""
        for pid in KERNELS:
            for role in ROLES:
                act = self._panel_action(pid, role)[0]
                man = self._expected_exec(pid, act.id)
                exp_exec = man["exec"]
                exp_args = list(exp_exec.get("args") or [])

                argv, env = self.mgr.build_argv(
                    act, {}, {"_scripts": "/opt/k", "_install_dir": "/opt/k"})
                self.assertTrue(argv, f"{pid}/{role}: argv 为空")
                self.assertIsInstance(env, dict)

                # 1) 角色参数：与 manifest 逐字一致（不在 PCC 里另写一份映射）
                if exp_args:
                    self.assertEqual(argv[-len(exp_args):], exp_args,
                                     f"{pid}/{role}: 角色直达参数与 manifest 不一致 → {argv}")
                # 2) 没有留下未插值的占位符
                self.assertNotIn("{", " ".join(argv),
                                 f"{pid}/{role}: argv 里还有未插值的占位符 → {argv}")
                # 3) 解释器/脚本本身也来自 manifest（path 或 path_candidates 之一）
                cands = [exp_exec.get("path") or ""] + list(exp_exec.get("path_candidates") or [])
                cands = [os.path.basename(c) for c in cands if c]
                self.assertTrue(cands, f"{pid}: manifest 没声明 path/path_candidates")
                self.assertTrue(
                    any(os.path.basename(a) in cands for a in argv),
                    f"{pid}/{role}: argv 里的脚本不在 manifest 声明的候选中 → {argv} vs {cands}")

    def test_hysteria2_reaches_the_role_menu_directly(self):
        """用户点名的例子：hy2 服务端直接进 server 菜单，客户端直接进 client 面板。"""
        for role, want in (("server", "server"), ("client", "client")):
            act = self._panel_action("hysteria2", role)[0]
            argv, _ = self.mgr.build_argv(act, {}, {"_scripts": "/opt/k",
                                                     "_install_dir": "/opt/k"})
            # 期望值取自 manifest（不是硬编码），再与用户诉求对齐一次
            exp = list(self._expected_exec("hysteria2", act.id)["exec"]["args"])
            self.assertEqual(argv[-len(exp):], exp)
            self.assertEqual(argv[-1], want)
            self.assertTrue(argv[-2].endswith(".sh"), f"argv 不像面板脚本：{argv}")

    def test_xray_and_sing_box_drop_into_their_menu(self):
        for pid in ("xray", "sing-box"):
            act = self._panel_action(pid, "client")[0]
            exp = list(self._expected_exec(pid, act.id)["exec"]["args"])
            argv, _ = self.mgr.build_argv(act, {}, {"_scripts": "/opt/k",
                                                     "_install_dir": "/opt/k"})
            self.assertEqual(argv[-len(exp):] if exp else [], exp)

    def test_resolve_action_accepts_panel_and_rejects_non_pty(self):
        from pcc.pty.manager import PtyKindDenied
        act, clean = PtyManager.resolve_action(self.reg, "hysteria2", "panel.open", {})
        self.assertEqual(act.id, "panel.open")
        self.assertEqual(clean, {})
        with self.assertRaises(PtyKindDenied):
            # 服务控制是非交互动作：不许占用网页终端（防止"直达"变成任意命令通道）
            PtyManager.resolve_action(self.reg, "hysteria2", "service.restart", {})


if __name__ == "__main__":
    unittest.main()
