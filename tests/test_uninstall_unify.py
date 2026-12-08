"""卸载语义统一（2026-12-07 用户决策）的回归测试。

用户原话：
    "删除这个选项，不要去保留什么客户端的文件……我的服务都没了，客户端也
     连不上，保留它干什么？"

锁死的行为：
  1. 四个内核的卸载动作**不再提供** keep_data / keep_nodes 之类的保留开关，
     参数里没有、argv 里也没有 --keep-data / --keep-nodes。
  2. 卸载一律是 PCC 编排的 builtin `core.uninstall`，且四核共用同一句话文案
     （影响预览里的 `impact.note`）。
  3. 编排层在 `/root/pcc-uninstall-backup-<ts>/` 打一份可解压的配置+证书包，
     结果里带恢复命令。
  4. 内核脚本不在（半删状态）时，PCC 按**显式清单**收干净；脚本退出码非 0
     （用户取消 / 前置校验失败）时**绝不**追加清理。
  5. `backup.guard` 对半删的 builtin 卸载放行"没有内容可备份"，但仍拒绝
     真正的备份失败与非卸载动作。

不碰真实系统：SYSTEM_ROOT / BACKUP_ROOT 指到临时目录，`_paths` 打桩，
systemctl 打桩。
"""
from __future__ import annotations

import json
import os
import sys
import tarfile
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))

from pcc import uninstall  # noqa: E402

MANIFEST_DIR = os.path.join(ROOT, "manifests", "projects")
UNINSTALL_NOTE = ("卸载会删除内核程序、服务单元、配置、证书和生成的客户端配置；"
                  "会先自动打包备份到 /root/pcc-uninstall-backup-<ts>/。")


class ManifestUninstallCopyTest(unittest.TestCase):
    """清单层：只留一种卸载语义 + 一句话文案。"""

    def _actions(self):
        for pid in ("xray", "mihomo", "sing-box", "hysteria2"):
            with open(os.path.join(MANIFEST_DIR, f"{pid}.json"), encoding="utf-8") as fh:
                doc = json.load(fh)
            for act in doc["actions"]:
                if act["id"].startswith("core.uninstall."):
                    yield pid, act

    def test_no_keep_options_anywhere(self):
        for pid, act in self._actions():
            params = act.get("params") or {}
            self.assertNotIn("keep_data", params, f"{pid}/{act['id']}")
            self.assertNotIn("keep_nodes", params, f"{pid}/{act['id']}")
            ex = act.get("exec") or {}
            args = [str(a) for a in (ex.get("args") or [])]
            for flag in ("--keep-data", "--keep-nodes", "--keep", "--wipe"):
                self.assertNotIn(flag, args, f"{pid}/{act['id']} 不许再带 {flag}")
            # 参数必须为空：卸载没有"保留什么"的可选项
            self.assertEqual(params, {}, f"{pid}/{act['id']} 还有可选项")

    def test_every_uninstall_is_the_same_orchestrator(self):
        seen = 0
        for pid, act in self._actions():
            seen += 1
            ex = act.get("exec") or {}
            self.assertEqual(ex.get("kind"), "builtin", f"{pid}/{act['id']}")
            self.assertEqual(ex.get("name"), "core.uninstall", f"{pid}/{act['id']}")
            # 旧 pty 交互式卸载已被取代：仍然必须"二次确认 + 派发前自动备份"
            # （派发时的审计由 POST /api/actions 统一写，见 test_backup_guard）。
            self.assertTrue(act["requires_confirm"], f"{pid}/{act['id']}")
            self.assertTrue(act["requires_backup"], f"{pid}/{act['id']}")
            self.assertEqual(act["impact"].get("note"), UNINSTALL_NOTE,
                             f"{pid}/{act['id']} 文案必须四核一致")
            self.assertIn(UNINSTALL_NOTE, act.get("description") or "",
                          f"{pid}/{act['id']} 描述必须包含统一文案")
        # 3 个服务端 + xray/mihomo/sing-box 客户端；HY2 客户端按 D-006 不登记
        self.assertEqual(seen, 7)

    def test_impact_keeps_are_only_shared_or_external_things(self):
        forbidden = ("客户端文件", "节点文件", "保留节点", "保留配置")
        for pid, act in self._actions():
            keeps = " ".join(act["impact"].get("keeps") or [])
            for word in forbidden:
                self.assertNotIn(word, keeps,
                                 f"{pid}/{act['id']} 的 keeps 还在说保留客户端/节点")
            self.assertIn("备份", keeps, f"{pid}/{act['id']} 必须说明备份位置")

    def test_no_pcc_recipe_keeps_the_old_keep_flags(self):
        for (pid, role), spec in uninstall.KERNELS.items():
            args = [str(a) for a in (spec.get("args") or [])]
            self.assertNotIn("--keep-data", args, f"{pid}/{role}")
            self.assertNotIn("--keep-nodes", args, f"{pid}/{role}")


class _Drill(unittest.TestCase):
    """伪根：SYSTEM_ROOT 指到 tmp，所有 systemctl 打桩。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="pcc-uninstall-")
        self.sys = os.path.join(self.tmp, "sys")
        self.bak = os.path.join(self.tmp, "backups")
        os.makedirs(os.path.join(self.sys, "etc/systemd/system"), exist_ok=True)
        os.makedirs(os.path.join(self.sys, "usr/local/bin"), exist_ok=True)
        os.makedirs(os.path.join(self.sys, "etc/systemd/system/multi-user.target.wants"),
                    exist_ok=True)
        os.makedirs(self.bak, exist_ok=True)
        self._old_sys, self._old_bak = uninstall.SYSTEM_ROOT, uninstall.BACKUP_ROOT
        from pcc import builtins as _bi
        self._old_paths, self._old_capture = uninstall._paths, uninstall._capture
        self._old_bi_paths = _bi._paths
        # 绝不往真实的 /var/lib/proxy-control-center/backups 里写测试归档
        self._env = {k: os.environ.get(k) for k in
                     ("PCC_DATA_DIR", "PCC_BACKUP_DIR", "PCC_AGENT_BACKUP_DIR")}
        for k in self._env:
            os.environ.pop(k, None)
        os.environ["PCC_DATA_DIR"] = os.path.join(self.tmp, "pccdata")
        uninstall.SYSTEM_ROOT = self.sys
        uninstall.BACKUP_ROOT = self.bak
        self.unit_files: set[str] = set()
        self.failed: list[str] = []
        self.calls: list[list[str]] = []

        def fake_capture(argv, timeout=20):
            self.calls.append(list(argv))
            if argv[:2] == ["systemctl", "list-unit-files"]:
                # 用真实目录内容模拟 daemon-reload 后的结果（文件删了就不该再列）
                d = os.path.join(self.sys, "etc/systemd/system")
                names = sorted(n for n in os.listdir(d) if n.endswith(".service"))
                return 0, "\n".join(names)
            if argv[:2] == ["systemctl", "list-units"]:
                return 0, "\n".join(self.failed)
            return 0, ""

        uninstall._capture = fake_capture
        self.paths = {"install_dir": "", "config_path": "", "service": ""}
        uninstall._paths = lambda pid, role: dict(self.paths)
        _bi._paths = lambda pid, role: dict(self.paths)

    def tearDown(self):
        uninstall.SYSTEM_ROOT, uninstall.BACKUP_ROOT = self._old_sys, self._old_bak
        uninstall._paths, uninstall._capture = self._old_paths, self._old_capture
        from pcc import builtins as _bi
        _bi._paths = self._old_bi_paths
        for k, v in self._env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def run_uninstall(self, pid, role):
        logs: list[str] = []
        result = uninstall.run({"_project": pid, "_role": role},
                               lambda s, l: logs.append(f"[{s}] {l}"),
                               lambda pct, note="": None)
        return result, logs

    def make_install(self, pid, role, *, conf=True):
        install = os.path.join(self.tmp, "install", pid, role)
        os.makedirs(install, exist_ok=True)
        if conf:
            os.makedirs(os.path.join(install, "conf"), exist_ok=True)
            with open(os.path.join(install, "conf", "node.yaml"), "w",
                      encoding="utf-8") as fh:
                fh.write("listen: :443\n")
        os.makedirs(os.path.join(install, "out"), exist_ok=True)
        with open(os.path.join(install, "out", "client.yaml"), "w",
                  encoding="utf-8") as fh:
            fh.write("server: example\n")
        self.paths["install_dir"] = install
        self.paths["config_path"] = os.path.join(install, "conf")
        return install

    def add_unit(self, name: str) -> str:
        path = os.path.join(self.sys, "etc/systemd/system", name)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("[Unit]\nDescription=drill\n")
        self.unit_files.add(name)
        return path

    def backups(self):
        return [d for d in os.listdir(self.bak)
                if d.startswith(uninstall.BACKUP_PREFIX)]


class FallbackCleanupTest(_Drill):
    """内核脚本不在（半删）→ 按显式清单收干净。"""

    def test_xray_half_deleted_is_cleaned_and_backed_up(self):
        install = self.make_install("xray", "server")
        self.add_unit("xrayls.service")
        result, logs = self.run_uninstall("xray", "server")

        self.assertFalse(os.path.exists(install), "安装目录必须被清掉")
        self.assertFalse(os.path.exists(
            os.path.join(self.sys, "etc/systemd/system/xrayls.service")))
        self.assertTrue(result["ok"], result)
        self.assertFalse(result["kernel"]["ran"])
        # 备份包可解压，且含配置/客户端产物
        arc = result["backup"]["archive"]
        self.assertTrue(os.path.isfile(arc), result["backup"])
        with tarfile.open(arc, "r:gz") as tf:
            names = tf.getnames()
        self.assertTrue(any(n.endswith("conf/node.yaml") for n in names), names)
        self.assertTrue(any(n.endswith("out/client.yaml") for n in names), names)
        self.assertIn("tar -xzf", result["restore_hint"])
        self.assertIn(uninstall.BACKUP_PREFIX, result["backup"]["dir"])
        # 逐条记录清理项
        paths = {c["path"] for c in result["pcc_cleanup"]}
        self.assertIn(install, paths)
        self.assertIn(uninstall._sys("/etc/systemd/system/xrayls.service"), paths)
        # systemctl reset-failed 真的调了
        self.assertTrue(any(c[:2] == ["systemctl", "reset-failed"] for c in self.calls))

    def test_hy2_cleans_everything_upstream_leaves(self):
        install = self.make_install("hysteria2", "server")
        etc = os.path.join(self.sys, "etc/hysteria")
        os.makedirs(etc, exist_ok=True)
        with open(os.path.join(etc, "node.yaml"), "w", encoding="utf-8") as fh:
            fh.write("listen: :443\n")
        self.add_unit("hysteria-server.service")
        self.add_unit("hysteria-server@.service")
        self.add_unit("hysteria-client.service")
        # 实例单元的 wants 链接
        wants = os.path.join(self.sys,
                             "etc/systemd/system/multi-user.target.wants"
                             "/hysteria-server@node1.service")
        os.symlink("../hysteria-server@.service", wants)
        client_dir = os.path.join(self.sys, "root/catmi/hy2_client")
        os.makedirs(client_dir, exist_ok=True)
        with open(os.path.join(client_dir, "current.yaml"), "w",
                  encoding="utf-8") as fh:
            fh.write("server: example\n")
        binp = os.path.join(self.sys, "usr/local/bin/hysteria")
        with open(binp, "w", encoding="utf-8") as fh:
            fh.write("#!/bin/sh\n")

        result, logs = self.run_uninstall("hysteria2", "server")

        self.assertFalse(os.path.exists(install))
        self.assertFalse(os.path.exists(etc))
        self.assertFalse(os.path.exists(client_dir))
        self.assertFalse(os.path.exists(binp))
        self.assertFalse(os.path.exists(wants))
        for u in ("hysteria-server.service", "hysteria-server@.service",
                  "hysteria-client.service"):
            self.assertFalse(os.path.exists(
                os.path.join(self.sys, "etc/systemd/system", u)), u)
        self.assertTrue(result["ok"], result)
        # 备份里必须有 /etc/hysteria 的节点配置（重建真正有用的东西）
        with tarfile.open(result["backup"]["archive"], "r:gz") as tf:
            names = tf.getnames()
        self.assertTrue(any(n.endswith("etc/hysteria/node.yaml") for n in names), names)

    def test_script_exit_nonzero_does_not_trigger_pcc_cleanup(self):
        """用户在内核菜单里取消 → 脚本返回非 0，PCC 绝不能接着删。"""
        install = self.make_install("mihomo", "server")
        script = os.path.join(install, "src")
        os.makedirs(script, exist_ok=True)
        with open(os.path.join(script, "server.sh"), "w", encoding="utf-8") as fh:
            fh.write("#!/bin/bash\necho cancelled\nexit 1\n")
        result, logs = self.run_uninstall("mihomo", "server")
        self.assertFalse(result["ok"])
        self.assertEqual(result["pcc_cleanup"], [])
        self.assertTrue(os.path.isdir(install), "取消后目录必须原样保留")
        self.assertTrue(result["backup"]["archive"], "取消前也已经备份")

    def test_script_exit_zero_then_pcc_cleans_leftovers(self):
        install = self.make_install("sing-box", "client")
        script = os.path.join(install, "client.sh")
        with open(script, "w", encoding="utf-8") as fh:
            fh.write("#!/bin/bash\necho '删除了一半'\nexit 0\n")
        result, logs = self.run_uninstall("sing-box", "client")
        self.assertTrue(result["ok"], result)
        self.assertFalse(os.path.exists(install),
                         "脚本退出 0 但没删干净时，PCC 按清单补删")


class StopUnitsBeforeDeleteTest(unittest.TestCase):
    """删单元文件前必须先 stop/disable：否则进程变成孤儿（真机踩过）。"""

    def test_stop_and_disable_before_removal(self):
        calls = []

        def fake_capture(cmd, timeout=10):
            calls.append(list(cmd))
            return 0, ""

        from unittest import mock
        with mock.patch.object(uninstall, "_capture", side_effect=fake_capture):
            out = uninstall._stop_units(["mihomo.service", "xrayls.service"], lambda *a: None)
        self.assertIn(["systemctl", "stop", "mihomo"], calls)
        self.assertIn(["systemctl", "disable", "xrayls"], calls)
        self.assertEqual(len(out), 4)

    def test_stop_failure_does_not_abort(self):
        from unittest import mock
        with mock.patch.object(uninstall, "_capture", return_value=(5, "not loaded")):
            out = uninstall._stop_units(["nope.service"], lambda *a: None)
        self.assertEqual(out, [])


class ReadWritePathsMountpointTest(unittest.TestCase):
    """PCC 自己的 unit 用 ReadWritePaths 把 /etc/hysteria 挂进沙箱。

    沙箱里能清空目录内容，但删不掉挂载点本身（rmdir → EBUSY）。这不等于
    "卸载失败"：否则用户每次"一键安装 HY2 再卸载"都会看到一条失败。
    """

    def test_remove_path_reports_empty_mountpoint_as_kept(self):
        import errno
        import tempfile
        from unittest import mock
        d = tempfile.mkdtemp(prefix="pcc-mountpoint-")
        try:
            with mock.patch.object(uninstall, "_empty_bind_mount", return_value=True), \
                    mock.patch.object(uninstall.shutil, "rmtree",
                                      side_effect=OSError(errno.EBUSY, "busy")):
                self.assertEqual(uninstall._remove_path(d), "kept_mountpoint")
            # 父目录 /etc 只读时是 EROFS（沙箱 ReadWritePaths 的典型 errno）
            for code in (errno.EROFS, errno.EACCES):
                with mock.patch.object(uninstall, "_empty_bind_mount", return_value=True), \
                        mock.patch.object(uninstall.shutil, "rmtree",
                                          side_effect=OSError(code, "denied")):
                    self.assertEqual(uninstall._remove_path(d), "kept_mountpoint")
            # 非空 / 非挂载点的 EBUSY 仍然算失败（不能把真残留吞掉）
            with mock.patch.object(uninstall, "_empty_bind_mount", return_value=False), \
                    mock.patch.object(uninstall.shutil, "rmtree",
                                      side_effect=OSError(errno.EBUSY, "busy")):
                self.assertEqual(uninstall._remove_path(d), "failed")
        finally:
            import shutil as _sh
            _sh.rmtree(d, ignore_errors=True)

    def test_verify_ignores_empty_mountpoint(self):
        from unittest import mock
        with mock.patch.object(uninstall, "_unit_files", return_value=set()), \
                mock.patch.object(uninstall, "_failed_units", return_value=[]), \
                mock.patch.object(uninstall.os.path, "exists", return_value=True), \
                mock.patch.object(uninstall, "_empty_bind_mount", return_value=True):
            out = uninstall._verify({}, "/etc/hysteria", ["/etc/hysteria"], [])
        self.assertTrue(out["ok"], out)
        self.assertEqual(out["paths_remaining"], [])


class BackupGuardEmptyTest(_Drill):
    """半删状态下没有配置可备份：builtin 卸载放行，其它动作仍拒绝。"""

    def _fake_action(self, kind="builtin", name="core.uninstall",
                     aid="core.uninstall.server"):
        class A:
            requires_backup = True
            role = "server"
            timeout = 900
            title = "卸载"
        a = A()
        a.id = aid
        a.exec = {"kind": kind, "name": name}
        return a

    def test_uninstall_with_nothing_to_back_up_is_allowed(self):
        from pcc import backup
        old = os.environ.get("PCC_DATA_DIR")
        os.environ["PCC_DATA_DIR"] = os.path.join(self.tmp, "pccdata")
        try:
            # _paths 指向不存在的目录 → config.backup 报 nothing to back up
            self.paths.update({"install_dir": os.path.join(self.tmp, "nope"),
                               "config_path": os.path.join(self.tmp, "nope2")})
            info = backup.guard(action=self._fake_action(), project_id="xray",
                                role="server",
                                host={"transport": "local", "name": "local"})
            self.assertTrue(info.get("empty"), info)
            self.assertEqual(info.get("path"), "")
        finally:
            if old is None:
                os.environ.pop("PCC_DATA_DIR", None)
            else:
                os.environ["PCC_DATA_DIR"] = old

    def test_pty_uninstall_still_fails_closed(self):
        from pcc import backup
        self.paths.update({"install_dir": os.path.join(self.tmp, "nope"),
                           "config_path": os.path.join(self.tmp, "nope2")})
        with self.assertRaises(backup.BackupFailed):
            backup.guard(action=self._fake_action(kind="pty", name=""),
                         project_id="xray", role="server",
                         host={"transport": "local", "name": "local"})


if __name__ == "__main__":
    unittest.main()
