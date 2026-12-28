import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from pcc2 import cli, core, proxy_switch, server  # noqa: E402


class TestCore(unittest.TestCase):
    def test_projects_latest_repos(self):
        repos = {p["repo"] for p in core.PROJECTS.values()}
        self.assertEqual(len(core.PROJECTS), 8)
        for old in ("xray--core", "mihomo--core", "sing-box-core"):
            self.assertFalse(any(old in r for r in repos))

    def test_no_pty_no_vendor(self):
        for p in core.PROJECTS.values():
            for argv in p["actions"].values():
                joined = " ".join(argv)
                self.assertNotIn("vendor", joined)
                self.assertNotIn("pty", joined.lower())

    def test_four_dry_run(self):
        for kind in ("install", "share"):
            r = core.four_in_one(kind, dry_run=True)
            self.assertTrue(r["ok"], r)
            self.assertEqual(set(r["results"]), set(core.KERNELS))

    def test_proxy_panel_client_actions(self):
        p = core.PROJECTS["proxy-panel"]
        self.assertEqual(p["kind"], "client")
        for a in ("status", "test", "doctor", "scan", "use", "off"):
            self.assertIn(a, p["actions"])
        for a in ("scan", "use", "off"):
            self.assertIn(a, core.WRITE_ACTIONS)
        r = core.run_action("proxy-panel", "use", {"node": "7890"}, dry_run=True)
        self.assertEqual(r["proxy"], "http://127.0.0.1:7890")
        # 无独立仓库：install 如实拒绝，不假装下载
        self.assertFalse(core.install("proxy-panel")["ok"])


    def test_catmi_layout_paths(self):
        # 统一布局：argo 在 $CATMI_ROOT/argo，未迁移回退旧 /opt/argo
        for argv in core.PROJECTS["argo"]["actions"].values():
            self.assertEqual(argv[1], core.CATMI_ROOT + "/argo/kctl.sh")
        self.assertEqual(core.LEGACY_PATHS[core.CATMI_ROOT + "/argo/kctl.sh"],
                         "/opt/argo/kctl.sh")
        # VERSION 文件与 core.VERSION 三处一致（健康接口用 core.VERSION）
        vf = os.path.join(os.path.dirname(os.path.dirname(
            os.path.abspath(__file__))), "VERSION")
        with open(vf) as fh:
            self.assertEqual(fh.read().strip(), core.VERSION)
        # 状态默认按角色分目录（server/client 不串登录态）
        self.assertTrue(server._default_state_dir().endswith(
            os.path.join("pcc", server.ROLE, "state"))
            or server._default_state_dir() == "/var/lib/proxy-control-center")

    def test_unknown_action_honest(self):
        self.assertFalse(core.run_action("hysteria2", "import")["ok"])
        self.assertFalse(core.run_action("nope", "status")["ok"])

    def test_redact(self):
        out = core.redact({"token": "x", "url": "https://e", "ok": True})
        self.assertEqual(out["token"], "***")
        self.assertEqual(out["url"], "***")

    def test_matrix_hy2_no_argo(self):
        hy2 = [m for m in core.ARGO_MATRIX if m["kernel"] == "hysteria2"]
        self.assertTrue(hy2 and not any(m["argo"] for m in hy2))

    def test_password_roundtrip(self):
        h = server.hash_password("correct horse battery")
        self.assertTrue(server.verify_password("correct horse battery", h))
        self.assertFalse(server.verify_password("wrong", h))

    def test_verify_v1_migrated_hash(self):
        # v1 (server/pcc/security.py) stores scrypt dklen=32; a migrated
        # admin must still log in. Regression: verify once omitted dklen
        # (hashlib default 64) so migrated logins always failed.
        import base64
        import hashlib
        salt = b"0123456789abcdef"
        dk = hashlib.scrypt(b"user-changed-pw", salt=salt, n=16384, r=8,
                            p=1, dklen=32, maxmem=64 * 1024 * 1024)
        b64 = lambda b: base64.urlsafe_b64encode(b).decode().rstrip("=")  # noqa: E731
        stored = f"scrypt$16384$8$1${b64(salt)}${b64(dk)}"
        self.assertTrue(server.verify_password("user-changed-pw", stored))
        self.assertFalse(server.verify_password("wrong", stored))

    def test_old_state_normalized_and_corrupt_backed_up(self):
        import json
        import tempfile
        old_dir = server.STATE_DIR
        try:
            with tempfile.TemporaryDirectory() as td:
                server.STATE_DIR = td
                path = os.path.join(td, "pcc2.json")
                # non-dict / incomplete admin / malformed sessions / unknown field
                with open(path, "w") as fh:
                    json.dump({"admin": {"username": "a"},
                               "sessions": {"x": {}, "y": {"exp": 9999999999}},
                               "future_field": 1}, fh)
                st = server.load_state()
                self.assertNotIn("admin", st)
                self.assertEqual(list(st["sessions"]), ["y"])
                self.assertEqual(st["future_field"], 1)
                with open(path, "w") as fh:
                    fh.write("[1,2]")
                self.assertEqual(server.load_state(), {})
                with open(path, "w") as fh:
                    fh.write("{corrupt")
                self.assertEqual(server.load_state(), {})
                self.assertTrue(os.path.exists(path + ".bak-corrupt"))
        finally:
            server.STATE_DIR = old_dir


class TestProxySwitch(unittest.TestCase):
    def test_switch_covers_all_sources(self):
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            # stale uppercase pointing at dead 2080: the original bug
            os.makedirs(os.path.join(td, "etc"), exist_ok=True)
            with open(os.path.join(td, "etc/environment"), "w") as fh:
                fh.write('HTTPS_PROXY="http://127.0.0.1:2080"\nKEEP=1\n')
            r = proxy_switch.switch(7890, root=td, verify=False)
            self.assertTrue(r["ok"])
            st = proxy_switch.status(root=td)
            file_sources = {k: v for k, v in st["sources"].items()
                            if k != "process_env"}
            seen = {x for vals in file_sources.values()
                    for x in vals.values() if x}
            self.assertEqual(seen, {"http://127.0.0.1:7890"})
            env_text = open(os.path.join(td, "etc/environment")).read()
            self.assertIn("KEEP=1", env_text)
            for v in proxy_switch.PROXY_VARS:
                self.assertIn(v, env_text)
            proxy_switch.off(root=td)
            self.assertIn("KEEP=1",
                          open(os.path.join(td, "etc/environment")).read())
            self.assertFalse(os.path.exists(
                os.path.join(td, "etc/profile.d/pcc-proxy.sh")))

    def test_normalize_and_snippet(self):
        self.assertEqual(proxy_switch.normalize("7890"),
                         "http://127.0.0.1:7890")
        self.assertIn("HTTPS_PROXY", proxy_switch.shell_snippet(
            "http://127.0.0.1:7890"))
        self.assertIn("unset", proxy_switch.shell_snippet(None))
        with self.assertRaises(ValueError):
            proxy_switch.normalize("not a proxy")


class TestVerifyFixes(unittest.TestCase):
    def test_version_file_matches_core(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(root, "VERSION")) as fh:
            self.assertEqual(fh.read().strip(), core.VERSION)

    def test_switch_dead_port_refused_without_writes(self):
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            r = proxy_switch.switch(18099, root=td)  # nothing listening
            self.assertFalse(r["ok"])
            self.assertEqual(r["written"], [])
            self.assertFalse(os.path.exists(
                os.path.join(td, "etc/profile.d/pcc-proxy.sh")))
            r = proxy_switch.switch(18099, root=td, force=True)
            self.assertTrue(r["ok"])
            self.assertIn("warning", r)
            self.assertFalse(proxy_switch.doctor(root=td)["ok"])

    def test_status_consistency_ignores_process_env(self):
        import tempfile
        old = os.environ.get("http_proxy")
        try:
            os.environ["http_proxy"] = "http://127.0.0.1:2080"
            with tempfile.TemporaryDirectory() as td:
                proxy_switch.switch(7890, root=td, verify=False)
                st = proxy_switch.status(root=td)
                self.assertTrue(st["consistent"], st)
                self.assertEqual(st["proxy"], "http://127.0.0.1:7890")
                # bash.bashrc managed block present, removed on off,
                # pre-existing content preserved
                bashrc = os.path.join(td, "etc/bash.bashrc")
                self.assertIn("HTTPS_PROXY", open(bashrc).read())
                proxy_switch.off(root=td)
                self.assertNotIn("PCC proxy", open(bashrc).read())
        finally:
            if old is None:
                os.environ.pop("http_proxy", None)
            else:
                os.environ["http_proxy"] = old

    def test_normalize_ipv6_and_speedtest_dead(self):
        self.assertEqual(proxy_switch.normalize("[::1]:7890"),
                         "http://[::1]:7890")
        self.assertEqual(proxy_switch.normalize("socks5h://127.0.0.1:1080"),
                         "socks5h://127.0.0.1:1080")
        r = proxy_switch.speedtest(18099)
        self.assertFalse(r["ok"])
        self.assertFalse(r["port_alive"])

    def test_empty_params_and_redaction(self):
        self.assertFalse(core.run_action(
            "xray", "import", {"url": ""}, dry_run=True)["ok"])
        r = core.four_in_one("import", url="", dry_run=True)
        self.assertFalse(r["ok"])
        self.assertFalse(r["results"]["xray"]["ok"])
        argv = core._redact_argv(["sb-client", "add",
                                  "https://example.com/share/SECRET"])
        self.assertNotIn("SECRET", " ".join(argv))
        self.assertNotIn("SECRET", core._redact_text("token=SECRET ok"))

    def test_menu_submenu_eof_clean(self):
        import builtins
        answers = iter(["1"])
        orig = builtins.input
        def fake_input(prompt=""):
            try:
                return next(answers)
            except StopIteration:
                raise EOFError
        builtins.input = fake_input
        try:
            self.assertEqual(cli.menu(), 0)
        finally:
            builtins.input = orig

    def test_real_system_paths_are_absolute(self):
        # Regression: root="" joined to "etc/..." wrote ./etc under
        # the caller's cwd instead of /etc, so switches never took.
        for path in proxy_switch._paths("").values():
            self.assertTrue(path.startswith("/etc/"), path)
        for path in proxy_switch._paths("/tmp/x").values():
            self.assertTrue(path.startswith("/tmp/x/etc/"), path)

    def test_home_env_fallback(self):
        old = os.environ.pop("HOME", None)
        try:
            self.assertTrue(proxy_switch._home_env()["HOME"])
        finally:
            if old is not None:
                os.environ["HOME"] = old

    def test_proxy_speedtest_action_registered(self):
        self.assertIn("speedtest",
                      core.PROJECTS["proxy-panel"]["actions"])
        r = core.run_action("proxy-panel", "speedtest",
                            {"node": "7890"}, dry_run=True)
        self.assertTrue(r["ok"], r)


class TestAllProtocols(unittest.TestCase):
    def test_version_240(self):
        self.assertEqual(core.VERSION, "2.4.0")

    def test_each_kernel_all_protocols_write(self):
        for k in core.KERNELS:
            self.assertIn("all_protocols", core.PROJECTS[k]["actions"], k)
        self.assertIn("all_protocols", core.WRITE_ACTIONS)
        self.assertIn("recommended", core.WRITE_ACTIONS)

    def test_xray_exposure_fallback_mutual_exclusion(self):
        declared = core.PROJECTS["xray"]["actions"]["all_protocols"]
        self.assertIn("--exposure", declared)
        self.assertIn("public,cdn", declared)
        r = core.run_action("xray", "all_protocols",
                            {"domain": "example.com"}, dry_run=True)
        self.assertTrue(r["ok"], r)
        presets = r["argv"][r["argv"].index("--presets") + 1].split(",")
        self.assertEqual(presets, core.XRAY_ALL_PRESETS)
        # 回落两档互斥：只保留 vless，trojan 明确剔除并标注
        self.assertIn("vless-tls-fallback-8443", presets)
        self.assertNotIn("trojan-tls-fallback-8443", presets)
        self.assertEqual(r["dropped_fallback"], "trojan-tls-fallback-8443")
        self.assertEqual(r["exposure"], "public,cdn")
        self.assertIn("--domain", r["argv"])
        self.assertIn("example.com", r["argv"])

    def test_sb_mihomo_batch_all_yes(self):
        sb = core.run_action("sing-box", "all_protocols", dry_run=True)
        self.assertEqual(sb["argv"][-4:], ["batch", "add", "--all", "--yes"])
        mi = core.run_action("mihomo", "all_protocols", dry_run=True)
        self.assertEqual(mi["argv"][-3:], ["batch", "--all", "--yes"])

    def test_hy2_recommended_and_all_real_node_create(self):
        for action, name in (("recommended", "pcc-recommended"),
                             ("all_protocols", "pcc-all")):
            r = core.run_action("hysteria2", action, dry_run=True)
            self.assertTrue(r["ok"], r)
            joined = " ".join(r["argv"])
            self.assertNotIn("doctor", joined)
            self.assertIn("server node create", joined)
            self.assertIn(core.CATMI_ROOT + "/hy2/kctl.sh", r["argv"])
            for token in ("--masq-type", "proxy", "--obfs-type",
                          "salamander", "--congestion", "bbr",
                          "--bbr-profile", "standard", "--domain",
                          "bing.com", name):
                self.assertIn(token, r["argv"], (action, token))
            # obfs 随机密码脱敏：argv 里只有 ***
            self.assertEqual(r["argv"][r["argv"].index("--obfs") + 1], "***")
            self.assertEqual(r["steps"][1][2:5], ["server", "node", "start"])
        # 全部 HY2 动作走 catmi 新路径，旧路径只作回退
        for argv in core.PROJECTS["hysteria2"]["actions"].values():
            self.assertEqual(argv[1], core.CATMI_ROOT + "/hy2/kctl.sh")
        self.assertEqual(
            core.LEGACY_PATHS[core.CATMI_ROOT + "/hy2/kctl.sh"],
            "/opt/hy2-panel/kctl.sh")

    def test_hy2_legacy_path_fallback(self):
        from unittest import mock
        new = core.CATMI_ROOT + "/hy2/kctl.sh"
        with mock.patch("pcc2.core.os.path.exists",
                        side_effect=lambda p: p == "/opt/hy2-panel/kctl.sh"):
            self.assertEqual(core._resolve_path(new),
                             "/opt/hy2-panel/kctl.sh")
        with mock.patch("pcc2.core.os.path.exists", return_value=True):
            self.assertEqual(core._resolve_path(new), new)

    def test_hy2_create_then_start_and_secret_not_echoed(self):
        from unittest import mock
        calls = []
        def fake_run(argv, timeout=180):
            calls.append(list(argv))
            return {"ok": True, "exit_code": 0, "argv": core._redact_argv(argv)}
        with mock.patch.object(core, "run_argv", fake_run):
            r = core.run_action("hysteria2", "all_protocols",
                                {"port": "24443"})
        self.assertTrue(r["ok"], r)
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0][2:5], ["server", "node", "create"])
        self.assertEqual(calls[1][2:5], ["server", "node", "start"])
        obfs = calls[0][calls[0].index("--obfs") + 1]
        self.assertEqual(len(obfs), 32)  # token_hex(16) 随机密码
        self.assertNotIn(obfs, str(r))
        # 启动失败不假成功
        def fake_fail(argv, timeout=180):
            ok = "create" in argv
            return {"ok": ok, "exit_code": 0 if ok else 1,
                    "argv": core._redact_argv(argv)}
        with mock.patch.object(core, "run_argv", fake_fail):
            r = core.run_action("hysteria2", "all_protocols",
                                {"port": "24443"})
        self.assertFalse(r["ok"])
        self.assertIn("启动失败", r["reason"])

    def test_hy2_bad_params_honest(self):
        self.assertFalse(core.run_action(
            "hysteria2", "all_protocols", {"name": "Bad Name"},
            dry_run=True)["ok"])
        self.assertFalse(core.run_action(
            "hysteria2", "all_protocols", {"port": "80"},
            dry_run=True)["ok"])

    def test_four_all_dry_run_and_unknown_kind(self):
        r = core.four_in_one("all", dry_run=True)
        self.assertTrue(r["ok"], r)
        self.assertEqual(set(r["results"]), set(core.KERNELS))
        for k in core.KERNELS:
            self.assertTrue(r["results"][k]["ok"], (k, r["results"][k]))
        self.assertFalse(core.four_in_one("nope", dry_run=True)["ok"])

    def test_cli_and_menu_and_web_parity(self):
        import contextlib
        import io
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = cli.main(["four", "all", "--dry-run"])
        self.assertEqual(rc, 0)
        self.assertIn('"kind": "all"', out.getvalue())
        # 终端菜单：四合一全协议预览（8 项目 +3）后退出
        import builtins
        answers = iter([str(len(core.PROJECTS) + 3), "0"])
        orig = builtins.input
        builtins.input = lambda prompt="": next(answers)
        try:
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(cli.menu(), 0)
        finally:
            builtins.input = orig
        self.assertIn("四合一全协议", out.getvalue())
        self.assertIn('"kind": "all"', out.getvalue())
        # Web：按钮 + WRITE 确认集合 + 标签
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        html = open(os.path.join(root, "pcc2/web.html")).read()
        self.assertIn("four('all')", html)
        self.assertIn("four('all',true)", html)
        self.assertIn("'all_protocols'", html)  # WRITE 集合
        self.assertIn("all_protocols:'一键全协议'", html)


if __name__ == "__main__":
    unittest.main()
