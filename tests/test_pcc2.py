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
    def test_version_241(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(root, "VERSION")) as fh:
            self.assertEqual(core.VERSION, fh.read().strip())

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
        with mock.patch.object(core, "run_argv", fake_run), mock.patch.object(core, "installed", return_value=True):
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
        with mock.patch.object(core, "run_argv", fake_fail), mock.patch.object(core, "installed", return_value=True):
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
        answers = iter([str(len(core.role_projects("server")) + 3), "0"])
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


class TestAcceptanceFixes241(unittest.TestCase):
    """2.4.0 双机验收失败项回归：新布局探测/import/share/透传/HY2 安装。"""

    def test_sb_mihomo_status_new_layout_no_kctl(self):
        for pid, frag in (("sing-box", "/sing-box/conf/sbcli.py"),
                          ("mihomo", "/mihomo/src/mihomo_cli.py")):
            for action in ("status", "capabilities"):
                argv = core.PROJECTS[pid]["actions"][action]
                self.assertNotIn("kctl.sh", " ".join(argv), (pid, action))
                self.assertTrue(argv[1].endswith(frag), argv)
                self.assertEqual(argv[2:], ["--json", action])
        # mihomo import 指客户端目录 + --url 非位置参数
        argv = core.PROJECTS["mihomo"]["actions"]["import"]
        self.assertIn("/mihomo-client/src/mihomo_cli.py", argv[1])
        self.assertEqual(argv[-2:], ["--url", "{url}"])
        r = core.run_action("mihomo", "import",
                            {"url": "https://example.com/share/SECRET"},
                            dry_run=True)
        self.assertTrue(r["ok"], r)
        self.assertNotIn("SECRET", " ".join(r["argv"]))  # --url 值脱敏

    def test_installed_and_status_client_only_layout(self):
        from unittest import mock
        sb_client = core.CATMI_ROOT + "/sing-box-client/client.sh"
        mi_client = core.CATMI_ROOT + "/mihomo-client/src/mihomo_cli.py"
        with mock.patch("pcc2.core.os.path.exists",
                        side_effect=lambda p: p in (sb_client, mi_client)):
            self.assertTrue(core.installed("sing-box"))
            self.assertTrue(core.installed("mihomo"))
            # SB status 回退 client.sh --json status
            self.assertEqual(core._action_argv("sing-box", "status"),
                             ["bash", sb_client, "--json", "status"])
            # mihomo status 主入口缺失时解析到客户端份 CLI
            self.assertEqual(
                core._resolve_path(
                    core.CATMI_ROOT + "/mihomo/src/mihomo_cli.py"),
                mi_client)
            # import 入口不算缺失（客户端份在位）
            self.assertNotIn(mi_client, core.missing_files("mihomo"))
        with mock.patch("pcc2.core.os.path.exists", return_value=False):
            self.assertFalse(core.installed("sing-box"))
            self.assertFalse(core.installed("mihomo"))

    def test_xray_import_url_file_not_argv(self):
        r = core.run_action("xray", "import",
                            {"url": "https://example.com/share/SECRET"},
                            dry_run=True)
        self.assertTrue(r["ok"], r)
        self.assertIn("--url-file", r["argv"])
        self.assertNotIn("SECRET", " ".join(r["argv"]))
        from unittest import mock
        seen = {}
        def fake_run(argv, timeout=180):
            path = argv[argv.index("--url-file") + 1]
            seen["path"] = path
            seen["mode"] = oct(os.stat(path).st_mode & 0o777)
            seen["content"] = open(path).read()
            seen["argv"] = list(argv)
            return {"ok": True, "argv": core._redact_argv(argv)}
        with mock.patch.object(core, "run_argv", fake_run), mock.patch.object(core, "installed", return_value=True):
            r = core.run_action(
                "xray", "import",
                {"url": "https://example.com/share/SECRET", "name": "sub1"})
        self.assertTrue(r["ok"], r)
        self.assertEqual(seen["content"],
                         "https://example.com/share/SECRET\n")
        self.assertEqual(seen["mode"], "0o600")
        self.assertNotIn("SECRET", " ".join(seen["argv"]))
        self.assertIn("sub1", seen["argv"])
        self.assertFalse(os.path.exists(seen["path"]))  # 用后即删

    def test_hy2_share_create_export_then_content_file(self):
        r = core.run_action("hysteria2", "share_create",
                            {"name": "pcc-all"}, dry_run=True)
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["steps"][0][2:5], ["server", "node", "export"])
        self.assertIn("--reveal", r["steps"][0])
        self.assertIn("--content-file", r["steps"][1])
        from unittest import mock
        seen = {}
        def fake_raw(argv, timeout=180):
            seen["export_argv"] = list(argv)
            return {"ok": True, "exit_code": 0,
                    "argv": core._redact_argv(argv),
                    "data": {"ok": True, "data": {
                        "share_url": "hysteria2://SECRET@example.com:443"}}}
        def fake_run(argv, timeout=180):
            path = argv[argv.index("--content-file") + 1]
            seen["path"] = path
            seen["mode"] = oct(os.stat(path).st_mode & 0o777)
            seen["content"] = open(path).read()
            return {"ok": True, "argv": core._redact_argv(argv),
                    "data": {"ok": True, "url": "***"}}
        with mock.patch.object(core, "_run_argv_raw", fake_raw), \
                mock.patch.object(core, "run_argv", fake_run), mock.patch.object(core, "installed", return_value=True):
            r = core.run_action("hysteria2", "share_create",
                                {"name": "pcc-all", "ttl": "3600"})
        self.assertTrue(r["ok"], r)
        self.assertEqual(seen["content"],
                         "hysteria2://SECRET@example.com:443\n")
        self.assertEqual(seen["mode"], "0o600")
        self.assertFalse(os.path.exists(seen["path"]))
        self.assertNotIn("SECRET", str(r))  # export 内容不回显
        # export 失败不假成功、不建分享
        def fake_raw_fail(argv, timeout=180):
            return {"ok": False, "exit_code": 4,
                    "argv": core._redact_argv(argv), "data": None}
        with mock.patch.object(core, "_run_argv_raw", fake_raw_fail), mock.patch.object(core, "installed", return_value=True):
            r = core.run_action("hysteria2", "share_create",
                                {"name": "pcc-all"})
        self.assertFalse(r["ok"])

    def test_four_all_params_forwarded_sb_mihomo(self):
        params = {"domain": "example.com", "cdn-domain": "cdn.example.com",
                  "cert_file": "/tmp/example.crt",
                  "key_file": "/tmp/example.key",
                  "public_host": "198.51.100.10",
                  "reality_target": "www.microsoft.com:443",
                  "server_names": "www.microsoft.com"}
        r = core.four_in_one("all", dry_run=True, params=params)
        self.assertTrue(r["ok"], r)
        sb = r["results"]["sing-box"]["argv"]
        for flag, val in (("--domain", "example.com"),
                          ("--cert", "/tmp/example.crt"),
                          ("--key", "/tmp/example.key"),
                          ("--server", "198.51.100.10")):
            self.assertEqual(sb[sb.index(flag) + 1], val, sb)
        mi = r["results"]["mihomo"]["argv"]
        for flag, val in (("--cdn-domain", "cdn.example.com"),
                          ("--domain", "example.com"),
                          ("--cert", "/tmp/example.crt"),
                          ("--key", "/tmp/example.key"),
                          ("--host", "198.51.100.10"),
                          ("--dest", "www.microsoft.com")):
            self.assertEqual(mi[mi.index(flag) + 1], val, mi)
        # 只给 domain 时 mihomo cdn-domain 回退同域名（CDN 档不再缺参）
        mi = core.run_action("mihomo", "all_protocols",
                             {"domain": "example.com"}, dry_run=True)["argv"]
        self.assertEqual(mi[mi.index("--cdn-domain") + 1], "example.com")
        # 无参数时 argv 不变（既有口径）
        sb = core.run_action("sing-box", "all_protocols",
                             dry_run=True)["argv"]
        self.assertEqual(sb[-4:], ["batch", "add", "--all", "--yes"])

    def test_hy2_install_args_noninteractive(self):
        # install.sh 无 --noninteractive：传 role 进菜单，不传+无 tty
        # 装完退出 0。PCC 不传 role，run_argv stdin=DEVNULL。
        self.assertEqual(core.PROJECTS["hysteria2"]["install_args"], [])
        r = core.install("hysteria2", "server", dry_run=True)
        self.assertEqual(r["argv"], ["bash", "<install.sh>"])
        self.assertIn("DEVNULL", r["note"])
        from unittest import mock
        import subprocess as sp
        done = mock.Mock(returncode=0, stdout="{}", stderr="")
        with mock.patch("pcc2.core.subprocess.run",
                        return_value=done) as run:
            core.run_argv(["bash", os.path.abspath(__file__)])
        self.assertEqual(run.call_args.kwargs["stdin"], sp.DEVNULL)



if __name__ == "__main__":
    unittest.main()


class ArgoFlowTest(unittest.TestCase):
    def test_deploy_dry(self):
        r = core.argo_flow("deploy", {"kernel": "xray", "node": "n1",
                           "origin_port": "30001", "landing_port": "18080", "hostname": "a.example.com", "mode": "named", "name": "tun1", "node_path": "/ws1"},
                           dry_run=True)
        self.assertTrue(r["ok"], r)
        self.assertIn("ENC", r["enc_note"])
        flat = str(r["steps"])
        self.assertIn("attach", flat); self.assertIn("local-service", flat)
        # landing attach 必须带隧道名，否则落到 default quick 隧道被拒 ingress
        self.assertIn("'--name', 'tun1'", flat)
    def test_hy2_rejected(self):
        self.assertFalse(core.argo_flow("deploy", {"kernel": "hysteria2",
                         "node": "n"}, dry_run=True)["ok"])
    def test_sync_keepalive_dry(self):
        for k in ("sync", "keepalive", "share"):
            self.assertTrue(core.argo_flow(k, {}, dry_run=True)["ok"], k)


class TestRoleWorkspaces260(unittest.TestCase):
    def test_server_client_separate(self):
        srv = [p["id"] for p in core.describe("server")["projects"]]
        cli_ = [p["id"] for p in core.describe("client")["projects"]]
        self.assertIn("catsafety", srv); self.assertNotIn("proxy-panel", srv)
        self.assertIn("proxy-panel", cli_); self.assertNotIn("catsafety", cli_)
        self.assertNotIn("argo", cli_)
        ka = core.describe("client")["projects"][0]["actions"]
        self.assertIn("import", ka); self.assertNotIn("share_create", ka)
        sa = core.describe("server")["projects"][0]["actions"]
        self.assertIn("share_create", sa); self.assertNotIn("import", sa)

    def test_uninstalled_friendly(self):
        from unittest import mock
        with mock.patch.object(core, "installed", return_value=False):
            r = core.run_action("catsafety", "ssh_status")
        self.assertFalse(r["ok"]); self.assertIn("未安装", r["reason"])


class TestWorkspace270(unittest.TestCase):
    """2.8.0 工作区重构：旧分区、字段默认值、终端功能全入 Web。"""

    def _html(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        return open(os.path.join(root, "pcc2/web.html")).read()

    def test_old_workspace_partitions(self):
        html = self._html()
        for label in ("总览", "内核工作台", "一键部署", "Argo 工作区",
                      "分享工作区", "安全门", "出网代理", "操作日志",
                      "设置与接入"):
            self.assertIn(label, html)

    def test_no_prompt_inline_forms_with_defaults(self):
        html = self._html()
        self.assertNotIn("prompt(", html)
        for default in ('value="www.microsoft.com:443"',
                        'value="www.microsoft.com"', 'value="::"',
                        'value="20000"', 'value="/argo-ws"',
                        'value="19111"', 'value="18080"',
                        'value="7890"', 'value="3600"',
                        'value="pcc-import"', 'value="bing.com"'):
            self.assertIn(default, html)

    def test_terminal_actions_all_in_web(self):
        # 终端每个项目动作在 Web 都有标签/按钮入口（LABEL 全覆盖）
        html = self._html()
        for pid, proj in core.PROJECTS.items():
            for action in proj["actions"]:
                self.assertIn(action + ":", html, (pid, action))
        for frag in ("four('install')", "four('share')",
                     "four('import')", "four('all')",
                     "argo('deploy')", "argo('sync')",
                     "argo('keepalive')", "argo('share')",
                     "loadLogs()", "mcpToggle"):
            self.assertIn(frag, html)


class DynamicLoginTest(unittest.TestCase):
    """2.8.0 动态登录：手动切换、无自动轮换、无第三方请求。"""

    def test_login_page(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        html = open(os.path.join(root, "pcc2/login.html")).read()
        self.assertIn("manual character switching (no auto rotation)", html)
        self.assertIn('data-set-theme="deepseek"', html)
        self.assertIn('data-set-theme="chatgpt"', html)
        self.assertIn("pcc-login-character", html)
        self.assertNotIn("fonts.googleapis", html)
        self.assertNotIn("exportBtn", html)
        server = open(os.path.join(root, "pcc2/server.py")).read()
        self.assertIn('"web.html" if _session_user(self) else "login.html"', server)


class LogoutSessionTest(unittest.TestCase):
    """退出必须清会话：无 CSRF（旧 cookie 会话）也能登出。"""

    def test_logout_csrf_exempt_and_relative_paths(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        server = open(os.path.join(root, "pcc2/server.py")).read()
        self.assertIn('path != "/api/logout"', server)
        self.assertIn("pcc_session=; Max-Age=0; HttpOnly; Path=/", server)
        web = open(os.path.join(root, "pcc2/web.html")).read()
        self.assertIn("api('api/logout',{})", web)
        login = open(os.path.join(root, "pcc2/login.html")).read()
        self.assertIn("api/login", login)
        self.assertNotIn("'/api/login'", login)


class CsrfRecoveryTest(unittest.TestCase):
    """2.8.4 会话恢复：me 回带 csrf，普通登录卡默认隐藏。"""

    def test_me_returns_session_csrf_and_card_hidden(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        server_src = open(os.path.join(root, "pcc2/server.py")).read()
        self.assertIn('"csrf": sess.get("csrf", "")', server_src)
        web = open(os.path.join(root, "pcc2/web.html")).read()
        self.assertIn('<section id="login" class="hide">', web)
        self.assertIn("if(me.csrf){csrf=me.csrf;"
                      "sessionStorage.setItem('csrf',csrf)}", web)
        # me 失败 reload 回动态页，且有防循环 guard
        self.assertIn("pcc_reload_at", web)
        self.assertIn("if(!me.ok){showLogin();return}", web)


class LoginSecurityTest(unittest.TestCase):
    """2.8.2 登录限流 + cookie Secure + 日志 fmtDetail。"""

    def setUp(self):
        server._login_failures.clear()
        self._env = {k: os.environ.get(k) for k in
                     ("PCC_TRUST_PROXY", "PCC_COOKIE_SECURE")}
        for k in self._env:
            os.environ.pop(k, None)

    def tearDown(self):
        server._login_failures.clear()
        for k, v in self._env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def _handler(self, headers=None, ip="203.0.113.9"):
        class H:
            pass
        h = H()
        h.headers = headers or {}
        h.client_address = (ip, 12345)
        return h

    def test_pair_limit_and_normalization(self):
        for i in range(5):
            server._record_login_failure(
                "203.0.113.9", " Admin " if i % 2 else "admin", now=1000 + i)
        self.assertGreater(
            server._login_retry_after("203.0.113.9", "ADMIN", now=1010), 0)
        # 窗口过期放行；成功清 pair 计数
        self.assertEqual(
            server._login_retry_after("203.0.113.9", "admin", now=1400), 0)
        server._clear_login_failures("203.0.113.9", "admin")
        self.assertEqual(
            server._login_retry_after("203.0.113.9", "admin", now=1010), 0)

    def test_ip_limit_and_username_no_hard_lock(self):
        for i in range(20):
            server._record_login_failure("203.0.113.9", f"user{i}", now=1000 + i)
        self.assertGreater(
            server._login_retry_after("203.0.113.9", "admin", now=1030), 0)
        # 换 IP 不受 per-username 硬锁（防管理员被喷洒锁死）
        self.assertEqual(
            server._login_retry_after("198.51.100.7", "admin", now=1030), 0)

    def test_forwarded_headers_only_when_trusted(self):
        h = self._handler({"X-Forwarded-For": "198.51.100.7",
                           "X-Forwarded-Proto": "https"})
        self.assertEqual(server._client_ip(h), "203.0.113.9")
        self.assertFalse(server._cookie_secure(h))
        os.environ["PCC_TRUST_PROXY"] = "1"
        self.assertEqual(server._client_ip(h), "198.51.100.7")
        self.assertTrue(server._cookie_secure(h))
        bad = self._handler({"X-Forwarded-For": "not-an-ip"})
        self.assertEqual(server._client_ip(bad), "203.0.113.9")

    def test_cookie_secure_and_logout_mirror(self):
        plain = self._handler()
        self.assertNotIn("Secure", server._session_cookie(plain, "tok"))
        # Cookie lifetime mirrors the 24h server-side session expiry.
        self.assertIn("Max-Age=86400", server._session_cookie(plain, "tok"))
        os.environ["PCC_COOKIE_SECURE"] = "1"
        self.assertIn("; Secure", server._session_cookie(plain, "tok"))
        clear = server._session_cookie(plain, "")
        for frag in ("Max-Age=0", "HttpOnly", "Path=/", "SameSite=Lax",
                     "Secure"):
            self.assertIn(frag, clear)

    def test_logs_fmt_detail(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        web = open(os.path.join(root, "pcc2/web.html")).read()
        self.assertIn("function fmtDetail(l)", web)
        self.assertIn("esc(fmtDetail(l))", web)
        self.assertNotIn("esc(l.reason||l.detail", web)


class TestShareDeadFields283(unittest.TestCase):
    def test_ttl_uses_forwarded_all_kernels(self):
        cases = {"xray": ["--ttl-hours", "1.0", "--max-uses", "1"],
                 "sing-box": ["--ttl-hours", "1.0", "--max-uses", "1"],
                 "mihomo": ["--ttl", "3600", "--max-uses", "1"]}
        for proj, frag in cases.items():
            r = core.run_action(proj, "share_create",
                                {"ttl": "3600", "max_uses": "1"},
                                dry_run=True)
            self.assertTrue(r["ok"], r)
            joined = " ".join(r["argv"])
            for f in frag:
                self.assertIn(f, joined, (proj, r["argv"]))

    def test_sb_nodes_rejected_not_silent_full(self):
        r = core.run_action("sing-box", "share_create",
                            {"nodes": "a"}, dry_run=True)
        self.assertFalse(r["ok"]); self.assertIn("不支持", r["reason"])

    def test_bad_ttl_rejected(self):
        r = core.run_action("xray", "share_create", {"ttl": "x"},
                            dry_run=True)
        self.assertFalse(r["ok"])

    def test_uninstalled_409_not_502(self):
        src = open(os.path.join(os.path.dirname(os.path.dirname(
            os.path.abspath(__file__))), "pcc2/server.py")).read()
        self.assertIn('409 if result.get("installed") is False', src)
