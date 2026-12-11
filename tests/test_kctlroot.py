"""安装根自动发现（Hysteria2 / sing-box）的测试。

守的是全新安装验收（2026-12-11）的两条真问题：

  * Hysteria2：面板把东西落在 `/etc/hysteria`，而 kctl.sh 的安装根默认是
    `/root/catmi/hy2` → `kctl hysteria2 ...` 永远回「安装目录不存在」；
  * sing-box：kctl.sh 的 `find_root()` 不认 `/opt/sing-box`、
    `/usr/local/etc/sing-box` 这些布局 → 「找不到安装目录（可用 SINGBOX_ROOT 指定）」。

要求（用户原话）：让 kctl 按优先级自动发现安装根，**环境变量优先**，找到即用；
探测到的实际根路径必须能被看到（`version --json` 回显）。

这一组用例全部在临时目录里造假根，不碰真机的 /etc、不启服务、不连网。
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))

from pcc import kctlroot, kernelcli  # noqa: E402


class _FakeKctlCase(unittest.TestCase):
    """造一棵假安装树 + 一个假 kctl.sh（把环境变量原样回显出来）。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="pcc-kctlroot-")
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, True))
        # 只测**自动探测**：把更上层的"显式设置项"（rootprefs，安装动作写入）
        # 按空处理。否则同一进程里先跑过的安装用例留下的临时根会混进来
        # （source=settings）—— 那是另一层，不该影响探测优先级。
        self._prefs = mock.patch("pcc.rootprefs.get", lambda project: "")
        self._prefs.start()
        self.addCleanup(self._prefs.stop)

    def mkroot(self, name: str, files: dict) -> str:
        root = os.path.join(self.tmp, name)
        os.makedirs(root, exist_ok=True)
        for rel, body in files.items():
            path = os.path.join(root, rel)
            os.makedirs(os.path.dirname(path) or root, exist_ok=True)
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(body)
        return root

    def fake_kctl(self, body: str) -> str:
        path = os.path.join(self.tmp, "kctl.sh")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("#!/usr/bin/env bash\nset -u\n" + body)
        os.chmod(path, 0o755)
        return path

    def patch_candidates(self, project: str, cands: list[str]):
        """把候选链换成临时假根（真机上 /root/catmi、/etc/hysteria 不该被碰）。"""
        name = "HY2_CANDIDATES" if project == kctlroot.HY2 else "SINGBOX_CANDIDATES"
        return mock.patch.object(kctlroot, name, tuple(cands))

    def no_manifest(self):
        return mock.patch.object(kctlroot, "_manifest_dirs", lambda project: [])


class Hy2RootDiscoveryTests(_FakeKctlCase):

    def test_falls_back_to_etc_hysteria_when_default_root_missing(self):
        """/root/catmi/hy2 不在（只装了内核的机器）→ 退到 /etc/hysteria。"""
        etc = self.mkroot("etc-hysteria", {"config.yaml": "listen: :443\n",
                                           "VERSION": "2.6.2\n"})
        absent = os.path.join(self.tmp, "no-such-catmi-hy2")
        with self.patch_candidates(kctlroot.HY2, [absent, etc]), self.no_manifest():
            info = kctlroot.root_of(kctlroot.HY2)
        self.assertEqual(info["root"], etc)
        self.assertEqual(info["source"], "default")
        self.assertTrue(info["valid"])
        self.assertEqual(info["env"], {"INSTALL_DIR": etc},
                         "发现到的根必须真的交给 kctl（kctl 认 INSTALL_DIR）")

    def test_default_root_wins_over_etc_hysteria(self):
        """两者都在时优先内核/面板的默认根 /root/catmi/hy2（等价：候选表第一条）。"""
        first = self.mkroot("catmi-hy2", {"VERSION": "2.6.2\n"})
        etc = self.mkroot("etc-hysteria", {"config.yaml": "x: 1\n"})
        # 候选顺序由 kctlroot 决定；但两者都为真时**先命中的赢**，与路径字面值无关
        with self.patch_candidates(kctlroot.HY2, [first, etc]), self.no_manifest():
            info = kctlroot.root_of(kctlroot.HY2)
        self.assertEqual(info["root"], first)
        self.assertEqual(info["env"], {"INSTALL_DIR": first})

    def test_env_wins_over_candidates(self):
        """显式环境变量（INSTALL_DIR）必须压过所有候选根。"""
        cand = self.mkroot("catmi-hy2", {"VERSION": "2.6.2\n"})
        envroot = self.mkroot("custom-hy2", {"hy2-panel-b.sh": "# __HY2_JSON__\n"})
        with self.patch_candidates(kctlroot.HY2, [cand]), self.no_manifest(), \
                mock.patch.dict(os.environ, {"INSTALL_DIR": envroot}, clear=False):
            info = kctlroot.root_of(kctlroot.HY2)
        self.assertEqual(info["root"], envroot)
        self.assertEqual(info["source"], "env:INSTALL_DIR")
        self.assertEqual(info["env"], {}, "显式指定时 kctl 自己就认，不必再注入")

    def test_pseudo_root_env_is_honoured_and_not_overridden(self):
        """HY2_ROOT（伪根，回归测试用）由 kctl 自己处理 → PCC 不再注入别的值。"""
        pseudo = self.mkroot("pseudo", {"root/catmi/hy2/VERSION": "2.6.2\n"})
        with self.patch_candidates(kctlroot.HY2, []), self.no_manifest(), \
                mock.patch.dict(os.environ, {"HY2_ROOT": pseudo}, clear=False):
            info = kctlroot.root_of(kctlroot.HY2)
        self.assertEqual(info["root"], pseudo)
        self.assertEqual(info["source"], "env:HY2_ROOT")
        self.assertEqual(kctlroot.env_for(kctlroot.HY2), {})

    def test_no_root_found_reports_probed_paths(self):
        with self.patch_candidates(kctlroot.HY2, [os.path.join(self.tmp, "nope")]), \
                self.no_manifest():
            info = kctlroot.root_of(kctlroot.HY2)
        self.assertEqual(info["root"], "")
        self.assertFalse(info["valid"])
        self.assertEqual([p["path"] for p in info["probed"]],
                         [os.path.join(self.tmp, "nope")])
        self.assertEqual(kctlroot.env_for(kctlroot.HY2), {})

    def test_version_json_echoes_discovered_root_and_kctl_uses_it(self):
        """① 发现到的根真的传给了 kctl；② `version --json` 回显这个根。"""
        root = self.mkroot("catmi-hy2", {"VERSION": "2.6.2\n"})
        kctl = self.fake_kctl(
            'if [ "${1:-}" = version ]; then\n'
            '  printf \'{"ok":true,"code":"OK","data":{"project_version":"2.6.2",'
            '"install_dir":"%s"},"meta":{"schema":1}}\\n\' "${INSTALL_DIR:-}"\n'
            '  exit 0\n'
            'fi\n'
            'printf \'{"ok":true,"code":"OK","data":{}}\\n\' "${INSTALL_DIR:-}"\n')
        with self.patch_candidates(kctlroot.HY2, [root]), self.no_manifest(), \
                mock.patch.dict(os.environ, {"PCC_KERNEL_HYSTERIA2_KCTL": kctl}, clear=False):
            doc = kernelcli.call(kctlroot.HY2, "version")
        # kctl 看到的 INSTALL_DIR 就是 PCC 发现的根（"找到即用"）
        self.assertEqual(doc["data"]["install_dir"], root)
        # 回显：调用方不用猜 kctl 到底在看哪个目录
        self.assertEqual(doc["meta"]["root"], root)
        self.assertEqual(doc["meta"]["root_source"], "default")
        self.assertTrue(doc["meta"]["root_valid"])


class SingboxRootDiscoveryTests(_FakeKctlCase):

    def test_panel_layout_opt_sing_box_is_discovered(self):
        """kctl 自己的候选里没有 /opt/sing-box —— PCC 必须补上。"""
        absent = os.path.join(self.tmp, "no-such-catmi-sb")
        panel = self.mkroot("opt-sing-box", {"sing-box.sh": "#!/bin/bash\n",
                                             "conf/vless.sh": "#!/bin/bash\n"})
        with self.patch_candidates(kctlroot.SINGBOX, [absent, panel]), self.no_manifest():
            info = kctlroot.root_of(kctlroot.SINGBOX)
        self.assertEqual(info["root"], panel)
        self.assertEqual(info["env"], {"SINGBOX_ROOT": panel})

    def test_usr_local_etc_sing_box_is_discovered(self):
        root = self.mkroot("usr-local-etc-sing-box",
                           {"src/client/client.sh": "#!/bin/bash\n"})
        with self.patch_candidates(kctlroot.SINGBOX, [root]), self.no_manifest():
            info = kctlroot.root_of(kctlroot.SINGBOX)
        self.assertEqual(info["root"], root)
        self.assertTrue(info["valid"])

    def test_binary_only_root_is_not_accepted(self):
        """只有二进制、没有脚本树的根，kctl 的 `_is_root()` 不认 → 不许注入。

        理由：注入了 kctl 会硬失败（它不再自己找），比"没找到"更难查。
        """
        binary_only = self.mkroot("binary-only", {"sing-box": "#!/bin/bash\n",
                                                  "config/config.json": "{}\n"})
        with self.patch_candidates(kctlroot.SINGBOX, [binary_only]), self.no_manifest():
            info = kctlroot.root_of(kctlroot.SINGBOX)
            self.assertEqual(kctlroot.env_for(kctlroot.SINGBOX), {})
        self.assertEqual(info["root"], "")
        self.assertEqual(info["probed"][0]["exists"], True)
        self.assertEqual(info["probed"][0]["valid"], False)

    def test_env_wins_over_candidates(self):
        cand = self.mkroot("catmi-sb", {"sing-box.sh": "#!/bin/bash\n"})
        envroot = self.mkroot("custom-sb", {"conf/vless.sh": "#!/bin/bash\n"})
        with self.patch_candidates(kctlroot.SINGBOX, [cand]), self.no_manifest(), \
                mock.patch.dict(os.environ, {"SINGBOX_ROOT": envroot}, clear=False):
            info = kctlroot.root_of(kctlroot.SINGBOX)
        self.assertEqual(info["root"], envroot)
        self.assertEqual(info["source"], "env:SINGBOX_ROOT")

    def test_kctl_receives_singbox_root_and_version_echoes_it(self):
        root = self.mkroot("opt-sing-box", {"sing-box.sh": "#!/bin/bash\n"})
        kctl = self.fake_kctl(
            'if [ "${1:-}" = version ]; then\n'
            '  printf \'{"ok":true,"code":"OK","data":{"project_version":"1.14.6",'
            '"root":"%s"},"meta":{"schema":1}}\\n\' "${SINGBOX_ROOT:-}"\n'
            '  exit 0\n'
            'fi\n')
        with self.patch_candidates(kctlroot.SINGBOX, [root]), self.no_manifest(), \
                mock.patch.dict(os.environ, {"PCC_KERNEL_SING_BOX_KCTL": kctl}, clear=False):
            doc = kernelcli.call(kctlroot.SINGBOX, "version")
        self.assertEqual(doc["data"]["root"], root)
        self.assertEqual(doc["meta"]["root"], root)
        self.assertEqual(doc["meta"]["root_source"], "default")

    def test_proxyctl_kctl_status_prints_the_discovered_root(self):
        """`proxyctl kctl status`（= kctldist.status/format_status）也要能看见根。

        手动排障时就靠这一条命令回答"kctl 到底在看哪个目录"。
        """
        from pcc import kctldist
        sb = self.mkroot("opt-sing-box", {"conf/batch.sh": "#!/bin/bash\n"})
        with self.patch_candidates(kctlroot.SINGBOX, [sb]), self.no_manifest():
            doc = kctldist.status()
            text = "\n".join(kctldist.format_status(doc))
        self.assertEqual(doc["projects"][kctlroot.SINGBOX]["root"]["path"], sb)
        self.assertIn("安装根", text)
        self.assertIn(sb, text)

    def test_status_all_exposes_root_for_both_projects(self):
        hy2 = self.mkroot("catmi-hy2", {"VERSION": "2.6.2\n"})
        sb = self.mkroot("opt-sing-box", {"conf/batch.sh": "#!/bin/bash\n"})
        with self.patch_candidates(kctlroot.HY2, [hy2]), \
                self.patch_candidates(kctlroot.SINGBOX, [sb]), self.no_manifest():
            out = kernelcli.status_all()
        self.assertEqual(out[kctlroot.HY2]["root"], hy2)
        self.assertEqual(out[kctlroot.SINGBOX]["root"], sb)
        self.assertEqual(out[kctlroot.SINGBOX]["root_source"], "default")
        self.assertIn(sb, out[kctlroot.SINGBOX]["root_probed"])


if __name__ == "__main__":
    unittest.main()
