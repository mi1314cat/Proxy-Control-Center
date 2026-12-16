"""`pcc` 独立终端入口的 CLI 契约测试（子进程、stdin=/dev/null）。

覆盖：`--json` 单行信封、退出码 0/2/6/7、只读 CLI 不建 DB、永久订阅必须确认、
默认不打印 token/URL、`pcc install --no-web` 透传 install.sh、仓库内 `./pcc` wrapper。
不启动服务、不装内核、不触碰真实数据。
"""
from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CLI = os.path.join(ROOT, "server", "pcc", "cli.py")
PCC = os.path.join(ROOT, "pcc")


class _CliBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="pcc-cli-")
        self.env = os.environ.copy()
        self.env.update({
            "PCC_ROLE": "server",
            "PCC_DATA_DIR": os.path.join(self.tmp, "data"),
            "PCC_ETC_DIR": os.path.join(self.tmp, "etc"),
            "PCC_STATE_DIR": os.path.join(self.tmp, "data", "state"),
            "PCC_ROOT": ROOT,
            "PCC_WEB_DIST": os.path.join(self.tmp, "web", "dist"),
            "PCC_INSTALL_SH": "",
            "PYTHONDONTWRITEBYTECODE": "1",
        })
        for k in ("PCC_ENV_FILE", "PCC_LOCK_DIR", "PCC_MANIFESTS",
                  "PCC_CTL_ROLE", "PCC_INSTALL_SH"):
            self.env.pop(k, None)

    def run_cli(self, args, *, env_extra=None, timeout=60):
        env = dict(self.env)
        if env_extra:
            env.update(env_extra)
        return subprocess.run([sys.executable, CLI] + list(args),
                              input="", capture_output=True, text=True,
                              env=env, timeout=timeout)

    def run_pcc(self, args, *, env_extra=None, timeout=60):
        env = dict(self.env)
        if env_extra:
            env.update(env_extra)
        return subprocess.run([PCC] + list(args), input="", capture_output=True,
                              text=True, env=env, timeout=timeout)

    def json_stdout(self, proc):
        lines = [l for l in proc.stdout.splitlines() if l.strip()]
        self.assertEqual(len(lines), 1, f"stdout 必须只有一行 JSON：{proc.stdout!r}")
        doc = json.loads(lines[0])
        self.assertIsInstance(doc, dict)
        for key in ("ok", "code", "message", "data", "meta"):
            self.assertIn(key, doc)
        self.assertEqual(doc["meta"].get("schema"), 1)
        return doc

    def make_db(self):
        sys.path.insert(0, os.path.join(ROOT, "server"))
        from pcc.db import Database
        os.makedirs(self.env["PCC_DATA_DIR"], exist_ok=True)
        db = Database(os.path.join(self.env["PCC_DATA_DIR"], "pcc.db"))
        db.init()
        return db


class CliContractTests(_CliBase):
    def test_version_json_is_single_line_clean_json(self):
        proc = self.run_cli(["--json", "version"])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        doc = self.json_stdout(proc)
        self.assertTrue(doc["ok"])
        self.assertEqual(doc["code"], "OK")
        self.assertEqual(doc["data"]["version"], "0.2.96")
        self.assertIn("pcc-v", doc["data"]["release"])
        self.assertNotIn("\x1b[", proc.stdout)

    def test_unknown_command_is_exit_2_with_json_envelope(self):
        proc = self.run_cli(["--json", "bogus-command"])
        self.assertEqual(proc.returncode, 2)
        doc = self.json_stdout(proc)
        self.assertFalse(doc["ok"])
        self.assertEqual(doc["code"], "INVALID_ARGUMENT")

    def test_invalid_role_is_exit_2(self):
        proc = self.run_cli(["--role", "root", "--json", "version"])
        self.assertEqual(proc.returncode, 2)
        doc = self.json_stdout(proc)
        self.assertEqual(doc["code"], "INVALID_ARGUMENT")

    def test_missing_role_status_is_exit_7(self):
        env = {"PCC_ROLE": ""}
        proc = self.run_cli(["--json", "status"], env_extra=env)
        self.assertEqual(proc.returncode, 7, proc.stdout + proc.stderr)
        doc = self.json_stdout(proc)
        self.assertEqual(doc["code"], "DEPENDENCY_MISSING")

    def test_status_is_read_only_and_does_not_create_db(self):
        # status 会探测内核（只读）；重点是它不得在数据目录落库/建目录。
        proc = self.run_cli(["--json", "node", "list"])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        doc = self.json_stdout(proc)
        self.assertEqual(doc["data"]["role"], "server")
        self.assertFalse(os.path.exists(self.env["PCC_DATA_DIR"]),
                         "只读 node list 不应创建数据目录/DB")

    def test_verify_pcc_scope_exit_0_and_reports_headless(self):
        self.make_db()
        proc = self.run_cli(["--json", "verify", "--scope", "pcc"])
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        doc = self.json_stdout(proc)
        self.assertTrue(doc["data"]["ok"], doc)
        web = [c for c in doc["data"]["checks"] if c["id"] == "pcc.web_dist"]
        self.assertTrue(web)
        self.assertIn("headless", str(web[0]["evidence"]))

    def test_verify_failure_is_exit_1_with_checks_data(self):
        # 不建 DB：verify pcc 检查 pcc.db 失败 -> 退出 1，但 JSON 里保留全部 checks。
        proc = self.run_cli(["--json", "verify", "--scope", "pcc"])
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        doc = self.json_stdout(proc)
        self.assertFalse(doc["ok"])
        self.assertEqual(doc["code"], "VERIFY_FAILED")
        self.assertTrue(doc["data"]["checks"])
        self.assertIn("pcc.db", doc["data"]["failures"])

    def test_verify_unknown_scope_exit_2(self):
        proc = self.run_cli(["--json", "verify", "--scope", "nope"])
        self.assertEqual(proc.returncode, 2)
        self.assertEqual(self.json_stdout(proc)["code"], "INVALID_ARGUMENT")


class CliSecurityTests(_CliBase):
    def test_subscribe_create_defaults_and_masks_token(self):
        proc = self.run_cli(["--json", "subscribe", "create", "--label", "demo",
                             "--base-url", "http://example.com"])
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        doc = self.json_stdout(proc)
        data = doc["data"]
        self.assertFalse(data["permanent"])
        self.assertEqual(data["max_syncs"], 20)
        self.assertEqual(data["ttl_seconds"], 30 * 86400)
        self.assertNotIn("token", data, "默认不得打印完整 token")
        self.assertNotIn("url", data, "默认不得打印完整订阅 URL")
        self.assertTrue(data.get("token_hint"))
        self.assertIn("url_masked", data)
        # 审计里也不得有 token/URL：库只应存 token_hash
        con = sqlite3.connect(os.path.join(self.env["PCC_DATA_DIR"], "pcc.db"))
        try:
            row = con.execute("SELECT token_hash, token_hint, max_syncs, "
                              "ttl_expires_at FROM subscriptions").fetchone()
            self.assertIsNotNone(row)
            self.assertEqual(len(row[0]), 64)  # sha256
            self.assertNotIn(data["token_hint"], row[0])
            self.assertEqual(row[2], 20)
            audits = " ".join(str(r[0]) for r in con.execute(
                "SELECT detail FROM audit WHERE action LIKE 'subscription.%'"))
            self.assertNotIn(data["token_hint"], audits)
        finally:
            con.close()

    def test_subscribe_show_link_is_explicit(self):
        proc = self.run_cli(["--json", "subscribe", "create", "--label", "demo",
                             "--base-url", "http://example.com", "--show-link"])
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        data = self.json_stdout(proc)["data"]
        self.assertIn("url", data)
        self.assertTrue(data["url"].startswith("http://example.com/sub/"))
        self.assertTrue(data.get("token"))

    def test_share_create_zero_ttl_is_exit_2_before_share_service(self):
        proc = self.run_cli(["--json", "share", "create", "--channel", "mihomo-all",
                             "--ttl-hours", "0"])
        self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
        self.assertEqual(self.json_stdout(proc)["code"], "INVALID_ARGUMENT")

    def test_subscribe_permanent_without_yes_is_exit_2(self):
        proc = self.run_cli(["--json", "subscribe", "create", "--permanent",
                             "--base-url", "http://example.com"])
        self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
        doc = self.json_stdout(proc)
        self.assertEqual(doc["code"], "CONFIRMATION_REQUIRED")
        con = sqlite3.connect(os.path.join(self.env["PCC_DATA_DIR"], "pcc.db"))
        try:
            n = con.execute("SELECT COUNT(*) FROM subscriptions").fetchone()[0]
            self.assertEqual(n, 0, "未确认的永久订阅不得创建")
        finally:
            con.close()

    def test_subscribe_ttl_zero_is_exit_2(self):
        proc = self.run_cli(["--json", "subscribe", "create", "--ttl-days", "0",
                             "--base-url", "http://example.com"])
        self.assertEqual(proc.returncode, 2)
        self.assertEqual(self.json_stdout(proc)["code"], "INVALID_ARGUMENT")

    def test_share_delete_requires_yes(self):
        proc = self.run_cli(["--json", "share", "delete", "--token", "abcdef0123456789"])
        self.assertEqual(proc.returncode, 2)
        doc = self.json_stdout(proc)
        self.assertEqual(doc["code"], "CONFIRMATION_REQUIRED")
        self.assertNotIn("abcdef0123456789", proc.stdout)

    def test_node_create_dry_run_missing_schema_is_not_fake_success(self):
        # 真实主机没有 kctl 时，dry-run 不能假装能建；返回 3 且 JSON 干净。
        proc = self.run_cli(["--json", "node", "create", "--kernel", "xray",
                             "--proto", "definitely-not-a-proto", "--dry-run"])
        self.assertIn(proc.returncode, (2, 3, 7))
        doc = self.json_stdout(proc)
        self.assertFalse(doc["ok"])


class InstallEntryTests(_CliBase):
    def test_kernel_install_all_dry_run_expands_four_kernels(self):
        """P1 回归：--kernel all 必须展开四内核，而不是把 all 当未知内核拒绝。"""
        base = os.path.join(self.tmp, "projects")
        for rel in ("xray/bin/xray_install.sh", "mihomo/src/core_install.sh",
                    "sing-box/src/conf/core.sh"):
            path = os.path.join(base, rel)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("#!/usr/bin/env bash\nexit 0\n")
            os.chmod(path, 0o755)
        proc = self.run_cli(["--json", "kernel", "install", "--kernel", "all",
                             "--dry-run"],
                            env_extra={"PCC_LOCAL_SCRIPTS_BASE": base})
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        doc = self.json_stdout(proc)
        data = doc["data"]
        self.assertTrue(data["dry_run"])
        self.assertEqual(data["would_install"],
                         ["xray", "mihomo", "sing-box", "hysteria2"])
        self.assertEqual([p["kernel"] for p in data["kernels"]],
                         ["xray", "mihomo", "sing-box", "hysteria2"])
        self.assertTrue(all(p["role"] == "server" for p in data["kernels"]))

    def _fake_installer(self, body: str = '#!/usr/bin/env bash\nexit 0\n'):
        path = os.path.join(self.tmp, "install.sh")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(body)
        os.chmod(path, 0o755)
        return path

    def test_install_no_web_passes_flag_and_hides_installer_output(self):
        cap = os.path.join(self.tmp, "args.txt")
        fake = self._fake_installer(
            '#!/usr/bin/env bash\n'
            f'printf "%s\\n" "$@" > {cap!r}\n'
            'echo "初始密码 SuperSecret-12345"\n'
            'exit 0\n')
        proc = self.run_cli(["--role", "server", "install", "--no-web", "--json"],
                            env_extra={"PCC_INSTALL_SH": fake})
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        doc = self.json_stdout(proc)
        self.assertTrue(doc["data"]["no_web"])
        self.assertTrue(doc["data"]["headless"])
        with open(cap, encoding="utf-8") as fh:
            args = fh.read().splitlines()
        self.assertIn("--no-web", args)
        self.assertIn("--mode", args)
        self.assertIn("server", args)
        self.assertIn("--yes", args)
        self.assertIn("--no-interactive", args)
        self.assertNotIn("SuperSecret-12345", proc.stdout)
        self.assertNotIn("SuperSecret-12345", proc.stderr)

    def test_install_nonzero_maps_to_json_error(self):
        fake = self._fake_installer('#!/usr/bin/env bash\necho boom >&2\nexit 1\n')
        proc = self.run_cli(["--role", "server", "install", "--no-web", "--json"],
                            env_extra={"PCC_INSTALL_SH": fake})
        self.assertEqual(proc.returncode, 1)
        doc = self.json_stdout(proc)
        self.assertFalse(doc["ok"])
        self.assertIn("installer_exit", doc["data"])

    def test_install_without_role_is_exit_2(self):
        fake = self._fake_installer()
        proc = self.run_cli(["install", "--no-web", "--json"],
                            env_extra={"PCC_ROLE": "", "PCC_INSTALL_SH": fake})
        self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
        self.assertEqual(self.json_stdout(proc)["code"], "INVALID_ARGUMENT")

    def test_install_sh_accepts_no_web_flag(self):
        script = (
            "set -uo pipefail\n"
            f"source {os.path.join(ROOT, 'install.sh')!r}\n"
            "parse_args --mode server --yes --no-web\n"
            "printf 'NO_WEB=%s MODE=%s ASSUME_YES=%s\\n' "
            "\"$NO_WEB\" \"$MODE\" \"$ASSUME_YES\"\n"
        )
        proc = subprocess.run(["bash", "-c", script], capture_output=True,
                              text=True, timeout=30, env=self.env)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("NO_WEB=1", proc.stdout)

    def test_install_sh_installs_pcc_and_skips_web_under_no_web(self):
        with open(os.path.join(ROOT, "install.sh"), encoding="utf-8") as fh:
            text = fh.read()
        self.assertIn('install -m 0755 "$SRC_DIR/pcc" /usr/local/bin/pcc', text)
        self.assertGreaterEqual(text.count('if [[ "$NO_WEB" == 1 ]]; then'), 2,
                                "安装与更新两条路径都必须支持 --no-web")
        self.assertIn('[[ -n "$ROOT" ]] && rm -rf "$ROOT/web/dist"', text)

    def test_repo_pcc_wrapper_runs_version_json(self):
        proc = self.run_pcc(["--json", "version"])
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        doc = self.json_stdout(proc)
        self.assertTrue(doc["ok"])
        self.assertEqual(doc["data"]["name"], "pcc")


if __name__ == "__main__":
    unittest.main()
