"""kctl.sh 分发（vendor/kctl → 内核安装目录）与能力缓存 TTL 的单元测试。

覆盖四件事：
  1. **路径解析**：四核 × 两角色，落点只来自 manifest（`roles.<role>.install_dir`），
     代码里不硬编码 `/root/catmi/*`；manifest 改了就跟着变。
  2. **落地语义**：没有→下发；相同 sha256→不覆盖（不刷 mtime、不产 .bak）；
     不同→覆盖并留 `kctl.sh.bak-<epoch>`；语法坏→拒绝落地；目标目录不在→如实跳过。
  3. **失败不阻断**：任何落地失败都只是结果里的 failed，`dist` 退出码仍是 0
     （PCC 安装不能被可选通道拽倒）。
  4. **能力缓存 TTL 30s** + `proxyctl kctl status` / install.sh 的接线（源码级断言）。

全部用临时目录里的假内核安装树，不碰真机、不起服务。
"""
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stdout

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))

from pcc import kctldist, kernelcli  # noqa: E402

REAL_MANIFESTS = os.path.join(ROOT, "manifests")

#: 每个内核最小的假 kctl（`bash -n` 能过、能跑 version/capabilities）
FAKE_KCTL = """#!/usr/bin/env bash
set -u
case "${1:-}" in
  version) printf '%s\\n' '{"ok":true,"code":"OK","data":{"project_version":"9.9.9"}}' ;;
  capabilities) printf '%s\\n' '{"ok":true,"code":"OK","data":{"commands":{"version":{"supported":true,"since":1},"client.import":{"supported":true,"since":12}}}}' ;;
  *) printf '%s\\n' '{"ok":true,"code":"OK","data":{}}' ;;
esac
"""


#: 假 hy2 面板：必须含机器入口标记（kctldist 落地前会 grep 它）
FAKE_PANEL = """#!/usr/bin/env bash
# __HY2_JSON__ v9.9.9
case "${1:-}" in
  __selftest) printf '%s\\n' '{"ok":true}' ;;
  *) exit 0 ;;
esac
"""


def _read_json(path: str):
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def _write(path: str, text: str, mode: int = 0o644) -> str:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)
    os.chmod(path, mode)
    return path


class Sandbox(unittest.TestCase):
    """把真实 manifest 复制到临时目录，并把 install_dir 改到临时内核树里。"""

    role_dirs: dict = {}

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="pcc-kctldist-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.manifests = os.path.join(self.tmp, "manifests")
        self.vendor = os.path.join(self.tmp, "vendor")
        self.kernels = os.path.join(self.tmp, "kernels")
        self._copy_manifests()
        self._make_vendor()
        kernelcli.invalidate()

    # -- 构造 ------------------------------------------------------------
    def _copy_manifests(self, rewrite=True, skip=()):
        src = os.path.join(REAL_MANIFESTS, "projects")
        dst = os.path.join(self.manifests, "projects")
        os.makedirs(dst, exist_ok=True)
        for name in sorted(os.listdir(src)):
            if not name.endswith(".json") or name in skip:
                continue
            doc = _read_json(os.path.join(src, name))
            project = doc.get("project") or {}
            pid = project.get("id")
            for role, spec in (project.get("roles") or {}).items():
                if rewrite and spec.get("install_dir"):
                    spec["install_dir"] = os.path.join(self.kernels, pid, role)
            _write(os.path.join(dst, name), json.dumps(doc, ensure_ascii=False))

    def _make_vendor(self):
        for pid in kctldist.PROJECTS:
            _write(os.path.join(self.vendor, pid, "kctl.sh"), FAKE_KCTL, 0o755)
        meta = {"projects": {pid: {"commit_short": f"c0{idx}", "sha256":
                                   kctldist.sha256_file(os.path.join(self.vendor, pid, "kctl.sh")),
                                   "commit": f"c0{idx}" * 8, "bytes": len(FAKE_KCTL)}
                             for idx, pid in enumerate(kctldist.PROJECTS)}}
        # 附件（hy2 面板）与 kctl.sh 同一条分发链：假发布版里也得有一份
        art_rows = []
        for spec in kctldist.ARTIFACTS.get("hysteria2", ()):
            path = _write(os.path.join(self.vendor, "hysteria2", spec["name"]),
                          FAKE_PANEL, 0o755)
            art_rows.append({"name": spec["name"], "path": f"hysteria2/{spec['name']}",
                             "bytes": len(FAKE_PANEL),
                             "sha256": kctldist.sha256_file(path),
                             "commit": "c0hy2" * 8, "commit_short": "c0hy2"})
        meta["artifacts"] = {"hysteria2": art_rows}
        _write(os.path.join(self.vendor, "sources.json"),
               json.dumps(meta, ensure_ascii=False))

    def install_kernel(self, pid: str, role: str, files=("VERSION",)) -> str:
        """在临时树里造一个"已安装"的内核目录。"""
        d = os.path.join(self.kernels, pid, role)
        os.makedirs(d, exist_ok=True)
        for name in files:
            _write(os.path.join(d, name), "1.0.0\n")
        return d

    def plan(self, role: str, **kw):
        return kctldist.plan(role, self.manifests, self.vendor, **kw)

    def item(self, role: str, pid: str, **kw) -> dict:
        for it in self.plan(role, **kw):
            if it["project"] == pid:
                return it
        raise AssertionError(f"{pid}/{role} 不在 plan 里")


# ---------------------------------------------------------------- 1. 路径解析
class PathResolutionTests(Sandbox):
    def test_four_kernels_two_roles_all_resolved(self):
        """四核 × 两角色 = 8 个落点，全部来自 manifest。"""
        seen = {}
        for role in kctldist.ROLES:
            items = self.plan(role)
            self.assertEqual([i["project"] for i in items], list(kctldist.PROJECTS))
            for it in items:
                self.assertEqual(it["role"], role)
                self.assertEqual(it["dest"], os.path.join(self.kernels, it["project"], role,
                                                          "kctl.sh"))
                seen[(it["project"], role)] = it["install_dir"]
        self.assertEqual(len(seen), 8)

    def test_no_hardcoded_install_paths(self):
        """manifest 改到哪，落点就跟到哪 —— 证明代码里没有写死 /root/catmi。"""
        moved = os.path.join(self.tmp, "elsewhere")
        path = os.path.join(self.manifests, "projects", "xray.json")
        doc = _read_json(path)
        doc["project"]["roles"]["server"]["install_dir"] = os.path.join(moved, "xray")
        doc["project"]["roles"]["client"]["install_dir"] = os.path.join(moved, "xray-cli")
        _write(path, json.dumps(doc, ensure_ascii=False))
        self.assertEqual(self.item("server", "xray")["install_dir"], os.path.join(moved, "xray"))
        self.assertEqual(self.item("client", "xray")["install_dir"],
                         os.path.join(moved, "xray-cli"))

    def test_install_dirs_match_real_manifests(self):
        """与真实 manifest 对齐（RN/CC 的落点就是这 8 个路径）。"""
        real = kctldist.load_manifests(REAL_MANIFESTS)
        expect = {
            ("xray", "server"): "/root/catmi/xray",
            ("xray", "client"): "/opt/xray-browser-dialer",
            ("mihomo", "server"): "/root/catmi/mihomo",
            ("mihomo", "client"): "/root/catmi/mihomo-client",
            ("sing-box", "server"): "/root/catmi/sing-box",
            ("sing-box", "client"): "/opt/sb-client",
            ("hysteria2", "server"): "/root/catmi/hy2",
            ("hysteria2", "client"): "/root/catmi/hy2_client",
        }
        for (pid, role), want in expect.items():
            self.assertEqual(real[pid]["install_dirs"][role], want)

    def test_non_kernel_projects_ignored(self):
        """share-service 是 kind=service，不该被当成内核分发 kctl。"""
        self.assertNotIn("share-service", kctldist.load_manifests(REAL_MANIFESTS))

    def test_broken_manifest_is_tolerated(self):
        _write(os.path.join(self.manifests, "projects", "broken.json"), "{not json")
        self.assertEqual(len(self.plan("server")), len(kctldist.PROJECTS))

    def test_dirs_for_returns_both_roles(self):
        self.assertEqual(kctldist.dirs_for("xray", self.manifests),
                         [os.path.join(self.kernels, "xray", "server"),
                          os.path.join(self.kernels, "xray", "client")])

    def test_missing_install_dir_in_manifest(self):
        path = os.path.join(self.manifests, "projects", "mihomo.json")
        doc = _read_json(path)
        doc["project"]["roles"]["server"].pop("install_dir", None)
        _write(path, json.dumps(doc, ensure_ascii=False))
        self.assertEqual(self.item("server", "mihomo")["action"],
                         kctldist.SKIP_NO_INSTALL_DIR)


# ---------------------------------------------------------------- 2. 落地语义
class PlanTests(Sandbox):
    def test_absent_install_dir_is_skipped(self):
        """内核没装 = 目录不存在 → 跳过，且绝不创建目录。"""
        it = self.item("server", "xray")
        self.assertEqual(it["action"], kctldist.SKIP_ABSENT)
        self.assertFalse(os.path.exists(os.path.join(self.kernels, "xray")))

    def test_empty_install_dir_treated_as_absent(self):
        os.makedirs(os.path.join(self.kernels, "mihomo", "server"), exist_ok=True)
        self.assertEqual(self.item("server", "mihomo")["action"], kctldist.SKIP_EMPTY)

    def test_create_when_dir_has_no_kctl(self):
        self.install_kernel("xray", "server")
        self.assertEqual(self.item("server", "xray")["action"], kctldist.ACTION_CREATE)

    def test_uptodate_when_sha_matches(self):
        d = self.install_kernel("xray", "server")
        _write(os.path.join(d, "kctl.sh"), FAKE_KCTL, 0o755)
        self.assertEqual(self.item("server", "xray")["action"], kctldist.ACTION_UPTODATE)

    def test_update_when_sha_differs(self):
        d = self.install_kernel("xray", "server")
        _write(os.path.join(d, "kctl.sh"), "#!/usr/bin/env bash\necho old\n", 0o755)
        it = self.item("server", "xray")
        self.assertEqual(it["action"], kctldist.ACTION_UPDATE)
        self.assertNotEqual(it["current_sha256"], it["vendor_sha256"])

    def test_missing_vendor_skips(self):
        os.unlink(os.path.join(self.vendor, "sing-box", "kctl.sh"))
        self.install_kernel("sing-box", "server")
        self.assertEqual(self.item("server", "sing-box")["action"], kctldist.SKIP_NO_VENDOR)

    def test_broken_vendor_refused(self):
        """发布版语法不过就不落地（宁可没有，也不放个跑不起来的）。"""
        _write(os.path.join(self.vendor, "hysteria2", "kctl.sh"), "if [[ ; then\n", 0o755)
        self.install_kernel("hysteria2", "server")
        self.assertEqual(self.item("server", "hysteria2")["action"], kctldist.SKIP_SYNTAX)

    def test_dest_is_a_directory_is_skipped(self):
        d = self.install_kernel("mihomo", "server")
        os.makedirs(os.path.join(d, "kctl.sh"))
        self.assertEqual(self.item("server", "mihomo")["action"], kctldist.SKIP_BROKEN)

    def test_plan_is_read_only(self):
        self.install_kernel("xray", "server")
        before = sorted(os.listdir(os.path.join(self.kernels, "xray", "server")))
        self.plan("server")
        after = sorted(os.listdir(os.path.join(self.kernels, "xray", "server")))
        self.assertEqual(before, after)


# ---------------------------------------------------------------- 3. 落地行为
class ApplyTests(Sandbox):
    def test_create_installs_and_chmods(self):
        self.install_kernel("xray", "server")
        res = kctldist.apply(self.plan("server"), stamp="100")
        row = [r for r in res if r["project"] == "xray"][0]
        self.assertEqual(row["result"], "created")
        dest = row["dest"]
        self.assertTrue(os.path.isfile(dest))
        self.assertEqual(stat.S_IMODE(os.stat(dest).st_mode) & 0o111, 0o111)
        self.assertEqual(kctldist.sha256_file(dest), row["vendor_sha256"])
        self.assertEqual(row["backup"], "")

    def test_uptodate_does_not_touch_file(self):
        d = self.install_kernel("xray", "server")
        dest = _write(os.path.join(d, "kctl.sh"), FAKE_KCTL, 0o755)
        os.utime(dest, (1_600_000_000, 1_600_000_000))
        res = kctldist.apply(self.plan("server"), stamp="100")
        row = [r for r in res if r["project"] == "xray"][0]
        self.assertEqual(row["result"], kctldist.ACTION_UPTODATE)
        self.assertEqual(int(os.stat(dest).st_mtime), 1_600_000_000)
        self.assertEqual([f for f in os.listdir(d) if ".bak-" in f], [])

    def test_update_backs_up_old_copy(self):
        d = self.install_kernel("xray", "server")
        old = "#!/usr/bin/env bash\necho old-version\n"
        _write(os.path.join(d, "kctl.sh"), old, 0o755)
        res = kctldist.apply(self.plan("server"), stamp="4242")
        row = [r for r in res if r["project"] == "xray"][0]
        self.assertEqual(row["result"], "updated")
        self.assertTrue(row["backup"].endswith("kctl.sh.bak-4242"))
        with open(row["backup"], encoding="utf-8") as fh:
            self.assertEqual(fh.read(), old)
        self.assertEqual(kctldist.sha256_file(row["dest"]), row["vendor_sha256"])

    def test_failure_does_not_raise_and_keeps_old(self):
        """落地失败：结果标 failed、旧文件原样保留、dist 仍然成功返回。"""
        self.install_kernel("xray", "server")
        self.install_kernel("mihomo", "server")
        _write(os.path.join(self.kernels, "mihomo", "server", "kctl.sh"),
               "#!/usr/bin/env bash\necho keep-me\n", 0o755)
        real_copy = shutil.copyfile

        def boom(src, dst, *a, **kw):
            if "xray" in str(dst):
                raise OSError(28, "No space left on device")
            return real_copy(src, dst, *a, **kw)

        shutil.copyfile = boom
        try:
            res = kctldist.apply(self.plan("server"), stamp="7")
        finally:
            shutil.copyfile = real_copy
        rows = {r["project"]: r for r in res}
        self.assertEqual(rows["xray"]["result"], "failed")
        self.assertIn("落地失败", rows["xray"]["message"])
        self.assertFalse(os.path.exists(rows["xray"]["dest"]))
        # 另一个内核照常完成（一个失败不影响其它），旧版本完整进了 .bak
        self.assertEqual(rows["mihomo"]["result"], "updated")
        self.assertTrue(rows["mihomo"]["backup"].endswith("kctl.sh.bak-7"))
        with open(rows["mihomo"]["backup"], encoding="utf-8") as fh:
            self.assertIn("keep-me", fh.read())
        with open(rows["mihomo"]["dest"], encoding="utf-8") as fh:
            self.assertIn("project_version", fh.read())

    def test_dry_run_writes_nothing(self):
        self.install_kernel("xray", "server")
        res = kctldist.apply(self.plan("server"), dry_run=True)
        row = [r for r in res if r["project"] == "xray"][0]
        self.assertEqual(row["result"], "dry-run")
        self.assertFalse(os.path.exists(row["dest"]))


class DistProjectTests(Sandbox):
    def test_dist_project_only_touches_target_kernel(self):
        """一键安装后的补发只动当前内核（kctl + hy2 面板附件）。"""
        self.install_kernel("xray", "server")
        self.install_kernel("mihomo", "server")
        self.install_kernel("hysteria2", "server")
        rows = kctldist.dist_project("hysteria2", "server",
                                     manifests_dir=self.manifests,
                                     vendor_dir=self.vendor)
        names = {(r["project"], r["name"]) for r in rows if r.get("result") == "created"}
        self.assertIn(("hysteria2", "kctl.sh"), names)
        self.assertIn(("hysteria2", "hy2-panel-b.sh"), names)
        self.assertFalse([n for n in names if n[0] != "hysteria2"])
        self.assertTrue(os.path.isfile(os.path.join(
            self.kernels, "hysteria2", "server", "kctl.sh")))
        self.assertFalse(os.path.exists(os.path.join(
            self.kernels, "mihomo", "server", "kctl.sh")))
        self.assertFalse(os.path.exists(os.path.join(
            self.kernels, "xray", "server", "kctl.sh")))


# ---------------------------------------------------------------- 4. 状态与 CLI
class StatusTests(Sandbox):
    def test_status_covers_four_projects_both_roles(self):
        doc = kctldist.status(self.manifests, self.vendor)
        self.assertEqual(list(doc["projects"]), list(kctldist.PROJECTS))
        for pid, item in doc["projects"].items():
            self.assertEqual([r["role"] for r in item["installs"]], list(kctldist.ROLES))
            self.assertTrue(item["distributable"])

    def test_status_states(self):
        self.install_kernel("xray", "server")
        d = os.path.join(self.kernels, "mihomo", "server")
        self.install_kernel("mihomo", "server")
        _write(os.path.join(d, "kctl.sh"), FAKE_KCTL, 0o755)
        doc = kctldist.status(self.manifests, self.vendor)
        xray = {r["role"]: r["state"] for r in doc["projects"]["xray"]["installs"]}
        mihomo = {r["role"]: r["state"] for r in doc["projects"]["mihomo"]["installs"]}
        self.assertEqual(xray["server"], "missing")
        self.assertEqual(xray["client"], "not-installed")
        self.assertEqual(mihomo["server"], "uptodate")

    def test_distributable_false_when_vendor_missing(self):
        os.unlink(os.path.join(self.vendor, "xray", "kctl.sh"))
        doc = kctldist.status(self.manifests, self.vendor)
        self.assertFalse(doc["projects"]["xray"]["distributable"])
        self.assertFalse(doc["projects"]["xray"]["vendor"]["exists"])

    def test_tampered_vendor_detected(self):
        """vendor 里的文件被人改过（与 sources.json 的 sha256 不符）→ 不可分发。"""
        _write(os.path.join(self.vendor, "xray", "kctl.sh"), FAKE_KCTL + "# x\n", 0o755)
        item = kctldist.status(self.manifests, self.vendor)["projects"]["xray"]
        self.assertTrue(item["vendor"]["tampered"])
        self.assertFalse(item["distributable"])

    def test_probe_reports_kernel_version_and_revision(self):
        d = self.install_kernel("hysteria2", "server")
        _write(os.path.join(d, "kctl.sh"), FAKE_KCTL, 0o755)
        row = [r for r in kctldist.status(self.manifests, self.vendor,
                                          probe=True)["projects"]["hysteria2"]["installs"]
               if r["role"] == "server"][0]
        self.assertTrue(row["reported"]["ok"])
        self.assertEqual(row["reported"]["project_version"], "9.9.9")
        self.assertEqual(row["revision"], 12)

    def test_format_status_text(self):
        self.install_kernel("xray", "server")
        d = os.path.join(self.kernels, "mihomo", "server")
        self.install_kernel("mihomo", "server")
        _write(os.path.join(d, "kctl.sh"), FAKE_KCTL, 0o755)
        text = "\n".join(kctldist.format_status(
            kctldist.status(self.manifests, self.vendor)))
        self.assertIn("kctl 分发状态", text)
        self.assertIn("可分发", text)
        self.assertIn("已是最新", text)
        self.assertIn("缺失（该装但没装）", text)
        self.assertIn("未安装", text)
        for pid in kctldist.PROJECTS:
            self.assertIn(pid, text)


class CliTests(Sandbox):
    def _run(self, *args) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, os.path.join(ROOT, "server", "pcc", "kctldist.py"), *args],
            capture_output=True, text=True, timeout=120)

    def test_dist_cli_creates_and_reports(self):
        self.install_kernel("xray", "server")
        proc = self._run("dist", "--role", "server",
                         "--manifests", self.manifests, "--vendor", self.vendor)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("kctl xray 已下发", proc.stdout)
        self.assertIn("kctl mihomo 跳过", proc.stdout)
        self.assertTrue(os.path.isfile(os.path.join(self.kernels, "xray", "server", "kctl.sh")))

    def test_dist_cli_is_idempotent(self):
        self.install_kernel("xray", "server")
        for _ in range(2):
            proc = self._run("dist", "--role", "server",
                             "--manifests", self.manifests, "--vendor", self.vendor)
            self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("kctl xray 已是最新", proc.stdout)

    def test_dist_cli_exit_zero_even_when_everything_fails(self):
        """发布版都不在 → 全跳过，退出码仍 0（安装器不会被拽倒）。"""
        proc = self._run("dist", "--role", "client",
                         "--manifests", self.manifests,
                         "--vendor", os.path.join(self.tmp, "nope"))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("跳过", proc.stdout)

    def test_status_cli_json(self):
        proc = self._run("status", "--json", "--manifests", self.manifests,
                         "--vendor", self.vendor)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        doc = json.loads(proc.stdout)
        self.assertEqual(sorted(doc["projects"]), sorted(kctldist.PROJECTS))
        self.assertTrue(doc["projects"]["sing-box"]["distributable"])

    def test_status_cli_text(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = kctldist.main(["status", "--manifests", self.manifests,
                                "--vendor", self.vendor])
        self.assertEqual(rc, 0)
        self.assertIn("kctl 分发状态", buf.getvalue())


# ---------------------------------------------------------------- 4b. 附件（hy2 面板）
class ArtifactTests(Sandbox):
    """面板与 kctl.sh 走同一条分发链：同一套 create/update/uptodate/安全跳过。

    RN 2026-12-08 的真实教训：kctl.sh 落到了 /root/catmi/hy2/，面板没落，
    于是 `kctl server config validate` 必然 MISSING_DEPENDENCY，一键建节点全红。
    """

    def art(self, role: str, name: str = "hy2-panel-b.sh") -> dict:
        for it in kctldist.plan_artifacts(role, self.manifests, self.vendor):
            if it["project"] == "hysteria2" and it["name"] == name:
                return it
        raise AssertionError(f"附件 {name} 不在 plan_artifacts({role}) 里")

    def test_plan_all_includes_the_panel(self):
        # 只看**单文件**项目（四内核 + hy2 面板）：整目录项目（argo）在
        # `plan_tree()`/`trees` 那套语义里，用 `tree=True` 标记，不混进这张清单。
        names = [(i["project"], i["name"]) for i in
                 kctldist.plan_all("server", self.manifests, self.vendor)
                 if not i.get("tree")]
        self.assertEqual(names, [("xray", "kctl.sh"), ("mihomo", "kctl.sh"),
                                 ("sing-box", "kctl.sh"), ("hysteria2", "kctl.sh"),
                                 ("hysteria2", "hy2-panel-b.sh")],
                         "面板必须和四份 kctl 一起出现在 plan_all 里（同一条链）")

    def test_panel_dest_is_the_install_dir(self):
        """落点仍然只来自 manifest（不硬编码 /root/catmi/hy2）。"""
        it = self.art("server")
        self.assertEqual(it["dest"], os.path.join(self.kernels, "hysteria2", "server",
                                                  "hy2-panel-b.sh"))

    def test_panel_skipped_when_kernel_not_installed(self):
        self.assertEqual(self.art("server")["action"], kctldist.SKIP_ABSENT)
        self.assertFalse(os.path.exists(os.path.join(self.kernels, "hysteria2")))

    def test_panel_created_next_to_kctl(self):
        d = self.install_kernel("hysteria2", "server")
        _write(os.path.join(d, "kctl.sh"), FAKE_KCTL, 0o755)
        res = kctldist.apply(kctldist.plan_artifacts("server", self.manifests,
                                                     self.vendor), stamp="11")
        row = res[0]
        self.assertEqual(row["result"], "created")
        self.assertTrue(os.path.isfile(row["dest"]))
        self.assertEqual(stat.S_IMODE(os.stat(row["dest"]).st_mode) & 0o111, 0o111,
                         "面板要 755（kctl 是 bash 方式调用，但人和内核脚本也会直接跑它）")
        self.assertEqual(kctldist.sha256_file(row["dest"]), row["vendor_sha256"])
        self.assertTrue(os.path.isfile(os.path.join(d, "kctl.sh")),
                        "附件不该把同目录的 kctl.sh 弄丢")

    def test_panel_uptodate_is_not_touched(self):
        d = self.install_kernel("hysteria2", "server")
        dest = _write(os.path.join(d, "hy2-panel-b.sh"), FAKE_PANEL, 0o755)
        os.utime(dest, (1_600_000_000, 1_600_000_000))
        res = kctldist.apply(kctldist.plan_artifacts("server", self.manifests,
                                                     self.vendor), stamp="12")
        self.assertEqual(res[0]["result"], kctldist.ACTION_UPTODATE)
        self.assertEqual(int(os.stat(dest).st_mtime), 1_600_000_000)
        self.assertEqual([f for f in os.listdir(d) if ".bak-" in f], [])

    def test_panel_update_backs_up_old_copy(self):
        d = self.install_kernel("hysteria2", "server")
        old = "#!/usr/bin/env bash\n# __HY2_JSON__ v2.0.0 (old)\n"
        _write(os.path.join(d, "hy2-panel-b.sh"), old, 0o644)
        res = kctldist.apply(kctldist.plan_artifacts("server", self.manifests,
                                                     self.vendor), stamp="13")
        row = res[0]
        self.assertEqual(row["result"], "updated")
        self.assertTrue(row["backup"].endswith("hy2-panel-b.sh.bak-13"))
        with open(row["backup"], encoding="utf-8") as fh:
            self.assertEqual(fh.read(), old)
        with open(row["dest"], encoding="utf-8") as fh:
            self.assertIn("__HY2_JSON__", fh.read())

    def test_panel_without_marker_is_refused(self):
        """发布版面板里没有 __HY2_JSON__ → 拒绝落地（放个老面板等于没放）。"""
        _write(os.path.join(self.vendor, "hysteria2", "hy2-panel-b.sh"),
               "#!/usr/bin/env bash\nexit 0\n", 0o755)
        self.install_kernel("hysteria2", "server")
        it = self.art("server")
        self.assertEqual(it["action"], kctldist.SKIP_NO_MARKER)
        self.assertIn("__HY2_JSON__", it["reason"])

    def test_panel_missing_from_vendor_is_reported(self):
        os.unlink(os.path.join(self.vendor, "hysteria2", "hy2-panel-b.sh"))
        self.install_kernel("hysteria2", "server")
        it = self.art("server")
        self.assertEqual(it["action"], kctldist.SKIP_NO_VENDOR)
        self.assertIn("hy2-panel-b.sh", it["reason"])

    def test_status_reports_panel_per_role(self):
        d = self.install_kernel("hysteria2", "server")
        _write(os.path.join(d, "kctl.sh"), FAKE_KCTL, 0o755)
        doc = kctldist.status(self.manifests, self.vendor)
        h = doc["projects"]["hysteria2"]
        server = [r for r in h["installs"] if r["role"] == "server"][0]
        client = [r for r in h["installs"] if r["role"] == "client"][0]
        self.assertEqual(server["artifacts"][0]["state"], "missing")
        self.assertEqual(server["artifacts"][0]["name"], "hy2-panel-b.sh")
        self.assertEqual(client["artifacts"][0]["state"], "not-installed")
        self.assertTrue(h["artifacts_ok"], "发布版齐、没被改过 → 可分发")
        kctldist.apply(kctldist.plan_artifacts("server", self.manifests, self.vendor))
        doc2 = kctldist.status(self.manifests, self.vendor)
        server2 = [r for r in doc2["projects"]["hysteria2"]["installs"]
                   if r["role"] == "server"][0]
        self.assertEqual(server2["artifacts"][0]["state"], "uptodate")

    def test_status_text_mentions_the_panel(self):
        self.install_kernel("hysteria2", "server")
        text = "\n".join(kctldist.format_status(kctldist.status(self.manifests, self.vendor)))
        self.assertIn("hy2-panel-b.sh", text, "状态表要能看出面板在不在")

    def test_format_plan_does_not_call_the_panel_kctl(self):
        self.install_kernel("hysteria2", "server")
        res = kctldist.apply(kctldist.plan_artifacts("server", self.manifests,
                                                     self.vendor), dry_run=True)
        text = "\n".join(kctldist.format_plan(res))
        self.assertIn("hysteria2 附件 hy2-panel-b.sh", text)
        self.assertNotIn("kctl hysteria2 附件", text)


# ---------------------------------------------------------------- 5. 接线（install.sh / proxyctl）
class WiringTests(unittest.TestCase):
    def _read(self, name: str) -> str:
        with open(os.path.join(ROOT, name), encoding="utf-8") as fh:
            return fh.read()

    def test_install_sh_defines_distribution(self):
        sh = self._read("install.sh")
        self.assertIn("kctl_distribute()", sh)
        self.assertIn("install_vendor()", sh)
        self.assertIn("server/pcc/kctldist.py", sh)
        # 两个入口都接上：install_role 与 update_role
        self.assertEqual(sh.count('kctl_distribute "$ROLE"'), 2)
        self.assertEqual(sh.count("install_vendor"), 3)   # 定义 1 + 调用 2

    def test_install_sh_distribution_never_dies(self):
        """分发段必须只有 warn/return 0，绝不能 die（PCC 安装不能被它带下来）。"""
        sh = self._read("install.sh")
        start = sh.index("kctl_distribute() {")
        end = sh.index("# ---------------------------------------------------------------- install", start)
        body = sh[start:end]
        self.assertNotIn("die ", body)
        self.assertIn("return 0", body)
        self.assertIn("warn", body)

    def test_install_sh_syntax(self):
        proc = subprocess.run(["bash", "-n", os.path.join(ROOT, "install.sh")],
                              capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_proxyctl_has_kctl_subcommand(self):
        sh = self._read("proxyctl")
        self.assertIn("kctl_cmd()", sh)
        self.assertIn("kctl)        kctl_cmd", sh)
        self.assertIn("proxyctl kctl status", sh)

    def test_proxyctl_syntax(self):
        proc = subprocess.run(["bash", "-n", os.path.join(ROOT, "proxyctl")],
                              capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_vendor_copies_present_and_match_sources(self):
        sources = kctldist.read_sources(os.path.join(ROOT, "vendor", "kctl"))
        self.assertEqual(sorted(sources), sorted(kctldist.PROJECTS))
        for pid in kctldist.PROJECTS:
            path = os.path.join(ROOT, "vendor", "kctl", pid, "kctl.sh")
            self.assertTrue(os.path.isfile(path), path)
            self.assertEqual(kctldist.sha256_file(path), sources[pid]["sha256"],
                             f"{pid}: vendor 副本与 sources.json 不一致（改过却没更新清单？）")
            self.assertTrue(sources[pid]["commit"])

    def test_vendor_panel_matches_artifacts_sources(self):
        """真发布版的 hy2 面板必须与 sources.json 的 artifacts 段一致，且带机器入口标记。"""
        arts = kctldist.read_artifact_sources(os.path.join(ROOT, "vendor", "kctl"))
        self.assertIn("hysteria2", arts, "sources.json 缺 artifacts 段（面板没登记来历）")
        rows = {r["name"]: r for r in arts["hysteria2"]}
        self.assertIn("hy2-panel-b.sh", rows)
        path = os.path.join(ROOT, "vendor", "kctl", "hysteria2", "hy2-panel-b.sh")
        self.assertTrue(os.path.isfile(path), path)
        self.assertEqual(kctldist.sha256_file(path), rows["hy2-panel-b.sh"]["sha256"])
        self.assertTrue(rows["hy2-panel-b.sh"]["commit"])
        with open(path, "rb") as fh:
            blob = fh.read()
        self.assertIn(b"__HY2_JSON__", blob, "面板里没有机器入口标记 → kctl 调不动它")
        proc = subprocess.run(["bash", "-n", path], capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr[:300])

    def test_install_sh_logs_panel_state(self):
        """install.sh 的逐核日志也要报附件，否则"kctl 在、面板缺"看起来像正常。"""
        with open(os.path.join(ROOT, "install.sh"), encoding="utf-8") as fh:
            sh = fh.read()
        self.assertIn("artifacts", sh)
        self.assertIn("附件 ${arts}", sh)

    def test_sync_script_copies_the_panel(self):
        with open(os.path.join(ROOT, "scripts", "sync_vendor_kctl.sh"),
                  encoding="utf-8") as fh:
            src = fh.read()
        self.assertIn("hy2-panel-b.sh", src)
        self.assertIn("ARTIFACTS=", src)
        self.assertIn("artifacts", src)

    def test_vendor_scripts_are_valid_bash(self):
        for pid in kctldist.PROJECTS:
            path = os.path.join(ROOT, "vendor", "kctl", pid, "kctl.sh")
            proc = subprocess.run(["bash", "-n", path], capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, f"{pid}: {proc.stderr[:200]}")

    def test_sync_script_syntax(self):
        proc = subprocess.run(["bash", "-n", os.path.join(ROOT, "scripts", "sync_vendor_kctl.sh")],
                              capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)


# ---------------------------------------------------------------- 6. 能力缓存 TTL
class CapsTtlTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="pcc-kctldist-ttl-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        kernelcli.invalidate()

    def tearDown(self):
        kernelcli.invalidate()

    def test_ttl_is_30_seconds(self):
        self.assertEqual(kernelcli.caps_ttl(), 30.0)
        self.assertEqual(kernelcli._CAPS_TTL, 30.0)

    def test_cache_expires_after_ttl(self):
        """30s 内命中缓存；超过 30s 必须重探（旧值 300s 是"装完界面还显示旧能力"的根因）。"""
        calls = []

        def fake_data(project, *args, **kw):
            calls.append(project)
            return {"role": "server", "commands": {"x": {"supported": True}}}

        orig_data, orig_avail, orig_time = kernelcli.data, kernelcli.available, kernelcli.time.time
        clock = [1000.0]
        kernelcli.data = fake_data
        kernelcli.available = lambda p: True
        kernelcli.time.time = lambda: clock[0]
        try:
            kernelcli.capabilities("xray")
            self.assertEqual(len(calls), 1)
            clock[0] += 29.0
            kernelcli.capabilities("xray")          # 仍在 TTL 内 → 命中缓存
            self.assertEqual(len(calls), 1)
            clock[0] += 2.0                         # 31s → 过期
            kernelcli.capabilities("xray")
            self.assertEqual(len(calls), 2)
        finally:
            kernelcli.data, kernelcli.available = orig_data, orig_avail
            kernelcli.time.time = orig_time

    def test_invalidate_forces_refresh(self):
        calls = []
        orig_data, orig_avail = kernelcli.data, kernelcli.available
        kernelcli.data = lambda p, *a, **k: (calls.append(p), {"commands": {}})[1]
        kernelcli.available = lambda p: True
        try:
            kernelcli.capabilities("mihomo")
            kernelcli.capabilities("mihomo")
            self.assertEqual(len(calls), 1)
            kernelcli.invalidate("mihomo")
            kernelcli.capabilities("mihomo")
            self.assertEqual(len(calls), 2)
        finally:
            kernelcli.data, kernelcli.available = orig_data, orig_avail


class FindKctlManifestTests(unittest.TestCase):
    """find_kctl 必须优先看 manifest 声明过的安装目录（分发机制的官方落点）。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="pcc-kctldist-find-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self._old_env = {k: os.environ.get(k) for k in
                         ("PCC_MANIFESTS_DIR", "PCC_KERNEL_XRAY_DIR", "PCC_KERNEL_XRAY_KCTL")}
        manifests = os.path.join(self.tmp, "manifests", "projects")
        install_dir = os.path.join(self.tmp, "custom-xray")
        os.makedirs(install_dir, exist_ok=True)
        _write(os.path.join(install_dir, "kctl.sh"), FAKE_KCTL, 0o755)
        _write(os.path.join(manifests, "xray.json"), json.dumps({
            "project": {"id": "xray", "kind": "kernel",
                        "roles": {"server": {"supported": True,
                                             "install_dir": install_dir}}}}))
        os.environ["PCC_MANIFESTS_DIR"] = os.path.join(self.tmp, "manifests")
        for var in ("PCC_KERNEL_XRAY_DIR", "PCC_KERNEL_XRAY_KCTL"):
            os.environ.pop(var, None)
        kernelcli.invalidate()

    def tearDown(self):
        for k, v in self._old_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        kernelcli.invalidate()

    def test_manifest_dir_is_used(self):
        found = kernelcli.find_kctl("xray")
        self.assertTrue(found.endswith(os.path.join("custom-xray", "kctl.sh")), found)
        self.assertTrue(kernelcli.available("xray"))

    def test_env_still_wins_over_manifest(self):
        other = os.path.join(self.tmp, "env-xray")
        os.makedirs(other, exist_ok=True)
        _write(os.path.join(other, "kctl.sh"), FAKE_KCTL, 0o755)
        os.environ["PCC_KERNEL_XRAY_DIR"] = other
        self.assertIn("env-xray", kernelcli.find_kctl("xray"))


class DistStateInStatusAllTests(Sandbox):
    def test_status_all_carries_vendor_state(self):
        env = os.environ.copy()
        os.environ["PCC_MANIFESTS_DIR"] = self.manifests
        os.environ["PCC_KCTL_VENDOR"] = self.vendor
        try:
            kernelcli.invalidate()
            doc = kernelcli.status_all()
        finally:
            for k, v in env.items():
                if k.startswith("PCC_MANIFESTS_DIR") or k.startswith("PCC_KCTL_VENDOR"):
                    os.environ.pop(k, None)
            kernelcli.invalidate()
        self.assertEqual(set(doc), set(kernelcli.PROJECTS))
        for pid, row in doc.items():
            self.assertIn("vendor", row)
            self.assertEqual(row["vendor"]["state"], "not-installed")
            self.assertTrue(row["vendor"]["vendor_sha256"])

    def test_status_all_prefers_the_role_that_actually_has_kctl(self):
        """两个角色的目录都在时，报告"真有 kctl 的那一行"，别被另一个角色的缺失带偏。"""
        env = os.environ.copy()
        os.environ["PCC_MANIFESTS_DIR"] = self.manifests
        os.environ["PCC_KCTL_VENDOR"] = self.vendor
        try:
            # server 目录在但没 kctl；client 目录在且已是最新（CC 的真实形状）
            self.install_kernel("mihomo", "server")
            d = self.install_kernel("mihomo", "client")
            _write(os.path.join(d, "kctl.sh"), FAKE_KCTL, 0o755)
            kernelcli.invalidate()
            row = kernelcli.status_all()["mihomo"]["vendor"]
        finally:
            for k in ("PCC_MANIFESTS_DIR", "PCC_KCTL_VENDOR"):
                if k in env:
                    os.environ[k] = env[k]
                else:
                    os.environ.pop(k, None)
            kernelcli.invalidate()
        self.assertEqual(row["state"], "uptodate")
        self.assertEqual(row["role"], "client")
        self.assertTrue(row["installed"])


if __name__ == "__main__":
    unittest.main()
