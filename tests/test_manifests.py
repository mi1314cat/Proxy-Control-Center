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
sys.path.insert(0, os.path.join(ROOT, "agent"))

from pcc import actions  # noqa: E402
from pcc_agent import executor as ex  # noqa: E402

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

    def test_all_five_projects_present(self):
        ids = {p.id for p in self.reg.projects()}
        self.assertEqual(ids, {"xray", "mihomo", "sing-box", "hysteria2", "share-service"})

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
        for p in self.reg.projects():
            if p.id == "share-service":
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
        for p in self.reg.projects():
            self.assertIn(p.kind, ("kernel", "service"), p.id)

    def test_bundle_build_action_exists(self):
        for p in self.reg.projects():
            act = p.action("bundle.build")
            self.assertIsNotNone(act, f"{p.id} cannot build a pull bundle")
            self.assertEqual(act.exec.get("kind"), "builtin")


class AgentManifestTests(unittest.TestCase):
    def test_agent_sees_the_same_actions(self):
        m = ex.Manifests(MANIFEST_DIR)
        self.assertEqual(m.errors, [])
        reg = actions.Registry(MANIFEST_DIR)
        for p in reg.projects():
            for a in p.actions():
                self.assertIsNotNone(m.get(p.id, a.id),
                                     f"agent cannot see {p.id}/{a.id}")

    def test_unknown_action_is_refused(self):
        m = ex.Manifests(MANIFEST_DIR)
        e = ex.Executor(m)
        with self.assertRaises(ex.ExecError):
            e.run("xray", "../../etc/passwd", {})

    def test_param_validation_rejects_unknown(self):
        m = ex.Manifests(MANIFEST_DIR)
        spec = m.get("sing-box", "node.create")
        with self.assertRaises(ex.ExecError):
            ex.validate_params(spec, {"not_a_param": "x"})

    def test_param_validation_enforces_enum(self):
        m = ex.Manifests(MANIFEST_DIR)
        spec = m.get("sing-box", "node.create")
        with self.assertRaises(ex.ExecError):
            ex.validate_params(spec, {"protocol": "../../evil", "port": 1,
                                      "server_addr": "1.2.3.4"})

    def test_param_validation_enforces_port_range(self):
        m = ex.Manifests(MANIFEST_DIR)
        spec = m.get("sing-box", "node.create")
        with self.assertRaises(ex.ExecError):
            ex.validate_params(spec, {"protocol": "anytls", "port": 99999,
                                      "server_addr": "1.2.3.4"})

    def test_unknown_param_rejected(self):
        m = ex.Manifests(MANIFEST_DIR)
        spec = m.get("xray", "node.create")
        with self.assertRaises(ex.ExecError):
            ex.validate_params(spec, {"protocol": "Reality", "name": "x; rm -rf /"})

    def test_dry_run_never_executes(self):
        m = ex.Manifests(MANIFEST_DIR)
        e = ex.Executor(m)
        lines = []
        res = e.run("sing-box", "node.create",
                    {"protocol": "anytls", "port": 39091,
                     "server_addr": "203.0.113.9", "dry_run": True},
                    log_cb=lambda s, l: lines.append(l))
        self.assertTrue(res.get("dry_run"))
        self.assertTrue(any("anytls.sh" in x for x in lines),
                        f"dry-run should show the command, got {lines}")
        self.assertFalse(os.path.exists("/root/catmi/sing-box/config/pcc-test.json"))


class ExecutorTemplateTests(unittest.TestCase):
    def test_interpolate_rejects_unknown(self):
        with self.assertRaises(ex.ExecError):
            ex.interpolate("{nope}", {})

    def test_build_argv_is_a_list(self):
        m = ex.Manifests(MANIFEST_DIR)
        spec = m.get("xray", "node.create")
        argv, env, cwd = ex.build_argv(spec, {
            "protocol": "Reality", "port": "30123", "domain": "",
            "_scripts": "/srv/xray", "_install_dir": "/root/catmi/xray"})
        self.assertIsInstance(argv, list)
        self.assertEqual(argv[0], "bash")
        self.assertIn("/srv/xray/conf/Reality.sh", argv)
        self.assertEqual(env.get("X_BATCH"), "1")

    def test_no_shell_metacharacters_survive_validation(self):
        m = ex.Manifests(MANIFEST_DIR)
        spec = m.get("xray", "node.create")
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
        act = reg.project("xray").action("node.batch_create")
        self.assertEqual(act.exec.get("name"), "xray.preset_batch")
        self.assertIn("tier", act.params)
