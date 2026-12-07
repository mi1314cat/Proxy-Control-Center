"""任务 1：角色记忆（从安装事实推断 + 冲突处理 + 显式覆盖）。

被测对象是 install.sh / proxyctl 里的同一套检测逻辑，四类断言：

1. **三个来源各自可单独推断**：systemd 单元 / BUILD_INFO 的 role= / *env 的 PCC_ROLE=。
2. **多来源一致 → installed**；**来源之间不一致 → conflict**（绝不按优先级猜）。
3. **需要角色的入口不再问 [server/client]**：唯一检测值直接用；冲突才用数字选。
4. **不新增元数据**：检测过程不写任何文件（不生成 role 标记文件）。

PCC_DETECT_ROOT 只是把上面三类路径挪到临时树里，真实安装路径不受影响。
"""

from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
INSTALL_SH = os.path.join(ROOT, "install.sh")
PROXYCTL = os.path.join(ROOT, "proxyctl")

RESULT = r'''printf 'RESULT state=%s role=%s\n' "${DETECT_STATE:-}" "${DETECT_ROLE:-}"'''


def _read(path: str) -> str:
    with open(path, encoding="utf-8") as fh:
        return fh.read()


class Base(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="pcc-detect-")
        self.addCleanup(shutil.rmtree, self.root, True)

    # ---- 造安装事实（不造任何"角色元数据"文件） ----
    def unit(self, role: str) -> str:
        p = os.path.join(self.root, "etc/systemd/system")
        os.makedirs(p, exist_ok=True)
        f = os.path.join(p, "pcc-%s.service" % role)
        with open(f, "w", encoding="utf-8") as fh:
            fh.write("[Unit]\nDescription=x\n")
        return f

    def build_info(self, role: str, version: str = "0.2.0") -> str:
        base = "proxy-control-center" if role == "server" else "proxy-control-center-client"
        d = os.path.join(self.root, "opt", base)
        os.makedirs(d, exist_ok=True)
        f = os.path.join(d, "BUILD_INFO")
        with open(f, "w", encoding="utf-8") as fh:
            fh.write("version=%s\nrole=%s\n" % (version, role))
        return f

    def env_file(self, role: str, pcc_role: str | None = None) -> str:
        etc = "proxy-control-center" if role == "server" else "proxy-control-center-client"
        d = os.path.join(self.root, "etc", etc)
        os.makedirs(d, exist_ok=True)
        f = os.path.join(d, ("server.env" if role == "server" else "client.env"))
        with open(f, "w", encoding="utf-8") as fh:
            fh.write("PCC_ROLE=%s\nPCC_BIND=127.0.0.1\nPCC_PORT=8788\n" % (pcc_role or role))
        return f

    # ---- 跑脚本片段 ----
    def run_sh(self, snippet: str, script: str = INSTALL_SH, stdin: str = "",
               env: dict | None = None, timeout: int = 30):
        code = "set -uo pipefail\nsource %s\n%s" % (shlex.quote(script), snippet)
        e = {**os.environ, "NO_COLOR": "1", "PCC_DETECT_ROOT": self.root}
        e.pop("PCC_CTL_ROLE", None)
        e.update(env or {})
        return subprocess.run(["bash", "-c", code], input=stdin, capture_output=True,
                              text=True, env=e, timeout=timeout)

    def detect(self, script: str = INSTALL_SH):
        p = self.run_sh("pcc_detect_role\n" + RESULT, script=script)
        self.assertEqual(p.returncode, 0, p.stderr)
        line = next(ln for ln in p.stdout.splitlines() if ln.startswith("RESULT "))
        return dict(kv.split("=", 1) for kv in line[len("RESULT "):].split())


class TestSources(Base):
    """三个来源都能单独推断出角色。"""

    def test_unit_only_server(self):
        self.unit("server")
        r = self.detect()
        self.assertEqual((r["state"], r["role"]), ("installed", "server"))

    def test_unit_only_client(self):
        self.unit("client")
        r = self.detect()
        self.assertEqual((r["state"], r["role"]), ("installed", "client"))

    def test_build_info_only_is_stale_but_role_known(self):
        self.build_info("server")
        r = self.detect()
        # 单元不在 = 服务没装（可能卸载保留数据），但角色仍然知道
        self.assertEqual((r["state"], r["role"]), ("stale", "server"))

    def test_env_only_is_stale_but_role_known(self):
        self.env_file("client")
        r = self.detect()
        self.assertEqual((r["state"], r["role"]), ("stale", "client"))

    def test_all_sources_agree(self):
        self.unit("server"); self.build_info("server"); self.env_file("server")
        r = self.detect()
        self.assertEqual((r["state"], r["role"]), ("installed", "server"))

    def test_no_evidence_is_absent(self):
        r = self.detect()
        self.assertEqual((r["state"], r["role"]), ("absent", ""))

    def test_evidence_labels_cover_three_sources(self):
        self.unit("server"); self.build_info("server"); self.env_file("server")
        p = self.run_sh('pcc_role_evidence\n')
        self.assertEqual(p.returncode, 0, p.stderr)
        labels = {ln.split("\t")[0] for ln in p.stdout.splitlines() if "\t" in ln}
        self.assertEqual(labels, {"unit", "build_info", "env"})

    def test_detection_writes_nothing(self):
        self.unit("server"); self.build_info("server"); self.env_file("server")
        before = sorted(os.walk(self.root))
        self.detect()
        after = sorted(os.walk(self.root))
        self.assertEqual(before, after, "角色检测不应写任何文件（不新增元数据）")

    def test_detection_ignores_real_system_paths_when_root_given(self):
        # 假根里没有单元/环境文件时，即使本机真实装了东西也不能"串味"
        r = self.detect()
        self.assertEqual(r["state"], "absent")


class TestConflicts(Base):
    """来源冲突：不猜，交给用户选。"""

    def test_unit_server_vs_build_info_client(self):
        self.unit("server"); self.build_info("client")
        r = self.detect()
        self.assertEqual(r["state"], "conflict")
        self.assertEqual(r["role"], "")

    def test_env_server_vs_env_client(self):
        self.env_file("server"); self.env_file("client")
        r = self.detect()
        self.assertEqual(r["state"], "conflict")

    def test_build_info_garbage_role_is_conflict(self):
        self.unit("server")
        f = self.build_info("server")
        with open(f, "w", encoding="utf-8") as fh:
            fh.write("version=0.2.0\nrole=weird\n")
        r = self.detect()
        self.assertEqual(r["state"], "conflict")

    def test_conflict_render_lists_evidence_and_numbers(self):
        self.unit("server"); self.build_info("client")
        p = self.run_sh("pcc_detect_role\nrender_menu_conflict\n")
        self.assertEqual(p.returncode, 0, p.stderr)
        out = p.stdout
        self.assertIn("检测到角色冲突", out)
        self.assertIn("证据", out)
        self.assertIn("systemd 单元", out)
        self.assertIn("BUILD_INFO", out)
        self.assertIn("[1]", out)
        self.assertIn("[2]", out)
        self.assertNotIn("[server/client]", out)


class TestResolveRole(Base):
    """需要角色的入口：唯一检测值直接用，冲突才用数字选。"""

    def test_installed_role_used_without_prompt(self):
        self.unit("server")
        p = self.run_sh('resolve_role "更新"\nprintf "ROLE=%s\\n" "$ROLE"\n', stdin="")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("ROLE=server", p.stdout)
        self.assertNotIn("1/2", p.stdout)
        self.assertNotIn("检测到角色冲突", p.stdout)

    def test_conflict_asks_numeric_and_accepts_2(self):
        self.unit("server"); self.build_info("client")
        p = self.run_sh('resolve_role "卸载"\nprintf "ROLE=%s\\n" "$ROLE"\n', stdin="2\n")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("ROLE=client", p.stdout)
        self.assertIn("[1]", p.stdout)
        self.assertIn("[2]", p.stdout)

    def test_conflict_invalid_then_valid(self):
        self.unit("server"); self.build_info("client")
        p = self.run_sh('resolve_role "更新"\nprintf "ROLE=%s\\n" "$ROLE"\n', stdin="9\nx\n1\n")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("无效选择", p.stdout)
        self.assertIn("ROLE=server", p.stdout)

    def test_nothing_detected_dies_with_hint(self):
        p = self.run_sh('resolve_role "更新"\n')
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("没有检测到已安装的 PCC 角色", p.stderr)
        self.assertIn("--role", p.stderr)

    def test_explicit_override_beats_detection(self):
        self.unit("server")
        p = self.run_sh('ROLE_OVERRIDE=client\nresolve_role "更新"\nprintf "ROLE=%s\\n" "$ROLE"\n')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("ROLE=client", p.stdout)

    def test_stale_role_still_resolves(self):
        self.build_info("client")
        p = self.run_sh('resolve_role "更新"\nprintf "ROLE=%s\\n" "$ROLE"\n')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("ROLE=client", p.stdout)


class TestDispatchWithoutRole(Base):
    """--mode update/uninstall 不再强制 --role：缺省时用检测值。"""

    STUB = ('update_role() { printf "STUB-UPDATE role=%s override=%s\\n" "$ROLE" "${ROLE_OVERRIDE:-none}"; }\n'
            'uninstall_role() { printf "STUB-UNINSTALL role=%s\\n" "$ROLE"; }\n')

    def test_mode_update_without_role_uses_detected(self):
        self.unit("server"); self.build_info("server"); self.env_file("server")
        p = self.run_sh(self.STUB + "parse_args --mode update\ndispatch_main\n")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("STUB-UPDATE role=server override=none", p.stdout)
        self.assertNotIn("哪个角色", p.stdout)

    def test_mode_update_with_explicit_role(self):
        self.unit("server")
        p = self.run_sh(self.STUB + "parse_args --mode update --role client\ndispatch_main\n")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("STUB-UPDATE role=client override=client", p.stdout)

    def test_mode_uninstall_without_role_uses_detected(self):
        self.unit("client")
        p = self.run_sh(self.STUB + "parse_args --mode uninstall\ndispatch_main\n")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("STUB-UNINSTALL role=client", p.stdout)

    def test_mode_update_nothing_installed_fails_clearly(self):
        p = self.run_sh(self.STUB + "parse_args --mode update\ndispatch_main\n")
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("没有检测到已安装的 PCC 角色", p.stderr)

    def test_legacy_suffix_modes_still_work(self):
        self.unit("client")
        p = self.run_sh(self.STUB + "parse_args --mode update-client\ndispatch_main\n")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("STUB-UPDATE role=client", p.stdout)

    def test_role_flag_rejects_unknown_value(self):
        p = self.run_sh("parse_args --mode update --role router\n")
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("--role 只接受 server 或 client", p.stderr)


class TestProxyctlDetection(Base):
    """proxyctl 是另一份菜单实现，检测/冲突/覆盖必须与 install.sh 一致。"""

    def test_proxyctl_detects_same_way(self):
        self.unit("client"); self.build_info("client"); self.env_file("client")
        r = self.detect(script=PROXYCTL)
        self.assertEqual((r["state"], r["role"]), ("installed", "client"))

    def test_proxyctl_conflict_is_conflict(self):
        self.unit("server"); self.env_file("client")
        r = self.detect(script=PROXYCTL)
        self.assertEqual(r["state"], "conflict")

    def test_proxyctl_require_role_numeric(self):
        self.unit("server"); self.build_info("client")
        p = self.run_sh('require_role "账户"\nprintf "ROLE=%s\\n" "$ROLE"\n',
                        script=PROXYCTL, stdin="1\n")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("ROLE=server", p.stdout)

    def test_proxyctl_pcc_ctl_role_override(self):
        self.unit("server")
        p = self.run_sh('printf "ROLE=%s\\n" "$ROLE_OVERRIDE"\n', script=PROXYCTL,
                        env={"PCC_CTL_ROLE": "client"})
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("ROLE=client", p.stdout)

    def test_proxyctl_cli_rejects_bad_role(self):
        p = subprocess.run(["bash", PROXYCTL, "--role", "router", "version"],
                           capture_output=True, text=True, timeout=30)
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("--role 只接受 server 或 client", p.stderr)

    def test_proxyctl_cli_accepts_role_override(self):
        p = subprocess.run(["bash", PROXYCTL, "--role", "server", "version"],
                           capture_output=True, text=True, timeout=30)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("proxyctl 0.2.0", p.stdout)


class TestDetectorsStayInSync(unittest.TestCase):
    """两份菜单实现的检测口径必须一致（同一套来源、同一套函数名）。"""

    def test_same_detection_markers(self):
        sh = _read(INSTALL_SH)
        tool = _read(PROXYCTL)
        for marker in ("pcc_unit_path", "pcc_root_path", "pcc_etc_path", "pcc_env_path",
                       "pcc_role_evidence", "pcc_detect_role", "pcc_print_evidence",
                       "pick_role_number", "resolve_role"):
            self.assertIn(marker, sh, "install.sh 缺少 %s" % marker)
            self.assertIn(marker, tool, "proxyctl 缺少 %s" % marker)

    def test_same_three_sources_documented(self):
        for path in (INSTALL_SH, PROXYCTL):
            text = _read(path)
            self.assertIn("/etc/systemd/system/pcc-", text, path)
            self.assertIn("BUILD_INFO", text, path)
            self.assertIn("PCC_ROLE", text, path)


if __name__ == "__main__":
    unittest.main()
