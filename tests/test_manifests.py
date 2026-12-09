"""Manifest + executor contract tests.

These guard the most important invariant of the project: the command surface is
finite and every declared action is executable-but-safe.
"""
import json
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))
from pcc import actions, spec as ex  # noqa: E402

MANIFEST_DIR = os.path.join(ROOT, "manifests")
VALID_EXEC = {"argv", "script", "builtin", "pty"}
VALID_PARAM_KINDS = {"string", "int", "bool", "enum", "port", "path", "name", "multiline"}
REQUIRED_ACTIONS = {"service.start", "service.stop", "service.restart",
                    "service.status", "logs.view", "config.validate",
                    "config.backup", "config.restore", "core.update_project",
                    "system.ping", "system.diag"}


def manifest_paths():
    base = os.path.join(MANIFEST_DIR, "projects")
    return [os.path.join(base, f) for f in sorted(os.listdir(base)) if f.endswith(".json")]


class ManifestTests(unittest.TestCase):
    def setUp(self):
        self.reg = actions.Registry(MANIFEST_DIR)

    def test_no_load_errors(self):
        self.assertEqual(self.reg.errors, [], f"manifest errors: {self.reg.errors}")

    def test_all_projects_present(self):
        # 项目清单 = 四个代理内核 + 分享服务 + **隧道（argo）**。
        # argo 不是内核（没有节点/协议），但同样按 manifest 描述命令面，
        # 所以它在同一张清单里、用 kind="tunnel" 区分。
        ids = {p.id for p in self.reg.projects()}
        self.assertEqual(ids, {"xray", "mihomo", "sing-box", "hysteria2",
                               "share-service", "argo"})

    def test_every_action_has_valid_shape(self):
        for p in self.reg.projects():
            self.assertTrue(p.repository.startswith("https://github.com/"), p.id)
            for a in p.actions():
                self.assertTrue(a.id, f"{p.id}: action without id")
                self.assertIn(a.role, ("server", "client", "any"), f"{p.id}/{a.id}")
                self.assertIn(a.risk, ("low", "medium", "high", "critical"), f"{p.id}/{a.id}")
                self.assertIn(a.exec.get("kind"), VALID_EXEC, f"{p.id}/{a.id}: {a.exec}")
                self.assertGreater(a.timeout, 0)

    def test_param_schemas_are_typed(self):
        for p in self.reg.projects():
            for a in p.actions():
                for name, spec in a.params.items():
                    self.assertIn(spec.get("kind"), VALID_PARAM_KINDS,
                                  f"{p.id}/{a.id}.{name}")
                    if spec["kind"] == "enum":
                        self.assertTrue(spec.get("values"), f"{p.id}/{a.id}.{name} enum without values")

    def test_high_risk_actions_require_confirm(self):
        for p in self.reg.projects():
            for a in p.actions():
                if a.risk in ("high", "critical"):
                    self.assertTrue(a.requires_confirm,
                                    f"{p.id}/{a.id} must require confirmation")
                if a.risk == "critical":
                    self.assertTrue(a.requires_backup,
                                    f"{p.id}/{a.id} must require backup")

    def test_core_actions_present_per_project(self):
        # 这套动作面（service.* / config.* / core.update_project / logs.view）
        # 是**代理内核**的契约：内核有自己的 systemd 单元与配置。非内核项目
        # （share-service 是独立服务、argo 是隧道）不套用，各自有专属动作面。
        for p in self.reg.projects():
            if p.kind != "kernel":
                continue
            ids = {a.id for a in p.actions()}
            missing = REQUIRED_ACTIONS - ids
            self.assertEqual(missing, set(), f"{p.id} missing {missing}")

    def test_role_specific_actions_match_supported_roles(self):
        for p in self.reg.projects():
            for a in p.actions():
                if a.role in ("server", "client"):
                    self.assertTrue(p.role_supported(a.role),
                                    f"{p.id}/{a.id} targets unsupported role {a.role}")

    def test_no_duplicate_action_ids(self):
        for p in self.reg.projects():
            seen = set()
            for a in p.actions():
                self.assertNotIn(a.id, seen, f"{p.id}: duplicate {a.id}")
                seen.add(a.id)

    def test_confidence_values(self):
        for p in self.reg.projects():
            for a in p.actions():
                self.assertIn(a.confidence, ("verified", "experimental", "unverified"),
                              f"{p.id}/{a.id}")


class KernelVsServiceTests(unittest.TestCase):
    """只有四个代理内核；分享服务必须被标记为服务。"""

    def setUp(self):
        self.reg = actions.Registry(MANIFEST_DIR)

    def test_exactly_four_kernels(self):
        kernels = sorted(p.id for p in self.reg.projects() if p.kind == "kernel")
        self.assertEqual(kernels, ["hysteria2", "mihomo", "sing-box", "xray"])

    def test_share_service_is_a_service_not_a_kernel(self):
        svc = [p for p in self.reg.projects() if p.id == "share-service"]
        self.assertEqual(len(svc), 1)
        self.assertEqual(svc[0].kind, "service")

    def test_every_project_declares_kind(self):
        # kernel = 代理内核 / service = 独立服务 / tunnel = 隧道管理（argo）
        for p in self.reg.projects():
            self.assertIn(p.kind, ("kernel", "service", "tunnel"), p.id)

    def test_bundle_build_action_exists(self):
        # 客户端拉取包只由"能产出客户端配置"的项目拼装；隧道（argo）不产配置，
        # 它只提供公网入口，所以不在这条契约里。
        for p in self.reg.projects():
            if p.kind == "tunnel":
                continue
            act = p.action("bundle.build")
            self.assertIsNotNone(act, f"{p.id} cannot build a pull bundle")
            self.assertEqual(act.exec.get("kind"), "builtin")


class ManifestContractTests(unittest.TestCase):
    """服务端 spec 与 manifest 必须看到同一批动作（不再有独立的 Agent 副本）。"""

    def test_spec_sees_the_same_actions(self):
        m = ex.Manifests(MANIFEST_DIR)
        self.assertEqual(m.errors, [])
        reg = actions.Registry(MANIFEST_DIR)
        for p in reg.projects():
            for a in p.actions():
                self.assertIsNotNone(m.get(p.id, a.id),
                                     f"spec cannot see {p.id}/{a.id}")

    def test_unknown_action_is_refused(self):
        m = ex.Manifests(MANIFEST_DIR)
        self.assertIsNone(m.get("xray", "../../etc/passwd"))
        self.assertIsNone(ex.Manifests(MANIFEST_DIR).get("nope", "anything"))

    def test_param_validation_rejects_unknown(self):
        m = ex.Manifests(MANIFEST_DIR)
        spec = m.get("sing-box", "node.create.batch")
        with self.assertRaises(ex.ExecError):
            ex.validate_params(spec, {"not_a_param": "x"})

    def test_param_validation_enforces_enum(self):
        m = ex.Manifests(MANIFEST_DIR)
        spec = m.get("sing-box", "node.create.batch")
        with self.assertRaises(ex.ExecError):
            ex.validate_params(spec, {"protocol": "../../evil", "port": 1,
                                      "server_addr": "1.2.3.4"})

    def test_param_validation_enforces_port_range(self):
        m = ex.Manifests(MANIFEST_DIR)
        spec = m.get("sing-box", "node.create.batch")
        with self.assertRaises(ex.ExecError):
            ex.validate_params(spec, {"protocol": "anytls", "port": 99999,
                                      "server_addr": "1.2.3.4"})

    def test_unknown_param_rejected(self):
        m = ex.Manifests(MANIFEST_DIR)
        spec = m.get("xray", "node.create.batch")
        with self.assertRaises(ex.ExecError):
            ex.validate_params(spec, {"protocol": "Reality", "name": "x; rm -rf /"})

    def test_dry_run_never_executes(self):
        """dry_run 只列出将要执行的命令，绝不真的执行。"""
        from pcc import runner as rn
        m = ex.Manifests(MANIFEST_DIR)
        act = m.get("sing-box", "node.create.batch")
        clean = ex.validate_params(act, {"protocol": "anytls", "port": 39091,
                                         "server_addr": "203.0.113.9",
                                         "dry_run": True})
        plan = rn.dry_run_plan(act, clean,
                               {"_scripts": "/srv/sing-box", "_install_dir": "/opt/sb"})
        text = "\n".join(plan)
        self.assertIn("anytls", text)
        self.assertNotIn("True", text.split("参数: ")[1].split("\n")[0],
                         "dry_run 本身不该出现在展示参数里")
        self.assertFalse(os.path.exists("/root/catmi/sing-box/config/pcc-test.json"))

    def test_dry_run_flag_parsing(self):
        """manifest 的 bool 默认值是字符串 "0"，不能被当成真值。"""
        from pcc import runner as rn
        self.assertFalse(rn._truthy("0"))
        self.assertTrue(rn._truthy("1"))
        self.assertTrue(rn._truthy(True))
        m = ex.Manifests(MANIFEST_DIR)
        act = m.get("xray", "service.restart")
        clean = ex.validate_params(act, {})
        self.assertFalse(rn._truthy(clean.get("dry_run", "0")))


class ExecutorTemplateTests(unittest.TestCase):
    def test_interpolate_rejects_unknown(self):
        with self.assertRaises(ex.ExecError):
            ex.interpolate("{nope}", {})

    def test_build_argv_is_a_list(self):
        m = ex.Manifests(MANIFEST_DIR)
        spec = m.get("xray", "node.create.batch")
        argv, env, cwd = ex.build_argv(spec, {
            "protocol": "Reality", "port": "30123", "domain": "",
            "_scripts": "/srv/xray", "_install_dir": "/root/catmi/xray"})
        self.assertIsInstance(argv, list)
        self.assertEqual(argv[0], "bash")
        self.assertIn("/srv/xray/conf/Reality.sh", argv)
        self.assertEqual(env.get("X_BATCH"), "1")

    def test_no_shell_metacharacters_survive_validation(self):
        m = ex.Manifests(MANIFEST_DIR)
        spec = m.get("xray", "node.create.batch")
        clean = ex.validate_params(spec, {"protocol": "Reality", "port": 30123})
        self.assertEqual(clean["protocol"], "Reality")
        self.assertEqual(clean["port"], "30123")


if __name__ == "__main__":
    unittest.main()


class DuplicateActionTests(unittest.TestCase):
    """审计发现：同一 manifest 内重复 action id 会让后者覆盖前者（推荐档被静默覆盖）。"""

    def test_no_duplicate_action_ids_in_any_manifest(self):
        """必须检查**原始 JSON**：Registry 内部用 dict 存 action，
        重复 id 会在加载时被静默折叠，遍历 p.actions() 永远发现不了。
        （架构审计 §7 指出原断言恒真，已改为直接读文件。）"""
        import json as _json
        from collections import Counter
        for path in manifest_paths():
            raw = _json.load(open(path, encoding="utf-8"))
            ids = [a.get("id") for a in (raw.get("actions") or [])]
            counts = Counter(ids)
            dups = {k: v for k, v in counts.items() if v > 1 and k}
            self.assertEqual(dups, {},
                             f"{os.path.basename(path)} raw JSON 有重复 action: {dups}")

    def test_xray_batch_uses_preset_batch(self):
        reg = actions.Registry(MANIFEST_DIR)
        act = reg.project("xray").action("node.batch_create.batch")
        self.assertEqual(act.exec.get("name"), "xray.preset_batch")
        self.assertIn("tier", act.params)


class PanelDirectEntryTests(unittest.TestCase):
    """面板直达：每个内核 × 每个角色都必须有"进本角色菜单"的 PTY 入口。

    用户反馈：点内核进原生面板时不该再问"服务端还是客户端"。这条不变量把
    "每个角色都有自己的入口"钉在清单里，而不是靠前端猜。
    """

    def setUp(self):
        self.reg = actions.Registry(MANIFEST_DIR)

    def _panel(self, pid: str, role: str):
        suffix = "" if role == "server" else ".client"
        return self.reg.project(pid).action(f"panel.open{suffix}")

    def test_every_kernel_role_has_a_panel_action(self):
        for p in self.reg.projects():
            if p.kind != "kernel":
                continue
            for role in ("server", "client"):
                if not p.role_supported(role):
                    continue
                act = self._panel(p.id, role)
                self.assertIsNotNone(act, f"{p.id}/{role} 没有 panel.open 入口")
                self.assertEqual(act.role, role, f"{p.id}/{act.id} 的角色必须与入口一致")
                self.assertEqual(act.exec.get("kind"), "pty",
                                 f"{p.id}/{act.id} 必须是交互式 PTY")
                self.assertFalse(act.requires_confirm, f"{p.id}/{act.id} 不该要确认")

    def test_panel_actions_do_not_ask_for_a_role(self):
        """入口要么无参、要么按角色传子命令；不许把"选服务端还是客户端"丢回终端。"""
        for p in self.reg.projects():
            for role in ("server", "client"):
                act = self._panel(p.id, role)
                if act is None:
                    continue
                argv = [str(x) for x in (act.exec.get("args") or [])]
                self.assertLessEqual(len(argv), 1,
                                     f"{p.id}/{act.id}: 面板入口不该带一串参数 {argv}")
                if argv:
                    # 只认两种：本角色名（HY2 侧将来支持 server|client 分派），
                    # 或内核自己文档化的 "menu"（sing-box / xbd 都是它）。
                    self.assertIn(argv[0], (role, "menu"),
                                  f"{p.id}/{act.id}: 子命令必须是角色名或 menu，"
                                  f"而不是 {argv[0]}")

    def test_xray_client_panel_is_xbd_menu_not_the_installer(self):
        """回归：客户端面板曾经错指向 l.sh（客户端安装器，会问一堆问题）。"""
        act = self._panel("xray", "client")
        path = str(act.exec.get("path") or "")
        cands = [str(c) for c in (act.exec.get("path_candidates") or [])]
        self.assertEqual(path, "{_install_dir}/bin/xbd")
        self.assertIn("bin/xbd", cands)
        self.assertNotIn("l.sh", cands)
        self.assertNotIn("Client/l.sh", cands)
        self.assertEqual(act.exec.get("args"), ["menu"])
        # 无扩展名入口必须显式声明解释器（PTY 程序白名单不放宽）
        self.assertEqual(act.exec.get("interpreter"), "bash")

    def test_hysteria2_panel_is_the_current_panel_with_role_argv(self):
        """回归：面板曾指向 v1.1.0 的 hy2-panel.sh，且不分角色。"""
        for role in ("server", "client"):
            act = self._panel("hysteria2", role)
            self.assertIsNotNone(act)
            self.assertEqual(str(act.exec.get("path")), "{_scripts}/hy2-panel-b.sh")
            cands = [str(c) for c in (act.exec.get("path_candidates") or [])]
            self.assertEqual(cands[0], "hy2-panel-b.sh",
                             "canonical 候选必须是当前现行的 b 版")
            self.assertEqual([str(x) for x in (act.exec.get("args") or [])], [role])

    def test_hy2_panel_uses_the_upstream_role_subcommands(self):
        """hy2-panel-b.sh 的 main() 自 485977b 起按 argv 直达（server / client）。

        未知参数与空参数都退化为主菜单、不报错 —— 清单依赖的正是这条契约。
        """
        self.assertEqual([str(x) for x in (self._panel("hysteria2", "server").exec.get("args") or [])],
                         ["server"])
        self.assertEqual([str(x) for x in (self._panel("hysteria2", "client").exec.get("args") or [])],
                         ["client"])

    def test_hy2_uninstall_does_not_pass_role_argv(self):
        """卸载入口只在主菜单 4) 系统与内核 里：传了角色子命令会进一个没有卸载项的菜单，
        而 server_menu / client_dashboard 的 0) 返回是退出面板（不回主菜单）。

        ⚠ 2026-12-05 收紧（D-006 修订 / D1）：HY2 **客户端**那条卸载已删除 ——
        它唯一能触达的是「4→4 卸载全部」，会连服务端一起清掉。所以这里只对 server
        断言"不传角色子命令"，并额外断言 client 侧**没有**这条动作（比原来只断言
        "存在且不传参"更严：原来那种形态反而是个会连带删服务端的坑）。
        """
        proj = self.reg.project("hysteria2")
        act = proj.action("core.uninstall.server")
        self.assertIsNotNone(act)
        self.assertEqual(list(act.exec.get("args") or []), [],
                         "hysteria2/core.uninstall.server 不能传角色子命令")
        self.assertIn("4) 系统与内核", act.description)
        self.assertIsNone(proj.action("core.uninstall.client"),
                          "HY2 没有客户端专属卸载，不许再登记一条会连带删服务端的入口")


class SingleKernelLifecycleTests(unittest.TestCase):
    """单内核安装 / 卸载：入口必须齐、必须危险等级正确、必须能预览影响。"""

    KERNELS = ("xray", "mihomo", "sing-box", "hysteria2")

    def setUp(self):
        self.reg = actions.Registry(MANIFEST_DIR)

    def test_every_kernel_role_can_install_and_uninstall(self):
        """每个项目每个角色：要么有卸载动作，要么在清单里明确写"不适用"。

        capabilities.uninstall_<role>.status == "absent" 就是"明确不适用"，
        且必须带 note/defect 说明为什么 —— 免得下次有人以为只是漏登记。
        """
        for pid in self.KERNELS:
            p = self.reg.project(pid)
            for role in ("server", "client"):
                if not p.role_supported(role):
                    continue
                aid = f"core.uninstall.{role}"
                install = p.action(f"core.install.{role}")
                self.assertIsNotNone(install, f"{pid}/{role} 缺 core.install.{role}")
                self.assertEqual(install.role, role, install.id)

                uninstall = p.action(aid)
                if uninstall is None:
                    cap = p.capabilities.get(f"uninstall_{role}") or {}
                    self.assertEqual(
                        cap.get("status"), "absent",
                        f"{pid}/{role} 既没有 {aid}，也没有把 "
                        f"capabilities.uninstall_{role} 标成 absent")
                    self.assertTrue(cap.get("note") or cap.get("invoke"),
                                    f"{pid}/{role} 的 uninstall_{role} 不适用却没说原因")
                    continue
                self.assertEqual(uninstall.role, role, uninstall.id)

    def test_uninstall_is_always_critical_confirmed_and_backed_up(self):
        for pid in self.KERNELS:
            for act in self.reg.project(pid).actions():
                if not act.id.startswith("core.uninstall."):
                    continue
                self.assertEqual(act.risk, "critical", f"{pid}/{act.id}")
                self.assertTrue(act.requires_confirm, f"{pid}/{act.id} 必须二次确认")
                self.assertTrue(act.requires_backup, f"{pid}/{act.id} 必须先备份")

    def test_uninstall_is_pcc_orchestrated_but_still_calls_the_kernel_entry(self):
        """2026-12-07 起：卸载从"pty 里人肉点菜单"改成 PCC 编排的 builtin。

        旧约定是"卸载必须走 PTY、PCC 不实现删除"；新决策要求
        **统一彻底删除 + 自动备份到 /root/pcc-uninstall-backup-<ts>/ +
        追加清理内核脚本留下的残留**，PTY 里没法可靠地做这些（用户取消也
        无法与"脚本失败"区分）。所以契约收紧为：
          * 动作必须是 builtin `core.uninstall`（不是任意命令、不拼 shell）；
          * 编排层仍必须调用内核自己的卸载入口（`pcc.uninstall.KERNELS`）；
          * 不许出现 --keep-data / --keep-nodes 这类"保留"开关。
        """
        import sys
        sys.path.insert(0, os.path.join(ROOT, "server"))
        from pcc import uninstall
        for pid in self.KERNELS:
            for act in self.reg.project(pid).actions():
                if not act.id.startswith("core.uninstall."):
                    continue
                ex = act.exec or {}
                self.assertEqual(ex.get("kind"), "builtin",
                                 f"{pid}/{act.id}: 卸载必须由 core.uninstall 编排")
                self.assertEqual(ex.get("name"), "core.uninstall",
                                 f"{pid}/{act.id}: 只能是 core.uninstall")
                # 编排配方必须存在，且入口是内核自己的脚本（不是 PCC 编的 rm 命令）
                role = act.role
                spec = uninstall.KERNELS.get((pid, role))
                self.assertIsNotNone(spec, f"{pid}/{role}: 缺少卸载配方")
                self.assertTrue(spec.get("scripts"), f"{pid}/{role}: 没登记内核入口")
                args = [str(a) for a in (spec.get("args") or [])]
                for flag in ("--keep-data", "--keep-nodes", "--keep", "--wipe"):
                    self.assertNotIn(flag, args,
                                     f"{pid}/{role}: 卸载不许带保留开关 {flag}")
                self.assertIsNone(act.params.get("keep_data"),
                                  f"{pid}/{act.id}: 不许再暴露 keep_data 选项")
                self.assertIsNone(act.params.get("keep_nodes"),
                                  f"{pid}/{act.id}: 不许再暴露 keep_nodes 选项")

    def test_uninstall_actions_carry_an_impact_preview(self):
        """确认弹窗要能显示"会删什么 / 保留什么"，数据必须在清单里。"""
        for pid in self.KERNELS:
            for act in self.reg.project(pid).actions():
                if not act.id.startswith("core.uninstall."):
                    continue
                self.assertTrue(act.impact, f"{pid}/{act.id} 缺 impact 影响预览")
                self.assertTrue(act.impact.get("deletes"),
                                f"{pid}/{act.id} 的 impact.deletes 不能为空")
                self.assertTrue(act.impact.get("keeps"),
                                f"{pid}/{act.id} 的 impact.keeps 不能为空")
                for item in act.impact["deletes"] + act.impact["keeps"]:
                    self.assertTrue(str(item).strip(), f"{pid}/{act.id}: 空条目")

    def test_impact_reaches_the_web_ui(self):
        """to_public() 是 UI 唯一的数据来源：impact 必须透出，且是副本。"""
        act = self.reg.project("xray").action("core.uninstall.client")
        pub = act.to_public()
        self.assertEqual(pub["impact"]["deletes"], act.impact["deletes"])
        self.assertIn("keeps", pub["impact"])
        pub["impact"]["deletes"].append("mutated")
        self.assertNotIn("mutated", act.impact["deletes"],
                         "to_public 不能把内部清单的引用交出去")

    def test_absent_uninstall_hides_the_entry(self):
        """capabilities.uninstall_client=absent ⇒ 前端不渲染卸载入口。

        前端 `lifecycle.uninstall` 取的是 `project.actions` 里同 id 的动作；
        动作不存在 → 这一项是 null → `LifecycleCard` 直接不渲染"卸载"按钮。
        所以这条契约必须在清单层锁死（JS 侧没有测试运行器，数据面就是唯一真源）。
        """
        proj = self.reg.project("hysteria2")
        cap = proj.capabilities.get("uninstall_client") or {}
        self.assertEqual(cap.get("status"), "absent")
        self.assertTrue(cap.get("note"))
        # 需求明确要求写清"那该怎么办"：停用走 service.stop.client，整机卸载走服务端入口
        self.assertIn("service.stop.client", cap.get("reason") or "")
        self.assertIn("core.uninstall.server", cap.get("invoke") or "")
        self.assertIsNone(proj.action("core.uninstall.client"))
        # 公开给 Web 的 payload 里也不能出现这条动作
        pub = proj.to_public()
        ids = {a["id"] for a in pub["actions"]}
        self.assertNotIn("core.uninstall.client", ids)
        self.assertIn("core.uninstall.server", ids)
        # 而"停用"仍然有正经入口（用户想停掉客户端时不能无路可走）
        self.assertIsNotNone(proj.action("service.stop.client"))

    def test_every_absent_capability_has_a_stop_path(self):
        """标记 absent 的能力必须给出"那该怎么办"，不能只留一个空状态。"""
        for pid in self.KERNELS:
            proj = self.reg.project(pid)
            for key, cap in (proj.capabilities or {}).items():
                if not isinstance(cap, dict) or cap.get("status") != "absent":
                    continue
                text = str(cap.get("note") or "") + str(cap.get("invoke") or "")
                self.assertTrue(text.strip(), f"{pid}.{key} 标了 absent 却没说怎么办")

    def test_install_client_args_are_documented(self):
        """core.install.client 的 argv 要么为空、要么是脚本文档化的旗标。"""
        allowed = {"--yes", "-y", "uninstall", "menu", "client", "server"}
        for pid in self.KERNELS:
            act = self.reg.project(pid).action("core.install.client")
            for arg in (act.exec.get("args") or []):
                self.assertIn(str(arg), allowed, f"{pid}/{act.id}: 未审计的参数 {arg}")
