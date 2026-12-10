"""R1 真机缺陷（2026-12-10）的 PCC 侧回归测试：整目录分发 + 单元沙箱放行。

真机报告 `handoff/verify-2026-12-10/R1-ARGO-REAL.md` 里，用户点面板装 Argo 会失败
在两处系统性问题（不是一次性环境问题）：

  1. **鸡生蛋**：manifest 的 `argo.install` 执行 `{_install_dir}/install.sh`，但
     `vendor/argo/` 的发布产物里**没有** install.sh；`plan_tree` 又对"安装目录不存在"
     直接跳过 → 冷机第一下点安装必然 `exit 127`。
     修法：整目录发布产物收进 install.sh + 缺必备文件从"静默跳过"改为**报错级** +
     manifest 声明 `bootstrap: true`（冷机先铺树，installer 才有得跑）。
  2. **沙箱没放行**：`pcc-server.service` 是 `ProtectSystem=full`，`ReadWritePaths`
     只放了四个内核的目录；argo 的 install.sh 在 `mkdir /etc/argo` 直接 EROFS。
     修法：PCC 安装器把 `/etc/argo`、`/var/lib/argo` 预建（带 `-` 前缀的
     ReadWritePaths 条目要求路径先存在）并加进 `ReadWritePaths`。

全部离线：只读仓库文件 + 临时目录，不起服务、不联网、不碰真 /etc。
"""
import json
import os
import re
import shutil
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))

from pcc import kctldist, spec, uninstall  # noqa: E402

VENDOR_KCTL = os.path.join(ROOT, "vendor", "kctl")
VENDOR_ARGO = os.path.join(ROOT, "vendor", "argo")
REAL_MANIFESTS = os.path.join(ROOT, "manifests")
PCC_INSTALL = os.path.join(ROOT, "install.sh")


def _sha(path: str) -> str:
    return kctldist.sha256_file(path)


def _argo_repo() -> str:
    """开发树里的 argo 仓库（没有就返回空串：CI 单独检出 PCC 时跳过 HEAD 比对）。"""
    for cand in (os.environ.get("ARGO_PROJECT_DIR", ""),
                 os.path.join(ROOT, "..", "argo-project"),
                 os.path.join(ROOT, "..", "..", "argo-project")):
        if cand and os.path.isdir(os.path.join(cand, ".git")) and \
                os.path.isfile(os.path.join(cand, "kctl.sh")):
            return os.path.abspath(cand)
    return ""


def _git(repo: str, *args: str) -> str:
    import subprocess
    proc = subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True)
    return proc.stdout


# =========================================================================== 1. vendor 完整性
class VendorTreeCompleteness(unittest.TestCase):
    """`vendor/argo` 必须是一棵**能装**的树：kctl.sh + install.sh + 全部 lib/*.sh。"""

    def test_install_sh_is_shipped(self):
        self.assertTrue(os.path.isfile(os.path.join(VENDOR_ARGO, "install.sh")),
                        "vendor/argo/install.sh 缺失：面板的 argo.install 必然 exit 127")

    def test_required_files_and_shas_match_sources_json(self):
        with open(os.path.join(VENDOR_KCTL, "sources.json"), encoding="utf-8") as fh:
            doc = json.load(fh)
        meta = (doc.get("trees") or {}).get("argo") or {}
        declared = {str(r.get("path") or ""): str(r.get("sha256") or "")
                    for r in (meta.get("files") or [])}
        # 必备文件（核心入口 + kctl.sh/install.sh 真正 source 的 lib）都在发布版里
        missing = kctldist.tree_required_missing("argo", VENDOR_ARGO)
        self.assertEqual(missing, [], f"vendor/argo 缺必备文件: {missing}")
        self.assertIn("install.sh", declared)
        self.assertIn("kctl.sh", declared)
        for rel in kctldist.tree_required("argo", VENDOR_ARGO):
            self.assertIn(rel, declared, f"sources.json 没记录 {rel} 的来历")
            self.assertEqual(_sha(os.path.join(VENDOR_ARGO, rel)), declared[rel],
                             f"{rel} 与 sources.json 记录的 sha256 不一致")
        self.assertTrue(any(p.startswith("lib/") for p in declared), "lib/*.sh 没进发布版")

    def test_vendored_tree_matches_argo_repo(self):
        """vendor 内容必须与 argo 源码一致（`sha 与 argo HEAD 一致`）。

        本机修复尚未提交时（argo 工作树脏），可比的是**工作树**＝下一次 sync 要发布的
        内容；仓库干净时再与 `git show HEAD:<path>` 逐个对比（提交后自动生效）。
        """
        repo = _argo_repo()
        if not repo:
            self.skipTest("没有 argo 仓库可对照（只检出 PCC 的机器上跳过）")
        dirty = bool(_git(repo, "status", "--porcelain").strip())
        rels = [r for r in kctldist.tree_required("argo", VENDOR_ARGO)]
        rels += sorted(f"lib/{p}" for p in os.listdir(os.path.join(VENDOR_ARGO, "lib"))
                       if p.endswith(".sh") and f"lib/{p}" not in rels)
        rels = sorted(set(rels))
        for rel in rels:
            vendored = os.path.join(VENDOR_ARGO, rel)
            self.assertTrue(os.path.isfile(vendored), rel)
            if dirty:
                worktree = os.path.join(repo, rel)
                self.assertTrue(os.path.isfile(worktree), worktree)
                with open(vendored, "rb") as a, open(worktree, "rb") as b:
                    self.assertEqual(a.read(), b.read(),
                                     f"{rel}: vendor 与 argo 工作树不一致")
            else:
                head = _git(repo, "show", f"HEAD:{rel}")
                self.assertTrue(head, f"{rel}: argo HEAD 里没有这个文件")
                with open(vendored, encoding="utf-8") as fh:
                    self.assertEqual(fh.read(), head,
                                     f"{rel}: vendor 与 argo HEAD 不一致（重跑 "
                                     f"scripts/sync_vendor_kctl.sh）")

    def test_sync_script_archives_install_sh(self):
        path = os.path.join(ROOT, "scripts", "sync_vendor_kctl.sh")
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
        self.assertIn("git -C \"$ARGO\" archive HEAD kctl.sh install.sh lib panel", text)
        self.assertNotIn("docs/install.sh/tests 不进发布产物", text)


# =========================================================================== 1b. 分发/告警
class PlanTreeHonesty(unittest.TestCase):
    """缺文件必须**报错**，而不是静默跳过；冷机要有 bootstrap 出路。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="pcc-argo-fix1-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.manifests = os.path.join(self.tmp, "manifests")
        self.vendor_kctl = os.path.join(self.tmp, "vendor", "kctl")
        self.vendor_argo = os.path.join(self.tmp, "vendor", "argo")
        self.install = os.path.join(self.tmp, "opt", "argo")
        os.makedirs(self.vendor_kctl)
        os.makedirs(os.path.join(self.vendor_argo, "lib"))
        os.makedirs(os.path.join(self.vendor_argo, "panel"))
        self._write("kctl.sh", "#!/usr/bin/env bash\n. \"$(dirname \"$0\")/lib/common.sh\"\n")
        self._write("install.sh", "#!/usr/bin/env bash\n. \"$(dirname \"$0\")/lib/common.sh\"\n")
        self._write("lib/common.sh", "#!/usr/bin/env bash\nA=1\n")
        self._write("panel/menu.sh", "#!/usr/bin/env bash\necho menu\n")
        self._manifests()

    def _write(self, rel: str, text: str):
        path = os.path.join(self.vendor_argo, rel)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.chmod(path, 0o755)

    def _manifests(self):
        dst = os.path.join(self.manifests, "projects")
        os.makedirs(dst)
        with open(os.path.join(REAL_MANIFESTS, "projects", "argo.json"),
                  encoding="utf-8") as fh:
            doc = json.load(fh)
        doc["project"]["roles"]["server"]["install_dir"] = self.install
        with open(os.path.join(dst, "argo.json"), "w", encoding="utf-8") as fh:
            json.dump(doc, fh, ensure_ascii=False)

    def test_missing_install_sh_is_reported_as_a_failure(self):
        os.unlink(os.path.join(self.vendor_argo, "install.sh"))
        items = kctldist.plan_tree("server", self.manifests, self.vendor_kctl)
        rows = [i for i in items if i["action"] == kctldist.SKIP_REQUIRED_MISSING]
        self.assertEqual([r["name"] for r in rows], ["install.sh"])
        self.assertIn("install.sh", rows[0]["reason"])
        # 人读输出里是"缺必备文件"，不是"跳过"
        text = "\n".join(kctldist.format_plan(items))
        self.assertIn("发布版缺必备文件", text)
        # status 里也不再说"可分发"
        st = kctldist.tree_status(self.manifests, self.vendor_kctl)["argo"]
        self.assertFalse(st["distributable"])
        self.assertEqual(st["required_missing"], ["install.sh"])

    def test_missing_lib_referenced_by_kctl_is_reported(self):
        """kctl.sh source 的库缺了也算发布版不完整（装上也是"跑不起来"）。"""
        os.unlink(os.path.join(self.vendor_argo, "lib", "common.sh"))
        items = kctldist.plan_tree("server", self.manifests, self.vendor_kctl)
        rows = [i for i in items if i["action"] == kctldist.SKIP_REQUIRED_MISSING]
        self.assertEqual([r["name"] for r in rows], ["lib/common.sh"])

    def test_bootstrap_seeds_a_cold_install_dir(self):
        res = kctldist.bootstrap_tree("argo", "server", self.install,
                                      self.manifests, self.vendor_kctl, stamp="1")
        self.assertTrue(res["ok"], res)
        self.assertEqual({r["name"] for r in res["created"]},
                         {"kctl.sh", "install.sh", "lib/common.sh", "panel/menu.sh"})
        self.assertTrue(os.path.isfile(os.path.join(self.install, "install.sh")))
        # 幂等：再跑一次什么都不改
        again = kctldist.bootstrap_tree("argo", "server", self.install,
                                        self.manifests, self.vendor_kctl, stamp="2")
        self.assertTrue(again["ok"])
        self.assertEqual(again["created"], [])

    def test_bootstrap_refuses_incomplete_vendor(self):
        os.unlink(os.path.join(self.vendor_argo, "install.sh"))
        res = kctldist.bootstrap_tree("argo", "server", self.install,
                                      self.manifests, self.vendor_kctl)
        self.assertFalse(res["ok"])
        self.assertIn("vendor-incomplete", res["reason"])
        self.assertIn("install.sh", res["reason"])
        self.assertFalse(os.path.exists(self.install))

    def test_bootstrap_for_action_only_for_the_installer(self):
        desc = {"_install_dir": self.install}
        # 安装器 + 冷机 → 铺树
        res = kctldist.bootstrap_for_action(
            "argo", "server",
            {"kind": "argv", "program": "{_install_dir}/install.sh"}, desc,
            self.manifests, self.vendor_kctl)
        self.assertIsNotNone(res)
        self.assertTrue(res["ok"])
        # 别的入口（kctl.sh）在冷机上必须如实"没装"，不能凭空铺树
        cold = os.path.join(self.tmp, "opt", "argo2")
        self.assertIsNone(kctldist.bootstrap_for_action(
            "argo", "server", {"kind": "argv", "program": "{_install_dir}/kctl.sh"},
            {"_install_dir": cold}, self.manifests, self.vendor_kctl))
        self.assertFalse(os.path.exists(cold))
        # 四内核（单文件 kctl）永远不走 bootstrap
        self.assertIsNone(kctldist.bootstrap_for_action(
            "xray", "server", {"kind": "argv", "program": "{_install_dir}/install.sh"},
            {"_install_dir": cold}, self.manifests, self.vendor_kctl))

    def test_runner_hooks_bootstrap_before_exec(self):
        """接线断言：executor 在执行 argv 动作前调用 bootstrap_for_action。"""
        with open(os.path.join(ROOT, "server", "pcc", "runner.py"),
                  encoding="utf-8") as fh:
            text = fh.read()
        self.assertIn("bootstrap_for_action", text)
        self.assertLess(text.index("bootstrap_for_action"), text.index("argv, env, cwd = self._build_argv"))


# =========================================================================== 2. 单元沙箱放行
class UnitSandboxPaths(unittest.TestCase):
    """`pcc-server.service` 必须放行 argo 的两个目录，且**先建目录**。"""

    def setUp(self):
        with open(PCC_INSTALL, encoding="utf-8") as fh:
            self.text = fh.read()

    def _rw_line(self) -> str:
        m = re.search(r"^ReadWritePaths=(.+)$", self.text, re.M)
        self.assertIsNotNone(m, "安装器里找不到 ReadWritePaths=")
        return m.group(1)

    def test_readwritepaths_covers_argo(self):
        paths = self._rw_line().split()
        self.assertIn("-/etc/argo", paths)
        self.assertIn("-/var/lib/argo", paths)
        # 原有四内核路径不能被顺手删掉
        for old in ("-/etc/mihomo", "-/etc/sing-box", "-/etc/hysteria", "-/opt"):
            self.assertIn(old, paths)

    def test_dirs_are_precreated_before_the_unit(self):
        """带 `-` 前缀的条目要求目录先存在，否则 unit 226/NAMESPACE。"""
        m = re.search(r"ensure_kernel_write_dirs\(\)\s*\{(.*?)\n\}", self.text, re.S)
        self.assertIsNotNone(m, "找不到 ensure_kernel_write_dirs()")
        body = m.group(1)
        self.assertIn("/etc/argo", body)
        self.assertIn("/var/lib/argo", body)
        self.assertRegex(body, r"install -d -m 0750 /etc/argo /var/lib/argo")
        # render_unit 之前必须调用过（否则目录在沙箱外就不存在）
        self.assertLess(self.text.index("ensure_kernel_write_dirs"),
                        self.text.index("ReadWritePaths="))

    def test_uninstall_knows_the_sandbox_dirs(self):
        self.assertIn("/etc/argo", uninstall.SANDBOX_KERNEL_DIRS)
        self.assertIn("/var/lib/argo", uninstall.SANDBOX_KERNEL_DIRS)


# =========================================================================== 6. 参数接线
class ManifestParamWiring(unittest.TestCase):
    """`start` / `purge` 必须真的翻成 `--no-start` / `--purge`（以前面板传了也白传）。"""

    def _argv(self, action_id: str, params: dict) -> list[str]:
        path = os.path.join(REAL_MANIFESTS, "projects", "argo.json")
        with open(path, encoding="utf-8") as fh:
            raw = json.load(fh)
        project = raw["project"]
        act_raw = [a for a in raw["actions"] if a["id"] == action_id][0]
        sp = spec.ActionSpec(project["id"], act_raw)
        clean = spec.validate_params(sp, params)
        # 执行上下文（安装根）由 runner 注入，不是动作参数
        ctx = dict(clean, _install_dir="/opt/argo", _scripts="/tmp/scripts/argo",
                   _scripts_base="/tmp/scripts")
        argv, _env, _cwd = spec.build_argv(sp, ctx)
        return argv

    def test_install_start_false_passes_no_start(self):
        argv = self._argv("argo.install", {"start": False})
        self.assertIn("--no-start", argv)
        self.assertEqual(argv[-1], "--no-start")   # bash <install.sh> --yes --no-start

    def test_install_start_true_has_no_no_start(self):
        argv = self._argv("argo.install", {"start": True})
        self.assertNotIn("--no-start", argv)

    def test_uninstall_purge_true_passes_purge(self):
        argv = self._argv("argo.uninstall", {"purge": True})
        self.assertIn("--purge", argv)
        self.assertIn("--uninstall", argv)

    def test_uninstall_purge_false_has_no_purge(self):
        argv = self._argv("argo.uninstall", {"purge": False})
        self.assertNotIn("--purge", argv)

    def test_manifest_declares_bootstrap(self):
        path = os.path.join(REAL_MANIFESTS, "projects", "argo.json")
        with open(path, encoding="utf-8") as fh:
            doc = json.load(fh)
        self.assertTrue(doc["project"]["roles"]["server"].get("bootstrap"),
                        "argo 的 server 角色必须声明 bootstrap: true（冷机装不上）")

    def test_conditional_arg_errors_are_loud(self):
        from pcc.exec.base import ExecError, expand_args
        with self.assertRaises(ExecError):
            expand_args([{"arg": "--x", "when": "nosuch=1"}], {})
        with self.assertRaises(ExecError):
            expand_args([{"arg": "--x", "bogus": 1}], {"start": "1"})
        self.assertEqual(expand_args([{"arg": "--x", "when": "start=0"}],
                                     {"start": "1"}), [])
        self.assertEqual(expand_args([{"arg": "--x", "when": "start=true"}],
                                     {"start": "1"}), ["--x"])


if __name__ == "__main__":
    unittest.main()
